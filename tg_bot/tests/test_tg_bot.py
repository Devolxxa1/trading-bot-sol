"""Offline tests for the Telegram-first bot (no network, no Telegram token)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

TG_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARENT_DIR = os.path.dirname(TG_DIR)
sys.path.insert(0, PARENT_DIR)
sys.path.insert(0, os.path.join(PARENT_DIR, "memecoin_bot"))
sys.path.insert(0, TG_DIR)

from memecoin_bot.core.bot import MemeCoinBot
from memecoin_bot.core.models import Position, RugReport, TokenSnapshot
from memecoin_bot.core.targets import build_targets
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "shared_test_helpers", os.path.join(PARENT_DIR, "memecoin_bot", "tests", "test_bot.py")
)
_shared = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_shared)
FakeClient, make_cfg, make_snap, raw_pair = (
    _shared.FakeClient, _shared.make_cfg, _shared.make_snap, _shared.raw_pair
)
from tg_config import TGConfig
from tgcore.classifier import classify
from tgcore.hold_advisor import advise_hold
from tgcore.telegram_handler import TelegramController


def make_tg_cfg(data_file: str) -> TGConfig:
    return TGConfig(
        telegram_bot_token="TEST_TOKEN",
        telegram_chat_id="12345",
        mode="paper",
        data_file=data_file,
    )


def make_position(**overrides) -> Position:
    base = dict(
        mint="MintAAA111111111111111111111111111111111",
        symbol="PEPEX",
        pair_address="PairAAA11111111111111111111111111111111",
        quote_symbol="SOL",
        entry_price=0.0000001,
        entry_amount=0.25,
        entry_tokens=2_500_000.0,
        remaining_tokens=2_500_000.0,
        peak_liquidity_usd=100_000,
        initial_liquidity_usd=100_000,
        targets=build_targets(0.0000001, make_cfg().ladder),
    )
    base.update(overrides)
    return Position(**base)


class ClassifierTests(unittest.TestCase):
    def test_meme_token(self):
        snap = make_snap(name="Pepe Moon", symbol="PEPE",
                         info={"description": "the funniest meme frog on solana"})
        profile = classify(snap)
        self.assertEqual(profile.category, "MEME")
        self.assertIn("2:25", profile.ladder)

    def test_utility_token(self):
        snap = make_snap(
            name="SolPay Protocol", symbol="PAY",
            volume_24h_usd=300_000, liquidity_usd=250_000,
            info={"description": "DeFi payment infrastructure protocol with governance and SDK",
                  "websites": [{"url": "https://solpay.io"}]},
        )
        profile = classify(snap)
        self.assertEqual(profile.category, "UTILITY")
        self.assertIn("1.5:25", profile.ladder)


class HoldAdvisorTests(unittest.TestCase):
    def setUp(self):
        self.cfg = make_cfg()
        self.pos = make_position()
        self.snap = make_snap()

    def test_hold_healthy_position(self):
        snap = make_snap(liquidity_usd=100_000)
        profile = classify(snap)
        rug = RugReport(mint=snap.mint, score=2, verdict="SAFE")
        advice = advise_hold(self.pos, self.pos.entry_price * 1.4, snap, profile, rug, self.cfg)
        self.assertEqual(advice.action, "HOLD")

    def test_trim_when_target_hit(self):
        profile = classify(self.snap)
        rug = RugReport(mint=self.snap.mint, score=2, verdict="SAFE")
        advice = advise_hold(self.pos, self.pos.entry_price * 2.1, self.snap, profile, rug, self.cfg)
        self.assertEqual(advice.action, "TRIM")
        self.assertIn("2x", advice.reasons[0])

    def test_exit_on_rug(self):
        profile = classify(self.snap)
        rug = RugReport(mint=self.snap.mint, score=90, verdict="RUG", flags=["CRITICAL: mint authority"])
        advice = advise_hold(self.pos, self.pos.entry_price * 1.4, self.snap, profile, rug, self.cfg)
        self.assertEqual(advice.action, "EXIT")

    def test_exit_on_liquidity_collapse(self):
        profile = classify(self.snap)
        snap = make_snap(liquidity_usd=40_000)
        advice = advise_hold(self.pos, self.pos.entry_price * 1.4, snap, profile, None, self.cfg)
        self.assertEqual(advice.action, "EXIT")

    def test_utility_tolerates_flat_price(self):
        snap = make_snap(
            name="SolPay Protocol", symbol="PAY",
            volume_24h_usd=300_000, liquidity_usd=250_000,
            price_change_5m_pct=0, price_change_1h_pct=1,
            buys_5m=30, sells_5m=28,
            info={"description": "DeFi payment infrastructure protocol with governance and SDK",
                  "websites": [{"url": "https://solpay.io"}]},
        )
        profile = classify(snap)
        advice = advise_hold(self.pos, self.pos.entry_price * 1.2, snap, profile, None, self.cfg)
        self.assertEqual(advice.action, "HOLD")


class TelegramHandlerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = make_tg_cfg(os.path.join(self.tmp.name, "tg_state.json"))
        self.client = FakeClient({"rugcheck.xyz": {"score_normalised": 2, "risks": []}})
        self.bot = MemeCoinBot(self.cfg.core_config(), self.client)
        self.controller = TelegramController(self.cfg, self.bot)
        self.controller._quote_usd = lambda: 150.0
        self.bot._current_quote_usd = lambda: 150.0
        self.snap = make_snap()
        self.client.responses["/tokens/v1/solana/"] = [raw_pair(
            baseToken={"address": self.snap.mint, "symbol": self.snap.symbol, "name": self.snap.name},
            priceUsd="0.000012",
            liquidity={"usd": 80000},
            volume={"m5": 12000, "h1": 95000, "h24": 420000},
            txns={"m5": {"buys": 90, "sells": 55}, "h1": {"buys": 520, "sells": 400}},
        )]

    def tearDown(self):
        self.tmp.cleanup()

    def test_help_balance_status(self):
        self.assertIn("/sell", self.controller.handle("/help"))
        self.assertIn("Balance", self.controller.handle("/balance"))
        self.assertIn("Status", self.controller.handle("/status"))

    def test_buy_rug_gate_and_forcebuy(self):
        self.client.responses["rugcheck.xyz"] = {
            "score_normalised": 90,
            "risks": [{"name": "Mint authority enabled"}],
            "rugged": False,
        }
        reply = self.controller.handle(f"/buy {self.snap.mint}")
        self.assertIn("BLOCKED BUY", reply)
        self.assertEqual(len(self.bot.portfolio.open_positions), 0)

        reply = self.controller.handle(f"/forcebuy {self.snap.mint} 0.2")
        self.assertIn("BOUGHT", reply)
        self.assertEqual(len(self.bot.portfolio.open_positions), 1)

    def test_sell_specific_token_and_hold(self):
        self.controller.handle(f"/forcebuy {self.snap.mint} 0.2")
        self.assertIn("HOLD", self.controller.handle("/hold"))
        self.assertIn("SOLD 50%", self.controller.handle(f"/sell {self.snap.symbol} 50"))
        self.assertEqual(len(self.bot.portfolio.open_positions), 1)
        self.controller.handle(f"/sell {self.snap.mint} 100")
        self.assertEqual(len(self.bot.portfolio.open_positions), 0)

    def test_hold_on_missing_position(self):
        self.assertIn("not found", self.controller.handle("/hold UNKNOWN"))

    def test_controls(self):
        self.assertIn("ON", self.controller.handle("/autotrade on"))
        self.assertIn("Paused", self.controller.handle("/pause"))
        self.assertIn("Resumed", self.controller.handle("/resume"))
        self.assertIn("2:30", self.controller.handle("/ladder 2:30,5:30"))
        self.assertIn("set to 25.0000", self.controller.handle("/setbalance 25"))


def run_selftest() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("\nTG BOT SELFTEST:", "PASS" if result.wasSuccessful() else "FAIL")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_selftest())
