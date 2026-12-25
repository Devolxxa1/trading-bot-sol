"""Telegram-first multi-chain trading bot (meme + utility tokens).

Paper mode uses REAL market prices (DexScreener) with demo USD balance.
Live mode is optional and currently Solana-only (Jupiter).

Setup:
  1. Create a bot with @BotFather, copy its token
  2. python main.py init   -> creates .env
  3. Fill TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in .env
  4. python main.py        -> starts Telegram polling + monitor + health server
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import requests

for stream in (sys.stdout, sys.stderr):
    if hasattr(stream, "reconfigure"):
        stream.reconfigure(encoding="utf-8", errors="replace")

from tg_config import BASE_DIR, TGConfig
from tgcore.classifier import classify
from tgcore.dashboard import DASHBOARD_HTML
from tgcore.hold_advisor import advise_hold
from tgcore.telegram_handler import TelegramController


def setup_logging(cfg: TGConfig) -> None:
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


def cmd_init() -> int:
    target = os.path.join(BASE_DIR, ".env")
    example = os.path.join(BASE_DIR, ".env.example")
    if os.path.exists(target):
        print(f".env already exists at {target} (left untouched)")
        return 0
    shutil.copyfile(example, target)
    print(f"Created {target}. Add your TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, then run: python main.py")
    return 0


def poll_updates(controller: TelegramController, offset: int | None) -> int | None:
    token = controller.cfg.telegram_bot_token
    url = f"https://api.telegram.org/bot{token}/getUpdates"
    params: dict[str, object] = {"timeout": 25}
    if offset is not None:
        params["offset"] = offset
    response = requests.get(url, params=params, timeout=35)
    response.raise_for_status()
    for update in response.json().get("result", []):
        offset = update["update_id"] + 1
        message = update.get("message") or update.get("edited_message")
        if not message:
            continue
        chat_id = str(message.get("chat", {}).get("id", ""))
        if chat_id not in (controller.cfg.allowed_chats or set()):
            logging.warning("Ignoring unauthorized chat %s", chat_id)
            continue
        text = message.get("text") or ""
        reply = controller.handle(text, chat_id)
        controller.notifier.send(reply, chat_id)
    return offset


def polling_loop(controller: TelegramController) -> None:
    offset: int | None = None
    while True:
        try:
            offset = poll_updates(controller, offset)
        except Exception:
            logging.exception("Telegram polling failed")
            time.sleep(5)


def background_loop(controller: TelegramController) -> None:
    from memecoin_bot.core.executor import quote_price_usd

    last_scan = 0.0
    while True:
        try:
            # Always monitor open positions (watch/exit/rug protection).
            controller.bot.monitor_once()
            quote_usd = quote_price_usd(controller.bot.client)
            for pos in controller.bot.portfolio.open_positions:
                snap = controller.bot.discovery.fetch_pair_by_address(pos.pair_address, getattr(pos, "chain_id", None))
                if snap is None:
                    continue
                profile = classify(snap)
                rug = None
                last_rc = controller.bot._last_rug_check.get(pos.mint, 0.0)
                if time.time() - last_rc >= controller.core_cfg.rug_rescore_minutes * 60:
                    rug = controller.bot.rug_scanner.check(pos.mint, snap)
                    controller.bot._last_rug_check[pos.mint] = time.time()
                advice = advise_hold(
                    pos, snap.price_usd / quote_usd, snap, profile, rug, controller.core_cfg
                )
                previous = controller._last_advice.get(pos.mint)
                if previous != advice.action:
                    controller._last_advice[pos.mint] = advice.action
                    if controller.cfg.alert_on_hold_change and previous is not None:
                        controller.notifier.send(
                            f"📢 Hold alert\n{advice.format()}",
                            sorted(controller.cfg.allowed_chats or set())[0]
                            if controller.cfg.allowed_chats else None,
                        )

            # Auto scan + research + buy on schedule (no manual /scan needed).
            now = time.time()
            if controller.autotrade and not controller.paused and (now - last_scan >= controller.cfg.scan_interval_seconds):
                last_scan = now
                logging.info("Auto-scan running (autotrade=%s)", controller.autotrade)
                controller.bot.scan_once(execute=True)

            time.sleep(max(5, controller.cfg.monitor_interval_seconds))
        except KeyboardInterrupt:
            break
        except Exception:
            logging.exception("Background monitor failed")
            time.sleep(max(5, controller.cfg.monitor_interval_seconds))


def start_health_server(controller: TelegramController) -> None:
    class Handler(BaseHTTPRequestHandler):
        def _send(self, body: str, status: int = 200, content_type: str = "text/plain; charset=utf-8") -> None:
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path in {"/", "/health"}:
                self._send("OK\n")
            elif path == "/status":
                self._send(controller.bot.portfolio.summary() + "\n")
            elif path == "/dashboard":
                self._send(DASHBOARD_HTML, content_type="text/html; charset=utf-8")
            elif path == "/api/state":
                self._send(
                    json.dumps(controller.bot.desk_state(), default=str),
                    content_type="application/json; charset=utf-8",
                )
            else:
                self._send("Not found\n", 404)

        def log_message(self, fmt, *args):  # noqa: A003
            return

    server = ThreadingHTTPServer(("0.0.0.0", controller.cfg.port), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logging.info("Health server listening on :%s", controller.cfg.port)


def main() -> int:
    parser = argparse.ArgumentParser(description="Telegram-first multi-chain trading bot")
    parser.add_argument("command", nargs="?", default="run", choices=["init", "run"])
    args = parser.parse_args()
    if args.command == "init":
        return cmd_init()

    cfg = TGConfig()
    setup_logging(cfg)
    controller = TelegramController(cfg)
    start_health_server(controller)
    controller.notifier.send(
        f"🤖 Bot online | {cfg.mode.upper()} demo (real prices) | "
        f"Chains: {cfg.chains} | Balance {controller.bot.portfolio.balance:.2f} {controller.core_cfg.quote_symbol} | "
        f"Autotrade {'ON' if controller.autotrade else 'OFF'}\nSend /help for commands."
    )
    threading.Thread(target=background_loop, args=(controller,), daemon=True).start()
    polling_loop(controller)
    return 0
if __name__ == "__main__":
    sys.exit(main())
