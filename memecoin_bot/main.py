"""CLI entry point for the Solana meme-coin bot.

Run from this folder:
    python main.py init
    python main.py scan --no-buy
    python main.py research <MINT>
    python main.py status
    python main.py run
    python main.py selftest
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import shutil
import sys

from config import BASE_DIR, CFG, Config
from core.bot import MemeCoinBot
from core.models import TokenSnapshot
from core.targets import format_ladder


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Modular Solana meme-coin trading bot")
    parser.add_argument(
        "command",
        choices=["init", "scan", "research", "rug", "status", "run", "selftest"],
        help="Action to perform",
    )
    parser.add_argument("mint", nargs="?", help="Token mint address (for research/rug)")
    parser.add_argument("--no-buy", action="store_true", help="Scan and decide without buying")
    parser.add_argument("--mode", choices=["paper", "live"], help="Override MODE env variable")
    return parser


def setup_logging(cfg: Config) -> None:
    logging.basicConfig(
        level=getattr(logging, cfg.log_level, logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )


def cmd_init() -> int:
    target = os.path.join(BASE_DIR, ".env")
    example = os.path.join(BASE_DIR, ".env.example")
    if os.path.exists(target):
        print(f".env already exists at {target} (left untouched)")
        return 0
    shutil.copyfile(example, target)
    print(f"Created {target}. Edit it to change settings. PAPER mode is default (safe, no wallet needed).")
    return 0


def cmd_status(bot: MemeCoinBot) -> int:
    print(bot.portfolio.summary())
    for position in bot.portfolio.open_positions:
        print(f"  Targets {position.symbol}: {format_ladder(position)}")
    return 0


def cmd_scan(bot: MemeCoinBot, no_buy: bool) -> int:
    decisions = bot.scan_once(execute=not no_buy)
    if not decisions:
        print("No candidates passed discovery filters.")
        return 0
    print("\n=== SCAN RESULTS ===")
    for d in decisions:
        print(f"[{d.action:5s}] {d.symbol:14s} {d.mint[:8]} score={d.score:5.1f}")
        for reason in d.reasons[:3]:
            print(f"      + {reason}")
        for veto in d.vetoes[:4]:
            print(f"      x {veto}")
    print("\n" + bot.portfolio.summary())
    return 0


def cmd_research(bot: MemeCoinBot, mint: str, rug_only: bool = False) -> int:
    if not mint:
        print("Usage: python main.py research <MINT>")
        return 2
    snap = bot.discovery.fetch_pairs([mint])
    if not snap:
        print(f"No active Solana pair found for {mint}")
        return 1
    snapshot: TokenSnapshot = snap[0]
    rug = bot.rug_scanner.check(mint, snapshot)
    print(f"\n=== {snapshot.symbol} ({snapshot.name}) | {mint} ===")
    print(f"Pair: {snapshot.pair_address} ({snapshot.dex_id}) | {snapshot.url}")
    print(f"Price: ${snapshot.price_usd:.10f} | Liquidity: ${snapshot.liquidity_usd:,.0f} | "
          f"5m vol: ${snapshot.volume_5m_usd:,.0f} | 1h vol: ${snapshot.volume_1h_usd:,.0f}")
    print(f"Changes: 5m {snapshot.price_change_5m_pct:+.1f}% | 1h {snapshot.price_change_1h_pct:+.1f}% | "
          f"24h {snapshot.price_change_24h_pct:+.1f}% | buy/sell 5m {snapshot.buy_sell_ratio_5m:.2f}")
    print(f"\nRUG SCAN: {rug.verdict} ({rug.score}/100)")
    for flag in rug.flags:
        print(f"  ! {flag}")
    print(json.dumps(rug.sources, indent=2))
    if rug_only:
        return 0
    research = bot.researcher.research(snapshot, rug)
    decision = bot.entry_gate.evaluate(
        snapshot, bot.portfolio.gate_context(), rug, research
    )
    print(f"\nRESEARCH: {research.verdict} ({research.score}/100)")
    for key, value in research.breakdown.items():
        print(f"  {key:24s} {value:5.1f}")
    for note in research.notes:
        print(f"  - {note}")
    print(f"Socials: {research.socials or 'none'}")
    print(f"\nENTRY DECISION: {decision.action} ({decision.score}/100)")
    for reason in decision.reasons:
        print(f"  + {reason}")
    for veto in decision.vetoes:
        print(f"  x {veto}")
    return 0


def cmd_selftest() -> int:
    """Offline end-to-end check of every module with synthetic data (no network)."""
    from tests.test_bot import run_selftest

    return run_selftest()


def main() -> int:
    # Windows consoles default to cp1252, which cannot print emoji from alerts.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args()
    cfg = Config(mode=args.mode) if args.mode else CFG
    setup_logging(cfg)

    if args.command == "init":
        return cmd_init()
    if args.command == "selftest":
        return cmd_selftest()

    bot = MemeCoinBot(cfg)
    if args.command == "status":
        return cmd_status(bot)
    if args.command == "scan":
        return cmd_scan(bot, args.no_buy)
    if args.command == "research":
        return cmd_research(bot, args.mint, rug_only=False)
    if args.command == "rug":
        return cmd_research(bot, args.mint, rug_only=True)
    if args.command == "run":
        bot.run()
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
