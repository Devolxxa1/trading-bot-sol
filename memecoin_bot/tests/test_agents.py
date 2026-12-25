"""Unit tests for the 10-agent trading desk and bug fixes (offline)."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
MEME_DIR = os.path.dirname(TESTS_DIR)
PARENT_DIR = os.path.dirname(MEME_DIR)
TG_DIR = os.path.join(PARENT_DIR, "tg_bot")
for p in (PARENT_DIR, MEME_DIR, TG_DIR):
    if p not in sys.path:
        sys.path.insert(0, p)

from core.bot import MemeCoinBot
from core.dynamic_targets import plan_dynamic_targets
from core.journal import AGENT_SPECS
from core.models import Decision, Position, RugReport
from core.position_monitor import PositionMonitor
from core.risk_guard import RiskGuard
from core.rug_scanner import RugScanner
from core.signal_engine import SignalEngine
from core.targets import build_targets, check_exits
from core.whale_watcher import WhaleWatcher
from tests.test_bot import FakeClient, make_cfg, make_snap, raw_pair
from tg_config import TGConfig
from tgcore.dashboard import DASHBOARD_HTML
from tgcore.telegram_handler import TelegramController


class TenAgentDeskTests(unittest.TestCase):
    def test_journal_has_all_ten_agents(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(data_file=os.path.join(tmp, "s.json"))
            bot = MemeCoinBot(cfg, FakeClient())
            names = [a["name"] for a in bot.journal.agent_list()]
            expected = [n for n, _, _ in AGENT_SPECS]
            self.assertEqual(len(names), 10)
            self.assertEqual(names, expected)

    def test_scan_updates_all_agent_states_and_desk_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(data_file=os.path.join(tmp, "s.json"))
            snap = make_snap()
            client = FakeClient(
                {
                    "/token-boosts/top/v1": [{"chainId": "solana", "tokenAddress": snap.mint}],
                    "/tokens/v1/solana/": [
                        raw_pair(
                            baseToken={"address": snap.mint, "symbol": snap.symbol, "name": snap.name},
                            priceUsd="0.000012",
                            liquidity={"usd": 90000},
                            volume={"m5": 12000, "h1": 95000, "h24": 420000},
                            txns={"m5": {"buys": 90, "sells": 50}, "h1": {"buys": 520, "sells": 400}},
                        )
                    ],
                    "rugcheck.xyz": {
                        "score_normalised": 4,
                        "risks": [],
                        "topHolders": [{"pct": 3.5}, {"pct": 2.5}, {"pct": 2.0}],
                    },
                }
            )
            bot = MemeCoinBot(cfg, client)
            bot._current_quote_usd = lambda: 150.0
            decisions = bot.scan_once(execute=False)
            self.assertEqual(len(decisions), 1)
            state = bot.desk_state()
            encoded = json.dumps(state)
            self.assertIn("CHIEF", encoded)
            self.assertIn("WHALE", encoded)
            self.assertIn("SIGNAL", encoded)
            self.assertEqual(len(state["desk"]["scanner"]), 1)

    def test_evm_goplus_blocks_honeypot_and_high_tax(self):
        cfg = make_cfg(chains=("base",))
        snap = make_snap(chain_id="base", mint="0xabc123")
        client = FakeClient(
            {
                "token_security/8453": {
                    "result": {
                        "0xabc123": {
                            "is_honeypot": "1",
                            "sell_tax": "0.25",
                            "holders": [{"percent": "0.35"}],
                        }
                    }
                }
            }
        )
        report = RugScanner(client, cfg).check("0xabc123", snap)
        self.assertEqual(report.verdict, "RUG")
        self.assertTrue(any("honeypot" in f.lower() for f in report.flags))
        whale = WhaleWatcher(cfg).analyze(snap, report)
        self.assertTrue(whale.is_blocked)
        self.assertGreater(whale.top1_holder_pct, 30.0)

    def test_rugcheck_holders_feed_whale_watcher(self):
        cfg = make_cfg(max_top_wallet_pct=10.0)
        snap = make_snap()
        client = FakeClient(
            {
                "rugcheck.xyz": {
                    "score_normalised": 10,
                    "risks": [],
                    "topHolders": [{"pct": 22.0, "insider": True}, {"pct": 15.0}],
                    "insiderNetworks": [{}, {}, {}],
                }
            }
        )
        rug = RugScanner(client, cfg).check(snap.mint, snap)
        whale = WhaleWatcher(cfg).analyze(snap, rug)
        self.assertTrue(whale.is_blocked)
        self.assertEqual(whale.insider_count, 3)

    def test_signal_engine_tracks_ema_and_flags_chase(self):
        eng = SignalEngine(make_cfg())
        for mult in (1.0, 1.03, 1.07, 1.11):
            rep = eng.evaluate(make_snap(price_usd=0.0001 * mult))
        self.assertEqual(rep.observations, 4)
        self.assertGreater(rep.ema5, rep.ema13)
        chase = eng.evaluate(make_snap(price_change_5m_pct=85.0), record=False)
        self.assertEqual(chase.bias, "CHASING")

    def test_risk_guard_auto_kill_and_daily_loss_pct(self):
        cfg = make_cfg(max_drawdown_pct=12.0, max_daily_loss_pct=5.0)
        rg = RiskGuard(cfg)
        snap = make_snap()
        rug = RugReport(mint=snap.mint, score=5, verdict="SAFE")
        from core.models import ResearchReport

        res = ResearchReport(mint=snap.mint, score=80, verdict="SOLID")
        vetoes = rg.evaluate_vetoes(
            snap,
            {"balance": 10, "drawdown_pct": 15.0, "daily_loss_pct": 6.0},
            rug,
            res,
        )
        self.assertTrue(any("auto-kill" in v for v in vetoes))
        self.assertTrue(any("daily loss %" in v for v in vetoes))

    def test_breakeven_stop_and_final_rung_close_all(self):
        cfg = make_cfg(breakeven_trigger_pct=35.0, close_on_final_rung=True, take_profit_ladder="2:25,3:25")
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=1.0, entry_amount=1.0, entry_tokens=1.0, remaining_tokens=1.0,
            targets=build_targets(1.0, cfg.ladder),
        )
        self.assertEqual(check_exits(pos, 1.4, cfg), [])  # +40% arms breakeven
        self.assertTrue(pos.breakeven_active)
        be = check_exits(pos, 1.00, cfg)
        self.assertEqual(len(be), 1)
        self.assertEqual(be[0]["type"], "BREAKEVEN_STOP")

        # Final rung sells 100% of remaining so no dust stays stuck open.
        pos2 = Position(
            mint="M2", symbol="Y", pair_address="P2", quote_symbol="SOL",
            entry_price=1.0, entry_amount=1.0, entry_tokens=1.0, remaining_tokens=1.0,
            targets=build_targets(1.0, cfg.ladder),
        )
        exits = check_exits(pos2, 3.1, cfg)
        self.assertEqual([e["sell_pct"] for e in exits], [25.0, 100.0])

    def test_manual_buy_does_not_mutate_global_trade_amount_and_commands_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            tg_cfg = TGConfig(
                telegram_bot_token="TEST_TOKEN",
                telegram_chat_id="12345",
                mode="paper",
                data_file=os.path.join(tmp, "tg.json"),
            )
            snap = make_snap()
            client = FakeClient(
                {
                    "rugcheck.xyz": {"score_normalised": 2, "risks": []},
                    "/tokens/v1/solana/": [
                        raw_pair(
                            baseToken={"address": snap.mint, "symbol": snap.symbol, "name": snap.name},
                            priceUsd="0.000012",
                            liquidity={"usd": 80000},
                            volume={"m5": 12000, "h1": 95000, "h24": 420000},
                            txns={"m5": {"buys": 90, "sells": 55}, "h1": {"buys": 520, "sells": 400}},
                        )
                    ],
                }
            )
            bot = MemeCoinBot(tg_cfg.core_config(), client)
            orig_stake = bot.cfg.trade_amount
            ctrl = TelegramController(tg_cfg, bot)
            ctrl._quote_usd = lambda: 150.0
            bot._current_quote_usd = lambda: 150.0

            reply = ctrl.handle(f"/buy {snap.mint} 5.0")
            self.assertIn("BOUGHT", reply)
            self.assertEqual(bot.cfg.trade_amount, orig_stake)
            self.assertIn("CHIEF", ctrl.handle("/agents"))
            self.assertIn("Desk Log", ctrl.handle("/log 5"))
            self.assertIn("RISK Limits", ctrl.handle("/risk"))
            self.assertIn("FIXED", ctrl.handle("/targets fixed"))
            self.assertIn("DYNAMIC", ctrl.handle("/targets dynamic"))
            self.assertIn("10-Agent Memecoin Desk", DASHBOARD_HTML)

    def test_dynamic_targets_adapt_to_setup(self):
        # Bullish lower-liq meme gets wider runner than deep-liq risky utility
        meme = make_snap(liquidity_usd=30_000, volume_24h_usd=450_000, buys_5m=120, sells_5m=45)
        util = make_snap(liquidity_usd=350_000, volume_24h_usd=500_000, buys_5m=60, sells_5m=52)
        clean_rug = RugReport(mint=meme.mint, score=4, verdict="SAFE")
        risky_rug = RugReport(mint=util.mint, score=22, verdict="CAUTION")
        sig = SignalEngine(make_cfg()).evaluate(meme)
        plan_meme = plan_dynamic_targets(0.001, meme, category="MEME", rug=clean_rug, signal=sig)
        plan_util = plan_dynamic_targets(0.001, util, category="UTILITY", rug=risky_rug)
        self.assertEqual(len(plan_meme.targets), 3)
        self.assertGreater(plan_meme.targets[1].multiple, plan_util.targets[1].multiple)
        self.assertLess(plan_util.stop_loss_pct, 18.0)

        # Ensure bot stores dynamic plan on opened position
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(data_file=os.path.join(tmp, "dyn.json"), target_mode="dynamic")
            bot = MemeCoinBot(cfg, FakeClient())
            res = bot.researcher.research(meme, clean_rug)
            dec = Decision(meme.mint, meme.symbol, "ENTER", 85.0, ["ok"], [], meme, clean_rug, res, signal=sig)
            pos = bot.execute_buy(dec, 1.0)
            self.assertEqual(pos.target_mode, "dynamic")
            self.assertEqual(len(pos.targets), 3)
            self.assertGreater(pos.stop_loss_pct, 0)

    def test_momentum_fade_profit_lock_and_strict_mode(self):
        cfg = make_cfg(momentum_fade_exit=True, momentum_fade_min_mult=1.18, strict_mode=True, min_txns_5m=12)
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="USD",
            entry_price=1.0, entry_amount=10.0, entry_tokens=10.0, remaining_tokens=10.0,
            peak_liquidity_usd=80_000, initial_liquidity_usd=80_000,
            targets=build_targets(1.0, cfg.ladder),
        )
        fade_snap = make_snap(liquidity_usd=80_000, buys_5m=12, sells_5m=20, price_change_5m_pct=-9.0)
        res = PositionMonitor(cfg).check(pos, 1.25, fade_snap, None)
        self.assertIsNotNone(res)
        self.assertEqual(res["action"], "MOMENTUM_EXIT")
        self.assertIn("PROFIT LOCK", res["reason"])

        # Strict mode blocks thin single-wallet candles and CHASING signals
        thin_snap = make_snap(buys_5m=3, sells_5m=1)
        rug = RugReport(mint=thin_snap.mint, score=5, verdict="SAFE")
        from core.models import ResearchReport
        from core.signal_engine import SignalReport

        research = ResearchReport(mint=thin_snap.mint, score=80, verdict="SOLID")
        chase_sig = SignalReport(mint=thin_snap.mint, score=40, bias="CHASING")
        vetoes = RiskGuard(cfg).evaluate_vetoes(thin_snap, {"balance": 100}, rug, research, signal=chase_sig)
        self.assertTrue(any("thin 5m activity" in v for v in vetoes))
        self.assertTrue(any("CHASING" in v for v in vetoes))

    def test_paper_mode_does_not_deadlock_after_six_losses(self):
        cfg = make_cfg(mode="paper", slippage_bps=150, min_trades_for_stats=20, performance_guard_enabled=False)
        snap = make_snap()
        rug = RugReport(mint=snap.mint, score=5, verdict="SAFE")
        from core.models import ResearchReport

        research = ResearchReport(mint=snap.mint, score=80, verdict="SOLID")
        vetoes = RiskGuard(cfg).evaluate_vetoes(
            snap,
            {"balance": 100, "closed_trades": 6, "recent_closed_trades": 6, "recent_expectancy": -3.08},
            rug,
            research,
        )
        self.assertFalse(any("performance guard" in v for v in vetoes))
        self.assertEqual(cfg.slippage_bps, 150)

    def test_scout_includes_major_coins_and_drawdown_uses_equity(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(
                data_file=os.path.join(tmp, "dd.json"),
                paper_starting_balance=100.0,
                trade_amount=40.0,
                max_pair_age_hours=720,
                discover_majors=True,
            )
            client = FakeClient(
                {
                    "/token-boosts/latest/v1": [{"chainId": "solana", "tokenAddress": "BoostMint1"}],
                    "/latest/dex/search": {
                        "pairs": [
                            raw_pair(
                                baseToken={"address": "BonkMint1", "symbol": "BONK", "name": "Bonk"},
                                liquidity={"usd": 500_000},
                                volume={"m5": 50_000, "h1": 400_000, "h24": 5_000_000},
                            )
                        ]
                    },
                }
            )
            bot = MemeCoinBot(cfg, client)
            addrs = bot.discovery.collect_addresses()
            self.assertIn(("solana", "BoostMint1"), addrs)
            self.assertIn(("solana", "BonkMint1"), addrs)

            # Opening a $40 position on $100 equity must NOT report 40% drawdown.
            from core.executor import Fill

            fill = Fill("BUY", "M1", "BONK", 40.0, 400.0, 0.1, 0.1, "PAPER-1")
            bot.portfolio.record_buy(fill, make_snap(mint="M1", symbol="BONK"))
            ctx = bot.portfolio.gate_context()
            self.assertAlmostEqual(ctx["equity"], 100.0, places=2)
            self.assertAlmostEqual(ctx["drawdown_pct"], 0.0, places=2)


if __name__ == "__main__":
    unittest.main()
