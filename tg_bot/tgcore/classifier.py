"""Re-export shared MEME/UTILITY classifier from memecoin_bot.core."""

from __future__ import annotations

import tg_config  # noqa: F401  (ensures parent directory is on sys.path)
from memecoin_bot.core.classifier import (  # noqa: F401
    MEME_KEYWORDS,
    UTILITY_KEYWORDS,
    Profile,
    classify,
)

__all__ = ["MEME_KEYWORDS", "UTILITY_KEYWORDS", "Profile", "classify"]
