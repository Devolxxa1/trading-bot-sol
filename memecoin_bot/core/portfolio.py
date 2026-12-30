"""FUNCTION 8: Portfolio state, risk accounting and blacklist persistence."""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any

from config import CFG
from core.executor import Fill
from core.models import Position, TokenSnapshot, utc_now
from core.targets import build_targets

log = logging.getLogger("memecoin.portfolio")


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Portfolio:
    def __init__(self, cfg=None, data_file: str | None = None):
        self.cfg = cfg or CFG
        self.data_file = data_file or self.cfg.data_file
        self.state: dict[str, Any] = self._default()
        self.load()

    def _default(self) -> dict[str, Any]:
        return {
            "mode": self.cfg.mode,
            "balance": self.cfg.paper_starting_balance,
            "peak_balance": self.cfg.paper_starting_balance,
            "positions": [],
            "closed": [],
            "blacklist": {},
            "cooldown_until": 0.0,
            "daily": {
                "day": _today(),
                "pnl": 0.0,
                "trades": 0,
                "wins": 0,
                "losses": 0,
                "consecutive_losses": 0,
            },
            "updated_at": utc_now(),
        }

    def load(self) -> None:
        if not os.path.exists(self.data_file):
            return
        try:
            with open(self.data_file, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                base = self._default()
                base.update(data)
                base["positions"] = [Position.from_dict(p) for p in base.get("positions", []) if isinstance(p, dict)]
                base["closed"] = [Position.from_dict(p) for p in base.get("closed", []) if isinstance(p, dict)]
                base["daily"].update(data.get("daily") or {})
                self.state = base
            log.info("Loaded state: %d open positions, balance %.4f", len(self.open_positions), self.balance)
        except Exception:
            log.exception("Failed to load state file; starting fresh")

    def save(self) -> None:
        self.state["updated_at"] = utc_now()
        try:
            tmp = self.data_file + ".tmp"
            payload = dict(self.state)
            payload["positions"] = [p.to_dict() for p in self.open_positions]
            payload["closed"] = [p.to_dict() for p in self.closed[-100:]]
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, indent=2, default=str)
            os.replace(tmp, self.data_file)
        except Exception:
            log.exception("Failed to save state file")

    @property
    def balance(self) -> float:
        return float(self.state.get("balance", 0.0))

    @property
    def open_positions(self) -> list[Position]:
        return [p for p in self.state.get("positions", []) if p.status == "OPEN"]

    @property
    def closed(self) -> list[Position]:
        return list(self.state.get("closed", []))

    @property
    def blacklist(self) -> dict[str, dict[str, Any]]:
        return self.state.setdefault("blacklist", {})

    def reset_daily_if_needed(self) -> None:
        daily = self.state.setdefault("daily", {})
        if daily.get("day") != _today():
            daily.update({"day": _today(), "pnl": 0.0, "trades": 0, "wins": 0, "losses": 0, "consecutive_losses": 0})
            self.state["cooldown_until"] = 0.0
            self.save()

    def gate_context(self) -> dict[str, Any]:
        self.reset_daily_if_needed()
        now = time.time()
        active_blacklist = {
            mint for mint, info in self.blacklist.items() if float(info.get("until", 0)) > now
        }
        daily = self.state["daily"]
        eq = self.equity()
        peak = max(float(self.state.get("peak_balance", eq)), eq, 1e-9)
        drawdown_pct = max(0.0, (peak - eq) / peak * 100.0)
        daily_loss = max(0.0, -float(daily.get("pnl", 0.0)))
        st = self.stats()
        # Build recently_sold dict for re-entry cooldown
        recently_sold = {}
        for mint, info in self.state.get("recently_sold", {}).items():
            if float(info.get("until", 0)) > now:
                recently_sold[mint] = info
        return {
            "balance": self.balance,
            "equity": eq,
            "open_positions": self.open_positions,
            "held_mints": {p.mint for p in self.open_positions},
            "blacklist": active_blacklist,
            "daily_loss": daily_loss,
            "daily_loss_pct": (daily_loss / max(float(self.cfg.paper_starting_balance), 1e-9) * 100.0),
            "drawdown_pct": drawdown_pct,
            "consecutive_losses": int(daily.get("consecutive_losses", 0)),
            "cooldown_until": float(self.state.get("cooldown_until", 0.0)),
            "closed_trades": st["closed_trades"],
            "win_rate_pct": st["win_rate_pct"],
            "expectancy": st["expectancy"],
            "recent_closed_trades": st["recent_closed_trades"],
            "recent_win_rate_pct": st["recent_win_rate_pct"],
            "recent_expectancy": st["recent_expectancy"],
            "net_pnl": st["net_pnl"],
            "recently_sold": recently_sold,
        }

    def position_size_for(self, score: float = 0.0) -> float:
        """Risk-based size: cap by configured trade_amount, max_clip_pct and risk-per-trade."""
        bal = max(self.balance, 0.0)
        # Risk budget = equity * risk_per_trade_pct; assume stop distance ~= stop_loss_pct
        stop_pct = max(float(getattr(self.cfg, "stop_loss_pct", 18.0)), 1.0) / 100.0
        risk_budget = bal * (max(float(getattr(self.cfg, "risk_per_trade_pct", 1.0)), 0.1) / 100.0)
        risk_sized = risk_budget / stop_pct
        max_clip = bal * (max(float(getattr(self.cfg, "max_clip_pct", 45.0)), 1.0) / 100.0)
        # Hard caps: never exceed configured amount, max clip, risk budget, or available balance.
        max_by_balance = max(0.0, bal - float(self.cfg.reserve_amount))
        size = min(float(self.cfg.trade_amount), max_clip, risk_sized, max_by_balance)
        # Optional small confidence nudge only when score is very low.
        if score and score < 60:
            size *= 0.85
        return round(max(0.0, size), 4)

    def blacklist_token(self, mint: str, reason: str) -> None:
        self.blacklist[mint] = {
            "until": time.time() + self.cfg.blacklist_hours * 3600,
            "reason": str(reason)[:240],
            "until_iso": datetime.fromtimestamp(
                time.time() + self.cfg.blacklist_hours * 3600, tz=timezone.utc
            ).isoformat(),
        }
        self.save()

    def _sync_peak(self) -> None:
        eq = self.equity()
        peak = float(self.state.get("peak_balance", eq))
        if eq > peak:
            self.state["peak_balance"] = eq

    def equity(self, quote_usd: float = 1.0) -> float:
        # Equity = cash + cost basis of open positions (prevents open trades from faking drawdown)
        open_cost = sum(float(p.entry_amount) * (float(p.remaining_tokens) / max(float(p.entry_tokens), 1e-18)) for p in self.open_positions)
        return self.balance + open_cost

    def drawdown_pct(self) -> float:
        eq = self.equity()
        peak = max(float(self.state.get("peak_balance", self.cfg.paper_starting_balance)), eq, 1e-9)
        return max(0.0, (peak - eq) / peak * 100.0)

    def stats(self) -> dict[str, Any]:
        closed = self.closed
        wins = [p for p in closed if (p.realized_quote - p.entry_amount) > 0]
        losses = [p for p in closed if (p.realized_quote - p.entry_amount) <= 0]
        pnls = [(p.realized_quote - p.entry_amount) for p in closed]
        total = sum(pnls)
        avg_win = (sum(pnls_for_w := [(p.realized_quote - p.entry_amount) for p in wins]) / len(pnls_for_w)) if wins else 0.0
        avg_loss = (sum(pnls_for_l := [(p.realized_quote - p.entry_amount) for p in losses]) / len(pnls_for_l)) if losses else 0.0
        win_rate = (len(wins) / len(closed) * 100.0) if closed else 0.0
        # Simple expectancy in quote currency per trade
        expectancy = (win_rate/100.0 * avg_win) + ((1-win_rate/100.0) * avg_loss)
        best = max(pnls) if pnls else 0.0
        worst = min(pnls) if pnls else 0.0
        # Rolling window (last 10 closed trades) so the performance guard can recover.
        recent_closed = closed[-10:]
        recent_pnls = [(p.realized_quote - p.entry_amount) for p in recent_closed]
        recent_wins = [x for x in recent_pnls if x > 0]
        recent_losses = [x for x in recent_pnls if x <= 0]
        recent_wr = (len(recent_wins) / len(recent_closed) * 100.0) if recent_closed else 0.0
        recent_aw = (sum(recent_wins) / len(recent_wins)) if recent_wins else 0.0
        recent_al = (sum(recent_losses) / len(recent_losses)) if recent_losses else 0.0
        recent_exp = (recent_wr / 100.0 * recent_aw) + ((1 - recent_wr / 100.0) * recent_al)
        return {
            "closed_trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate_pct": win_rate,
            "net_pnl": total,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "expectancy": expectancy,
            "recent_closed_trades": len(recent_closed),
            "recent_win_rate_pct": recent_wr,
            "recent_expectancy": recent_exp,
            "best_trade": best,
            "worst_trade": worst,
            "drawdown_pct": self.drawdown_pct(),
            "peak_balance": float(self.state.get("peak_balance", self.balance)),
        }

    def record_buy(
        self,
        fill: Fill,
        snap: TokenSnapshot,
        *,
        custom_targets=None,
        target_mode: str = "fixed",
        stop_loss_pct: float = 0.0,
        breakeven_trigger_pct: float = 0.0,
        trailing_stop_pct: float = 0.0,
    ) -> Position:
        self.state["balance"] = self.balance - fill.amount_quote
        self._sync_peak()
        position = Position(
            mint=fill.mint,
            symbol=fill.symbol,
            pair_address=snap.pair_address,
            quote_symbol=snap.quote_symbol,
            entry_price=fill.price_quote,
            entry_amount=fill.amount_quote,
            entry_tokens=fill.tokens,
            chain_id=getattr(snap, "chain_id", "solana"),
            entry_price_usd=fill.price_usd,
            peak_price=fill.price_quote,
            initial_liquidity_usd=snap.liquidity_usd,
            peak_liquidity_usd=snap.liquidity_usd,
            remaining_tokens=fill.tokens,
            image_url=str(
                (snap.info or {}).get("imageUrl")
                or (snap.info or {}).get("icon")
                or ""
            ),
            target_mode=target_mode,
            stop_loss_pct=stop_loss_pct,
            breakeven_trigger_pct=breakeven_trigger_pct,
            trailing_stop_pct=trailing_stop_pct,
            targets=custom_targets if custom_targets is not None else build_targets(fill.price_quote, self.cfg.ladder),
            history=[{"side": "BUY", **fill.__dict__}],
        )
        self.state.setdefault("positions", []).append(position)
        self.save()
        return position

    def record_sell(self, position: Position, fill: Fill, reason: str = "") -> dict[str, Any]:
        cost_basis = position.entry_amount * (fill.tokens / max(position.entry_tokens, 1e-18))
        pnl = fill.amount_quote - cost_basis
        self.state["balance"] = self.balance + fill.amount_quote
        self._sync_peak()
        position.remaining_tokens = max(0.0, position.remaining_tokens - fill.tokens)
        position.realized_quote += fill.amount_quote
        position.history.append({"side": "SELL", "pnl": pnl, **fill.__dict__})

        daily = self.state.setdefault("daily", {"day": _today()})
        daily["pnl"] = float(daily.get("pnl", 0.0)) + pnl
        daily["trades"] = int(daily.get("trades", 0)) + 1
        if pnl >= 0:
            daily["wins"] = int(daily.get("wins", 0)) + 1
            daily["consecutive_losses"] = 0
        else:
            daily["losses"] = int(daily.get("losses", 0)) + 1
            daily["consecutive_losses"] = int(daily.get("consecutive_losses", 0)) + 1
            self.state["cooldown_until"] = time.time() + self.cfg.loss_cooldown_minutes * 60
            if fill.side == "SELL" and "RUG EXIT" in reason:
                self.blacklist_token(position.mint, reason)

        sold_fraction = fill.tokens / max(position.entry_tokens, 1e-18)
        if position.remaining_tokens <= position.entry_tokens * 0.001 or sold_fraction >= 0.999:
            position.status = "CLOSED"
            position.closed_at = utc_now()
            position.close_reason = reason or "fully exited"
            self.state["positions"] = [p for p in self.open_positions if p.mint != position.mint]
            self.state.setdefault("closed", []).append(position)

        self.save()
        return {"pnl": pnl, "closed": position.status == "CLOSED"}

    def summary(self) -> str:
        self.reset_daily_if_needed()
        daily = self.state["daily"]
        lines = [
            f"Mode: {self.cfg.mode} | Balance: {self.balance:.4f} {self.cfg.quote_symbol}",
            f"Open positions: {len(self.open_positions)}/{self.cfg.max_positions}",
            f"Daily P/L: {daily['pnl']:+.4f} | Trades: {daily['trades']} | W/L: {daily['wins']}/{daily['losses']}",
            f"Consecutive losses: {daily['consecutive_losses']}/{self.cfg.max_consecutive_losses}",
            f"Blacklisted tokens: {len(self.blacklist)}",
        ]
        for p in self.open_positions:
            mult = p.peak_price / p.entry_price if p.entry_price else 0
            lines.append(
                f"  - {p.symbol} ({p.mint[:8]}) entry ${p.entry_price:.10f} | peak {mult:.2f}x | "
                f"remaining {p.remaining_tokens / max(p.entry_tokens, 1e-18) * 100:.0f}%"
            )
        return "\n".join(lines)
