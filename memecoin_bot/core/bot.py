"""CHIEF agent & 10-agent trading desk orchestrator.

Agents:
  1. CHIEF   -> desk orchestrator (this module)
  2. SCOUT   -> discovery.py (new pool / boost / profile scanning)
  3. RUG     -> rug_scanner.py (RugCheck + GoPlus Solana/EVM safety)
  4. WHALE   -> whale_watcher.py (top wallets, dev %, insider & flow spikes)
  5. SHILL   -> researcher.py + classifier.py (socials, narrative, MEME/UTILITY)
  6. SIGNAL  -> signal_engine.py (EMA5/EMA13, volume velocity, multi-scan bias)
  7. RISK    -> risk_guard.py (hard vetoes, drawdown auto-kill, limits)
  8. SNIPER  -> entry_gate.py (BUY / WATCH / SKIP timing)
  9. EXIT    -> targets.py + position_monitor.py (TP ladder, breakeven, stops, rug exit)
  10. JOURNAL -> journal.py (event feed, agent status badges, veto ledger)
"""

from __future__ import annotations

import logging
import time
from typing import Any

from config import CFG
from core.classifier import classify
from core.discovery import DiscoveryModule
from core.dynamic_targets import plan_dynamic_targets
from core.entry_gate import EntryGate
from core.executor import make_executor, quote_price_usd
from core.journal import DeskJournal
from core.models import Decision, Position, RugReport
from core.notifier import Notifier
from core.portfolio import Portfolio
from core.position_monitor import PositionMonitor
from core.researcher import ResearchModule
from core.risk_guard import RiskGuard
from core.rug_scanner import RugScanner
from core.signal_engine import SignalEngine
from core.targets import check_exits, format_ladder
from core.whale_watcher import WhaleWatcher

log = logging.getLogger("memecoin.bot")


