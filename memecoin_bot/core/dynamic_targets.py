"""Dynamic / adaptive take-profit & stop-loss planner (TARGET_MODE=dynamic).

Instead of rigid round multiples (2x / 3x / 5x / 10x) that often miss real
peaks like 1.47x or 1.91x, this computes token-specific targets and stop/BE
levels from live market structure:
  - Category (MEME vs UTILITY)
  - Liquidity depth & 24h turnover
  - Momentum / volume velocity / EMA trend (SIGNAL report)
  - Order-flow buy/sell pressure
  - Rug & whale risk penalty (tightens targets on riskier setups)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.models import RugReport, Target, TokenSnapshot


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


@dataclass
class DynamicPlan:
    targets: list[Target]
    multiples: list[tuple[float, float]]
    stop_loss_pct: float
    breakeven_trigger_pct: float
    trailing_stop_pct: float
    rationale: list[str] = field(default_factory=list)

    def summary(self) -> str:
        rungs = ", ".join(f"{m:.2f}x ({p:.0f}%)" for m, p in self.multiples)
        return f"{rungs} | SL -{self.stop_loss_pct:.0f}% | BE +{self.breakeven_trigger_pct:.0f}%"


def plan_dynamic_targets(
    entry_price: float,
    snap: TokenSnapshot,
    *,
    category: str = "MEME",
    rug: RugReport | None = None,
    whale: Any | None = None,
    signal: Any | None = None,
    base_stop_loss_pct: float = 18.0,
    base_breakeven_pct: float = 25.0,
    base_trailing_pct: float = 16.0,
) -> DynamicPlan:
    """Compute adaptive, non-round TP multiples tailored to this exact setup."""
    rationale: list[str] = []

    is_utility = category.upper() == "UTILITY"
    # Starting anchors before market adjustments
    if is_utility:
        tp1, tp2, tp3 = 1.28, 1.62, 2.35
        rationale.append("utility pace")
    else:
        tp1, tp2, tp3 = 1.38, 1.88, 2.85
        rationale.append("meme pace")

    # 1. Liquidity depth: deeper pools take more capital to multiply
    liq = max(snap.liquidity_usd, 1.0)
    if liq >= 250_000:
        liq_factor = 0.86
        rationale.append("deep liq (tighter)")
    elif liq >= 100_000:
        liq_factor = 0.94
    elif liq <= 35_000:
        liq_factor = 1.12
        rationale.append("smaller liq (wider swing)")
    else:
        liq_factor = 1.0

    # 2. Signal momentum & volume velocity
    sig_score = float(getattr(signal, "score", 55.0)) if signal is not None else 55.0
    vel = float(getattr(signal, "volume_velocity", 1.0)) if signal is not None else 1.0
    bias = str(getattr(signal, "bias", "NEUTRAL")).upper() if signal is not None else "NEUTRAL"

    flow_factor = 1.0
    if bias == "BULLISH" and vel >= 1.5:
        flow_factor += 0.14
        rationale.append(f"strong vol {vel:.1f}x")
    elif vel >= 1.2 or snap.buy_sell_ratio_5m >= 1.45:
        flow_factor += 0.06
        rationale.append(f"flow {snap.buy_sell_ratio_5m:.2f}x")
    elif snap.buy_sell_ratio_5m < 1.12 or sig_score < 55:
        flow_factor -= 0.09
        rationale.append("mild flow (bank early)")

    # 3. Micro-adjustment from turnover so targets adapt smoothly to volatility
    turnover = snap.volume_24h_usd / liq
    vol_adj = _clamp((turnover - 6.0) * 0.008, -0.06, 0.14)
    if abs(vol_adj) >= 0.04:
        rationale.append(f"turnover {turnover:.1f}x")

    # 4. Risk compression: higher rug/whale scores pull targets closer for safer exits
    rug_score = float(rug.score) if rug is not None else 10.0
    whale_score = float(getattr(whale, "score", 0.0)) if whale is not None else 0.0
    risk_drag = _clamp((rug_score - 8.0) * 0.006 + max(0.0, whale_score - 25.0) * 0.004, 0.0, 0.18)
    if risk_drag >= 0.06:
        rationale.append(f"risk-tightened (rug {rug_score:.0f})")

    # Compute distinct, non-round multiples (e.g., 1.41x, 1.91x, 2.94x)
    tp1_mult = round(_clamp(1.0 + (tp1 - 1.0) * liq_factor * (0.95 + flow_factor * 0.1) * (1.0 - risk_drag * 0.7), 1.18, 1.65), 2)
    tp2_mult = round(_clamp(1.0 + (tp2 - 1.0) * liq_factor * (flow_factor + vol_adj) * (1.0 - risk_drag), max(tp1_mult + 0.25, 1.48), 2.85), 2)
    tp3_mult = round(_clamp(1.0 + (tp3 - 1.0) * liq_factor * (flow_factor + vol_adj * 1.3) * (1.0 - risk_drag), max(tp2_mult + 0.45, 2.10), 6.50), 2)

    # Split: lock more on TP1/TP2 when risk is elevated; let runner breathe when clean + bullish
    if risk_drag >= 0.08 or sig_score < 58:
        multiples = [(tp1_mult, 45.0), (tp2_mult, 60.0), (tp3_mult, 100.0)]
    elif bias == "BULLISH" and vel >= 1.4 and rug_score <= 12:
        multiples = [(tp1_mult, 30.0), (tp2_mult, 45.0), (tp3_mult, 100.0)]
    else:
        multiples = [(tp1_mult, 35.0), (tp2_mult, 50.0), (tp3_mult, 100.0)]

    # Dynamic stop loss & breakeven trigger (tighter on utility / weak setups)
    stop_loss_pct = round(_clamp(base_stop_loss_pct * (0.85 if is_utility else 1.0) * (1.0 - risk_drag * 0.5), 10.0, 20.0), 1)
    be_trigger_pct = round(_clamp(min(base_breakeven_pct, (tp1_mult - 1.0) * 65.0), 12.0, 35.0), 1)
    trail_pct = round(_clamp(base_trailing_pct * (0.85 if is_utility else 1.0), 10.0, 22.0), 1)

    targets = [
        Target(multiple=m, sell_pct=pct, trigger_price=round(entry_price * m, 12))
        for m, pct in multiples
    ]

    return DynamicPlan(
        targets=targets,
        multiples=multiples,
        stop_loss_pct=stop_loss_pct,
        breakeven_trigger_pct=be_trigger_pct,
        trailing_stop_pct=trail_pct,
        rationale=rationale,
    )
