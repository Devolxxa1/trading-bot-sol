"""FUNCTION 9: Notifications (console log + optional Telegram alerts).

Telegram policy: ONLY trade outcomes (buy/sell/loss) and critical errors.
No scan spam, no WATCH spam.
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.http_client import ApiClient

log = logging.getLogger("memecoin.notify")


class Notifier:
    def __init__(self, cfg=None, client: ApiClient | None = None):
        self.cfg = cfg or CFG
        self.client = client or ApiClient()
        self.telegram_enabled = bool(self.cfg.telegram_bot_token and self.cfg.telegram_chat_id)

    def send(self, message: str, level: str = "info", telegram: bool = False) -> None:
        """Log always; send to Telegram only when telegram=True."""
        getattr(log, level if level in {"info", "warning", "error"} else "info")(message)
        if telegram and self.telegram_enabled:
            try:
                self.client.post(
                    f"https://api.telegram.org/bot{self.cfg.telegram_bot_token}/sendMessage",
                    json_body={"chat_id": self.cfg.telegram_chat_id, "text": str(message)[:3900]},
                )
            except Exception as exc:
                log.warning("Telegram notification failed: %s", exc)

    def trade(self, message: str, level: str = "info") -> None:
        """Trade outcome notification (goes to Telegram)."""
        self.send(message, level=level, telegram=True)

    def decision(self, decision: Any) -> None:
        # Console-only. No Telegram spam for scan decisions.
        if decision.action == "ENTER":
            log.info("APE CANDIDATE %s (%s) score=%.0f | %s", decision.symbol, decision.mint[:8], decision.score, "; ".join(decision.reasons[:3]))
        elif decision.action == "WATCH":
            log.info("WATCH %s (%s) score=%.0f | %s", decision.symbol, decision.mint[:8], decision.score, "; ".join(decision.reasons[:2]))
        else:
            log.debug("SKIP %s score=%.0f", getattr(decision, "symbol", "?"), getattr(decision, "score", 0))
