"""RISK agent: hard veto engine, drawdown kill-switch, and recoverable cooldowns.

Checks every hard trading rule independently of the SNIPER entry score:
  - blacklist / already held (mint AND chain:mint)
  - rug score & critical authority flags (Mint/Freeze revoked, LP unlocked, honeypot)
  - whale concentration / dump flow
  - liquidity / volume / order-flow / chasing / falling-knife guards
  - portfolio max positions, daily loss ($ AND %), max drawdown auto-kill,
    consecutive losses cooldown, balance check, and recoverable performance guard
"""

from __future__ import annotations

import time
from typing import Any

from config import CFG
from core.models import ResearchReport, RugReport, TokenSnapshot


class RiskGuard:
    def __init__(self, cfg=None):
        self.cfg = cfg or CFG

    def evaluate_vetoes(
        self,
        snap: TokenSnapshot,
        portfolio: dict[str, Any],
        rug: RugReport,
        research: ResearchReport,
        whale: Any | None = None,
        signal: Any | None = None,
        *,
        max_rug_override: float | None = None,
        min_research_override: float | None = None,
    ) -> list[str]:
        vetoes: list[str] = []
        key = f"{getattr(snap, 'chain_id', 'solana').lower()}:{snap.mint.lower()}"
        blacklist = {str(x) for x in portfolio.get("blacklist", [])}
        blacklist_low = {x.lower() for x in blacklist}
        held = {str(x) for x in portfolio.get("held_mints", [])}
        held_low = {x.lower() for x in held}

        if snap.mint in blacklist or key in blacklist_low or snap.mint.lower() in blacklist_low:
            vetoes.append("token blacklisted")
        if snap.mint in held or key in held_low or snap.mint.lower() in held_low:
            vetoes.append("position already open")

        # Safety / Rug vetoes
        max_rug = self.cfg.max_rug_score if max_rug_override is None else float(max_rug_override)
        if rug.verdict in {"RUG", "DANGER"} or rug.score > max_rug:
            vetoes.append(f"rug risk {rug.score:.0f} > {max_rug:.0f} ({rug.verdict})")
        critical = [f for f in rug.flags if "CRITICAL" in f]
        if critical:
            vetoes.append(critical[0][:140])

        # Whale / top-wallet concentration veto
        if whale is not None and getattr(whale, "is_blocked", False):
            detail = whale.flags[0] if getattr(whale, "flags", None) else f"whale verdict {whale.verdict}"
            vetoes.append(f"whale: {detail}")

        # Research quality floor
        min_research = (
            self.cfg.min_research_score if min_research_override is None else float(min_research_override)
        )
        if research.score < min_research:
            vetoes.append(f"research score {research.score:.0f} < {min_research:.0f}")

        # Market quality & chasing vetoes
        if snap.liquidity_usd < self.cfg.min_liquidity_usd:
            vetoes.append(f"liquidity ${snap.liquidity_usd:,.0f} below minimum")
        if snap.volume_5m_usd < self.cfg.min_volume_5m_usd:
            vetoes.append(f"5m volume ${snap.volume_5m_usd:,.0f} below minimum")
        if snap.buy_sell_ratio_5m < self.cfg.min_buy_sell_ratio:
            vetoes.append(f"sell pressure (buy/sell {snap.buy_sell_ratio_5m:.2f})")

        # Strict smart filters: block thin single-wallet candles & chasing/bearish signals
        strict = bool(getattr(self.cfg, "strict_mode", False))
        min_txns = int(getattr(self.cfg, "min_txns_5m", 0))
        if strict and min_txns > 0 and (snap.buys_5m + snap.sells_5m) < min_txns:
            vetoes.append(f"thin 5m activity ({snap.buys_5m + snap.sells_5m} < {min_txns} txns)")
        if strict and signal is not None:
            bias = str(getattr(signal, "bias", "")).upper()
            if bias == "CHASING":
                vetoes.append("signal CHASING: wait for pullback")
            elif bias == "BEARISH":
                vetoes.append("signal BEARISH: momentum against entry")

        max_spike = float(getattr(self.cfg, "max_price_change_5m_pct", self.cfg.max_price_change_15m_pct))
        if snap.price_change_5m_pct > max_spike:
            vetoes.append(f"parabolic 5m move +{snap.price_change_5m_pct:.0f}% (late ape)")
        if snap.price_change_1h_pct > max(max_spike * 1.8, 180.0):
            vetoes.append(f"overextended 1h move +{snap.price_change_1h_pct:.0f}% (late ape)")
        if snap.price_change_1h_pct < -20:
            vetoes.append(f"falling knife (1h {snap.price_change_1h_pct:.0f}%)")

        # Portfolio & auto-kill limits
        if len(portfolio.get("open_positions", [])) >= self.cfg.max_positions:
            vetoes.append("max open positions reached")
        if float(portfolio.get("daily_loss", 0.0)) >= self.cfg.max_daily_loss:
            vetoes.append("daily loss limit reached")

        max_daily_loss_pct = float(getattr(self.cfg, "max_daily_loss_pct", 0.0))
        daily_loss_pct = float(portfolio.get("daily_loss_pct", 0.0))
        if max_daily_loss_pct > 0 and daily_loss_pct >= max_daily_loss_pct:
            vetoes.append(f"daily loss % limit reached ({daily_loss_pct:.1f}% >= {max_daily_loss_pct:.1f}%)")

        max_dd_pct = float(getattr(self.cfg, "max_drawdown_pct", 0.0))
        dd_pct = float(portfolio.get("drawdown_pct", 0.0))
        if max_dd_pct > 0 and dd_pct >= max_dd_pct:
            vetoes.append(f"auto-kill: drawdown {dd_pct:.1f}% >= {max_dd_pct:.1f}%")

        if int(portfolio.get("consecutive_losses", 0)) >= self.cfg.max_consecutive_losses:
            vetoes.append("consecutive loss limit reached")

        cooldown_until = float(portfolio.get("cooldown_until", 0.0))
        if cooldown_until > time.time():
            vetoes.append(f"loss cooldown ({int(cooldown_until - time.time())}s left)")

        if float(portfolio.get("balance", self.cfg.trade_amount)) < self.cfg.trade_amount + self.cfg.reserve_amount:
            vetoes.append("insufficient balance")

        # Recoverable performance guard: uses rolling window and never deadlocks paper data collection.
        closed_trades = int(portfolio.get("closed_trades", 0))
        recent_closed = int(portfolio.get("recent_closed_trades", closed_trades))
        expectancy = float(portfolio.get("recent_expectancy", portfolio.get("expectancy", 0.0)))
        win_rate = float(portfolio.get("recent_win_rate_pct", portfolio.get("win_rate_pct", 0.0)))
        min_trades = int(getattr(self.cfg, "min_trades_for_stats", 20))
        guard_enabled = bool(getattr(self.cfg, "performance_guard_enabled", False))
        if guard_enabled:
            if recent_closed >= min_trades and expectancy < 0:
                vetoes.append(
                    f"performance guard: negative expectancy after {recent_closed} trades ({expectancy:+.4f})"
                )
            if recent_closed >= max(10, min_trades) and win_rate < 35.0:
                vetoes.append(
                    f"performance guard: low win rate {win_rate:.1f}% after {recent_closed} trades"
                )

        return vetoes

    def limits_summary(self) -> dict[str, Any]:
        return {
            "max_clip_pct": float(getattr(self.cfg, "max_clip_pct", 45.0)),
            "mint_freeze": "Revoked",
            "max_top_wallet_pct": float(getattr(self.cfg, "max_top_wallet_pct", 10.0)),
            "hard_stop_pct": -abs(float(getattr(self.cfg, "stop_loss_pct", 18.0))),
            "breakeven_pct": float(getattr(self.cfg, "breakeven_trigger_pct", 35.0)),
            "max_daily_loss_pct": float(getattr(self.cfg, "max_daily_loss_pct", 5.0)),
            "max_drawdown_pct": float(getattr(self.cfg, "max_drawdown_pct", 12.0)),
            "auto_kill": bool(float(getattr(self.cfg, "max_drawdown_pct", 0.0)) > 0),
        }
