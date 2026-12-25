"""WHALE agent: top-wallet concentration, insider flags, and flow-size spikes.

Uses free data already returned by RugCheck (Solana), GoPlus (Solana + EVM),
and DexScreener snapshot metrics (avg trade size, buy/sell imbalance).
Does not pretend to have private mempool/wallet-label feeds when none are wired.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from config import CFG
from core.models import RugReport, TokenSnapshot


@dataclass
class WhaleReport:
    mint: str
    score: float  # 0 = healthy distribution, 100 = heavily whale-controlled/dumping
    verdict: str  # CLEAN | WATCH | HEAVY | DUMP | UNKNOWN
    top1_holder_pct: float = 0.0
    top10_holder_pct: float = 0.0
    avg_tx_usd_5m: float = 0.0
    insider_count: int = 0
    flags: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def is_blocked(self) -> bool:
        return self.verdict in {"HEAVY", "DUMP"}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


class WhaleWatcher:
    """Evaluates holder concentration and large-order flow imbalances."""

    def __init__(self, cfg=None):
        self.cfg = cfg or CFG

    def analyze(self, snap: TokenSnapshot, rug: RugReport | None = None) -> WhaleReport:
        flags: list[str] = []
        notes: list[str] = []
        score = 0.0
        top1 = 0.0
        top10 = 0.0
        insider_count = 0

        sources = (rug.sources if rug else {}) or {}

        # 1. RugCheck parsed holder stats (Solana)
        rc = sources.get("rugcheck") or {}
        if isinstance(rc, dict):
            top1 = max(top1, _to_float(rc.get("top1_holder_pct")))
            top10 = max(top10, _to_float(rc.get("top10_holder_pct")))
            insider_count = int(_to_float(rc.get("insider_count")))
            if rc.get("dev_balance_pct"):
                dev_pct = _to_float(rc.get("dev_balance_pct"))
                if dev_pct > 5.0:
                    flags.append(f"dev wallet holds {dev_pct:.1f}%")
                    score = max(score, 55.0 + min(30.0, dev_pct))

        # 2. GoPlus holder stats (Solana + EVM)
        gp = sources.get("goplus") or {}
        if isinstance(gp, dict):
            gp_top10 = _to_float(gp.get("top10_holder_percent"))
            if 0 < gp_top10 <= 1.0:
                gp_top10 *= 100.0  # GoPlus sometimes encodes ratios as 0..1
            top10 = max(top10, gp_top10)
            gp_top1 = _to_float(gp.get("top1_holder_percent"))
            if 0 < gp_top1 <= 1.0:
                gp_top1 *= 100.0
            top1 = max(top1, gp_top1)
            owner_pct = _to_float(gp.get("owner_percent"))
            if 0 < owner_pct <= 1.0:
                owner_pct *= 100.0
            if owner_pct > 5.0:
                flags.append(f"owner wallet holds {owner_pct:.1f}%")
                score = max(score, 60.0)

        max_top10 = float(getattr(self.cfg, "max_top10_holder_pct", 45.0))
        max_top1 = float(getattr(self.cfg, "max_top_wallet_pct", 10.0))

        if top1 > 0:
            if top1 > max_top1 * 2:
                flags.append(f"whale concentration: top wallet {top1:.1f}% > {max_top1:.0f}%")
                score = max(score, 78.0)
            elif top1 > max_top1:
                flags.append(f"top wallet {top1:.1f}% exceeds cap {max_top1:.0f}%")
                score = max(score, 55.0)
            else:
                notes.append(f"top wallet {top1:.1f}% ok")

        if top10 > 0:
            if top10 > max_top10 + 15:
                flags.append(f"top10 wallets own {top10:.1f}% (severe)")
                score = max(score, 80.0)
            elif top10 > max_top10:
                flags.append(f"top10 wallets own {top10:.1f}% > {max_top10:.0f}%")
                score = max(score, 60.0)
            else:
                notes.append(f"top10 wallets {top10:.1f}% ok")

        if insider_count >= 3:
            flags.append(f"{insider_count} insider networks flagged")
            score = max(score, 65.0)
        elif insider_count > 0:
            notes.append(f"{insider_count} insider wallet(s) noted")
            score = max(score, 30.0)

        # 3. Order-size / whale flow heuristics from DexScreener snapshot
        tx_5m = snap.buys_5m + snap.sells_5m
        avg_tx_5m = (snap.volume_5m_usd / tx_5m) if tx_5m > 0 else 0.0
        if snap.liquidity_usd > 0 and avg_tx_5m > 0:
            tx_liq_pct = avg_tx_5m / snap.liquidity_usd * 100.0
            if tx_liq_pct >= 2.5:
                if snap.buy_sell_ratio_5m < 0.7:
                    flags.append(f"whale dump flow (avg tx ${avg_tx_5m:,.0f}, b/s {snap.buy_sell_ratio_5m:.2f})")
                    score = max(score, 75.0)
                elif snap.buy_sell_ratio_5m >= 1.3:
                    notes.append(f"whale accumulation (avg tx ${avg_tx_5m:,.0f}, b/s {snap.buy_sell_ratio_5m:.2f})")
                else:
                    notes.append(f"elevated avg tx ${avg_tx_5m:,.0f} ({tx_liq_pct:.1f}% of liq)")

        # 4. Sudden sell-side imbalance vs 1h baseline
        ratio_1h = snap.buys_1h / max(snap.sells_1h, 1)
        if tx_5m >= 15 and snap.buy_sell_ratio_5m < 0.6 and ratio_1h > 1.0:
            flags.append(f"flow flipped bearish (5m b/s {snap.buy_sell_ratio_5m:.2f} vs 1h {ratio_1h:.2f})")
            score = max(score, 58.0)

        if score >= 75:
            verdict = "DUMP" if snap.buy_sell_ratio_5m < 0.75 else "HEAVY"
        elif score >= 45:
            verdict = "WATCH"
        elif top1 > 0 or top10 > 0 or tx_5m > 0:
            verdict = "CLEAN"
        else:
            verdict = "UNKNOWN"

        return WhaleReport(
            mint=snap.mint,
            score=round(min(100.0, score), 1),
            verdict=verdict,
            top1_holder_pct=round(top1, 2),
            top10_holder_pct=round(top10, 2),
            avg_tx_usd_5m=round(avg_tx_5m, 2),
            insider_count=insider_count,
            flags=flags[:8],
            notes=notes[:6],
        )
