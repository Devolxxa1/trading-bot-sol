# Meme Coin Bot (Solana) — modular auto-ape + rug defence

A Python bot that discovers fresh Solana meme coins, checks them for rugs,
researches whether the project looks solid, decides when to enter (or not),
automatically buys, and manages staged **2x → 3x → 5x → 10x** take-profits
while continuously watching open positions for rug pulls.

**Default mode is `paper`** — it uses real live prices from DexScreener with
virtual SOL, so you can run the entire pipeline with no wallet, no keys, and no
risk. Live trading is opt-in (`MODE=live`) via Jupiter v6 with a local keypair.

> ⚠️ Meme coins are extremely volatile and this is not financial advice. Never
> trade money you cannot afford to lose. Rug checks reduce risk; they cannot
> eliminate it. Live mode signs real transactions on mainnet.

## Quick start

```bash
cd memecoin_bot
pip install -r requirements.txt
python main.py init          # creates .env from .env.example (safe defaults)
python main.py selftest      # 19 offline tests, no network
python main.py scan --no-buy # live read-only scan: see decisions without buying
python main.py research <MINT>
python main.py status
python main.py run           # start the paper-trading loop
```

## Every function is a separate module

| # | Module | What it does (and what it does NOT do) |
|---|--------|----------------------------------------|
| 1 | `core/discovery.py` | Auto-searches DexScreener boosts, token profiles and search for fresh Solana pairs; normalizes snapshots and applies liquidity/volume/age filters. Never decides buy/sell. |
| 2 | `core/rug_scanner.py` | Dedicated rug-pull scanner: Rugcheck.xyz (primary), GoPlus (fallback), plus local market heuristics (thin liquidity, drawdown, sell avalanche). Flags mint/freeze authority, unlocked LP, honeypot, rugged, top-holder concentration. |
| 3 | `core/researcher.py` | "Know solid projects": scores ownership safety, liquidity depth, organic tx activity, socials/website/description and price structure into a `SOLID / PROMISING / SPECULATIVE / JUNK` grade. |
| 4 | `core/entry_gate.py` | "Know when to enter and not to": combines rug + research + momentum + portfolio limits into `ENTER / WATCH / SKIP` with explicit veto reasons (blacklist, parabolic move, sell pressure, daily loss, cooldown, max positions, insufficient balance). |
| 5 | `core/executor.py` | Auto-ape execution. `PaperExecutor` simulates fills with slippage/fee; `JupiterExecutor` signs real Solana swaps (requires `solders` + `base58`). Live buys refuse to run without a passing rug check. |
| 6 | `core/targets.py` | Staged take-profit ladder (`2x:25%, 3x:25%, 5x:25%, 10x:25%` by default), hard stop loss, and trailing stop after the first rung. |
| 7 | `core/position_monitor.py` | Live rug watch on open positions: liquidity drain vs peak, crash from peak, Rugcheck degradation on re-check, sell avalanche → emergency 100% market exit + token blacklist. |
| 8 | `core/portfolio.py` | Balance, open/closed positions, realized P/L, daily loss/consecutive loss limits, cooldown, blacklist — persisted to `state.json`. |
| 9 | `core/notifier.py` | Console logs + optional Telegram alerts. |

`core/bot.py` wires them together; `main.py` is the CLI; `config.py` holds all settings.

## Take-profit ladder ("from 2x to different x")

Configured in `.env`:

```env
TAKE_PROFIT_LADDER=2:25,3:25,5:25,10:25
```

Format: `multiple:sell_percent_of_remaining_position,...`. Examples:

- `2:30,3:30,5:20,10:20` — bank 30% at 2x, 30% at 3x, 20% at 5x, leave 20% runner
- `1.5:20,2:20,3:20,5:20,8:10,15:10` — finer ladder for different x multiples
- `2,3,5,10` — percentages omitted → split remaining position evenly

`STOP_LOSS_PCT=35` sells everything at -35% from entry. After
`TRAILING_ACTIVATION_MULTIPLE=1.8`, `TRAILING_STOP_PCT=25` sells the remainder
if price falls 25% below the observed peak.

## Risk controls

- `MAX_RUG_SCORE=30` and any critical authority/honeypot flag = hard veto
- `MIN_RESEARCH_SCORE=55`, `MIN_ENTRY_SCORE=70`, `WATCH_ENTRY_SCORE=58`
- `MIN_LIQUIDITY_USD`, `MIN_VOLUME_5M_USD`, `MIN_BUY_SELL_RATIO`, `MAX_PRICE_CHANGE_15M_PCT`
- `MAX_POSITIONS`, `TRADE_AMOUNT`, `MAX_DAILY_LOSS`, `MAX_CONSECUTIVE_LOSSES`, `LOSS_COOLDOWN_MINUTES`
- Live rug exit: `RUG_EXIT_LIQUIDITY_DROP_PCT=40`, `RUG_EXIT_PRICE_DROP_PCT=45`, re-check every `RUG_RESCORE_MINUTES=5`

## Going live (optional)

1. `pip install solders base58`
2. In `.env`, set `MODE=live`, `SOLANA_PRIVATE_KEY` (base58 or JSON byte array from `~/.config/solana/id.json`), and optionally a private `SOLANA_RPC_URL` (public RPC rate-limits quickly).
3. Start with tiny `TRADE_AMOUNT` and run `python main.py scan --no-buy` first to check the gate's choices.

Public APIs used (all free, no key): DexScreener, Rugcheck.xyz, GoPlus Labs,
Jupiter v6, Solana JSON-RPC.

## CLI

```bash
python main.py init                 # create .env
python main.py selftest             # offline unit + lifecycle tests
python main.py scan                 # scan, decide, and auto-ape on ENTER
python main.py scan --no-buy        # read-only decision preview
python main.py research <MINT>      # full rug + research + entry breakdown
python main.py rug <MINT>           # rug report only
python main.py status               # balance, positions, targets, daily P/L
python main.py run                  # continuous scan + monitor loop
python main.py run --mode paper     # override MODE for this run
```
