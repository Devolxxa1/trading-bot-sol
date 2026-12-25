"""Shared data structures passed between the bot's independent modules."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class TokenSnapshot:
    """Normalized market data for one token pair from DexScreener."""

    mint: str
    symbol: str
    name: str
    pair_address: str
    dex_id: str
    quote_symbol: str
    price_usd: float
    liquidity_usd: float
    volume_5m_usd: float
    volume_1h_usd: float
    volume_24h_usd: float
    price_change_5m_pct: float
    price_change_1h_pct: float
    price_change_6h_pct: float
    price_change_24h_pct: float
    buys_5m: int
    sells_5m: int
    buys_1h: int
    sells_1h: int
    pair_created_at_ms: int
    url: str
    chain_id: str = "solana"
    info: dict[str, Any] = field(default_factory=dict)
    fetched_at: str = field(default_factory=utc_now)

    @property
    def buy_sell_ratio_5m(self) -> float:
        return self.buys_5m / max(self.sells_5m, 1)

    @property
    def age_minutes(self) -> float:
        if not self.pair_created_at_ms:
            return 0.0
        return max(0.0, (datetime.now(timezone.utc).timestamp() * 1000 - self.pair_created_at_ms) / 60000.0)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class RugReport:
    """Output of the dedicated rug-pull scanner (pre-entry and re-checks)."""

    mint: str
    score: float  # 0 = clean, 100 = certain rug
    verdict: str  # SAFE | CAUTION | DANGER | RUG | UNKNOWN
    flags: list[str] = field(default_factory=list)
    sources: dict[str, Any] = field(default_factory=dict)
    checked_at: str = field(default_factory=utc_now)

    @property
    def is_rug(self) -> bool:
        return self.verdict in {"DANGER", "RUG"}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ResearchReport:
    """Output of the project-research module ('know solid projects')."""

    mint: str
    score: float  # 0 = junk, 100 = rock solid
    verdict: str  # SOLID | PROMISING | SPECULATIVE | JUNK | UNKNOWN
    breakdown: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    socials: dict[str, str] = field(default_factory=dict)
    researched_at: str = field(default_factory=utc_now)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Decision:
    """Output of the entry gate ('know when to enter and not to')."""

    mint: str
    symbol: str
    action: str  # ENTER | WATCH | SKIP
    score: float
    reasons: list[str] = field(default_factory=list)
    vetoes: list[str] = field(default_factory=list)
    snapshot: TokenSnapshot | None = None
    rug: RugReport | None = None
    research: ResearchReport | None = None
    whale: Any = None
    signal: Any = None
    category: str = "MEME"
    decided_at: str = field(default_factory=utc_now)

    @property
    def should_buy(self) -> bool:
        return self.action == "ENTER"

    def to_dict(self) -> dict[str, Any]:
        return {
            "mint": self.mint,
            "symbol": self.symbol,
            "action": self.action,
            "score": round(self.score, 1),
            "category": self.category,
            "reasons": self.reasons,
            "vetoes": self.vetoes,
            "decided_at": self.decided_at,
            "snapshot": self.snapshot.to_dict() if self.snapshot else None,
            "rug": self.rug.to_dict() if self.rug else None,
            "research": self.research.to_dict() if self.research else None,
            "whale": self.whale.to_dict() if hasattr(self.whale, "to_dict") else self.whale,
            "signal": self.signal.to_dict() if hasattr(self.signal, "to_dict") else self.signal,
        }


@dataclass
class Target:
    """One rung of a staged take-profit ladder."""

    multiple: float
    sell_pct: float  # percent of remaining position to sell
    trigger_price: float
    hit: bool = False
    hit_at: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Position:
    """An open (or recently closed) token position."""

    mint: str
    symbol: str
    pair_address: str
    quote_symbol: str
    entry_price: float
    entry_amount: float  # amount spent in quote currency
    entry_tokens: float  # quantity of base token bought
    chain_id: str = "solana"
    entry_price_usd: float = 0.0
    opened_at: str = field(default_factory=utc_now)
    targets: list[Target] = field(default_factory=list)
    peak_price: float = 0.0
    peak_liquidity_usd: float = 0.0
    initial_liquidity_usd: float = 0.0
    trailing_active: bool = False
    breakeven_active: bool = False
    category: str = "MEME"
    target_mode: str = "fixed"
    stop_loss_pct: float = 0.0
    breakeven_trigger_pct: float = 0.0
    trailing_stop_pct: float = 0.0
    status: str = "OPEN"  # OPEN | CLOSED
    closed_at: str = ""
    close_reason: str = ""
    realized_quote: float = 0.0
    remaining_tokens: float = 0.0
    image_url: str = ""
    history: list[dict[str, Any]] = field(default_factory=list)

    @property
    def multiple(self) -> float:
        return self.peak_price / self.entry_price if self.entry_price > 0 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Position":
        data = dict(data)
        targets = [Target(**t) for t in data.pop("targets", [])]
        return cls(targets=targets, **data)
