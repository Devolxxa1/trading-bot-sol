"""Telegram bot configuration.

Reuses the tested core Config from memecoin_bot and adds Telegram-specific
settings. All secrets live in tg_bot/.env (never committed to GitHub).
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, replace

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PARENT_DIR = os.path.dirname(BASE_DIR)
MEME_DIR = os.path.join(PARENT_DIR, "memecoin_bot")
for path in (PARENT_DIR, MEME_DIR):
    if path not in sys.path:
        sys.path.insert(0, path)


def _load_dotenv(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and key not in os.environ:
                os.environ[key] = value


_load_dotenv(os.path.join(BASE_DIR, ".env"))


def env_str(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        return default


def env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    return default if val is None else val.strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class TGConfig:
    telegram_bot_token: str = env_str("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = env_str("TELEGRAM_CHAT_ID", "")  # single chat or "id1,id2"
    allowed_chats: set[str] | None = None

    mode: str = env_str("MODE", "paper").lower()
    chains: str = env_str("CHAINS", "solana,ethereum,base,bsc,arbitrum")
    market_source: str = env_str("MARKET_SOURCE", "dexscreener").lower()  # dexscreener | fomo
    fomo_api_base: str = env_str("FOMO_API_BASE", "https://api.fomo.family")
    fomo_api_key: str = env_str("FOMO_API_KEY", "")
    data_file: str = env_str("DATA_FILE", os.path.join(BASE_DIR, "tg_state.json"))
    autotrade: bool = env_bool("AUTOTRADE", True)
    scan_interval_seconds: int = max(10, env_int("SCAN_INTERVAL_SECONDS", 30))
    monitor_interval_seconds: int = max(5, env_int("MONITOR_INTERVAL_SECONDS", 10))
    alert_on_hold_change: bool = env_bool("ALERT_ON_HOLD_CHANGE", True)
    port: int = env_int("PORT", 10000)
    log_level: str = env_str("LOG_LEVEL", "INFO").upper()

    # Category-specific settings ("meme" vs "utility")
    meme_ladder: str = env_str("MEME_LADDER", "2:25,3:25,5:25,10:25")
    utility_ladder: str = env_str("UTILITY_LADDER", "1.5:25,2:25,3:25,5:25")
    meme_max_rug_score: float = env_float("MEME_MAX_RUG_SCORE", 30)
    utility_max_rug_score: float = env_float("UTILITY_MAX_RUG_SCORE", 22)
    meme_min_research_score: float = env_float("MEME_MIN_RESEARCH_SCORE", 55)
    utility_min_research_score: float = env_float("UTILITY_MIN_RESEARCH_SCORE", 65)
    hold_trailing_pct_meme: float = env_float("HOLD_TRAILING_PCT_MEME", 20)
    hold_trailing_pct_utility: float = env_float("HOLD_TRAILING_PCT_UTILITY", 15)

    def __post_init__(self) -> None:
        self.allowed_chats = {
            c.strip() for c in self.telegram_chat_id.split(",") if c.strip()
        }
        if self.mode not in {"paper", "live"}:
            raise ValueError("MODE must be paper or live")
        if not self.telegram_bot_token:
            raise RuntimeError("Set TELEGRAM_BOT_TOKEN in tg_bot/.env (from @BotFather)")

    def core_config(self):
        """Return a memecoin_bot Config populated from this .env."""
        from memecoin_bot.config import CFG as CORE_CFG

        chains = tuple(c.strip().lower() for c in self.chains.split(",") if c.strip()) or ("solana",)
        return replace(
            CORE_CFG,
            mode=self.mode,
            data_file=self.data_file,
            chains=chains,
            scan_interval_seconds=self.scan_interval_seconds,
            monitor_interval_seconds=self.monitor_interval_seconds,
            take_profit_ladder=self.meme_ladder,
            telegram_bot_token=self.telegram_bot_token,
            telegram_chat_id=self.telegram_chat_id,
            quote_symbol="USD",
            paper_starting_balance=env_float("PAPER_STARTING_BALANCE", 1000.0),
            trade_amount=env_float("TRADE_AMOUNT", 25.0),
            max_daily_loss=env_float("MAX_DAILY_LOSS", 75.0),
            reserve_amount=env_float("RESERVE_AMOUNT", 5.0),
            min_liquidity_usd=env_float("MIN_LIQUIDITY_USD", 15000),
            min_volume_24h_usd=env_float("MIN_VOLUME_24H_USD", 20000),
            min_volume_5m_usd=env_float("MIN_VOLUME_5M_USD", 1000),
            max_rug_score=env_float("MEME_MAX_RUG_SCORE", 30),
            min_research_score=env_float("MEME_MIN_RESEARCH_SCORE", 55),
            max_positions=env_int("MAX_POSITIONS", 4),
            target_mode=env_str("TARGET_MODE", "dynamic").lower(),
            strict_mode=env_bool("STRICT_MODE", True),
            min_txns_5m=env_int("MIN_TXNS_5M", 12),
            min_entry_score=env_float("MIN_ENTRY_SCORE", 72),
            max_price_change_5m_pct=env_float("MAX_PRICE_CHANGE_5M_PCT", 65),
            stop_loss_pct=env_float("STOP_LOSS_PCT", 18),
            breakeven_trigger_pct=env_float("BREAKEVEN_TRIGGER_PCT", 25),
            trailing_stop_pct=env_float("TRAILING_STOP_PCT", 16),
            momentum_fade_exit=env_bool("MOMENTUM_FADE_EXIT", True),
            max_top_wallet_pct=env_float("MAX_TOP_WALLET_PCT", 10),
            max_clip_pct=env_float("MAX_CLIP_PCT", 45.0),
            max_daily_loss_pct=env_float("MAX_DAILY_LOSS_PCT", 5.0),
            max_drawdown_pct=env_float("MAX_DRAWDOWN_PCT", 12.0),
            loss_cooldown_minutes=env_int("LOSS_COOLDOWN_MINUTES", 10),
            max_pair_age_hours=env_float("MAX_PAIR_AGE_HOURS", 720),
            discover_majors=env_bool("DISCOVER_MAJORS", True),
            slippage_bps=env_int("SLIPPAGE_BPS", 150),
            min_trades_for_stats=env_int("MIN_TRADES_FOR_STATS", 20),
            performance_guard_enabled=env_bool("PERFORMANCE_GUARD_ENABLED", self.mode == "live"),
            close_on_final_rung=env_bool("CLOSE_ON_FINAL_RUNG", True),
            market_source=self.market_source,
            fomo_api_base=self.fomo_api_base,
            fomo_api_key=self.fomo_api_key,
        )
