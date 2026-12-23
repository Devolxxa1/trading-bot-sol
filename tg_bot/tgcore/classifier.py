"""Classify a token as MEME or UTILITY so each gets its own rules.

Meme coins and utility tokens behave differently: memes move on momentum and
social hype, utility tokens move on adoption/liquidity stability. This module
assigns a category plus a tailored risk/exit profile.
"""

from __future__ import annotations

from dataclasses import dataclass

import tg_config  # noqa: F401  (ensures parent directory is on sys.path)
from memecoin_bot.core.models import TokenSnapshot

UTILITY_KEYWORDS = (
    "protocol", "platform", "network", "infrastructure", "defi", "staking",
    "governance", "oracle", "wallet", "exchange", "dex", "payment", "l2",
    "scale", "sdk", "api", "developer", "whitepaper", "utility", "app",
    "analytics", "identity", "storage", "compute", "cloud", "ai ", "agent",
    "real world", "rwa", "credit", "lending", "insurance", "dao",
)

MEME_KEYWORDS = (
    "pepe", "doge", "dog", "cat", "frog", "moon", "bonk", "shib", "inu",
    "meme", "wojak", "chad", "milady", "fomo", "pump", "cum", "based",
    "pussy", "wif", "popcat", "floki", "baby", "cute", "x can", "solana cat",
)


@dataclass
class Profile:
    category: str  # MEME | UTILITY
    max_rug_score: float
    min_research_score: float
    ladder: str
    trailing_stop_pct: float
    rationale: str


def classify(snap: TokenSnapshot) -> Profile:
    """Return the trading profile for this token based on metadata & market shape."""
    text = " ".join(
        str(x or "").lower()
        for x in (snap.name, snap.symbol, (snap.info or {}).get("description", ""))
    )
    meme_hits = sum(1 for k in MEME_KEYWORDS if k in text)
    utility_hits = sum(1 for k in UTILITY_KEYWORDS if k in text)
    socials = snap.info or {}
    has_socials = bool(socials.get("websites") or socials.get("socials"))
    turnover = snap.volume_24h_usd / max(snap.liquidity_usd, 1.0)

    # Strong utility signals: whitepaper/site/protocol language + calmer turnover.
    utility_score = utility_hits * 2 + (2 if has_socials else 0) + (1 if turnover < 8 else 0)
    meme_score = meme_hits * 3 + (2 if turnover > 25 else 0) + (1 if snap.age_minutes and snap.age_minutes < 240 else 0)

    if utility_score > meme_score:
        return Profile(
            "UTILITY",
            max_rug_score=22,
            min_research_score=65,
            ladder="1.5:25,2:25,3:25,5:25",
            trailing_stop_pct=15,
            rationale=f"utility signals (keywords={utility_hits}, turnover={turnover:.1f}x)",
        )
    return Profile(
        "MEME",
        max_rug_score=30,
        min_research_score=55,
        ladder="2:25,3:25,5:25,10:25",
        trailing_stop_pct=20,
        rationale=f"meme/hype signals (keywords={meme_hits}, turnover={turnover:.1f}x)",
    )
