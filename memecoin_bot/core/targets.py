"""FUNCTION 5: Take-profit ladder ('set its target from 2x to different x').

Supports an arbitrary ladder such as "2:25,3:25,5:25,10:25" (sell 25% of the
remaining position at each multiple), plus a hard stop loss and an optional
trailing stop that activates after the first rung is hit.
"""

from __future__ import annotations

import logging
from typing import Any

from config import CFG
from core.models import Position, Target, utc_now

log = logging.getLogger("memecoin.targets")


def build_targets(entry_price: float, ladder: list[tuple[float, float]] | None = None) -> list[Target]:
    cfg_ladder = ladder if ladder is not None else CFG.ladder
    return [
        Target(multiple=mult, sell_pct=pct, trigger_price=round(entry_price * mult, 12))
        for mult, pct in sorted(cfg_ladder, key=lambda x: x[0])
    ]


def check_exits(
    position: Position,
    current_price: float,
    cfg=None,
) -> list[dict[str, Any]]:
    """Return exit actions to execute now, updating target flags/position state.

    Each action: {"type": "TP"|"STOP_LOSS"|"TRAILING_STOP",
                  "sell_pct": float, "multiple": float, "price": float, "reason": str}
    """
    cfg = cfg or CFG
    if position.status != "OPEN" or current_price <= 0 or position.entry_price <= 0:
        return []

    sl_pct = float(getattr(position, "stop_loss_pct", 0.0) or cfg.stop_loss_pct)
    be_pct = float(getattr(position, "breakeven_trigger_pct", 0.0) or getattr(cfg, "breakeven_trigger_pct", 0.0))
    trail_pct = float(getattr(position, "trailing_stop_pct", 0.0) or cfg.trailing_stop_pct)

    multiple = current_price / position.entry_price
    if current_price > position.peak_price:
        position.peak_price = current_price
    if multiple >= cfg.trailing_activation_multiple:
        position.trailing_active = True

    if be_pct > 0 and multiple >= (1.0 + be_pct / 100.0):
        position.breakeven_active = True

    actions: list[dict[str, Any]] = []

    # 1. Stop loss (hard floor) - only if no TP is hit at this price.
    stop_price = position.entry_price * (1.0 - sl_pct / 100.0)
    if current_price <= stop_price:
        actions.append(
            {
                "type": "STOP_LOSS",
                "sell_pct": 100.0,
                "multiple": round(multiple, 3),
                "price": current_price,
                "reason": f"stop loss at -{sl_pct:.0f}% (${stop_price:.8f})",
            }
        )
        return actions

    # 1b. Breakeven stop: once winner hit +be_pct, protect entry + small fee buffer.
    be_active = bool(getattr(position, "breakeven_active", False))
    be_price = position.entry_price * 1.006
    if be_active and current_price <= be_price and not any(t.hit for t in position.targets):
        actions.append(
            {
                "type": "BREAKEVEN_STOP",
                "sell_pct": 100.0,
                "multiple": round(multiple, 3),
                "price": current_price,
                "reason": f"breakeven stop after +{be_pct:.0f}% peak",
            }
        )
        return actions

    # 2. Staged take-profit rungs.
    close_final = bool(getattr(cfg, "close_on_final_rung", False))
    last_idx = len(position.targets) - 1
    for idx, target in enumerate(position.targets):
        if target.hit:
            continue
        if current_price >= target.trigger_price:
            target.hit = True
            target.hit_at = utc_now()
            sell_pct = target.sell_pct if target.sell_pct > 0 else _auto_rung_pct(position.targets)
            if close_final and idx == last_idx:
                sell_pct = 100.0
            actions.append(
                {
                    "type": "TP",
                    "sell_pct": sell_pct,
                    "multiple": target.multiple,
                    "price": current_price,
                    "reason": f"take-profit {target.multiple:g}x hit",
                }
            )
            if target.multiple >= cfg.trailing_activation_multiple:
                position.trailing_active = True
        else:
            break  # ladder is ordered; later rungs are not reachable yet

    # 3. Trailing stop after a winner (protects remaining runners).
    if (
        position.trailing_active
        and position.peak_price > position.entry_price
        and current_price <= position.peak_price * (1.0 - trail_pct / 100.0)
    ):
        actions.append(
            {
                "type": "TRAILING_STOP",
                "sell_pct": 100.0,
                "multiple": round(multiple, 3),
                "price": current_price,
                "reason": f"trailing stop -{trail_pct:.0f}% from peak {position.peak_price:.8f}",
            }
        )

    return actions


def _auto_rung_pct(targets: list[Target]) -> float:
    """If ladder entries omit percentages, split remaining amount evenly."""
    unpriced = sum(1 for t in targets if t.sell_pct <= 0)
    return 100.0 / max(unpriced, 1)


def format_ladder(position: Position) -> str:
    return " | ".join(
        f"{t.multiple:g}x{' ✓' if t.hit else ''} @ ${t.trigger_price:.8f} ({t.sell_pct:g}%)"
        for t in position.targets
    )
