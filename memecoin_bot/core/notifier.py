"""FUNCTION 9: Notifications (console log + optional Telegram alerts).

Telegram policy: ONLY trade outcomes (buy/sell/loss) and critical errors.
No scan spam, no WATCH spam. Trade outcomes include a PNG receipt card with
the coin image and big profit/loss percentage (falls back to plain text).
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.http_client import ApiClient
from core.trade_card import build_trade_card

log = logging.getLogger("memecoin.notify")


class Notifier:
    def __init__(self, cfg=None, client: ApiClient | None = None):
        self.cfg = cfg or CFG
        self.client = client or ApiClient()
        self.telegram_enabled = bool(self.cfg.telegram_bot_token and self.cfg.telegram_chat_id)
        self._chats = [
            c.strip() for c in str(self.cfg.telegram_chat_id or "").split(",") if c.strip()
        ]

    def send(self, message: str, level: str = "info", telegram: bool = False) -> None:
        """Log always; send to Telegram only when telegram=True."""
        getattr(log, level if level in {"info", "warning", "error"} else "info")(message)
        if telegram and self.telegram_enabled:
            for chat in self._chats:
                try:
                    self.client.post(
                        f"https://api.telegram.org/bot{self.cfg.telegram_bot_token}/sendMessage",
                        json_body={"chat_id": chat, "text": str(message)[:3900]},
                    )
                except Exception as exc:
                    log.warning("Telegram notification failed: %s", exc)

    def _send_photo(self, png: bytes, caption: str) -> bool:
        post_multipart = getattr(self.client, "post_multipart", None)
        if post_multipart is None:
            return False
        sent = 0
        for chat in self._chats:
            try:
                post_multipart(
                    f"https://api.telegram.org/bot{self.cfg.telegram_bot_token}/sendPhoto",
                    data={"chat_id": chat, "caption": str(caption)[:1024]},
                    files={"photo": ("trade_card.png", png, "image/png")},
                )
                sent += 1
            except Exception as exc:
                log.warning("Telegram sendPhoto failed for %s: %s", chat, exc)
        return sent > 0

    def trade(self, message: str, level: str = "info", card: dict[str, Any] | None = None) -> None:
        """Trade outcome notification (PNG card + caption, or plain text fallback)."""
        getattr(log, level if level in {"info", "warning", "error"} else "info")(message)
        if not self.telegram_enabled:
            return
        sent = False
        if card and getattr(self.cfg, "trade_card_images", True):
            try:
                png = build_trade_card(**card)
            except Exception as exc:
                log.warning("Trade card generation failed: %s", exc)
                png = None
            if png:
                sent = self._send_photo(png, message)
        if not sent:
            self.send(message, level=level, telegram=True)

    def decision(self, decision: Any) -> None:
        # Console-only. No Telegram spam for scan decisions.
        if decision.action == "ENTER":
            log.info("APE CANDIDATE %s (%s) score=%.0f | %s", decision.symbol, decision.mint[:8], decision.score, "; ".join(decision.reasons[:3]))
        elif decision.action == "WATCH":
            log.info("WATCH %s (%s) score=%.0f | %s", decision.symbol, decision.mint[:8], decision.score, "; ".join(decision.reasons[:2]))
        else:
            log.debug("SKIP %s score=%.0f", getattr(decision, "symbol", "?"), getattr(decision, "score", 0))
