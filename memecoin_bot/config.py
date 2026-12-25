"""Configuration for the Solana meme-coin bot.

Everything is controlled via environment variables (or a local .env file).
Defaults are intentionally conservative and PAPER mode is the default so the
bot can be explored safely without a wallet or API keys.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def _load_dotenv(path: str) -> None:
    """Minimal .env loader without extra dependencies."""
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as handle:
        for raw in handle:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip('"').strip("'")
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
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def parse_ladder(spec: str) -> list[tuple[float, float]]:
    """Parse "2:25,3:25,5:25,10:25" into [(multiple, sell_percent), ...]."""
    result: list[tuple[float, float]] = []
    for chunk in spec.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        if ":" in chunk:
            mult_s, pct_s = chunk.split(":", 1)
            mult, pct = float(mult_s), float(pct_s)
        else:
            mult, pct = float(chunk), 0.0
        if mult < 1.05:
            raise ValueError(f"Take-profit multiple must be >= 1.05: {chunk}")
        result.append((mult, pct))
    return result


@dataclass
class Config:
    mode: str = env_str("MODE", "paper").lower()
    data_file: str = env_str("DATA_FILE", os.path.join(BASE_DIR, "state.json"))
    chains: tuple[str, ...] = tuple(
        c.strip().lower() for c in env_str("CHAINS", "solana").split(",") if c.strip()
    ) or ("solana",)
    market_source: str = env_str("MARKET_SOURCE", "dexscreener").lower()  # dexscreener | fomo
    fomo_api_base: str = env_str("FOMO_API_BASE", "https://api.fomo.family")
    fomo_api_key: str = env_str("FOMO_API_KEY", "")

    # Wallet / execution (only needed for MODE=live, Solana)
    solana_rpc_url: str = env_str("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
    solana_private_key: str = env_str("SOLANA_PRIVATE_KEY", "")
    quote_mint: str = env_str(
        "QUOTE_MINT", "So11111111111111111111111111111111111111112"
    )  # wrapped SOL
    quote_symbol: str = env_str("QUOTE_SYMBOL", "USD")  # paper accounting currency
    slippage_bps: int = env_int("SLIPPAGE_BPS", 150)  # 1.5% per side (~3.6% round-trip w/ fees)
    priority_fee_lamports: int = env_int("PRIORITY_FEE_LAMPORTS", 200_000)
    paper_starting_balance: float = env_float("PAPER_STARTING_BALANCE", 1000.0)

    # Position sizing / risk (smarter risk management)
    trade_amount: float = env_float("TRADE_AMOUNT", 25.0)  # base USD per position in paper mode
    max_positions: int = max(1, env_int("MAX_POSITIONS", 4))
    max_daily_loss: float = env_float("MAX_DAILY_LOSS", 75.0)  # USD
    max_daily_loss_pct: float = env_float("MAX_DAILY_LOSS_PCT", 5.0)  # % of starting/peak balance
    max_drawdown_pct: float = env_float("MAX_DRAWDOWN_PCT", 12.0)  # halt if equity drawdown exceeds
    risk_per_trade_pct: float = env_float("RISK_PER_TRADE_PCT", 1.0)  # max risk per trade (% equity)
    max_consecutive_losses: int = max(1, env_int("MAX_CONSECUTIVE_LOSSES", 3))
    loss_cooldown_minutes: int = max(0, env_int("LOSS_COOLDOWN_MINUTES", 10))
    reserve_amount: float = env_float("RESERVE_AMOUNT", 5.0)  # USD reserved
    min_trades_for_stats: int = max(1, env_int("MIN_TRADES_FOR_STATS", 20))

    # Discovery filters
    min_liquidity_usd: float = env_float("MIN_LIQUIDITY_USD", 15_000)
    min_volume_24h_usd: float = env_float("MIN_VOLUME_24H_USD", 20_000)
    min_volume_5m_usd: float = env_float("MIN_VOLUME_5M_USD", 1_000)
    min_pair_age_minutes: float = env_float("MIN_PAIR_AGE_MINUTES", 3)
    max_pair_age_hours: float = env_float("MAX_PAIR_AGE_HOURS", 720)  # 30 days (0 = no max age)
    discover_majors: bool = env_bool("DISCOVER_MAJORS", True)
    max_candidates_per_scan: int = max(1, env_int("MAX_CANDIDATES_PER_SCAN", 20))
    scan_interval_seconds: int = max(10, env_int("SCAN_INTERVAL_SECONDS", 30))
    monitor_interval_seconds: int = max(5, env_int("MONITOR_INTERVAL_SECONDS", 10))
    cache_ttl_seconds: int = max(5, env_int("CACHE_TTL_SECONDS", 12))

    # Rug / research / entry gates
    max_rug_score: float = env_float("MAX_RUG_SCORE", 30)  # Rugcheck risk score (0 safe, 100 risky)
    min_research_score: float = env_float("MIN_RESEARCH_SCORE", 55)
    min_entry_score: float = env_float("MIN_ENTRY_SCORE", 72)
    watch_entry_score: float = env_float("WATCH_ENTRY_SCORE", 58)
    max_top10_holder_pct: float = env_float("MAX_TOP10_HOLDER_PCT", 45)
    max_top_wallet_pct: float = env_float("MAX_TOP_WALLET_PCT", 10)
    max_clip_pct: float = env_float("MAX_CLIP_PCT", 45.0)
    max_price_change_15m_pct: float = env_float("MAX_PRICE_CHANGE_15M_PCT", 120)
    max_price_change_5m_pct: float = env_float("MAX_PRICE_CHANGE_5M_PCT", 65)
    min_buy_sell_ratio: float = env_float("MIN_BUY_SELL_RATIO", 1.05)
    min_txns_5m: int = max(0, env_int("MIN_TXNS_5M", 12))
    strict_mode: bool = env_bool("STRICT_MODE", True)
    blacklist_hours: float = env_float("BLACKLIST_HOURS", 24)
    # Default ON only in live mode; paper mode must keep trading to gather real stats.
    performance_guard_enabled: bool = env_bool(
        "PERFORMANCE_GUARD_ENABLED", env_str("MODE", "paper").lower() == "live"
    )

    # Take-profit ladder & dynamic exits ("target of its choice", e.g. 1.91x)
    target_mode: str = env_str("TARGET_MODE", "dynamic").lower()  # dynamic | fixed
    take_profit_ladder: str = env_str("TAKE_PROFIT_LADDER", "2:25,3:25,5:25,10:25")
    stop_loss_pct: float = env_float("STOP_LOSS_PCT", 18)  # -18% hard stop from entry
    breakeven_trigger_pct: float = env_float("BREAKEVEN_TRIGGER_PCT", 25)  # move stop to breakeven
    trailing_stop_pct: float = env_float("TRAILING_STOP_PCT", 16)  # after first TP
    trailing_activation_multiple: float = env_float("TRAILING_ACTIVATION_MULTIPLE", 1.5)
    momentum_fade_exit: bool = env_bool("MOMENTUM_FADE_EXIT", True)
    momentum_fade_min_mult: float = env_float("MOMENTUM_FADE_MIN_MULT", 1.18)
    max_hold_hours_stagnant: float = env_float("MAX_HOLD_HOURS_STAGNANT", 0)  # 0 = disabled
    close_on_final_rung: bool = env_bool("CLOSE_ON_FINAL_RUNG", True)
    journal_file: str = env_str("JOURNAL_FILE", "")

    # Live rug-pull monitor on open positions
    rug_exit_liquidity_drop_pct: float = env_float("RUG_EXIT_LIQUIDITY_DROP_PCT", 40)
    rug_exit_price_drop_pct: float = env_float("RUG_EXIT_PRICE_DROP_PCT", 45)
    rug_rescore_minutes: float = env_float("RUG_RESCORE_MINUTES", 5)

    # Notifications
    telegram_bot_token: str = env_str("TELEGRAM_BOT_TOKEN", "")
    telegram_chat_id: str = env_str("TELEGRAM_CHAT_ID", "")
    trade_card_images: bool = env_bool("TRADE_CARD_IMAGES", True)
    log_level: str = env_str("LOG_LEVEL", "INFO").upper()

    # HTTP
    request_timeout: float = env_float("REQUEST_TIMEOUT", 12)
    user_agent: str = env_str(
        "USER_AGENT", "memecoin-bot/1.0 (+https://github.com/local/memecoin-bot)"
    )

    ladder: list[tuple[float, float]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.ladder = parse_ladder(self.take_profit_ladder)
        total_pct = sum(pct for _, pct in self.ladder)
        if total_pct > 100:
            raise ValueError("TAKE_PROFIT_LADDER sell percentages sum to more than 100%")
        if self.mode not in {"paper", "live"}:
            raise ValueError("MODE must be 'paper' or 'live'")
        if self.mode == "live" and not self.solana_private_key:
            raise RuntimeError("MODE=live requires SOLANA_PRIVATE_KEY")


CFG = Config()
