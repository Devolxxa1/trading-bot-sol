# Solana + EVM 24/7 Paper Trading Bot (Telegram controlled)

Paper/demo trading on **real market prices** with auto scan, research, rug checks,
entry gates, staged take-profits, stop-loss/trailing exits, and Telegram alerts.

**SECURITY:** `.env`, tokens, private keys, and local state files are gitignored.
Never upload `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, or `SOLANA_PRIVATE_KEY`.

## 1) Run locally (Windows PowerShell)
```powershell
cd "C:\Users\HP\Documents\Default Project\solana_247_bot"
copy .env.example tg_bot\.env
# Fill TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in tg_bot\.env
python tg_bot/main.py
```
Health check: `http://localhost:10000/health` -> `OK`

Tests:
```powershell
python -m unittest memecoin_bot.tests.test_bot tg_bot.tests.test_tg_bot
```

## 2) Upload to GitHub
```powershell
cd "C:\Users\HP\Documents\Default Project\solana_247_bot"
git init
git add .
git commit -m "24/7 paper trading bot"
# Create an EMPTY private/public repo on github.com (no README, no .gitignore), then:
git remote add origin https://github.com/<YOUR_USERNAME>/<YOUR_REPO>.git
git branch -M main
git push -u origin main
```
Verify on GitHub that there is **no `.env`** file.

## 3) Run 24/7 on Render (recommended, minimal setup)
1. Go to https://render.com -> New -> **Blueprint** -> connect your GitHub repo.
   (Or: New -> Web Service -> connect repo; Build `pip install -r requirements.txt`,
   Start `python tg_bot/main.py`, Health Check `/health`.)
2. In Render -> Environment -> add secret variables:
   - `TELEGRAM_BOT_TOKEN` = your bot token
   - `TELEGRAM_CHAT_ID` = your chat ID
   - `MODE=paper` (default)
   - `AUTOTRADE=true`
3. Deploy. Check Logs until you see: `Bot online | PAPER demo (real prices)`.
4. In Telegram send `/status` and `/balance`.

`render.yaml` uses the **Free** plan (no card needed, but the service sleeps after
~15 min of inactivity). For true 24/7 on Free, set up a free monitor (e.g. UptimeRobot)
to ping `https://<your-service>.onrender.com/health` every 5–10 minutes so it stays awake.
Upgrade to Starter / Railway / VPS later if you want always-on without a keep-alive ping.

## Trade result images
Every buy/sell alert includes a PNG receipt card showing the coin's image,
chain, and big P/L percentage (e.g. `+12.40%` green / `-8.30%` red), plus entry,
exit, and USD P/L. Set `TRADE_CARD_IMAGES=false` to send text-only alerts.
Coin icon comes from DexScreener pair info, falling back to DexScreener token
OG art, then a generated symbol badge.

## Telegram commands
`/balance` `/positions` `/status` `/stats` `/hold [token]` `/buy <token> [usd]`
`/sell <token> [pct]` `/scan [n]` `/research <token>` `/rug <token>`
`/autotrade on|off` `/pause` `/resume` `/setbalance <usd>`

## Architecture
- `memecoin_bot/` — discovery, rug scanner, researcher, entry gate, targets,
  executor, portfolio, position monitor, notifier.
- `tg_bot/` — Telegram controller, classifier (MEME/UTILITY), hold advisor,
  polling + background scanner + `/health` server.
