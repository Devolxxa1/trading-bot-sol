"""FUNCTION 4: Entry gate ('know when to enter and not to').

Combines the independent rug scanner, project researcher, market momentum and
portfolio risk limits into one explicit, explainable decision:
  ENTER -> ape in
  WATCH -> log and re-check next scan, do not buy
  SKIP  -> do not buy (with exact veto reasons)
"""

from __future__ import annotations

import logging
import time
from typing import Any

from config import CFG
from core.models import Decision, ResearchReport, RugReport, TokenSnapshot

log = logging.getLogger("memecoin.entry")


def _momentum_score(snap: TokenSnapshot) -> float:
    """Short-term momentum quality; penalizes late parabolic/chasing entries."""
    score = 45.0
    # Prefer positive but not vertical 5m move
    m5 = snap.price_change_5m_pct
    if 0 < m5 <= 8:
        score += 18
    elif 8 < m5 <= 20:
        score += 10
    elif m5 > 20:
        score -= min(30.0, (m5 - 20) * 0.8)  # late/chasing
    else:
        score += max(-25.0, m5 * 1.0)

    # 1h trend should be healthy, not already exhausted
    h1 = snap.price_change_1h_pct
    if 0 < h1 <= 40:
        score += 12
    elif 40 < h1 <= 120:
        score += 4
    elif h1 > 120:
        score -= 20
    elif h1 < -15:
        score -= 15

    # Buy pressure / order flow
    ratio = snap.buy_sell_ratio_5m
    if ratio >= 1.2:
        score += 12
    elif ratio >= 1.0:
        score += 5
    else:
        score -= min(20.0, (1.0 - ratio) * 30.0)

    # Volume acceleration (recent activity picking up)
    if snap.volume_5m_usd > 0 and snap.volume_1h_usd > 0:
        if snap.volume_5m_usd > snap.volume_1h_usd / 12.0:
            score += 8
        if snap.volume_1h_usd >= 50000:
            score += 5

    # Liquidity quality
    if snap.liquidity_usd >= 100000:
        score += 5
    elif snap.liquidity_usd < 15000:
        score -= 10

    return max(0.0, min(100.0, score))


class EntryGate:
    def __init__(self, cfg=None):
        self.cfg = cfg or CFG

    def evaluate(
        self,
        snap: TokenSnapshot,
        portfolio: dict[str, Any],
        rug: RugReport | None = None,
        research: ResearchReport | None = None,
    ) -> Decision:
        vetoes: list[str] = []
        reasons: list[str] = []
        rug = rug or RugReport(mint=snap.mint, score=0, verdict="UNKNOWN")
        research = research or ResearchReport(mint=snap.mint, score=0, verdict="UNKNOWN")

        # --- Hard NO-TRADE vetoes (each is a separate, explicit rule) ---
        if snap.mint in set(portfolio.get("blacklist", [])):
            vetoes.append("token blacklisted")
        if snap.mint in set(portfolio.get("held_mints", [])):
            vetoes.append("position already open")
        if rug.verdict in {"RUG", "DANGER"} or rug.score > self.cfg.max_rug_score:
            vetoes.append(f"rug risk {rug.score:.0f} > {self.cfg.max_rug_score:.0f} ({rug.verdict})")
        critical = [f for f in rug.flags if "CRITICAL" in f]
        if critical:
            vetoes.append(critical[0][:140])
        if research.score < self.cfg.min_research_score:
            vetoes.append(f"research score {research.score:.0f} < {self.cfg.min_research_score:.0f}")
        if snap.liquidity_usd < self.cfg.min_liquidity_usd:
            vetoes.append(f"liquidity ${snap.liquidity_usd:,.0f} below minimum")
        if snap.volume_5m_usd < self.cfg.min_volume_5m_usd:
            vetoes.append(f"5m volume ${snap.volume_5m_usd:,.0f} below minimum")
        if snap.buy_sell_ratio_5m < self.cfg.min_buy_sell_ratio:
            vetoes.append(f"sell pressure (buy/sell {snap.buy_sell_ratio_5m:.2f})")
        if snap.price_change_5m_pct > self.cfg.max_price_change_15m_pct:
            vetoes.append(f"parabolic 5m move +{snap.price_change_5m_pct:.0f}% (late ape)")
        if snap.price_change_1h_pct < -20:
            vetoes.append(f"falling knife (1h {snap.price_change_1h_pct:.0f}%)")

        # --- Portfolio / risk vetoes ---
        if len(portfolio.get("open_positions", [])) >= self.cfg.max_positions:
            vetoes.append("max open positions reached")
        if float(portfolio.get("daily_loss", 0.0)) >= self.cfg.max_daily_loss:
            vetoes.append("daily loss limit reached")
        if int(portfolio.get("consecutive_losses", 0)) >= self.cfg.max_consecutive_losses:
            vetoes.append("consecutive loss limit reached")
        cooldown_until = float(portfolio.get("cooldown_until", 0.0))
        if cooldown_until > time.time():
            vetoes.append(f"loss cooldown ({int(cooldown_until - time.time())}s left)")
        if float(portfolio.get("balance", self.cfg.trade_amount)) < self.cfg.trade_amount + self.cfg.reserve_amount:
            vetoes.append("insufficient balance")

        # Performance guard (learn from results): pause new entries when edge is negative.
        closed_trades = int(portfolio.get("closed_trades", 0))
        expectancy = float(portfolio.get("expectancy", 0.0))
        win_rate = float(portfolio.get("win_rate_pct", 0.0))
        min_trades = int(getattr(self.cfg, "min_trades_for_stats", 5))
        if closed_trades >= min_trades and expectancy < 0:
            vetoes.append(f"performance guard: negative expectancy after {closed_trades} trades ({expectancy:+.4f})")
        if closed_trades >= max(10, min_trades) and win_rate < 35.0:
            vetoes.append(f"performance guard: low win rate {win_rate:.1f}% after {closed_trades} trades")

        if vetoes:
            return Decision(snap.mint, snap.symbol, "SKIP", 0.0, reasons, vetoes, snap, rug, research)

        momentum = _momentum_score(snap)
        score = round(research.score * 0.45 + (100.0 - rug.score) * 0.35 + momentum * 0.20, 1)

        reasons.append(f"research {research.verdict} ({research.score:.0f})")
        reasons.append(f"rug {rug.verdict} ({rug.score:.0f})")
        reasons.append(f"momentum {momentum:.0f}, buy/sell {snap.buy_sell_ratio_5m:.2f}")
        reasons.append(f"liquidity ${snap.liquidity_usd:,.0f}, 5m vol ${snap.volume_5m_usd:,.0f}")

        if score >= self.cfg.min_entry_score:
            action = "ENTER"
        elif score >= self.cfg.watch_entry_score:
            action = "WATCH"
        else:
            action = "SKIP"
            reasons.append(f"score {score:.0f} below entry threshold {self.cfg.min_entry_score:.0f}")

        return Decision(snap.mint, snap.symbol, action, score, reasons, vetoes, snap, rug, research)
