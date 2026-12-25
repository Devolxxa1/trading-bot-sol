"""JOURNAL agent: structured event log, agent status board, and trade ledger.

Tracks every agent's latest status/tag (for Telegram `/agents` and the live
`/dashboard` UI) plus a rolling ring buffer of timestamped desk events and
per-decision veto stats so the bot is transparent and auditable.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any

AGENT_SPECS: tuple[tuple[str, str, str], ...] = (
    ("CHIEF", "DESK", "#a78bfa"),
    ("SCOUT", "NEW POOL", "#38bdf8"),
    ("RUG", "SAFETY", "#60a5fa"),
    ("WHALE", "WALLETS", "#facc15"),
    ("SNIPER", "BUY", "#f87171"),
    ("RISK", "VETO", "#4ade80"),
    ("EXIT", "EXITS", "#c084fc"),
    ("SHILL", "SOCIAL", "#22d3ee"),
    ("SIGNAL", "MOMENTUM", "#fb923c"),
    ("JOURNAL", "LOG", "#fbbf24"),
)


def _ts_hm() -> str:
    return datetime.now(timezone.utc).strftime("%H:%M")


def _ts_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class AgentState:
    name: str
    role: str
    color: str
    status: str = "IDLE"  # IDLE | SCAN | OK | WARN | VETO | ACTIVE | LOCKED
    detail: str = "Standing by"
    updated_at: str = field(default_factory=_ts_hm)
    count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


class DeskJournal:
    """Thread-safe desk journal shared by all 10 agents."""

    def __init__(self, max_events: int = 120, log_file: str | None = None):
        self._lock = threading.RLock()
        self._events: deque[dict[str, Any]] = deque(maxlen=max_events)
        self._log_file = log_file
        self.session_started_at: float = time.time()
        self.session_started_iso: str = _ts_iso()
        self.veto_counts: dict[str, int] = {}
        self.agents: dict[str, AgentState] = {
            name: AgentState(name=name, role=role, color=color)
            for name, role, color in AGENT_SPECS
        }
        self.last_scanner_rows: list[dict[str, Any]] = []
        self.record("JOURNAL", "Session opened", status="ACTIVE", detail="Logging live")

    def set_agent(
        self,
        agent: str,
        status: str,
        detail: str,
        *,
        increment: bool = False,
    ) -> None:
        key = agent.upper()
        with self._lock:
            state = self.agents.get(key)
            if state is None:
                state = AgentState(name=key, role=key, color="#94a3b8")
                self.agents[key] = state
            state.status = status.upper()
            state.detail = str(detail)[:120]
            state.updated_at = _ts_hm()
            if increment:
                state.count += 1

    def record(
        self,
        agent: str,
        message: str,
        *,
        level: str = "info",
        status: str | None = None,
        detail: str | None = None,
        meta: dict[str, Any] | None = None,
        increment: bool = False,
    ) -> dict[str, Any]:
        key = agent.upper()
        entry: dict[str, Any] = {
            "time": _ts_hm(),
            "ts": _ts_iso(),
            "agent": key,
            "level": level,
            "message": str(message)[:240],
        }
        if meta:
            entry["meta"] = meta
        with self._lock:
            self._events.append(entry)
            if status is not None or detail is not None or increment:
                st = self.agents.get(key)
                if st is not None:
                    if status is not None:
                        st.status = status.upper()
                    if detail is not None:
                        st.detail = str(detail)[:120]
                    elif status is not None:
                        st.detail = str(message)[:120]
                    st.updated_at = entry["time"]
                    if increment:
                        st.count += 1
        if self._log_file:
            self._append_jsonl(entry)
        return entry

    def record_veto(self, reason: str, symbol: str = "") -> None:
        bucket = reason.split(":", 1)[0].split("(", 1)[0].strip()[:40] or "other"
        with self._lock:
            self.veto_counts[bucket] = self.veto_counts.get(bucket, 0) + 1
        msg = f"{symbol} veto: {reason}" if symbol else f"Veto: {reason}"
        self.record("RISK", msg, level="warn", status="VETO", detail=reason[:80], increment=True)

    def set_scanner_rows(self, rows: list[dict[str, Any]]) -> None:
        with self._lock:
            self.last_scanner_rows = list(rows[:16])

    def recent(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._events)
        return items[-max(1, limit) :]

    def agent_list(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self.agents[name].to_dict() for name, _, _ in AGENT_SPECS if name in self.agents]

    def top_vetoes(self, limit: int = 5) -> list[tuple[str, int]]:
        with self._lock:
            items = sorted(self.veto_counts.items(), key=lambda kv: kv[1], reverse=True)
        return items[:limit]

    def format_agents(self) -> str:
        lines = ["🤖 10-Agent Desk"]
        for a in self.agent_list():
            icon = {
                "ACTIVE": "🟢",
                "OK": "🟢",
                "SCAN": "🔵",
                "WARN": "🟡",
                "VETO": "🔴",
                "LOCKED": "🛑",
                "IDLE": "⚪",
            }.get(a["status"], "⚪")
            cnt = f" ({a['count']})" if a["count"] else ""
            lines.append(f"{icon} {a['name']} [{a['role']}]{cnt}: {a['status']} — {a['detail']}")
        return "\n".join(lines)

    def format_log(self, limit: int = 12) -> str:
        entries = self.recent(limit)
        if not entries:
            return "Journal is empty."
        lines = [f"📓 Desk Log (last {len(entries)})"]
        for e in entries:
            lines.append(f"{e['time']} {e['agent']:<7} {e['message']}")
        return "\n".join(lines)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "session_started_iso": self.session_started_iso,
                "elapsed_seconds": int(max(0.0, time.time() - self.session_started_at)),
                "agents": self.agent_list(),
                "events": list(self._events)[-40:],
                "veto_counts": dict(self.veto_counts),
                "scanner": list(self.last_scanner_rows),
            }

    def _append_jsonl(self, entry: dict[str, Any]) -> None:
        try:
            parent = os.path.dirname(self._log_file)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(self._log_file, "a", encoding="utf-8") as handle:
                handle.write(json.dumps(entry, default=str) + "\n")
        except Exception:
            pass
