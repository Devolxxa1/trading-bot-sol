"""Telegram command controller.

Every action the user needs is available as a Telegram command: balance,
positions, buy, sell a specific token, hold advice, research, rug scan,
ladder config, risk limits, pause/resume and autotrade.
"""

from __future__ import annotations

import logging
from typing import Any

import tg_config  # noqa: F401  (ensures parent directory is on sys.path)
import requests
from memecoin_bot.config import parse_ladder
from memecoin_bot.core.bot import MemeCoinBot
from memecoin_bot.core.executor import quote_price_usd
from memecoin_bot.core.models import TokenSnapshot
from memecoin_bot.core.targets import build_targets, format_ladder
from tg_config import TGConfig
from tgcore.classifier import classify
from tgcore.hold_advisor import advise_hold

log = logging.getLogger("tg_bot.handler")

HELP = """🤖 *10-Agent Trading Bot (DEMO | Real Prices)*

PORTFOLIO
/balance - balance + open value
/positions - open trades
/hold [token] - HOLD | TRIM | EXIT
/status - mode, risk, PnL
/stats - win rate, expectancy, drawdown
/setbalance <usd> - set demo balance

10-AGENT DESK
/agents - all 10 agents + live status tags
/log [n] - recent desk event journal
/risk - active risk limits & top vetoes

TRADE
/buy <token|address> [usd]
/sell <token|address> [pct]
/scan [n] - find candidates
/research <token|address>
/rug <token|address>

AUTO
/autotrade on|off
/pause | /resume

RULES
/targets <dynamic|fixed> - adaptive targets vs fixed ladder
/ladder <2:25,3:25,5:25,10:25>
/blacklist <token>

Live desk UI: /dashboard on the bot server.
Mode: paper demo (real market prices)."""


class TelegramNotifier:
    def __init__(self, cfg: TGConfig):
        self.cfg = cfg
        self.api = f"https://api.telegram.org/bot{cfg.telegram_bot_token}"

    def send(self, text: str, chat_id: str | None = None) -> None:
        targets = [chat_id] if chat_id else sorted(self.cfg.allowed_chats or set())
        for target in targets:
            if not target:
                continue
            try:
                requests.post(
                    f"{self.api}/sendMessage",
                    json={"chat_id": target, "text": str(text)[:3900]},
                    timeout=15,
                )
            except Exception:
                log.exception("Telegram send failed to %s", target)