class MemeCoinBot:
    def __init__(self, cfg=None, client=None):
        self.cfg = cfg or CFG
        self.client = client or DiscoveryModule().client
        self.discovery = DiscoveryModule(self.client, self.cfg)
        self.rug_scanner = RugScanner(self.client, self.cfg)
        self.whale_watcher = WhaleWatcher(self.cfg)
        self.researcher = ResearchModule(self.client, self.cfg)
        self.signal_engine = SignalEngine(self.cfg)
        self.risk_guard = RiskGuard(self.cfg)
        self.entry_gate = EntryGate(self.cfg, risk_guard=self.risk_guard, signal_engine=self.signal_engine)
        self.executor = make_executor(self.cfg)
        self.monitor = PositionMonitor(self.cfg)
        self.portfolio = Portfolio(self.cfg)
        self.journal = DeskJournal(log_file=getattr(self.cfg, "journal_file", "") or None)
        self.notifier = Notifier(self.cfg, self.client)
        self._last_rug_check: dict[str, float] = {}
        self.journal.record(
            "CHIEF",
            f"Desk online | {self.cfg.mode.upper()} | ${self.portfolio.balance:.2f} {self.cfg.quote_symbol}",
            status="ACTIVE",
            detail=f"${self.portfolio.balance:.2f} • {len(self.portfolio.open_positions)} open",
        )
        self.journal.set_agent("RISK", "OK", f"Auto-kill {self.cfg.max_drawdown_pct:.0f}% DD")

    def _current_quote_usd(self) -> float:
        return quote_price_usd(self.client)

    def _price_quote(self, snap, quote_usd: float) -> float:
        # Paper mode is USD-accounted so PnL is consistent across chains.
        return snap.price_usd / max(quote_usd, 1e-12)

    def _safe_to_buy(self, decision: Decision) -> bool:
        if decision.rug is None:
            return False
        return (
            decision.rug.verdict not in {"RUG", "DANGER"}
            and not any("CRITICAL" in f for f in decision.rug.flags)
            and decision.rug.score <= self.cfg.max_rug_score
        )

    def execute_buy(
        self,
        decision: Decision,
        quote_usd: float,
        *,
        size_override: float | None = None,
    ) -> Position | None:
        if not decision.snapshot or not decision.should_buy:
            return None
        if not self._safe_to_buy(decision):
            log.warning("Blocked buy of %s: rug check failed", decision.symbol)
            self.journal.record_veto("rug check failed at execution", decision.symbol)
            return None
        try:
            size = float(size_override) if size_override is not None else self.portfolio.position_size_for(decision.score)
            if size <= 0:
                log.info("Skip buy %s: position size is 0 (risk/balance limit)", decision.symbol)
                self.journal.record_veto("position size is 0", decision.symbol)
                return None
            fill = self.executor.buy(
                decision.snapshot,
                size,
                quote_usd,
                rug_ok=True,
                reason="entry gate approved",
            )
            t_mode = str(getattr(self.cfg, "target_mode", "dynamic")).lower()
            plan = None
            if t_mode == "dynamic":
                plan = plan_dynamic_targets(
                    fill.price_quote,
                    decision.snapshot,
                    category=getattr(decision, "category", "MEME"),
                    rug=decision.rug,
                    whale=getattr(decision, "whale", None),
                    signal=getattr(decision, "signal", None),
                    base_stop_loss_pct=float(self.cfg.stop_loss_pct),
                    base_breakeven_pct=float(getattr(self.cfg, "breakeven_trigger_pct", 25.0)),
                    base_trailing_pct=float(self.cfg.trailing_stop_pct),
                )
            position = self.portfolio.record_buy(
                fill,
                decision.snapshot,
                custom_targets=plan.targets if plan else None,
                target_mode="dynamic" if plan else "fixed",
                stop_loss_pct=plan.stop_loss_pct if plan else 0.0,
                breakeven_trigger_pct=plan.breakeven_trigger_pct if plan else 0.0,
                trailing_stop_pct=plan.trailing_stop_pct if plan else 0.0,
            )
            position.category = getattr(decision, "category", "MEME")
            self.portfolio.save()
            self._last_rug_check[position.mint] = time.time()
            plan_note = f" | dynamic ({'; '.join(plan.rationale[:3])})" if plan else " | fixed ladder"
            self.journal.record(
                "SNIPER",
                f"BUY {position.symbol} ${fill.amount_quote:.2f} @ {position.entry_price_usd:.8f} (score {decision.score:.0f}){plan_note}",
                status="ACTIVE",
                detail=f"Bought {position.symbol}",
                increment=True,
            )
            self.notifier.trade(
                f"✅ BOUGHT {position.symbol} ({getattr(position,'chain_id','?')})\n"
                f"Amount: {fill.amount_quote:.4f} {self.cfg.quote_symbol} @ {position.entry_price_usd:.10f} USD\n"
                f"Score: {decision.score:.0f} | Rug: {decision.rug.score:.0f} ({decision.rug.verdict}){plan_note}\n"
                f"Targets: {format_ladder(position)}",
                card={
                    "side": "BUY",
                    "symbol": position.symbol,
                    "chain": getattr(position, "chain_id", "solana"),
                    "mint": position.mint,
                    "entry_usd": position.entry_price_usd,
                    "amount_usd": fill.amount_quote,
                    "mode": self.cfg.mode,
                    "quote_symbol": self.cfg.quote_symbol,
                    "image_url": getattr(position, "image_url", ""),
                    "reason": f"Score {decision.score:.0f} | Rug {decision.rug.score:.0f}",
                },
            )
            return position
        except Exception as exc:
            log.exception("Buy failed for %s", decision.symbol)
            self.journal.record("CHIEF", f"Buy failed {decision.symbol}: {exc}", level="error", status="WARN")
            self.notifier.trade(f"⚠️ BUY FAILED {decision.symbol}: {exc}", "error")
            return None

    def execute_sell(self, position: Position, sell_pct: float, price_quote: float, reason: str) -> None:
        quote_usd = self._current_quote_usd()
        price_usd = price_quote * quote_usd
        fill = self.executor.sell(position, sell_pct, price_usd, quote_usd, reason)
        result = self.portfolio.record_sell(position, fill, reason)
        mult = price_quote / position.entry_price if position.entry_price else 0.0
        cost_basis = position.entry_amount * (fill.tokens / max(position.entry_tokens, 1e-18))
        pnl_pct = (result["pnl"] / cost_basis * 100.0) if cost_basis > 0 else 0.0
        icon = "🟢" if result["pnl"] >= 0 else "🔴"
        tag = "WIN" if result["pnl"] >= 0 else "LOSS"
        self.journal.record(
            "EXIT",
            f"{tag} {sell_pct:.0f}% {position.symbol} {pnl_pct:+.1f}% ({reason})",
            status="ACTIVE" if result["pnl"] >= 0 else "WARN",
            detail=f"{position.symbol} {pnl_pct:+.1f}%",
            increment=True,
        )
        self.notifier.trade(
            f"{icon} {tag} SOLD {sell_pct:.0f}% {position.symbol} ({getattr(position,'chain_id','?')})\n"
            f"Price: {mult:.2f}x | Got: {fill.amount_quote:.4f} {self.cfg.quote_symbol}\n"
            f"P/L: {result['pnl']:+.4f} {self.cfg.quote_symbol} ({pnl_pct:+.2f}%)\n"
            f"Reason: {reason}",
            card={
                "side": "SELL",
                "symbol": position.symbol,
                "chain": getattr(position, "chain_id", "solana"),
                "mint": position.mint,
                "pnl_pct": pnl_pct,
                "pnl_usd": result["pnl"],
                "entry_usd": position.entry_price_usd or position.entry_price,
                "exit_usd": price_usd,
                "sold_pct": sell_pct,
                "mode": self.cfg.mode,
                "quote_symbol": self.cfg.quote_symbol,
                "image_url": getattr(position, "image_url", ""),
                "reason": reason,
            },
        )

    def scan_once(self, execute: bool = True) -> list[Decision]:
        """Run all 10 agents across one discovery/evaluation cycle."""
        ctx = self.portfolio.gate_context()
        self.journal.set_agent("CHIEF", "SCAN", f"Running desk • ${self.portfolio.balance:.2f}", increment=True)
        self.journal.set_agent("SCOUT", "SCAN", "Scanning new pools")
        candidates = self.discovery.scan(ctx["blacklist"], ctx["held_mints"])
        self.journal.record(
            "SCOUT",
            f"Found {len(candidates)} candidate pairs",
            status="OK" if candidates else "IDLE",
            detail=f"{len(candidates)} pairs queued",
            increment=True,
        )

        decisions: list[Decision] = []
        scanner_rows: list[dict[str, Any]] = []
        quote_usd = self._current_quote_usd()
        enters = 0
        watches = 0
        skips = 0

        for snap in candidates:
            try:
                # RUG agent
                rug = self.rug_scanner.check(snap.mint, snap)
                self.journal.set_agent(
                    "RUG",
                    "VETO" if rug.is_rug else ("WARN" if rug.verdict == "CAUTION" else "OK"),
                    f"{snap.symbol}: {rug.verdict} ({rug.score:.0f})",
                    increment=True,
                )

                # WHALE agent
                whale = self.whale_watcher.analyze(snap, rug)
                self.journal.set_agent(
                    "WHALE",
                    "VETO" if whale.is_blocked else ("WARN" if whale.verdict == "WATCH" else "OK"),
                    f"{snap.symbol}: {whale.verdict} (t10 {whale.top10_holder_pct:.0f}%)",
                    increment=True,
                )

                # SHILL agent (social / narrative + MEME/UTILITY classification)
                profile = classify(snap)
                research = self.researcher.research(snap, rug)
                self.journal.set_agent(
                    "SHILL",
                    "OK" if research.score >= profile.min_research_score else "WARN",
                    f"{snap.symbol} [{profile.category}]: {research.score:.0f}",
                    increment=True,
                )

                # SIGNAL agent (rolling EMA5/EMA13 + volume velocity)
                signal = self.signal_engine.evaluate(snap, record=True)
                self.journal.set_agent(
                    "SIGNAL",
                    "OK" if signal.bias == "BULLISH" else ("WARN" if signal.bias in {"BEARISH", "CHASING"} else "SCAN"),
                    f"{snap.symbol}: {signal.bias} ({signal.score:.0f})",
                    increment=True,
                )

                # RISK + SNIPER agents (apply category-specific thresholds automatically!)
                decision = self.entry_gate.evaluate(
                    snap,
                    ctx,
                    rug,
                    research,
                    whale=whale,
                    signal=signal,
                    category=profile.category,
                    max_rug_override=min(float(self.cfg.max_rug_score), float(profile.max_rug_score)),
                    min_research_override=max(float(self.cfg.min_research_score), float(profile.min_research_score)),
                )
                decisions.append(decision)
                scanner_rows.append(
                    {
                        "symbol": snap.symbol,
                        "chain": snap.chain_id,
                        "category": profile.category,
                        "price_usd": snap.price_usd,
                        "chg_5m": snap.price_change_5m_pct,
                        "chg_1h": snap.price_change_1h_pct,
                        "liq_usd": snap.liquidity_usd,
                        "vol_5m": snap.volume_5m_usd,
                        "rug": rug.score,
                        "whale": whale.verdict,
                        "research": research.score,
                        "signal": signal.bias,
                        "action": decision.action,
                        "score": decision.score,
                        "veto": decision.vetoes[0] if decision.vetoes else "",
                        "spark": self.signal_engine.recent_prices(snap)[-12:],
                    }
                )
                self.notifier.decision(decision)

                if decision.action == "ENTER":
                    enters += 1
                    self.journal.set_agent("SNIPER", "ACTIVE", f"ENTER {snap.symbol} ({decision.score:.0f})")
                    if execute:
                        self.execute_buy(decision, quote_usd)
                        ctx = self.portfolio.gate_context()
                elif decision.action == "WATCH":
                    watches += 1
                    self.journal.set_agent("SNIPER", "SCAN", f"WATCH {snap.symbol} ({decision.score:.0f})")
                else:
                    skips += 1
                    if decision.vetoes:
                        self.journal.record_veto(decision.vetoes[0], snap.symbol)
            except Exception as exc:
                log.exception("Evaluation failed for %s", snap.symbol)
                self.journal.record("CHIEF", f"Eval error {snap.symbol}: {exc}", level="error", status="WARN")
                self.notifier.send(f"⚠️ Evaluate failed for {snap.symbol}: {exc}", "warning")

        self.journal.set_scanner_rows(scanner_rows)
        dd_pct = float(ctx.get("drawdown_pct", 0.0))
        max_dd = float(getattr(self.cfg, "max_drawdown_pct", 0.0))
        if max_dd > 0 and dd_pct >= max_dd:
            self.journal.set_agent("RISK", "LOCKED", f"Auto-kill {dd_pct:.1f}% >= {max_dd:.1f}%")
        elif not ctx.get("open_positions") and skips == len(candidates) and candidates:
            self.journal.set_agent("RISK", "VETO", f"Blocked {skips}/{len(candidates)} candidates")
        else:
            self.journal.set_agent("RISK", "OK", f"DD {dd_pct:.1f}% | Daily -${ctx.get('daily_loss', 0):.2f}")

        self.journal.set_agent(
            "CHIEF",
            "ACTIVE",
            f"Last scan: {enters} buy / {watches} watch / {skips} skip",
        )
        return decisions

    def monitor_once(self, force_rug_rescore: bool = False) -> None:
        """EXIT agent: monitor open positions for TP ladder, breakeven, stops, and rugs."""
        positions = self.portfolio.open_positions
        if not positions:
            self.journal.set_agent("EXIT", "IDLE", "0 open positions")
            return
        self.journal.set_agent("EXIT", "SCAN", f"Watching {len(positions)} position(s)")
        quote_usd = self._current_quote_usd()
        now = time.time()

        for position in list(positions):
            try:
                snap = self.discovery.fetch_pair_by_address(
                    position.pair_address, getattr(position, "chain_id", None), cache=False
                )
            except TypeError:
                snap = self.discovery.fetch_pair_by_address(
                    position.pair_address, getattr(position, "chain_id", None)
                )
            if snap is None or snap.price_usd <= 0:
                log.debug("No live price for %s (%s)", position.symbol, position.mint[:8])
                continue
            price_quote = self._price_quote(snap, quote_usd)
            self.signal_engine.observe(snap)

            rug: RugReport | None = None
            last_check = self._last_rug_check.get(position.mint, 0.0)
            if force_rug_rescore or now - last_check >= self.cfg.rug_rescore_minutes * 60:
                rug = self.rug_scanner.check(position.mint, snap)
                self._last_rug_check[position.mint] = now

            emergency = self.monitor.check(position, price_quote, snap, rug)
            if emergency:
                self.execute_sell(position, emergency["sell_pct"], price_quote, emergency["reason"])
                continue

            exits = check_exits(position, price_quote, self.cfg)
            for action in exits:
                if position.status != "OPEN":
                    break
                self.execute_sell(position, action["sell_pct"], price_quote, action["reason"])
                self.portfolio.save()

    def desk_state(self) -> dict[str, Any]:
        """Structured snapshot for the /dashboard UI and /api/state endpoint."""
        st = self.portfolio.stats()
        j = self.journal.snapshot()
        open_pos = []
        for p in self.portfolio.open_positions:
            mult = p.peak_price / p.entry_price if p.entry_price else 1.0
            left_pct = (p.remaining_tokens / max(p.entry_tokens, 1e-18)) * 100.0
            open_pos.append(
                {
                    "symbol": p.symbol,
                    "chain": p.chain_id,
                    "category": getattr(p, "category", "MEME"),
                    "entry_usd": p.entry_price_usd or p.entry_price,
                    "peak_mult": round(mult, 2),
                    "left_pct": round(left_pct, 1),
                    "breakeven": bool(getattr(p, "breakeven_active", False)),
                    "trailing": bool(p.trailing_active),
                    "targets": format_ladder(p),
                }
            )
        closed_pos = []
        for p in reversed(self.portfolio.closed[-15:]):
            pnl = p.realized_quote - p.entry_amount
            pnl_pct = (pnl / p.entry_amount * 100.0) if p.entry_amount > 0 else 0.0
            closed_pos.append(
                {
                    "symbol": p.symbol,
                    "chain": p.chain_id,
                    "size": round(p.entry_amount, 2),
                    "pnl": round(pnl, 2),
                    "pnl_pct": round(pnl_pct, 2),
                    "reason": p.close_reason,
                    "closed_at": p.closed_at,
                }
            )
        return {
            "mode": self.cfg.mode,
            "target_mode": getattr(self.cfg, "target_mode", "dynamic"),
            "quote_symbol": self.cfg.quote_symbol,
            "balance": round(self.portfolio.balance, 4),
            "starting_balance": self.cfg.paper_starting_balance,
            "open_count": len(open_pos),
            "max_positions": self.cfg.max_positions,
            "stats": st,
            "limits": self.risk_guard.limits_summary(),
            "open_positions": open_pos,
            "trade_history": closed_pos,
            "desk": j,
        }

    def run(self) -> None:
        self.notifier.send(
            f"🚀 Meme-coin 10-agent desk started in {self.cfg.mode.upper()} mode | "
            f"stake {self.cfg.trade_amount} {self.cfg.quote_symbol} | "
            f"ladder {self.cfg.take_profit_ladder} | "
            f"max rug {self.cfg.max_rug_score} | hard stop -{self.cfg.stop_loss_pct:.0f}%"
        )
        while True:
            try:
                self.monitor_once()
                self.scan_once(execute=True)
                self.notifier.send(self.portfolio.summary())
                time.sleep(self.cfg.scan_interval_seconds)
            except KeyboardInterrupt:
                self.notifier.send("🛑 Bot stopped by user")
                break
            except Exception as exc:
                log.exception("Main loop error")
                self.journal.record("CHIEF", f"Loop error: {exc}", level="error", status="WARN")
                self.notifier.send(f"⚠️ Loop error: {exc}", "error")
                time.sleep(max(5.0, self.cfg.monitor_interval_seconds))
