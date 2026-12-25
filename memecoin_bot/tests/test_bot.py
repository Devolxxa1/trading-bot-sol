"""Offline unit tests + end-to-end selftest (no network, no wallet)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config import Config
from core.bot import MemeCoinBot
from core.discovery import DiscoveryModule, parse_pair
from core.entry_gate import EntryGate
from core.executor import PaperExecutor
from core.models import Position, RugReport, Target, TokenSnapshot
from core.portfolio import Portfolio
from core.position_monitor import PositionMonitor
from core.researcher import ResearchModule
from core.rug_scanner import RugScanner
from core.targets import build_targets, check_exits


class FakeClient:
    """Deterministic stand-in for ApiClient."""

    def __init__(self, responses: dict[str, object] | None = None):
        self.responses = responses or {}
        self.photo_calls: list[tuple[str, dict, dict]] = []

    def get(self, url: str, **kwargs):
        for key, value in self.responses.items():
            if key in url:
                return value
        return None

    def post(self, url: str, **kwargs):
        return {"ok": True}

    def post_multipart(self, url: str, *, data=None, files=None, **kwargs):
        self.photo_calls.append((url, data or {}, files or {}))
        return {"ok": True}


def make_cfg(**overrides) -> Config:
    base = dict(
        mode="paper",
        trade_amount=0.25,
        paper_starting_balance=10.0,
        min_liquidity_usd=15_000,
        min_volume_24h_usd=20_000,
        min_volume_5m_usd=1_000,
        max_rug_score=30,
        min_research_score=55,
        min_entry_score=70,
        watch_entry_score=58,
        take_profit_ladder="2:25,3:25,5:25,10:25",
        target_mode="fixed",
        stop_loss_pct=35,
        trailing_stop_pct=25,
        trailing_activation_multiple=1.8,
        rug_exit_liquidity_drop_pct=40,
        rug_exit_price_drop_pct=45,
        min_buy_sell_ratio=1.05,
        max_price_change_15m_pct=120,
        max_positions=3,
        max_daily_loss=1.0,
        max_consecutive_losses=3,
        loss_cooldown_minutes=30,
        blacklist_hours=24,
        slippage_bps=500,
        reserve_amount=0.05,
    )
    base.update(overrides)
    return Config(**base)


def make_snap(**overrides) -> TokenSnapshot:
    base = dict(
        mint="MintAAA111111111111111111111111111111111",
        symbol="PEPEX",
        name="Pepe X",
        pair_address="PairAAA11111111111111111111111111111111",
        dex_id="raydium",
        quote_symbol="SOL",
        price_usd=0.000012,
        liquidity_usd=80_000,
        volume_5m_usd=12_000,
        volume_1h_usd=95_000,
        volume_24h_usd=420_000,
        price_change_5m_pct=8.0,
        price_change_1h_pct=28.0,
        price_change_6h_pct=45.0,
        price_change_24h_pct=60.0,
        buys_5m=90,
        sells_5m=55,
        buys_1h=520,
        sells_1h=400,
        pair_created_at_ms=0,
        url="https://dexscreener.com/solana/test",
        info={
            "description": "Community meme token",
            "websites": [{"url": "https://pepex.example"}],
            "socials": [{"type": "twitter", "url": "https://x.com/pepex"}],
        },
    )
    base.update(overrides)
    return TokenSnapshot(**base)


def raw_pair(**overrides):
    pair = {
        "chainId": "solana",
        "dexId": "raydium",
        "pairAddress": "PairAAA",
        "baseToken": {"address": "MintAAA", "symbol": "TEST", "name": "Test Coin"},
        "quoteToken": {"symbol": "SOL"},
        "priceUsd": "0.0001",
        "liquidity": {"usd": 90000},
        "volume": {"m5": 4000, "h1": 50000, "h24": 200000},
        "priceChange": {"m5": 3.1, "h1": 12.0, "h6": 30.0, "h24": 40.0},
        "txns": {
            "m5": {"buys": 30, "sells": 20},
            "h1": {"buys": 200, "sells": 150},
        },
        "pairCreatedAt": 0,
        "info": {"description": "test"},
    }
    pair.update(overrides)
    return pair


class DiscoveryTests(unittest.TestCase):
    def test_parse_pair_normalizes_fields(self):
        snap = parse_pair(raw_pair())
        self.assertIsNotNone(snap)
        self.assertEqual(snap.mint, "MintAAA")
        self.assertEqual(snap.quote_symbol, "SOL")
        self.assertEqual(snap.liquidity_usd, 90000.0)
        self.assertEqual(snap.buys_5m, 30)

    def test_parse_pair_rejects_unsupported_chain_and_quote(self):
        self.assertIsNone(parse_pair(raw_pair(chainId="ethereum"), allowed_chains={"solana"}))
        self.assertIsNone(parse_pair(raw_pair(quoteToken={"symbol": "DOGE"}), allowed_chains={"solana"}))

    def test_market_filters(self):
        mod = DiscoveryModule(FakeClient(), make_cfg())
        ok, _ = mod.passes_market_filters(make_snap())
        self.assertTrue(ok)
        thin = make_snap(liquidity_usd=1000)
        ok, why = mod.passes_market_filters(thin)
        self.assertFalse(ok)
        self.assertIn("liquidity", why)


class RugScannerTests(unittest.TestCase):
    def test_clean_report(self):
        client = FakeClient({"rugcheck.xyz": {"score_normalised": 5, "risks": [{"name": "Low liquidity"}]}})
        report = RugScanner(client, make_cfg()).check("MintAAA", make_snap())
        self.assertEqual(report.verdict, "SAFE")
        self.assertLess(report.score, 20)

    def test_critical_flags_block(self):
        client = FakeClient(
            {
                "rugcheck.xyz": {
                    "score_normalised": 75,
                    "risks": [{"name": "Mint authority enabled"}, {"name": "Freeze authority enabled"}],
                }
            }
        )
        report = RugScanner(client, make_cfg()).check("MintAAA", make_snap())
        self.assertEqual(report.verdict, "RUG")
        self.assertTrue(report.is_rug)
        self.assertTrue(any("CRITICAL" in f for f in report.flags))

    def test_market_rug_signals(self):
        client = FakeClient({"rugcheck.xyz": {"score_normalised": 0, "risks": []}})
        snap = make_snap(price_change_1h_pct=-60, buys_5m=5, sells_5m=90)
        report = RugScanner(client, make_cfg()).check("MintAAA", snap)
        self.assertGreaterEqual(report.score, 50)
        self.assertTrue(any("MARKET:" in f for f in report.flags))


class ResearchTests(unittest.TestCase):
    def test_solid_project_scores_high(self):
        rug = RugReport(mint="MintAAA", score=5, verdict="SAFE")
        report = ResearchModule(FakeClient(), make_cfg()).research(make_snap(), rug)
        self.assertGreaterEqual(report.score, 70)
        self.assertIn(report.verdict, {"SOLID", "PROMISING"})

    def test_junk_project_scores_low(self):
        rug = RugReport(mint="MintAAA", score=80, verdict="RUG", flags=["CRITICAL: mint authority"])
        snap = make_snap(
            liquidity_usd=20_000,
            buys_1h=2,
            sells_1h=1,
            volume_5m_usd=1_100,
            info={},
        )
        report = ResearchModule(FakeClient(), make_cfg()).research(snap, rug)
        self.assertLess(report.score, 40)
        self.assertEqual(report.verdict, "JUNK")


class EntryGateTests(unittest.TestCase):
    def test_enter_on_good_setup(self):
        gate = EntryGate(make_cfg())
        rug = RugReport(mint="MintAAA", score=5, verdict="SAFE")
        research = ResearchModule(FakeClient(), make_cfg()).research(make_snap(), rug)
        decision = gate.evaluate(make_snap(), {"balance": 10}, rug, research)
        self.assertEqual(decision.action, "ENTER")
        self.assertEqual(decision.vetoes, [])

    def test_skip_on_rug(self):
        rug = RugReport(mint="MintAAA", score=85, verdict="RUG", flags=["CRITICAL: mint authority"])
        decision = EntryGate(make_cfg()).evaluate(make_snap(), {"balance": 10}, rug)
        self.assertEqual(decision.action, "SKIP")
        self.assertTrue(any("rug risk" in v or "CRITICAL" in v for v in decision.vetoes))

    def test_skip_on_portfolio_limits(self):
        rug = RugReport(mint="MintAAA", score=5, verdict="SAFE")
        research = ResearchModule(FakeClient(), make_cfg()).research(make_snap(), rug)
        ctx = {"balance": 10, "daily_loss": 1.5, "open_positions": [1, 2, 3]}
        decision = EntryGate(make_cfg()).evaluate(make_snap(), ctx, rug, research)
        self.assertEqual(decision.action, "SKIP")
        self.assertTrue(any("daily loss" in v for v in decision.vetoes))
        self.assertTrue(any("max open positions" in v for v in decision.vetoes))

    def test_watch_on_mediocre_score(self):
        cfg = make_cfg(min_entry_score=99, watch_entry_score=50)
        rug = RugReport(mint="MintAAA", score=5, verdict="SAFE")
        research = ResearchModule(FakeClient(), cfg).research(make_snap(), rug)
        decision = EntryGate(cfg).evaluate(make_snap(), {"balance": 10}, rug, research)
        self.assertEqual(decision.action, "WATCH")


class TargetTests(unittest.TestCase):
    def test_ladder_from_2x_to_10x(self):
        targets = build_targets(0.01, make_cfg().ladder)
        self.assertEqual([t.multiple for t in targets], [2, 3, 5, 10])
        self.assertEqual([t.trigger_price for t in targets], [0.02, 0.03, 0.05, 0.1])

    def test_staged_exits_at_3x(self):
        cfg = make_cfg()
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=0.01, entry_amount=0.25, entry_tokens=25, remaining_tokens=25,
            targets=build_targets(0.01, cfg.ladder),
        )
        actions = check_exits(pos, 0.03, cfg)
        self.assertEqual(len(actions), 2)
        self.assertEqual([a["multiple"] for a in actions], [2, 3])
        self.assertEqual([a["sell_pct"] for a in actions], [25, 25])
        self.assertTrue(all(t.hit for t in pos.targets[:2]))
        self.assertFalse(pos.targets[2].hit)

    def test_stop_loss(self):
        cfg = make_cfg()
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=0.01, entry_amount=0.25, entry_tokens=25, remaining_tokens=25,
            targets=build_targets(0.01, cfg.ladder),
        )
        actions = check_exits(pos, 0.006, cfg)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["type"], "STOP_LOSS")
        self.assertEqual(actions[0]["sell_pct"], 100)

    def test_trailing_stop_after_runner(self):
        cfg = make_cfg()
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=0.01, entry_amount=0.25, entry_tokens=25, remaining_tokens=25,
            targets=build_targets(0.01, cfg.ladder),
        )
        check_exits(pos, 0.05, cfg)  # hits 2x, 3x, 5x; peak 5x
        actions = check_exits(pos, 0.04, cfg)  # -20% from 5x peak -> trailing -25% not yet
        self.assertEqual(actions, [])
        actions = check_exits(pos, 0.037, cfg)  # -26% from peak
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["type"], "TRAILING_STOP")


class MonitorTests(unittest.TestCase):
    def test_liquidity_vanish_triggers_emergency(self):
        cfg = make_cfg()
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=0.01, entry_amount=0.25, entry_tokens=25, remaining_tokens=25,
            peak_liquidity_usd=100_000, initial_liquidity_usd=100_000,
            targets=build_targets(0.01, cfg.ladder),
        )
        snap = make_snap(liquidity_usd=40_000)
        result = PositionMonitor(cfg).check(pos, 0.011, snap, None)
        self.assertIsNotNone(result)
        self.assertIn("liquidity dropped", result["reason"])

    def test_rug_recheck_triggers_emergency(self):
        cfg = make_cfg()
        pos = Position(
            mint="M", symbol="X", pair_address="P", quote_symbol="SOL",
            entry_price=0.01, entry_amount=0.25, entry_tokens=25, remaining_tokens=25,
            targets=build_targets(0.01, cfg.ladder),
        )
        rug = RugReport(mint="M", score=90, verdict="RUG", flags=["CRITICAL: mint authority"])
        result = PositionMonitor(cfg).check(pos, 0.01, make_snap(), rug)
        self.assertIsNotNone(result)
        self.assertIn("rug re-check", result["reason"])


class PaperLifecycleTests(unittest.TestCase):
    def test_full_buy_tp_and_rug_exit(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "state.json")
            cfg = make_cfg(data_file=state)
            bot = MemeCoinBot(cfg, FakeClient())
            bot._current_quote_usd = lambda: 150.0

            rug = RugReport(mint="MintAAA", score=5, verdict="SAFE")
            research = bot.researcher.research(make_snap(), rug)
            from core.models import Decision

            decision = Decision("MintAAA", "PEPEX", "ENTER", 85, ["test"], [], make_snap(), rug, research)
            pos = bot.execute_buy(decision, 150.0)
            self.assertIsNotNone(pos)
            self.assertAlmostEqual(bot.portfolio.balance, 10.0 - 0.25, places=4)
            self.assertEqual(len(pos.targets), 4)

            # Price reaches 3x of the filled entry (includes 5% slippage) -> two TP rungs.
            snap_3x = make_snap(price_usd=0.0000378, liquidity_usd=120_000)
            bot.discovery.fetch_pair_by_address = lambda _addr, _chain=None: snap_3x
            bot._last_rug_check[pos.mint] = 1e12  # skip rug rescore for this step
            bot.monitor_once()
            self.assertEqual(sum(1 for t in pos.targets if t.hit), 2)
            self.assertGreater(bot.portfolio.balance, 9.75)

            # Rug hits: liquidity drained -> full emergency exit + blacklist.
            snap_rug = make_snap(price_usd=0.000010, liquidity_usd=30_000, buys_5m=2, sells_5m=95)
            bot.discovery.fetch_pair_by_address = lambda _addr, _chain=None: snap_rug
            bot.monitor_once()
            self.assertEqual(pos.status, "CLOSED")
            self.assertEqual(pos.close_reason[:8], "RUG EXIT")
            self.assertIn(pos.mint, bot.portfolio.blacklist)


class TradeCardTests(unittest.TestCase):
    def setUp(self):
        from core import trade_card

        self.card_mod = trade_card
        self._orig_logo = trade_card._load_logo
        trade_card._load_logo = lambda *a, **kw: None  # keep tests offline

    def tearDown(self):
        self.card_mod._load_logo = self._orig_logo

    def test_card_renders_png_for_win_and_loss(self):
        from core.trade_card import build_trade_card

        win = build_trade_card(
            symbol="PEPEX", chain="solana", side="SELL",
            pnl_pct=12.4, pnl_usd=3.1, entry_usd=0.00001, exit_usd=0.00001124,
            reason="TP1 hit", mode="PAPER", mint="MintAAA",
        )
        loss = build_trade_card(
            symbol="PEPEX", chain="solana", side="SELL",
            pnl_pct=-12.4, pnl_usd=-3.1, entry_usd=0.00001, exit_usd=0.00000876,
            reason="Stop loss", mode="PAPER", mint="MintAAA",
        )
        self.assertTrue(win and win.startswith(b"\x89PNG"))
        self.assertTrue(loss and loss.startswith(b"\x89PNG"))

        from io import BytesIO
        from PIL import Image

        def count_green_red(png):
            img = Image.open(BytesIO(png)).convert("RGB")
            px = list(img.crop((150, 220, 750, 330)).getdata())
            g = sum(1 for r, gr, b in px if gr > 150 and gr > r + 60)
            rd = sum(1 for r, gr, b in px if r > 180 and r > gr + 60)
            return g, rd

        g_win, r_win = count_green_red(win)
        g_loss, r_loss = count_green_red(loss)
        self.assertGreater(g_win, r_win)
        self.assertGreater(r_loss, g_loss)

    def test_card_returns_none_without_pillow(self):
        from core import trade_card

        orig = trade_card.HAS_PILLOW
        trade_card.HAS_PILLOW = False
        try:
            self.assertIsNone(trade_card.build_trade_card(symbol="X"))
        finally:
            trade_card.HAS_PILLOW = orig

    def test_notifier_sends_photo_with_pl_caption(self):
        from core.notifier import Notifier

        client = FakeClient()
        cfg = make_cfg(telegram_bot_token="TEST", telegram_chat_id="12345")
        notifier = Notifier(cfg, client)
        notifier.trade(
            "🟢 WIN SOLD PEPEX | P/L: +3.1000 USD (+12.40%)",
            card={
                "symbol": "PEPEX", "chain": "solana", "side": "SELL",
                "pnl_pct": 12.4, "pnl_usd": 3.1, "entry_usd": 0.00001,
                "exit_usd": 0.00001124, "reason": "TP1 hit", "mint": "MintAAA",
            },
        )
        self.assertEqual(len(client.photo_calls), 1)
        url, data, files = client.photo_calls[0]
        self.assertTrue(url.endswith("/sendPhoto"))
        self.assertIn("+12.40%", data["caption"])
        self.assertIn("photo", files)
        self.assertTrue(files["photo"][1].startswith(b"\x89PNG"))

    def test_notifier_falls_back_to_text_if_card_unavailable(self):
        import core.notifier as notifier_mod

        orig = notifier_mod.build_trade_card
        notifier_mod.build_trade_card = lambda **kw: None
        try:
            client = FakeClient()
            cfg = make_cfg(telegram_bot_token="TEST", telegram_chat_id="12345")
            notifier_mod.Notifier(cfg, client).trade("✅ BOUGHT X", card={"symbol": "X"})
            self.assertEqual(len(client.photo_calls), 0)
        finally:
            notifier_mod.build_trade_card = orig

    def test_execute_sell_includes_pl_percent_in_alert_and_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = make_cfg(
                data_file=os.path.join(tmp, "state.json"),
                telegram_bot_token="TEST",
                telegram_chat_id="12345",
            )
            client = FakeClient()
            bot = MemeCoinBot(cfg, client)
            bot._current_quote_usd = lambda: 150.0
            snap = make_snap()
            from core.models import Decision, RugReport

            rug = RugReport(mint=snap.mint, score=5, verdict="SAFE")
            research = bot.researcher.research(snap, rug)
            decision = Decision(snap.mint, snap.symbol, "ENTER", 85, ["test"], [], snap, rug, research)
            pos = bot.execute_buy(decision, 150.0)
            self.assertEqual(len(client.photo_calls), 1)

            higher = make_snap(price_usd=snap.price_usd * 1.25)
            bot.execute_sell(pos, 100.0, higher.price_usd / 150.0, "manual test sell")
            self.assertEqual(len(client.photo_calls), 2)
            self.assertIn("%", client.photo_calls[1][1]["caption"])
            self.assertIn("+", client.photo_calls[1][1]["caption"])


def run_selftest() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromModule(sys.modules[__name__])
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    print("\nSELFTEST:", "PASS" if result.wasSuccessful() else "FAIL")
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    sys.exit(run_selftest())
