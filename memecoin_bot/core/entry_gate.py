"""FUNCTION 4 / SNIPER agent: entry timing & final decision gate.

Combines reports from:
  - RUG (safety/authority checks)
  - WHALE (top-wallet concentration & dump flow)
  - SHILL (research / socials / category)
  - SIGNAL (rolling EMA5/EMA13 & volume velocity)
  - RISK (hard portfolio/safety vetoes)
into one explainable ENTER / WATCH / SKIP decision.
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.models import Decision, ResearchReport, RugReport, TokenSnapshot
from core.risk_guard import RiskGuard
from core.signal_engine import SignalEngine

log = logging.getLogger("memecoin.entry")


def _momentum_score(snap: TokenSnapshot) -> float:
    """Backward-compatible wrapper around SignalEngine momentum score."""
    return SignalEngine().evaluate(snap, record=False).score


class EntryGate:
    def __init__(self, cfg=None, risk_guard: RiskGuard | None = None, signal_engine: SignalEngine | None = None):
        self.cfg = cfg or CFG
        self.risk_guard = risk_guard or RiskGuard(self.cfg)
        self.signal_engine = signal_engine or SignalEngine(self.cfg)

    def evaluate(
        self,
        snap: TokenSnapshot,
        portfolio: dict[str, Any],
        rug: RugReport | None = None,
        research: ResearchReport | None = None,
        whale: Any | None = None,
        signal: Any | None = None,
        *,
        category: str = "MEME",
        max_rug_override: float | None = None,
        min_research_override: float | None = None,
    ) -> Decision:
        reasons: list[str] = []
        rug = rug or RugReport(mint=snap.mint, score=0, verdict="UNKNOWN")
        research = research or ResearchReport(mint=snap.mint, score=0, verdict="UNKNOWN")
        if signal is None:
            signal = self.signal_engine.evaluate(snap, record=False)

        vetoes = self.risk_guard.evaluate_vetoes(
            snap,
            portfolio,
            rug,
            research,
            whale=whale,
            signal=signal,
            max_rug_override=max_rug_override,
            min_research_override=min_research_override,
        )
        if vetoes:
            return Decision(
                snap.mint,
                snap.symbol,
                "SKIP",
                0.0,
                reasons,
                vetoes,
                snap,
                rug,
                research,
                whale=whale,
                signal=signal,
                category=category,
            )

        momentum = float(getattr(signal, "score", 50.0))
        whale_penalty = 0.0
        if whale is not None:
            whale_penalty = min(15.0, max(0.0, (float(getattr(whale, "score", 0.0)) - 25.0) * 0.25))

        score = round(
            max(0.0, min(100.0, research.score * 0.40 + (100.0 - rug.score) * 0.30 + momentum * 0.30 - whale_penalty)),
            1,
        )

        reasons.append(f"research {research.verdict} ({research.score:.0f})")
        reasons.append(f"rug {rug.verdict} ({rug.score:.0f})")
        reasons.append(
            f"signal {getattr(signal, 'bias', 'NEUTRAL')} ({momentum:.0f}), buy/sell {snap.buy_sell_ratio_5m:.2f}"
        )
        if whale is not None:
            reasons.append(f"whale {getattr(whale, 'verdict', 'UNKNOWN')} ({getattr(whale, 'score', 0):.0f})")
        reasons.append(f"liquidity ${snap.liquidity_usd:,.0f}, 5m vol ${snap.volume_5m_usd:,.0f}")

        if score >= self.cfg.min_entry_score:
            action = "ENTER"
        elif score >= self.cfg.watch_entry_score:
            action = "WATCH"
        else:
            action = "SKIP"
            reasons.append(f"score {score:.0f} below entry threshold {self.cfg.min_entry_score:.0f}")

        return Decision(
            snap.mint,
            snap.symbol,
            action,
            score,
            reasons,
            vetoes,
            snap,
            rug,
            research,
            whale=whale,
            signal=signal,
            category=category,
        )
