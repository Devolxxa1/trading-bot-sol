"""FUNCTION 7: Live rug-pull monitor on open positions ('observe rug pull').

While targets.py handles planned exits (2x, 3x, 5x ... and stop loss), this
module watches for an actual rug unfolding and triggers an emergency market
sell before the TP ladder can help:
  - liquidity vanishing vs observed peak
  - sudden price collapse from peak
  - Rugcheck degrading into DANGER/RUG on re-check
  - sell-side avalanche in recent transactions
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.models import Position, RugReport, TokenSnapshot

log = logging.getLogger("memecoin.monitor")


class PositionMonitor:
    def __init__(self, cfg=None):
        self.cfg = cfg or CFG

    def check(
        self,
        position: Position,
        current_price: float,
        snap: TokenSnapshot | None,
        rug: RugReport | None = None,
    ) -> dict[str, Any] | None:
        """Return an emergency-exit instruction if a rug is detected, else None.

        `current_price` and `position.peak_price` are in the position's quote
        currency (e.g. SOL per token).
        """
        if position.status != "OPEN":
            return None

        triggers: list[str] = []

        if current_price > position.peak_price:
            position.peak_price = current_price

        if snap is not None:
            if snap.liquidity_usd > position.peak_liquidity_usd:
                position.peak_liquidity_usd = snap.liquidity_usd

            peak_liq = position.peak_liquidity_usd or snap.liquidity_usd
            if snap.liquidity_usd <= 0:
                triggers.append("liquidity gone (pair drained)")
            elif peak_liq > 0:
                liq_drop = (peak_liq - snap.liquidity_usd) / peak_liq * 100.0
                if liq_drop >= self.cfg.rug_exit_liquidity_drop_pct:
                    triggers.append(f"liquidity dropped {liq_drop:.0f}% from peak ${peak_liq:,.0f}")

            total_5m = snap.buys_5m + snap.sells_5m
            if total_5m >= 20 and snap.buy_sell_ratio_5m < 0.35:
                triggers.append(f"sell avalanche (buy/sell {snap.buy_sell_ratio_5m:.2f})")

        peak_price = position.peak_price or position.entry_price
        if peak_price > position.entry_price * 1.15 and peak_price > 0 and current_price > 0:
            price_drop = (peak_price - current_price) / peak_price * 100.0
            if price_drop >= self.cfg.rug_exit_price_drop_pct:
                triggers.append(f"price crashed {price_drop:.0f}% from peak")

        if rug is not None:
            if rug.verdict in {"RUG", "DANGER"} or rug.score >= 65:
                triggers.append(f"rug re-check {rug.verdict} (score {rug.score:.0f})")
            if any("CRITICAL" in f for f in rug.flags):
                triggers.append("new critical rug flag on re-check")

        if not triggers:
            # Smart momentum-fade profit lock: don't round-trip a solid winner when sellers take over.
            fade_enabled = bool(getattr(self.cfg, "momentum_fade_exit", False))
            fade_min_mult = float(getattr(self.cfg, "momentum_fade_min_mult", 1.18))
            mult = current_price / position.entry_price if position.entry_price > 0 else 0.0
            if (
                fade_enabled
                and snap is not None
                and mult >= fade_min_mult
                and (snap.buys_5m + snap.sells_5m) >= 15
                and snap.buy_sell_ratio_5m < 0.72
                and snap.price_change_5m_pct <= -6.0
            ):
                reason = (
                    f"PROFIT LOCK: momentum faded at {mult:.2f}x "
                    f"(b/s {snap.buy_sell_ratio_5m:.2f}, 5m {snap.price_change_5m_pct:.1f}%)"
                )
                log.info("%s %s -> %s", position.symbol, position.mint[:8], reason)
                return {
                    "action": "MOMENTUM_EXIT",
                    "sell_pct": 100.0,
                    "reason": reason,
                    "triggers": [reason],
                }
            return None

        reason = "RUG EXIT: " + "; ".join(triggers[:4])
        log.warning("%s %s -> %s", position.symbol, position.mint[:8], reason)
        return {
            "action": "EMERGENCY_EXIT",
            "sell_pct": 100.0,
            "reason": reason,
            "triggers": triggers,
        }