class TelegramController:
    def __init__(self, cfg: TGConfig, bot: MemeCoinBot | None = None):
        self.cfg = cfg
        self.core_cfg = cfg.core_config()
        self.bot = bot or MemeCoinBot(self.core_cfg)
        self.notifier = TelegramNotifier(cfg)
        self.autotrade = cfg.autotrade
        self.paused = False
        self._last_advice: dict[str, str] = {}

    # ---------- helpers ----------

    def resolve_token(self, query: str) -> tuple[str, str] | None:
        """Return (chain_id, token_address) for a mint/address/symbol query."""
        query = query.strip()
        if not query:
            return None
        # Raw address/mint: try configured chains.
        if len(query) >= 30 and " " not in query:
            for chain in self.bot.cfg.chains:
                pairs = self.bot.discovery.fetch_pairs([(chain, query)])
                if pairs:
                    p = pairs[0]
                    return p.chain_id, p.mint
            # Fall back to assuming first configured chain.
            return (self.bot.discovery.primary_chain, query)

        try:
            data = self.bot.client.get(
                "https://api.dexscreener.com/latest/dex/search", params={"q": query}
            )
            best = None
            for pair in (data or {}).get("pairs", []) or []:
                chain = str(pair.get("chainId", "")).lower()
                if chain not in set(self.bot.cfg.chains):
                    continue
                base = pair.get("baseToken") or {}
                symbol = str(base.get("symbol") or "").lower()
                name = str(base.get("name") or "").lower()
                if query.lower() not in {symbol, name.lower()} and symbol != query.lower():
                    # allow exact symbol first; loose name only when no better match
                    pass
                if symbol != query.lower() and name != query.lower():
                    continue
                liq = float((pair.get("liquidity") or {}).get("usd") or 0)
                addr = str(base.get("address") or "")
                if addr and (best is None or liq > best[0]):
                    best = (liq, chain, addr)
            if best:
                return best[1], best[2]
        except Exception as exc:
            log.debug("Symbol lookup failed for %s: %s", query, exc)
        return None

    def get_snapshot(self, token: str, chain_id: str | None = None) -> TokenSnapshot | None:
        if chain_id:
            pairs = self.bot.discovery.fetch_pairs([(chain_id, token)])
        else:
            resolved = self.resolve_token(token)
            if not resolved:
                return None
            pairs = self.bot.discovery.fetch_pairs([resolved])
        return pairs[0] if pairs else None

    def find_position(self, query: str):
        q = query.strip().lower()
        for pos in self.bot.portfolio.open_positions:
            if q in (pos.mint.lower(), pos.symbol.lower(), pos.mint[:8].lower()):
                return pos
        resolved = self.resolve_token(q)
        if resolved:
            _chain, mint = resolved
            for pos in self.bot.portfolio.open_positions:
                if pos.mint.lower() == mint.lower():
                    return pos
        return None

    def _quote_usd(self) -> float:
        return quote_price_usd(self.bot.client)

    def _advice_for(self, pos, snap: TokenSnapshot | None = None) -> str:
        snap = snap or self.get_snapshot(pos.mint, getattr(pos, 'chain_id', None))
        if snap is None:
            return "no live pair data"
        profile = classify(snap)
        rug = self.bot.rug_scanner.check(pos.mint, snap)
        advice = advise_hold(
            pos,
            snap.price_usd / max(self._quote_usd(), 1e-12),
            snap,
            profile,
            rug,
            self.core_cfg,
        )
        return advice.format()

    # ---------- command handlers ----------

    def cmd_hold(self, args: list[str]) -> str:
        positions = self.bot.portfolio.open_positions
        if args:
            pos = self.find_position(args[0])
            if pos is None:
                return f"Position not found for '{args[0]}'."
            positions = [pos]
        if not positions:
            return "No open positions. Nothing to hold/exit."
        return "\n\n".join(self._advice_for(pos) for pos in positions)

    def cmd_buy(self, args: list[str], force: bool = False) -> str:
        if not args:
            return "Usage: /buy <mint|symbol|address> [amount_usd]"
        resolved = self.resolve_token(args[0])
        if not resolved:
            return f"Could not resolve '{args[0]}' on configured chains ({', '.join(self.bot.cfg.chains)})."
        chain_id, mint = resolved
        snap = self.get_snapshot(mint, chain_id)
        if snap is None:
            return f"No active pair found for {mint} on {chain_id}"
        profile = classify(snap)
        amount = None
        if len(args) > 1:
            try:
                amount = float(args[1])
            except ValueError:
                return "Amount must be a number (USD)."
        else:
            amount = self.bot.portfolio.position_size_for(0)
        if amount <= 0 or self.bot.portfolio.balance < amount + self.core_cfg.reserve_amount:
            return f"Insufficient balance ({self.bot.portfolio.balance:.4f} {self.core_cfg.quote_symbol}). Use /setbalance in paper mode."

        rug = self.bot.rug_scanner.check(mint, snap)
        whale = self.bot.whale_watcher.analyze(snap, rug)
        research = self.bot.researcher.research(snap, rug)
        signal = self.bot.signal_engine.evaluate(snap, record=False)
        decision = self.bot.entry_gate.evaluate(
            snap,
            self.bot.portfolio.gate_context(),
            rug,
            research,
            whale=whale,
            signal=signal,
            category=profile.category,
        )

        vetoes = list(decision.vetoes)
        max_rug = float(getattr(profile, "max_rug_score", self.core_cfg.max_rug_score))
        min_research = float(getattr(profile, "min_research_score", self.core_cfg.min_research_score))
        if not force:
            if rug.verdict in {"RUG", "DANGER"} or rug.score > max_rug:
                vetoes.append(f"rug {rug.score:.0f} > {max_rug:.0f} for {profile.category}")
            if research.score < min_research:
                vetoes.append(f"research {research.score:.0f} < {min_research:.0f} for {profile.category}")
        if vetoes and not force:
            return f"⛔ BLOCKED BUY ({snap.symbol})\n" + "\n".join(f"- {v}" for v in vetoes[:8])

        decision.action = "ENTER"
        if force:
            # Manual override: still paper/demo, but bypass rug gate for this one buy.
            try:
                size = amount
                if size <= 0:
                    return "Amount must be > 0."
                fill = self.bot.executor.buy(snap, size, self._quote_usd(), rug_ok=True, reason="manual forcebuy")
                pos = self.bot.portfolio.record_buy(fill, snap)
                pos.category = profile.category
                self.bot.portfolio.save()
                self.bot._last_rug_check[pos.mint] = __import__('time').time()
                self.bot.journal.record(
                    "SNIPER",
                    f"FORCEBUY {pos.symbol} ${fill.amount_quote:.2f}",
                    status="WARN",
                    detail=f"Forcebuy {pos.symbol}",
                    increment=True,
                )
                self.bot.notifier.trade(
                    f"✅ BOUGHT {pos.symbol} ({getattr(pos,'chain_id','?')})\n"
                    f"Amount: {fill.amount_quote:.4f} {self.core_cfg.quote_symbol} @ {pos.entry_price_usd:.10f} USD\n"
                    f"Mode: FORCEBUY (rug gate bypassed)\n"
                    f"Targets: {format_ladder(pos)}",
                    card={
                        "side": "BUY",
                        "symbol": pos.symbol,
                        "chain": getattr(pos, "chain_id", "solana"),
                        "mint": pos.mint,
                        "entry_usd": pos.entry_price_usd,
                        "amount_usd": fill.amount_quote,
                        "mode": self.core_cfg.mode,
                        "quote_symbol": self.core_cfg.quote_symbol,
                        "image_url": getattr(pos, "image_url", ""),
                        "reason": "FORCEBUY (rug gate bypassed)",
                    },
                )
            except Exception as exc:
                return f"Buy failed: {exc}"
        else:
            # Pass size_override instead of mutating global self.core_cfg.trade_amount.
            pos = self.bot.execute_buy(decision, self._quote_usd(), size_override=amount)
        if pos is None:
            return "Buy failed (see logs)."
        return (
            f"✅ BOUGHT {pos.symbol} ({pos.chain_id})\n"
            f"Category: {profile.category}\n"
            f"Amount: {pos.entry_amount:.4f} {self.core_cfg.quote_symbol}\n"
            f"Entry: {pos.entry_price:.10f} USD\n"
            f"Rug/Research: {rug.score:.0f}/{research.score:.0f}\n"
            f"Targets: {format_ladder(pos)}"
        )

    def cmd_sell(self, args: list[str]) -> str:
        if not args:
            return "Usage: /sell <mint|symbol> [percent]"
        pos = self.find_position(args[0])
        if pos is None:
            return f"Position not found for '{args[0]}'."
        pct = 100.0
        if len(args) > 1:
            try:
                pct = float(args[1])
            except ValueError:
                return "Percent must be a number (e.g. 25 or 100)."
        pct = max(1.0, min(100.0, pct))
        snap = self.get_snapshot(pos.mint, getattr(pos, 'chain_id', None))
        if snap is None or snap.price_usd <= 0:
            return "No live price available to sell right now."
        price_quote = snap.price_usd / max(self._quote_usd(), 1e-12)
        self.bot.execute_sell(pos, pct, price_quote, "manual Telegram sell")
        return (
            f"🔴 SOLD {pct:.0f}% {pos.symbol} ({getattr(pos,'chain_id','?')}) @ {price_quote:.10f}\n"
            f"Status: {pos.status} | Balance: {self.bot.portfolio.balance:.4f} {self.core_cfg.quote_symbol}"
        )

    def cmd_balance(self) -> str:
        quote_usd = self._quote_usd()
        open_value = 0.0
        for pos in self.bot.portfolio.open_positions:
            snap = self.get_snapshot(pos.mint, getattr(pos, 'chain_id', None))
            if snap:
                open_value += pos.remaining_tokens * (snap.price_usd / max(quote_usd, 1e-12))
        daily = self.bot.portfolio.state["daily"]
        return (
            f"💰 *Balance*\n"
            f"Cash: {self.bot.portfolio.balance:.4f} {self.core_cfg.quote_symbol}\n"
            f"Open positions value: {open_value:.4f} {self.core_cfg.quote_symbol}\n"
            f"Total equity: {self.bot.portfolio.balance + open_value:.4f} {self.core_cfg.quote_symbol}\n"
            f"Daily P/L: {daily['pnl']:+.4f} {self.core_cfg.quote_symbol} "
            f"(W/L {daily['wins']}/{daily['losses']})"
        )

    def cmd_positions(self) -> str:
        positions = self.bot.portfolio.open_positions
        if not positions:
            return "No open positions."
        lines = [f"📂 *Open positions ({len(positions)})*"]
        for pos in positions:
            mult = (pos.peak_price / pos.entry_price) if pos.entry_price else 0
            lines.append(
                f"\n*{pos.symbol}* ({pos.mint[:8]}) | peak {mult:.2f}x | "
                f"entry {pos.entry_price:.10f} | left {(pos.remaining_tokens / max(pos.entry_tokens, 1e-18) * 100):.0f}%\n"
                f"Targets: {format_ladder(pos)}"
            )
            lines.append(self._advice_for(pos))
        return "\n".join(lines)

    def cmd_status(self) -> str:
        lines = ["⚙️ Status"]
        lines.append(f"Mode: {self.cfg.mode.upper()} | Source: {getattr(self.core_cfg,'market_source','dexscreener')}")
        lines.append(f"Autotrade: {'ON' if self.autotrade else 'OFF'} | Paused: {self.paused}")
        lines.append(f"Monitor: {self.cfg.monitor_interval_seconds}s | Scan: {self.cfg.scan_interval_seconds}s")
        lines.append(f"Chains: {self.cfg.chains}")
        lines.append(f"Risk: max_pos={self.core_cfg.max_positions} max_daily_loss={self.core_cfg.max_daily_loss} dd_limit={getattr(self.core_cfg,'max_drawdown_pct',0)}% risk/trade={getattr(self.core_cfg,'risk_per_trade_pct',0)}%")
        lines.append(self.bot.portfolio.summary())
        return "\n".join(lines)

    def cmd_stats(self) -> str:
        st = self.bot.portfolio.stats()
        return (
            "📊 Stats\n"
            f"Closed trades: {st['closed_trades']}\n"
            f"W/L: {st['wins']}/{st['losses']} ({st['win_rate_pct']:.1f}% win rate)\n"
            f"Net P/L: {st['net_pnl']:+.4f} {self.core_cfg.quote_symbol}\n"
            f"Avg win: {st['avg_win']:+.4f} | Avg loss: {st['avg_loss']:+.4f}\n"
            f"Expectancy/trade: {st['expectancy']:+.4f}\n"
            f"Best/Worst: {st['best_trade']:+.4f} / {st['worst_trade']:+.4f}\n"
            f"Drawdown: {st['drawdown_pct']:.2f}% | Peak bal: {st['peak_balance']:.2f}"
        )

    def cmd_buy_scan(self, args: list[str]) -> str:
        limit = 8
        if args:
            try:
                limit = max(1, min(20, int(args[0])))
            except ValueError:
                return "Usage: /scan [limit 1-20]"
        decisions = self.bot.scan_once(execute=False)
        lines = [f"🔎 *Scan results (top {limit})*"]
        for d in decisions[:limit]:
            profile = ""
            if d.snapshot:
                profile = f" [{classify(d.snapshot).category}]"
            lines.append(f"[{d.action}] {d.symbol}{profile}: score {d.score:.0f}")
            if d.vetoes:
                lines.append(f"   x {d.vetoes[0][:110]}")
            else:
                lines.append("   + " + "; ".join(d.reasons[:2]))
        return "\n".join(lines)

    def cmd_research(self, args: list[str], rug_only: bool = False) -> str:
        if not args:
            return "Usage: /research <mint|symbol>"
        resolved = self.resolve_token(args[0])
        if not resolved:
            return f"Could not resolve '{args[0]}' on configured chains ({', '.join(self.bot.cfg.chains)})."
        chain_id, mint = resolved
        snap = self.get_snapshot(mint, chain_id)
        if snap is None:
            return f"No active pair found for {mint} on {chain_id}."
        profile = classify(snap)
        rug = self.bot.rug_scanner.check(mint, snap)
        whale = self.bot.whale_watcher.analyze(snap, rug)
        lines = [
            f"🔬 *{snap.symbol}* — {profile.category} ({profile.rationale})\n"
            f"Price ${snap.price_usd:.10f} | Liq ${snap.liquidity_usd:,.0f} | "
            f"5m vol ${snap.volume_5m_usd:,.0f} | buy/sell {snap.buy_sell_ratio_5m:.2f}\n"
            f"RUG: {rug.verdict} ({rug.score:.0f}/100)\n"
            f"WHALE: {whale.verdict} (top1 {whale.top1_holder_pct:.1f}%, top10 {whale.top10_holder_pct:.1f}%)",
        ]
        lines.extend(f"  ! {f}" for f in rug.flags[:4])
        lines.extend(f"  ! whale: {f}" for f in whale.flags[:2])
        if rug_only:
            return "\n".join(lines)
        research = self.bot.researcher.research(snap, rug)
        signal = self.bot.signal_engine.evaluate(snap, record=False)
        decision = self.bot.entry_gate.evaluate(
            snap,
            self.bot.portfolio.gate_context(),
            rug,
            research,
            whale=whale,
            signal=signal,
            category=profile.category,
        )
        lines.append(
            f"SHILL/Research: {research.verdict} ({research.score:.0f}/100)\n"
            f"SIGNAL: {signal.bias} ({signal.score:.0f}/100, obs={signal.observations})\n"
            f"SNIPER: {decision.action} ({decision.score:.0f})"
        )
        lines.extend(f"  x {v}" for v in decision.vetoes[:3])
        return "\n".join(lines)

    def cmd_risk(self) -> str:
        l = self.bot.risk_guard.limits_summary()
        top_v = self.bot.journal.top_vetoes(5)
        lines = [
            "🛡 RISK Limits",
            f"Max clip: {l['max_clip_pct']:.0f}% | Top wallet cap: <= {l['max_top_wallet_pct']:.0f}%",
            f"Mint / Freeze: {l['mint_freeze']}",
            f"Hard stop: {l['hard_stop_pct']:.0f}% | Breakeven: +{l['breakeven_pct']:.0f}%",
            f"Daily loss cap: {l['max_daily_loss_pct']:.1f}% | Auto-kill: {l['max_drawdown_pct']:.0f}% DD",
        ]
        if top_v:
            lines.append("Top vetoes:")
            lines.extend(f"  - {k}: {v}" for k, v in top_v)
        return "\n".join(lines)

    def handle(self, text: str, chat_id: str = "") -> str:
        parts = (text or "").strip().split()
        if not parts:
            return "Send /help to see commands."
        cmd = parts[0].split("@", 1)[0].lower()
        args = parts[1:]

        try:
            if cmd in {"/start", "/help"}:
                return HELP
            if cmd == "/balance":
                return self.cmd_balance()
            if cmd == "/positions":
                return self.cmd_positions()
            if cmd == "/status":
                return self.cmd_status()
            if cmd == "/agents":
                return self.bot.journal.format_agents()
            if cmd == "/log" or cmd == "/journal":
                n = 12
                if args:
                    try:
                        n = max(1, min(40, int(args[0])))
                    except ValueError:
                        return "Usage: /log [1-40]"
                return self.bot.journal.format_log(n)
            if cmd == "/risk":
                return self.cmd_risk()
            if cmd == "/hold":
                return self.cmd_hold(args)
            if cmd == "/buy":
                return self.cmd_buy(args)
            if cmd == "/forcebuy":
                return self.cmd_buy(args, force=True)
            if cmd == "/sell":
                return self.cmd_sell(args)
            if cmd == "/scan":
                return self.cmd_buy_scan(args)
            if cmd == "/research":
                return self.cmd_research(args)
            if cmd == "/rug":
                return self.cmd_research(args, rug_only=True)
            if cmd == "/autotrade":
                if not args:
                    return f"Autotrade: {'ON' if self.autotrade else 'OFF'}"
                if args[0].lower() in {"on", "true", "1"}:
                    self.autotrade = True
                    return "Autotrade ON — background scans will auto-ape on ENTER decisions."
                if args[0].lower() in {"off", "false", "0"}:
                    self.autotrade = False
                    return "Autotrade OFF — background scans are read-only."
                return "Usage: /autotrade <on|off>"
            if cmd == "/pause":
                self.paused = True
                return "⏸ Paused — no new manual or auto buys."
            if cmd == "/resume":
                self.paused = False
                return "▶️ Resumed."
            if cmd == "/targets":
                if not args:
                    return f"Target mode: {getattr(self.core_cfg, 'target_mode', 'dynamic').upper()}"
                mode = args[0].lower()
                if mode not in {"dynamic", "fixed"}:
                    return "Usage: /targets <dynamic|fixed>"
                self.core_cfg.target_mode = mode
                return (
                    f"Target mode set to {mode.upper()} "
                    + ("(adaptive targets like 1.38x / 1.91x / 2.84x per coin)." if mode == "dynamic" else f"(fixed ladder {self.core_cfg.take_profit_ladder}).")
                )
            if cmd == "/ladder":
                if not args:
                    return f"Current ladder: {self.core_cfg.take_profit_ladder}"
                try:
                    ladder = parse_ladder(args[0])
                    if sum(pct for _, pct in ladder) > 100:
                        return "Ladder percentages cannot exceed 100%."
                    self.core_cfg.take_profit_ladder = args[0]
                    self.core_cfg.ladder = ladder
                    return f"Ladder set to {args[0]} for new buys."
                except ValueError as exc:
                    return f"Invalid ladder: {exc}\nExample: 2:25,3:25,5:25,10:25"
            if cmd == "/applyladder":
                if len(args) < 2:
                    return "Usage: /applyladder <token> <spec>"
                pos = self.find_position(args[0])
                if pos is None:
                    return f"No open position for '{args[0]}'."
                try:
                    ladder = parse_ladder(args[1])
                    pos.targets = build_targets(pos.entry_price, ladder)
                    self.bot.portfolio.save()
                    return f"Updated {pos.symbol} targets: {format_ladder(pos)}"
                except ValueError as exc:
                    return f"Invalid ladder: {exc}"
            if cmd == "/setbalance":
                if self.core_cfg.mode != "paper":
                    return "Only available in paper mode."
                if not args:
                    return f"Paper balance: {self.bot.portfolio.balance:.4f} {self.core_cfg.quote_symbol}"
                try:
                    amount = float(args[0])
                    if amount < 0:
                        return "Balance must be >= 0."
                    self.bot.portfolio.state["balance"] = amount
                    self.bot.portfolio.save()
                    return f"Paper balance set to {amount:.4f} {self.core_cfg.quote_symbol}"
                except ValueError:
                    return "Usage: /setbalance <amount_usd>"
            if cmd == "/blacklist":
                if not args:
                    return "Usage: /blacklist <mint>"
                self.bot.portfolio.blacklist_token(args[0], "manual Telegram blacklist")
                return f"Blacklisted {args[0][:12]}"
            if cmd == "/clearblacklist":
                self.bot.portfolio.blacklist.clear()
                self.bot.portfolio.save()
                return "Blacklist cleared."
            if cmd == "/stats":
                return self.cmd_stats()
            return "Unknown command. Send /help."
        except Exception as exc:
            log.exception("Command %s failed", cmd)
            return f"⚠️ Error running {cmd}: {str(exc)[:250]}"
