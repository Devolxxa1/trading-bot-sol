# Telegram Trading Bot — meme + utility tokens, with "when to hold"

A **separate Telegram-first bot** that reuses the tested engine in `../memecoin_bot`
but is controlled entirely from your Telegram chat. You don't need to sit on
DexScreener or FOMO apps: ask the bot for balance, positions, hold advice,
research, rug checks, or to buy/sell a specific token.

**Starts in `MODE=paper`** (virtual SOL + real prices). Live mode is opt-in.

## Where to start (local → GitHub → deploy)

1. **Local first (do this now).** Code + secrets stay on your PC while you test.
2. **GitHub second.** Push only code; `.env`, `tg_state.json`, and wallet keys
   are in `.gitignore` and must **never** be uploaded.
3. **Deploy last** (Render / a small VPS) using environment variables for the
   token and keys, so it runs 24/7.

```bash
cd tg_bot
pip install -r ../memecoin_bot/requirements.txt
python main.py init      # creates .env
python -m unittest discover -s tests -v   # 12 offline tests
```

### Get your Telegram credentials

1. Chat with **@BotFather** → `/newbot` → copy the HTTP API token into `TELEGRAM_BOT_TOKEN`.
2. Get your numeric chat ID: message **@userinfobot**, or send any message to your
   new bot and open `https://api.telegram.org/bot<TOKEN>/getUpdates` to read `"chat":{"id":...}`.
   Put it in `TELEGRAM_CHAT_ID` (comma-separate multiple IDs if needed). Only
   these chats can control the bot.
3. Run:

```bash
python main.py
```

## Telegram commands

| Command | What it does |
|---|---|
| `/balance` | Cash balance + open-position value + daily P/L |
| `/positions` | Every open trade: multiple, target ladder, hold advice |
| `/hold [token]` | **"Know when to hold"** → `HOLD` / `TRIM` / `EXIT` with reasons |
| `/buy <mint\|symbol> [amount]` | Auto-buy (rug gate applies; MEME/UTILITY ladder auto-selected) |
| `/forcebuy <mint\|symbol> [amount]` | Buy even if rug gate blocks (explicit risk) |
| `/sell <mint\|symbol> [pct]` | Sell a specific token (default 100%) |
| `/research <mint\|symbol>` | Rug + project research + entry decision |
| `/rug <mint\|symbol>` | Rug report only |
| `/scan [limit]` | Discover & grade candidates (read-only) |
| `/autotrade <on\|off>` | Let background scans auto-ape |
| `/pause` / `/resume` | Block/allow entries |
| `/ladder <2:25,3:25,...>` | Change ladder for future buys |
| `/applyladder <token> <spec>` | Change ladder on an existing position |
| `/setbalance <sol>` | Paper-mode virtual top-up |
| `/status`, `/blacklist`, `/clearblacklist` | Risk limits and blacklist |

## How MEME vs UTILITY differs

`tgcore/classifier.py` grades token metadata, name/description and turnover to
assign a profile automatically:

| | MEME | UTILITY |
|---|---|---|
| Rug limit | 30 | 22 (stricter) |
| Research min | 55 | 65 (stricter) |
| Ladder | `2:25,3:25,5:25,10:25` | `1.5:25,2:25,3:25,5:25` |
| Hold style | Momentum + buy/sell flow sensitive | Tolerates flat price; liquidity/safety weighted |

## How "when to hold" works

`tgcore/hold_advisor.py` is a separate decision layer from entry and take-profit:
- **EXIT** if rug score escalates, liquidity drops ≥40% from peak, or stop/trailing stop is hit.
- **TRIM** if the next target rung is hit, or if 2+ health checks weaken (momentum, flow, liquidity, safety).
- **HOLD** while trend/flow/liquidity/safety are intact, with the next target shown.

Background thread checks open positions every `SCAN_INTERVAL_SECONDS`, runs the
rug monitor, and messages you when a hold verdict changes to `TRIM` or `EXIT`.

## Going live

Set `MODE=live`, add `SOLANA_PRIVATE_KEY` and a private `SOLANA_RPC_URL` in
`.env`, and install `pip install solders base58`. Start with tiny `TRADE_AMOUNT`.
Never share your `.env` or commit it to GitHub.

> ⚠️ High-risk trading, not financial advice. Rug checks reduce risk but cannot
> guarantee safety.
