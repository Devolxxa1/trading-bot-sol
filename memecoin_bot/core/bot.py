"""Orchestrator wiring the nine independent modules together.

Cycle:
  1. discovery  -> find candidate Solana meme pairs
  2. rug_scanner -> score rug risk for each candidate
  3. researcher  -> score project quality
  4. entry_gate  -> ENTER / WATCH / SKIP with explicit reasons
  5. executor    -> auto-ape on ENTER
  6. targets     -> staged 2x/3x/5x/10x take-profit + stop/trailing exits
  7. monitor     -> emergency rug-pull exit on open positions
  8. portfolio   -> balance, P/L, risk limits, blacklist
  9. notifier    -> console + optional Telegram
"""

from __future__ import annotations

import logging
import time
from typing import Any

from config import CFG
from core.discovery import DiscoveryModule
from core.entry_gate import EntryGate
from core.executor import make_executor, quote_price_usd
from core.models import Decision, Position, RugReport, TokenSnapshot
from core.notifier import Notifier
from core.portfolio import Portfolio
from core.position_monitor import PositionMonitor
from core.researcher import ResearchModule
from core.rug_scanner import RugScanner
from core.targets import check_exits, format_ladder

log = logging.getLogger("memecoin.bot")


class MemeCoinBot:
    def __init__(self, cfg=None, client=None):
        self.cfg = cfg or CFG
        self.client = client or DiscoveryModule().client
        self.discovery = DiscoveryModule(self.client, self.cfg)
        self.rug_scanner = RugScanner(self.client, self.cfg)
        self.researcher = ResearchModule(self.client, self.cfg)
        self.entry_gate = EntryGate(self.cfg)
        self.executor = make_executor(self.cfg)
        self.monitor = PositionMonitor(self.cfg)
        self.portfolio = Portfolio(self.cfg)
        self.notifier = Notifier(self.cfg, self.client)
        self._last_rug_check: dict[str, float] = {}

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

    def execute_buy(self, decision: Decision, quote_usd: float) -> Position | None:
        if not decision.snapshot or not decision.should_buy:
            return None
        if not self._safe_to_buy(decision):
            log.warning("Blocked buy of %s: rug check failed", decision.symbol)
            return None
        try:
            size = self.portfolio.position_size_for(decision.score)
            if size <= 0:
                log.info("Skip buy %s: position size is 0 (risk/balance limit)", decision.symbol)
                return None
            fill = self.executor.buy(
                decision.snapshot,
                size,
                quote_usd,
                rug_ok=True,
                reason="entry gate approved",
            )
            position = self.portfolio.record_buy(fill, decision.snapshot)
            self._last_rug_check[position.mint] = time.time()
            self.notifier.trade(
                f"✅ BOUGHT {position.symbol} ({getattr(position,'chain_id','?')})\n"
                f"Amount: {fill.amount_quote:.4f} {self.cfg.quote_symbol} @ {position.entry_price_usd:.10f} USD\n"
                f"Score: {decision.score:.0f} | Rug: {decision.rug.score:.0f} ({decision.rug.verdict})\n"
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
        """One discovery + research + rug + entry-gate pass."""
        ctx = self.portfolio.gate_context()
        candidates = self.discovery.scan(ctx["blacklist"], ctx["held_mints"])
        decisions: list[Decision] = []
        quote_usd = self._current_quote_usd()

        for snap in candidates:
            try:
                rug = self.rug_scanner.check(snap.mint, snap)
                research = self.researcher.research(snap, rug)
                decision = self.entry_gate.evaluate(snap, ctx, rug, research)
                decisions.append(decision)
                self.notifier.decision(decision)
                if execute and decision.should_buy:
                    self.execute_buy(decision, quote_usd)
                    ctx = self.portfolio.gate_context()  # refresh limits immediately
            except Exception as exc:
                log.exception("Evaluation failed for %s", snap.symbol)
                self.notifier.send(f"⚠️ Evaluate failed for {snap.symbol}: {exc}", "warning")

        return decisions

    def monitor_once(self, force_rug_rescore: bool = False) -> None:
        """Check open positions for staged TPs / stops / rug-pull emergencies."""
        positions = self.portfolio.open_positions
        if not positions:
            return
        quote_usd = self._current_quote_usd()
        now = time.time()

        for position in list(positions):
            snap = self.discovery.fetch_pair_by_address(position.pair_address, getattr(position, "chain_id", None))
            if snap is None or snap.price_usd <= 0:
                log.debug("No live price for %s (%s)", position.symbol, position.mint[:8])
                continue
            price_quote = self._price_quote(snap, quote_usd)

            # Periodic rug re-check on held tokens (independent of entry-time check).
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

    def run(self) -> None:
        self.notifier.send(
            f"🚀 Meme-coin bot started in {self.cfg.mode.upper()} mode | "
            f"stake {self.cfg.trade_amount} {self.cfg.quote_symbol} | "
            f"ladder {self.cfg.take_profit_ladder} | "
            f"max rug score {self.cfg.max_rug_score} | min research {self.cfg.min_research_score}"
        )
        last_monitor = 0.0
        while True:
            try:
                self.monitor_once()
                last_monitor = time.time()
                self.scan_once(execute=True)
                self.notifier.send(self.portfolio.summary())
                time.sleep(self.cfg.scan_interval_seconds)
            except KeyboardInterrupt:
                self.notifier.send("🛑 Bot stopped by user")
                break
            except Exception as exc:
                log.exception("Main loop error")
                self.notifier.send(f"⚠️ Loop error: {exc}", "error")
                time.sleep(max(5.0, self.cfg.monitor_interval_seconds))
