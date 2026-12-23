"""FUNCTION: 'Know when to hold' (separate from entry and take-profit logic).

Answers the question a Telegram user asks while watching a position:
"should I still be holding this, or should I trim / get out now?"

Considers category (MEME vs UTILITY), rug degradation, liquidity stability,
order flow, momentum and the staged target ladder.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import tg_config  # noqa: F401  (tg_bot config adds parent directory to sys.path)
from memecoin_bot.config import Config as CoreConfig
from memecoin_bot.core.models import Position, RugReport, TokenSnapshot
from tgcore.classifier import Profile


@dataclass
class HoldAdvice:
    mint: str
    symbol: str
    action: str  # HOLD | TRIM | EXIT
    confidence: float  # 0-100
    reasons: list[str] = field(default_factory=list)
    category: str = "MEME"

    def format(self) -> str:
        icon = {"HOLD": "✋", "TRIM": "✂️", "EXIT": "🚨"}[self.action]
        lines = [f"{icon} {self.action} {self.symbol} ({self.category}, {self.confidence:.0f}% confidence)"]
        lines.extend(f"  - {r}" for r in self.reasons)
        return "\n".join(lines)


def advise_hold(
    position: Position,
    price_quote: float,
    snap: TokenSnapshot,
    profile: Profile,
    rug: RugReport | None = None,
    core_cfg: CoreConfig | None = None,
) -> HoldAdvice:
    cfg = core_cfg or CoreConfig()
    reasons: list[str] = []
    multiple = price_quote / position.entry_price if position.entry_price > 0 else 0.0

    # 1. Hard danger: rug pull or collapsing liquidity -> EXIT immediately.
    if rug is not None and (rug.verdict in {"RUG", "DANGER"} or rug.score >= 65):
        return HoldAdvice(
            position.mint, position.symbol, "EXIT", 95,
            [f"rug risk escalated to {rug.score:.0f} ({rug.verdict})", *rug.flags[:2]],
            profile.category,
        )
    peak_liq = max(position.peak_liquidity_usd, snap.liquidity_usd, 1.0)
    liq_drop = (peak_liq - snap.liquidity_usd) / peak_liq * 100.0
    if liq_drop >= cfg.rug_exit_liquidity_drop_pct:
        return HoldAdvice(
            position.mint, position.symbol, "EXIT", 92,
            [f"liquidity down {liq_drop:.0f}% from peak ${peak_liq:,.0f}"],
            profile.category,
        )

    # 2. Stop-loss / trailing-stop already breached -> EXIT.
    if price_quote <= position.entry_price * (1 - cfg.stop_loss_pct / 100):
        return HoldAdvice(
            position.mint, position.symbol, "EXIT", 90,
            [f"price below -{cfg.stop_loss_pct:.0f}% stop loss"], profile.category,
        )
    if position.trailing_active and position.peak_price > 0:
        trail = profile.trailing_stop_pct
        if price_quote <= position.peak_price * (1 - trail / 100):
            return HoldAdvice(
                position.mint, position.symbol, "EXIT", 88,
                [f"trailing stop (-{trail:.0f}% from peak) triggered"], profile.category,
            )

    # 3. Next target rung reached -> TRIM (let the ladder bank some profit).
    next_target = next((t for t in position.targets if not t.hit), None)
    if next_target and price_quote >= next_target.trigger_price:
        return HoldAdvice(
            position.mint, position.symbol, "TRIM", 85,
            [f"{next_target.multiple:g}x target hit; banking {next_target.sell_pct:g}% of remaining"],
            profile.category,
        )

    # 4. Health checks, weighted differently for MEME vs UTILITY.
    flow_ok = snap.buy_sell_ratio_5m >= 0.9
    liq_ok = liq_drop < 20
    safety_ok = rug is None or rug.score <= profile.max_rug_score + 15
    if profile.category == "MEME":
        trend_ok = snap.price_change_5m_pct > -8 and snap.price_change_1h_pct > -20
        required = (trend_ok, flow_ok, liq_ok, safety_ok)
        fail_reasons = [
            "5m/1h momentum fading",
            "sell pressure outweighing buys",
            "liquidity thinning",
            "rug score elevated",
        ]
    else:
        # Utility tokens move slower; tolerate flat price but not broken structure.
        trend_ok = snap.price_change_1h_pct > -25
        required = (trend_ok, liq_ok, safety_ok)
        fail_reasons = ["structure weakening", "liquidity thinning", "safety degraded"]

    failed = [r for ok, r in zip(required, fail_reasons) if not ok]
    if len(failed) >= 2 or not (liq_ok and safety_ok):
        return HoldAdvice(
            position.mint, position.symbol, "TRIM", 75,
            [f"holding at {multiple:.2f}x, but: {'; '.join(failed or ['safety weakened'])}"],
            profile.category,
        )

    reasons.append(f"holding at {multiple:.2f}x, no rug/liquidity alarm")
    if trend_ok:
        reasons.append("trend intact")
    if flow_ok:
        reasons.append(f"buy/sell flow healthy ({snap.buy_sell_ratio_5m:.2f})")
    if next_target:
        reasons.append(f"next target {next_target.multiple:g}x @ {next_target.trigger_price:.10f}")
    else:
        reasons.append("letting final runner ride trailing stop")

    confidence = 80.0 if not failed else 65.0
    return HoldAdvice(position.mint, position.symbol, "HOLD", confidence, reasons, profile.category)
