"""SIGNAL agent: rolling EMA5/EMA13, volume velocity, and multi-scan momentum.

Tracks observed snapshots per token across scans so the bot doesn't blindly buy
single-tick spikes. Works gracefully even on the very first observation (falls
back cleanly to DexScreener 5m/1h/6h/24h metrics).
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any

from config import CFG
from core.models import TokenSnapshot


def _ema(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    k = 2.0 / (period + 1)
    ema = values[0]
    for v in values[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


@dataclass
class SignalReport:
    mint: str
    score: float  # 0..100
    bias: str  # BULLISH | NEUTRAL | BEARISH | CHASING
    observations: int = 1
    ema5: float = 0.0
    ema13: float = 0.0
    volume_velocity: float = 0.0
    reasons: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class SignalEngine:
    """Maintains rolling per-token history and computes entry momentum signals."""

    def __init__(self, cfg=None, history_len: int = 24):
        self.cfg = cfg or CFG
        self.history_len = history_len
        self._prices: dict[str, deque[float]] = {}
        self._volumes: dict[str, deque[float]] = {}
        self._ratios: dict[str, deque[float]] = {}

    def _key(self, snap: TokenSnapshot) -> str:
        return f"{getattr(snap, 'chain_id', 'solana').lower()}:{snap.mint}"

    def observe(self, snap: TokenSnapshot) -> int:
        key = self._key(snap)
        prices = self._prices.setdefault(key, deque(maxlen=self.history_len))
        vols = self._volumes.setdefault(key, deque(maxlen=self.history_len))
        ratios = self._ratios.setdefault(key, deque(maxlen=self.history_len))
        if snap.price_usd > 0:
            prices.append(snap.price_usd)
        vols.append(snap.volume_5m_usd)
        ratios.append(snap.buy_sell_ratio_5m)
        return len(prices)

    def evaluate(self, snap: TokenSnapshot, *, record: bool = True) -> SignalReport:
        if record:
            self.observe(snap)
        key = self._key(snap)
        prices = list(self._prices.get(key, []))
        vols = list(self._volumes.get(key, []))
        ratios = list(self._ratios.get(key, []))
        obs = len(prices)

        reasons: list[str] = []
        score = 45.0

        # 1. Short-term 5m momentum (reward controlled strength, penalize parabolic chase)
        m5 = snap.price_change_5m_pct
        if 0 < m5 <= 8:
            score += 18
            reasons.append(f"healthy 5m +{m5:.1f}%")
        elif 8 < m5 <= 20:
            score += 10
            reasons.append(f"strong 5m +{m5:.1f}%")
        elif m5 > 20:
            score -= min(30.0, (m5 - 20) * 0.8)
            reasons.append(f"extended 5m +{m5:.1f}% (chase risk)")
        else:
            score += max(-25.0, m5 * 1.0)

        # 2. 1h trend structure
        h1 = snap.price_change_1h_pct
        if 0 < h1 <= 40:
            score += 12
        elif 40 < h1 <= 120:
            score += 4
        elif h1 > 120:
            score -= 20
            reasons.append(f"exhausted 1h +{h1:.0f}%")
        elif h1 < -15:
            score -= 15
            reasons.append(f"weak 1h {h1:.0f}%")

        # 3. Order flow (buy/sell ratio)
        ratio = snap.buy_sell_ratio_5m
        if ratio >= 1.2:
            score += 12
            reasons.append(f"buy pressure {ratio:.2f}x")
        elif ratio >= 1.0:
            score += 5
        else:
            score -= min(20.0, (1.0 - ratio) * 30.0)

        # 4. Volume velocity (5m vs hourly run-rate)
        vel = 0.0
        if snap.volume_5m_usd > 0 and snap.volume_1h_usd > 0:
            vel = snap.volume_5m_usd / max(snap.volume_1h_usd / 12.0, 1.0)
            if vel >= 1.4:
                score += 9
                reasons.append(f"volume accelerating {vel:.1f}x")
            elif vel >= 1.0:
                score += 5
            elif vel < 0.4:
                score -= 5
        if snap.volume_1h_usd >= 50_000:
            score += 5

        # 5. Liquidity stability bonus
        if snap.liquidity_usd >= 100_000:
            score += 5
        elif snap.liquidity_usd < 15_000:
            score -= 10

        # 6. Rolling EMA5 / EMA13 & multi-scan confirmation (when seen >= 2 times)
        ema5 = _ema(prices, 5) if prices else snap.price_usd
        ema13 = _ema(prices, 13) if prices else snap.price_usd
        if obs >= 3:
            if ema5 > ema13 and snap.price_usd >= ema5 * 0.99:
                score += 8
                reasons.append("EMA5 > EMA13 uptrend")
            elif ema5 < ema13 * 0.98:
                score -= 10
                reasons.append("EMA5 < EMA13 fading")
        if len(vols) >= 2 and vols[-1] > vols[-2] * 1.1:
            score += 4
        if len(ratios) >= 2 and ratios[-1] > ratios[-2] and ratios[-1] >= 1.1:
            score += 3

        score = max(0.0, min(100.0, score))
        if m5 > 35 or h1 > 120:
            bias = "CHASING"
        elif score >= 65:
            bias = "BULLISH"
        elif score <= 38:
            bias = "BEARISH"
        else:
            bias = "NEUTRAL"

        return SignalReport(
            mint=snap.mint,
            score=round(score, 1),
            bias=bias,
            observations=obs,
            ema5=ema5,
            ema13=ema13,
            volume_velocity=round(vel, 2),
            reasons=reasons[:6],
        )

    def recent_prices(self, snap_or_key: TokenSnapshot | str) -> list[float]:
        key = self._key(snap_or_key) if isinstance(snap_or_key, TokenSnapshot) else snap_or_key
        return list(self._prices.get(key, []))
