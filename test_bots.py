#!/usr/bin/env python3
"""
test_bots.py — Unit tests for all trading rules.
Run: python3 -m pytest test_bots.py -v   (or: python3 test_bots.py)
"""
import time
import unittest
from datetime import datetime, timedelta
import rules


class TestRule1_TakeProfit(unittest.TestCase):
    def test_tp_triggers_at_exactly_1_pct(self):
        self.assertTrue(rules.should_take_profit(100.0, 101.0))

    def test_tp_triggers_above_1_pct(self):
        self.assertTrue(rules.should_take_profit(100.0, 101.5))

    def test_tp_does_not_trigger_below_1_pct(self):
        self.assertFalse(rules.should_take_profit(100.0, 100.99))

    def test_tp_does_not_trigger_on_loss(self):
        self.assertFalse(rules.should_take_profit(100.0, 99.0))


class TestRule2_PositionSize(unittest.TestCase):
    def test_position_is_exactly_10_pct(self):
        qty = rules.position_size(10_000, 100.0)
        self.assertAlmostEqual(qty * 100.0, 1_000.0, places=1)

    def test_position_never_exceeds_10_pct(self):
        for pv in [1_000, 10_000, 250_000]:
            for px in [0.5, 10, 150, 5000]:
                qty = rules.position_size(pv, px)
                self.assertLessEqual(qty * px, pv * rules.MAX_POSITION_PCT + 0.01)

    def test_zero_portfolio_returns_zero(self):
        self.assertEqual(rules.position_size(0, 100), 0.0)

    def test_invalid_price_returns_zero(self):
        self.assertEqual(rules.position_size(10_000, 0), 0.0)


class TestRule3_NoOvertrading(unittest.TestCase):
    def test_cooldown_blocks_within_24h(self):
        now = datetime(2026, 7, 1, 12, 0)
        last = now - timedelta(hours=23)
        self.assertFalse(rules.cooldown_clear(last, now))

    def test_cooldown_clears_after_24h(self):
        now = datetime(2026, 7, 1, 12, 0)
        last = now - timedelta(hours=25)
        self.assertTrue(rules.cooldown_clear(last, now))

    def test_daily_cap_blocks_third_trade(self):
        self.assertTrue(rules.daily_cap_ok(0))
        self.assertTrue(rules.daily_cap_ok(1))
        self.assertFalse(rules.daily_cap_ok(2))


class TestRule4_CircuitBreaker(unittest.TestCase):
    def test_trips_at_2_pct_daily_loss(self):
        self.assertTrue(rules.circuit_breaker_tripped(10_000, 9_800))

    def test_does_not_trip_at_1_pct(self):
        self.assertFalse(rules.circuit_breaker_tripped(10_000, 9_900))

    def test_does_not_trip_on_gain(self):
        self.assertFalse(rules.circuit_breaker_tripped(10_000, 10_500))


class TestStopLoss(unittest.TestCase):
    def test_sl_triggers_at_0_5_pct(self):
        self.assertTrue(rules.should_stop_loss(100.0, 99.5))

    def test_sl_does_not_trigger_at_0_4_pct(self):
        self.assertFalse(rules.should_stop_loss(100.0, 99.61))


class TestSolEntry(unittest.TestCase):
    GOOD = dict(ema9=103, ema21=102, ema50=100, rsi=55,
                macd=1.2, macd_sig=0.8, vol_ratio=1.8, close=104, bb_mid=101)

    def test_all_conditions_pass(self):
        self.assertTrue(rules.sol_entry_ok(**self.GOOD))

    def test_blocked_if_rsi_overbought(self):
        bad = {**self.GOOD, "rsi": 70}
        self.assertFalse(rules.sol_entry_ok(**bad))

    def test_blocked_if_volume_weak(self):
        bad = {**self.GOOD, "vol_ratio": 1.2}
        self.assertFalse(rules.sol_entry_ok(**bad))

    def test_blocked_if_trend_broken(self):
        bad = {**self.GOOD, "ema9": 99}
        self.assertFalse(rules.sol_entry_ok(**bad))


class TestEtfEntryAndVix(unittest.TestCase):
    GOOD = dict(ema21=102, ema50=100, rsi=50, vix=16,
                rel_strength_vs_spy=0.004, days_since_last=3, open_positions=1)

    def test_all_conditions_pass(self):
        self.assertTrue(rules.etf_entry_ok(**self.GOOD))

    def test_vix_25_blocks_entry(self):
        bad = {**self.GOOD, "vix": 25}
        self.assertFalse(rules.etf_entry_ok(**bad))

    def test_max_positions_blocks_entry(self):
        bad = {**self.GOOD, "open_positions": 4}
        self.assertFalse(rules.etf_entry_ok(**bad))

    def test_cooldown_blocks_entry(self):
        bad = {**self.GOOD, "days_since_last": 1}
        self.assertFalse(rules.etf_entry_ok(**bad))

    def test_vix_regimes(self):
        self.assertEqual(rules.vix_action(15), "OK")
        self.assertEqual(rules.vix_action(27), "NO_ENTRY")
        self.assertEqual(rules.vix_action(33), "REDUCE")
        self.assertEqual(rules.vix_action(45), "EXIT_ALL")




# ── Scanner tests (added with scanner.py) ───────────────────
import pandas as pd
import numpy as np
from scanner import score_candidate, rank_candidates, Candidate


def _make_df(trend_up=True, rsi_zone=True, vol_high=True, n=80):
    """Synthetic candles engineered to pass/fail specific conditions."""
    base = np.linspace(100, 130, n) if trend_up else np.linspace(130, 100, n)
    # Zigzag noise ensures both up AND down moves exist → RSI is computable
    rng = np.random.default_rng(7)
    noise = np.cumsum(rng.normal(0, 0.8 if rsi_zone else 5.0, n))
    noise -= np.linspace(0, noise[-1], n)  # detrend noise so 'base' sets the trend
    close = base + noise
    vol = np.full(n, 1000.0)
    if vol_high:
        vol[-1] = 2500.0
    df = pd.DataFrame({"close": close, "volume": vol})
    from scanner import _indicators
    return _indicators(df)


class TestScanner(unittest.TestCase):
    def test_uptrend_scores_high(self):
        score, ready, cond = score_candidate(_make_df())
        self.assertGreaterEqual(score, 3)
        self.assertTrue(cond["trend"])

    def test_downtrend_not_ready(self):
        score, ready, cond = score_candidate(_make_df(trend_up=False))
        self.assertFalse(ready)
        self.assertFalse(cond["trend"])

    def test_low_volume_fails_volume_condition(self):
        score, ready, cond = score_candidate(_make_df(vol_high=False))
        self.assertFalse(cond["volume"])
        self.assertFalse(ready)

    def test_insufficient_data_scores_zero(self):
        df = _make_df(n=20)
        score, ready, cond = score_candidate(df.head(20))
        self.assertEqual(score, 0)
        self.assertFalse(ready)

    def test_rank_filters_below_min_score(self):
        cands = [Candidate("A", 1, 2, False), Candidate("B", 1, 4, False),
                 Candidate("C", 1, 5, True)]
        ranked = rank_candidates(cands, top_n=5, min_score=3)
        self.assertEqual([c.symbol for c in ranked], ["C", "B"])

    def test_rank_puts_ready_first_and_caps_top_n(self):
        cands = [Candidate(f"S{i}", 1, 4, False) for i in range(6)]
        cands.append(Candidate("READY", 1, 5, True))
        ranked = rank_candidates(cands, top_n=3, min_score=3)
        self.assertEqual(ranked[0].symbol, "READY")
        self.assertEqual(len(ranked), 3)




class TestLiquidityFilter(unittest.TestCase):
    def test_good_liquidity_passes(self):
        self.assertTrue(rules.liquidity_ok(10_000_000, 100.00, 100.10))

    def test_low_volume_fails(self):
        self.assertFalse(rules.liquidity_ok(1_000_000, 100.00, 100.10))

    def test_wide_spread_fails(self):
        # 0.5% spread > 0.2% max
        self.assertFalse(rules.liquidity_ok(10_000_000, 100.00, 100.50))

    def test_spread_at_exactly_limit_passes(self):
        bid, ask = 100.00, 100.20  # ~0.1998% of mid
        self.assertTrue(rules.liquidity_ok(10_000_000, bid, ask))

    def test_invalid_quotes_fail(self):
        self.assertFalse(rules.liquidity_ok(10_000_000, 0, 100))
        self.assertFalse(rules.liquidity_ok(10_000_000, 100.5, 100.0))  # crossed


class TestGlobalCryptoCap(unittest.TestCase):
    def test_slots_available_below_cap(self):
        self.assertTrue(rules.crypto_slots_available(0))
        self.assertTrue(rules.crypto_slots_available(2))

    def test_no_slot_at_cap(self):
        self.assertFalse(rules.crypto_slots_available(3))
        self.assertFalse(rules.crypto_slots_available(5))



# ── Configurable take profit / stop (added for per-bot .env settings) ──
class TestConfigurablePercents(unittest.TestCase):
    def test_custom_take_profit(self):
        self.assertFalse(rules.should_take_profit(100.0, 101.5, tp=0.02))
        self.assertTrue(rules.should_take_profit(100.0, 102.0, tp=0.02))

    def test_custom_stop(self):
        self.assertFalse(rules.should_stop_loss(100.0, 99.5, sl=0.01))
        self.assertTrue(rules.should_stop_loss(100.0, 99.0, sl=0.01))

    def test_parse_pct_valid(self):
        self.assertAlmostEqual(rules.parse_pct("2", 0.01), 0.02)
        self.assertAlmostEqual(rules.parse_pct("1.5%", 0.01), 0.015)

    def test_parse_pct_falls_back(self):
        for bad in (None, "", "abc", "0", "50", "-1"):
            self.assertEqual(rules.parse_pct(bad, 0.01), 0.01)

    def test_round_down(self):
        self.assertEqual(rules.round_down(0.123456, 4), 0.1234)
        self.assertEqual(rules.round_down(98765.4321, 1), 98765.4)


# ── ETF bot helpers (Interactive Brokers / Xetra) ──────────
import json
import os
import sys
import tempfile
import types
from datetime import timezone
import etf_logic as L


class TestXetraHours(unittest.TestCase):
    def test_open_midday_weekday(self):
        # Mon 5 Jan 2026, 11:00 UTC = 12:00 Berlin
        self.assertTrue(L.is_xetra_open(datetime(2026, 1, 5, 11, 0, tzinfo=timezone.utc)))

    def test_closed_before_9_berlin(self):
        self.assertFalse(L.is_xetra_open(datetime(2026, 1, 5, 7, 30, tzinfo=timezone.utc)))

    def test_closes_at_1730_berlin_in_summer(self):
        # Summer time: Berlin = UTC+2, so 15:29 UTC open, 15:30 UTC closed
        self.assertTrue(L.is_xetra_open(datetime(2026, 7, 6, 15, 29, tzinfo=timezone.utc)))
        self.assertFalse(L.is_xetra_open(datetime(2026, 7, 6, 15, 30, tzinfo=timezone.utc)))

    def test_closed_weekend(self):
        self.assertFalse(L.is_xetra_open(datetime(2026, 1, 10, 11, 0, tzinfo=timezone.utc)))


class TestPriceRounding(unittest.TestCase):
    def test_round_modes(self):
        self.assertAlmostEqual(L.round_price(10.0037, 0.005, "down"), 10.0)
        self.assertAlmostEqual(L.round_price(10.0037, 0.005, "up"), 10.005)
        self.assertAlmostEqual(L.round_price(10.0037, 0.005, "nearest"), 10.005)

    def test_no_float_artifacts(self):
        p = L.round_price(0.1 + 0.2, 0.01, "nearest")
        self.assertEqual(f"{p:.10f}", "0.3000000000")

    def test_tick_from_market_rule(self):
        rule = [(0.0, 0.001), (10.0, 0.002), (100.0, 0.01)]
        self.assertEqual(L.tick_for_price(5.0, rule), 0.001)
        self.assertEqual(L.tick_for_price(55.0, rule), 0.002)
        self.assertEqual(L.tick_for_price(650.0, rule), 0.01)

    def test_bracket_never_weaker_than_rules(self):
        for entry in (7.123, 30.71, 612.34, 1103.9):
            for tick in (0.001, 0.005, 0.02):
                e, tp, sl = L.bracket_prices(entry, 0.01, 0.005, tick)
                self.assertLessEqual(e, entry)
                self.assertGreaterEqual(tp, e * 1.01 - 1e-9)
                self.assertLessEqual(sl, e * 0.995 + 1e-9)


class TestAccountSafety(unittest.TestCase):
    def test_paper_needs_paper_account(self):
        self.assertTrue(L.account_mode_ok(True, "DU1234567")[0])
        self.assertFalse(L.account_mode_ok(True, "U1234567")[0])

    def test_live_refuses_paper_account(self):
        self.assertTrue(L.account_mode_ok(False, "U1234567")[0])
        self.assertFalse(L.account_mode_ok(False, "DU1234567")[0])


class TestFearGaugeFallback(unittest.TestCase):
    def test_not_enough_data(self):
        self.assertIsNone(L.realized_vol_proxy([100.0] * 10))

    def test_calm_vs_wild(self):
        calm = [100 * (1.001 if i % 2 else 0.999) ** 1 for i in range(30)]
        wild = [100 * (1.04 if i % 2 else 0.96) for i in range(30)]
        self.assertLess(L.realized_vol_proxy(calm), L.realized_vol_proxy(wild))
        self.assertNotEqual(rules.vix_action(L.realized_vol_proxy(wild)), "OK")


class TestFillReasonsAndState(unittest.TestCase):
    def test_fill_reasons(self):
        self.assertEqual(L.fill_reason("BOT", "LMT"), "ENTRY")
        self.assertEqual(L.fill_reason("SLD", "LMT"), "TP")
        self.assertEqual(L.fill_reason("SLD", "STP"), "SL")
        self.assertTrue(L.fill_reason("SLD", "MKT").startswith("EXIT"))

    def test_state_roundtrip_and_corrupt_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.json")
            st = L.load_state(path)
            st["managed"].append("SXR8")
            st["journaled_execs"] = [str(i) for i in range(L.MAX_EXEC_IDS + 50)]
            L.save_state(path, st)
            back = L.load_state(path)
            self.assertEqual(back["managed"], ["SXR8"])
            self.assertEqual(len(back["journaled_execs"]), L.MAX_EXEC_IDS)
            with open(path, "w") as f:
                f.write("{not json")
            self.assertEqual(L.load_state(path)["managed"], [])

    def test_days_since(self):
        now = datetime(2026, 3, 5, 12, tzinfo=timezone.utc)
        self.assertEqual(L.days_since(None, now), 9999)
        self.assertEqual(L.days_since("2026-03-03T12:00:00+00:00", now), 2)

    def test_split_positions_leaves_yours_alone(self):
        mine, foreign = L.split_positions({"SXR8": (3, 600.0), "QDVE": (10, 30.0)}, ["QDVE"])
        self.assertEqual(set(mine), {"QDVE"})
        self.assertEqual(set(foreign), {"SXR8"})


# ── ETF bot against a fake IB Gateway ───────────────────────
from collections import namedtuple
from decimal import Decimal
from types import SimpleNamespace as NS


def _install_stubs():
    """Stand-ins for ib_async / yfinance / dotenv so the bot logic can be
    tested without IB Gateway or internet."""
    if "dotenv" not in sys.modules:
        try:
            import dotenv  # noqa: F401
        except ImportError:
            m = types.ModuleType("dotenv"); m.load_dotenv = lambda *a, **k: None
            sys.modules["dotenv"] = m
    ib = types.ModuleType("ib_async")
    def _order(kind):
        def make(action, qty, price=None):
            return NS(action=action, totalQuantity=qty, orderType=kind, lmtPrice=price,
                      auxPrice=price, tif="DAY", ocaGroup="", orderId=0, parentId=0)
        return make
    ib.LimitOrder, ib.StopOrder = _order("LMT"), _order("STP")
    ib.MarketOrder = lambda action, qty: _order("MKT")(action, qty)
    ib.Stock = lambda sym, exch, cur, **kw: NS(symbol=sym, exchange=exch, currency=cur, conId=0, **kw)
    ib.IB = object
    sys.modules["ib_async"] = ib
    return ib


Bracket = namedtuple("Bracket", "parent takeProfit stopLoss")


class OnePass:
    """A Stopper stand-in: lets a bot's loop run exactly one pass, then stops it
    at its first wait — the same path a real `docker stop` takes."""
    def __init__(self):
        import ops
        self._s = ops.Stopper()
        self.waits = []
    @property
    def stopping(self):
        return self._s.stopping
    @property
    def reason(self):
        return self._s.reason
    def stop(self, reason="test"):
        self._s.stop(reason)
    def wait(self, seconds, sleeper=None, beat=None):
        self.waits.append(seconds)
        self._s.stop("one pass done")
        return True


class FakeIB:
    def __init__(self):
        self.placed, self.cancelled, self._fills, self._positions = [], [], [], []
        self.next_id = 1
        ib = sys.modules["ib_async"]
        self._ib = ib

    def bracketOrder(self, action, qty, lmt, tp, sl):
        return Bracket(self._ib.LimitOrder(action, qty, lmt),
                       self._ib.LimitOrder("SELL", qty, tp), self._ib.StopOrder("SELL", qty, sl))

    def placeOrder(self, contract, order):
        order.orderId = self.next_id; self.next_id += 1
        self.placed.append(NS(contract=contract, order=order))

    def openTrades(self):
        return [t for t in self.placed if t.order not in self.cancelled]

    def trades(self):
        return self.placed

    def cancelOrder(self, order):
        self.cancelled.append(order)

    @staticmethod
    def oneCancelsAll(orders, group, kind):
        for o in orders:
            o.ocaGroup = group

    def fills(self):
        return self._fills

    def positions(self):
        return self._positions

    def sleep(self, *_):
        pass

    def reqContractDetails(self, c):
        return [NS(validExchanges="SMART,IBIS2,GETTEX", marketRuleIds="1,2,3", minTick=Decimal("0.001"))]

    def reqMarketRule(self, rid):
        return {2: [NS(lowEdge=Decimal("0"), increment=Decimal("0.002")),
                    NS(lowEdge=Decimal("100"), increment=Decimal("0.05"))]}.get(rid, [])


class TestEtfBotWithFakeGateway(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.old_cwd = os.getcwd()
        cls.tmp = tempfile.TemporaryDirectory()
        _install_stubs()
        sys.path.insert(0, cls.old_cwd)
        os.chdir(cls.tmp.name)
        import importlib
        cls.bot = importlib.import_module("etf_bot")

    @classmethod
    def tearDownClass(cls):
        import logging
        for h in list(logging.getLogger().handlers):
            if isinstance(h, logging.FileHandler):
                h.close(); logging.getLogger().removeHandler(h)
        os.chdir(cls.old_cwd)
        cls.tmp.cleanup()

    def setUp(self):
        for f in ("trade_journal.csv", "etf_state.json"):
            if os.path.exists(f):
                os.remove(f)
        self.ib = FakeIB()
        self.state = L.load_state("etf_state.json")
        self.c = NS(symbol="QDVE")

    def test_bracket_order_is_complete_and_marks_etf_as_bots(self):
        self.bot.place_bracket(self.ib, self.c, 30, 30.711, 0.002, self.state)
        parent, tp, sl = [t.order for t in self.ib.placed]
        self.assertEqual((parent.action, tp.action, sl.action), ("BUY", "SELL", "SELL"))
        self.assertEqual((parent.tif, tp.tif, sl.tif), ("DAY", "GTC", "GTC"))
        self.assertGreaterEqual(tp.lmtPrice, parent.lmtPrice * (1 + self.bot.TAKE_PROFIT) - 1e-9)
        self.assertLessEqual(sl.auxPrice, parent.lmtPrice * (1 - self.bot.STOP_LOSS) + 1e-9)
        self.assertIn("QDVE", self.state["managed"])
        self.assertIn("QDVE", json.load(open("etf_state.json"))["managed"])

    def test_fills_journaled_once_and_only_for_bot_etfs(self):
        self.state["managed"].append("QDVE")
        self.ib.placed = [NS(contract=self.c, order=NS(orderId=7, orderType="LMT", action="BUY")),
                          NS(contract=self.c, order=NS(orderId=8, orderType="LMT", action="SELL"))]
        self.ib._fills = [
            NS(contract=self.c, execution=NS(execId="e1", side="BOT", shares=Decimal("30"), price=Decimal("30.7"), orderId=7)),
            NS(contract=self.c, execution=NS(execId="e2", side="SLD", shares=Decimal("30"), price=Decimal("31.1"), orderId=8)),
            NS(contract=NS(symbol="SXR8"), execution=NS(execId="e3", side="BOT", shares=Decimal("1"), price=Decimal("600"), orderId=0)),
        ]
        self.bot.sync_fills(self.ib, self.state)
        self.bot.sync_fills(self.ib, self.state)   # second pass must not duplicate
        rows = open("trade_journal.csv").read().strip().splitlines()
        self.assertEqual(len(rows), 3)              # header + 2 QDVE fills; your SXR8 buy ignored
        self.assertIn("ENTRY", rows[1]); self.assertIn("TP", rows[2])
        self.assertIn("QDVE", self.state["last_trade"])

    def test_forget_closed(self):
        self.state["managed"] = ["QDVE", "SXR8"]
        orders = {"SXR8": [NS(order=NS(action="BUY"))]}
        self.bot.forget_closed(self.state, {}, orders)
        self.assertEqual(self.state["managed"], ["SXR8"])   # QDVE closed; SXR8 entry still pending

    def test_tick_uses_xetra_rule(self):
        self.assertEqual(self.bot.get_tick(self.ib, self.c, 30.0), 0.002)
        self.assertEqual(self.bot.get_tick(self.ib, self.c, 600.0), 0.05)

    def test_positions_handle_decimals(self):
        self.ib._positions = [NS(contract=NS(symbol="QDVE"), position=Decimal("12"), avgCost=Decimal("30.5")),
                              NS(contract=NS(symbol="AAPL"), position=Decimal("5"), avgCost=Decimal("200"))]
        self.assertEqual(self.bot.universe_positions(self.ib), {"QDVE": (12.0, 30.5)})

    def test_protect_places_linked_exits(self):
        self.bot.protect(self.ib, self.c, 7, 30.0, 0.002, "test")
        tp, sl = [t.order for t in self.ib.placed]
        self.assertEqual(tp.ocaGroup, sl.ocaGroup)
        self.assertEqual((tp.totalQuantity, sl.totalQuantity), (7, 7))


class TestEtfBotFullLoop(unittest.TestCase):
    """Runs one complete pass of etf_bot.run() against the fake gateway."""
    setUpClass = classmethod(TestEtfBotWithFakeGateway.setUpClass.__func__)
    tearDownClass = classmethod(TestEtfBotWithFakeGateway.tearDownClass.__func__)
    setUp = TestEtfBotWithFakeGateway.setUp

    def _run_once(self, vix=15.0, positions=None, managed=None, equity=10_000.0):
        bot = self.bot
        ib = FakeIB()
        ib.isConnected = lambda: True
        ib.disconnect = lambda: None
        ib.accountSummary = lambda: [NS(tag="NetLiquidation", value=str(equity), currency="EUR")]
        ib._positions = positions or []
        ib.sleep = lambda sec=0: None
        self.stopper = OnePass()          # stop after one pass
        if managed:
            st = L.load_state("etf_state.json"); st["managed"] = list(managed)
            L.save_state("etf_state.json", st)

        n = 120   # gentle uptrend with noise → EMA21 > EMA50, RSI in the 40–60 zone
        rng = np.random.default_rng(3)
        close = 100 + np.linspace(0, 6, n) + rng.normal(0, 0.9, n)
        def fake_bars(_ib, sym, _c):
            df = pd.DataFrame({"close": close * (1.002 if sym != L.BENCHMARK else 1.0) ** np.arange(n) / 1.0,
                               "volume": np.full(n, 1000.0)})
            df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
            df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
            df["rsi"] = 50.0
            return df
        saved = (bot.connect, bot.make_contracts, bot.get_bars, bot.get_vix, L.is_xetra_open)
        bot.connect = lambda: ib
        bot.make_contracts = lambda _ib: {s: NS(symbol=s) for s in L.UNIVERSE}
        bot.get_bars, bot.get_vix = fake_bars, lambda closes: (vix, "VIX")
        L.is_xetra_open = lambda now: True
        try:
            bot.run(stopper=self.stopper)
        finally:
            bot.connect, bot.make_contracts, bot.get_bars, bot.get_vix, L.is_xetra_open = saved
        return ib, L.load_state("etf_state.json")

    def test_calm_market_respects_daily_entry_cap(self):
        ib, st = self._run_once(vix=15.0)
        buys = [t for t in ib.placed if t.order.action == "BUY"]
        self.assertEqual(len(buys), rules.MAX_TRADES_PER_DAY)    # 2 a day, even with 5 setups
        self.assertEqual(st["entries_today"], rules.MAX_TRADES_PER_DAY)
        self.assertEqual(len(ib.placed), 3 * len(buys))          # every entry has TP + SL
        for t in buys:
            self.assertLessEqual(t.order.totalQuantity * t.order.lmtPrice, 10_000 * 0.10 + 1e-6)
        self.assertEqual(set(st["managed"]), {t.contract.symbol for t in buys})

    def test_max_four_open_positions(self):
        held = [NS(contract=NS(symbol=s), position=Decimal("3"), avgCost=Decimal("100"))
                for s in ("SXRV", "ZPRR", "QDVE", "QDVG")]
        ib, _ = self._run_once(vix=15.0, positions=held, managed=["SXRV", "ZPRR", "QDVE", "QDVG"])
        self.assertEqual([t for t in ib.placed if t.order.action == "BUY"], [])

    def test_fear_blocks_entries(self):
        ib, _ = self._run_once(vix=27.0)
        self.assertEqual(ib.placed, [])

    def test_your_own_holding_is_untouched(self):
        mine = [NS(contract=NS(symbol="SXR8"), position=Decimal("5"), avgCost=Decimal("600"))]
        ib, st = self._run_once(vix=45.0, positions=mine)   # even at VIX 45, it isn't sold
        self.assertEqual(ib.placed, [])
        self.assertNotIn("SXR8", st["managed"])

    def test_unprotected_bot_position_gets_exits(self):
        pos = [NS(contract=NS(symbol="QDVE"), position=Decimal("20"), avgCost=Decimal("30"))]
        ib, _ = self._run_once(vix=27.0, positions=pos, managed=["QDVE"])
        kinds = sorted(t.order.orderType for t in ib.placed if t.contract.symbol == "QDVE")
        self.assertEqual(kinds, ["LMT", "STP"])

    def test_high_fear_halves_once(self):
        pos = [NS(contract=NS(symbol="QDVE"), position=Decimal("20"), avgCost=Decimal("30"))]
        ib, st = self._run_once(vix=33.0, positions=pos, managed=["QDVE"])
        mkt = [t.order for t in ib.placed if t.order.orderType == "MKT"]
        self.assertEqual([o.totalQuantity for o in mkt], [10])
        self.assertIn("QDVE", st["reduced_on"])
        # Never more shares for sale than held: the 10 sold at market + one set of
        # linked exits (10 each, one cancels the other) for the 10 that remain.
        live = [t.order for t in ib.openTrades() if t.order.action == "SELL"]
        exits = [o for o in live if o.orderType in ("LMT", "STP")]
        self.assertEqual(sorted(o.totalQuantity for o in exits), [10, 10])
        self.assertEqual(len({o.ocaGroup for o in exits}), 1)


# ── Alpaca ETF bot (for users outside the EU) ──────────────
def _install_alpaca_stubs():
    import enum
    pkg = types.ModuleType("alpaca"); trading = types.ModuleType("alpaca.trading")
    client_m = types.ModuleType("alpaca.trading.client")
    req_m = types.ModuleType("alpaca.trading.requests")
    enums_m = types.ModuleType("alpaca.trading.enums")
    class OrderSide(enum.Enum): BUY = "buy"; SELL = "sell"
    class TimeInForce(enum.Enum): DAY = "day"; GTC = "gtc"
    class OrderClass(enum.Enum): SIMPLE = "simple"; OCO = "oco"; BRACKET = "bracket"
    class QueryOrderStatus(enum.Enum): OPEN = "open"; CLOSED = "closed"
    for e in (OrderSide, TimeInForce, OrderClass, QueryOrderStatus):
        setattr(enums_m, e.__name__, e)
    def req(kind):
        class R:
            def __init__(self, **kw):
                self.__dict__.update(kw); self.kind = kind
        R.__name__ = kind
        return R
    for name in ("LimitOrderRequest", "MarketOrderRequest", "TakeProfitRequest",
                 "StopLossRequest", "GetOrdersRequest"):
        setattr(req_m, name, req(name))
    client_m.TradingClient = object
    for name, m in (("alpaca", pkg), ("alpaca.trading", trading), ("alpaca.trading.client", client_m),
                    ("alpaca.trading.requests", req_m), ("alpaca.trading.enums", enums_m)):
        sys.modules[name] = m
    return enums_m


class FakeAlpaca:
    def __init__(self, enums, positions=None, open_orders=None, closed=None, equity=10_000):
        self.E, self.submitted, self.cancelled = enums, [], []
        self._positions = positions or []
        self._open = list(open_orders or [])
        self._closed = closed or []
        self._equity = equity
        self.n = 0

    def get_account(self):
        return NS(equity=str(self._equity), daytrade_count=0, account_number="PA1")

    def get_all_positions(self):
        return self._positions

    def get_clock(self):
        return NS(is_open=True)

    def get_orders(self, req):
        if req.status == self.E.QueryOrderStatus.OPEN:
            return [o for o in self._open if o.id not in self.cancelled]
        return self._closed

    def submit_order(self, r):
        self.n += 1
        kind = {"LimitOrderRequest": "limit", "MarketOrderRequest": "market"}[r.kind]
        o = NS(id=f"o{self.n}", symbol=r.symbol, side=r.side, qty=str(r.qty), type=kind,
               order_class=getattr(r, "order_class", None), req=r)
        self.submitted.append(o); self._open.append(o)

    def cancel_order_by_id(self, oid):
        self.cancelled.append(oid)


class TestAlpacaBot(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        cls.E = _install_alpaca_stubs()
        cls.old_cwd = os.getcwd()
        cls.tmp = tempfile.TemporaryDirectory()
        os.chdir(cls.tmp.name)
        import importlib
        cls.bot = importlib.import_module("etf_bot_alpaca")

    @classmethod
    def tearDownClass(cls):
        import logging
        for h in list(logging.getLogger().handlers):
            if isinstance(h, logging.FileHandler):
                h.close(); logging.getLogger().removeHandler(h)
        os.chdir(cls.old_cwd)
        cls.tmp.cleanup()

    def setUp(self):
        for f in ("trade_journal.csv", "etf_alpaca_state.json"):
            if os.path.exists(f):
                os.remove(f)

    def _run_once(self, client, vix=15.0, managed=None):
        bot = self.bot
        if managed:
            st = L.load_state(bot.STATE_FILE); st["managed"] = list(managed); L.save_state(bot.STATE_FILE, st)
        n = 120
        rng = np.random.default_rng(3)
        close = 100 + np.linspace(0, 6, n) + rng.normal(0, 0.9, n)
        def fake_bars(sym):
            df = pd.DataFrame({"close": close * (1.002 if sym != bot.BENCHMARK else 1.0) ** np.arange(n),
                               "volume": np.full(n, 1000.0)})
            df["ema21"] = df["close"].ewm(span=21, adjust=False).mean()
            df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
            df["rsi"] = 50.0
            return df
        fake_sleep = lambda sec=0: None   # noqa: E731
        saved = (bot.connect, bot.get_bars, bot.get_vix, bot.time)
        bot.connect, bot.get_bars = (lambda: client), fake_bars
        bot.get_vix = lambda closes: (vix, "VIX")
        bot.time = NS(sleep=fake_sleep, time=time.time)
        try:
            bot.run(stopper=OnePass())
        finally:
            bot.connect, bot.get_bars, bot.get_vix, bot.time = saved
        return L.load_state(bot.STATE_FILE)

    def test_key_mode_check(self):
        self.assertTrue(self.bot.key_mode_ok(True, "PKABC")[0])
        self.assertFalse(self.bot.key_mode_ok(True, "AKABC")[0])
        self.assertFalse(self.bot.key_mode_ok(False, "PKABC")[0])
        self.assertFalse(self.bot.key_mode_ok(True, "")[0])

    def test_calm_market_two_day_limit_buys(self):
        c = FakeAlpaca(self.E)
        st = self._run_once(c)
        buys = [o for o in c.submitted if o.side == self.E.OrderSide.BUY]
        self.assertEqual(len(buys), rules.MAX_TRADES_PER_DAY)
        for o in buys:
            self.assertEqual(o.req.time_in_force, self.E.TimeInForce.DAY)
            self.assertLessEqual(float(o.qty) * o.req.limit_price, 10_000 * 0.10 + 1e-6)
        self.assertEqual(set(st["managed"]), {o.symbol for o in buys})

    def test_filled_entry_gets_oco_exits(self):
        c = FakeAlpaca(self.E, positions=[NS(symbol="QQQ", qty="3", avg_entry_price="500")])
        self._run_once(c, vix=27.0, managed=["QQQ"])
        oco = [o for o in c.submitted if o.order_class == self.E.OrderClass.OCO]
        self.assertEqual(len(oco), 1)
        r = oco[0].req
        self.assertEqual((r.qty, r.time_in_force), (3, self.E.TimeInForce.GTC))
        self.assertGreaterEqual(r.take_profit.limit_price, 500 * 1.01 - 1e-9)
        self.assertLessEqual(r.stop_loss.stop_price, 500 * 0.995 + 1e-9)

    def test_partial_fill_only_uncovered_shares_protected(self):
        existing = NS(id="x1", symbol="QQQ", side=self.E.OrderSide.SELL, qty="12", type="limit", order_class=None)
        c = FakeAlpaca(self.E, positions=[NS(symbol="QQQ", qty="20", avg_entry_price="500")], open_orders=[existing])
        self._run_once(c, vix=27.0, managed=["QQQ"])
        oco = [o for o in c.submitted if o.order_class == self.E.OrderClass.OCO]
        self.assertEqual([o.req.qty for o in oco], [8])

    def test_your_own_holding_untouched(self):
        c = FakeAlpaca(self.E, positions=[NS(symbol="SPY", qty="10", avg_entry_price="600")])
        st = self._run_once(c, vix=45.0)
        self.assertEqual(c.submitted, [])
        self.assertNotIn("SPY", st["managed"])

    def test_journal_includes_filled_stop_leg_once(self):
        leg = NS(id="leg1", symbol="QQQ", side=self.E.OrderSide.SELL, type="stop", filled_qty="3", filled_avg_price="497.5")
        parent = NS(id="p1", symbol="QQQ", side=self.E.OrderSide.SELL, type="limit", filled_qty="0",
                    filled_avg_price=None, legs=[leg])
        c = FakeAlpaca(self.E, closed=[parent])
        st = L.load_state(self.bot.STATE_FILE); st["managed"] = ["QQQ"]
        self.bot.sync_fills(c, st); self.bot.sync_fills(c, st)
        rows = open("trade_journal.csv").read().strip().splitlines()
        self.assertEqual(len(rows), 2)
        self.assertIn("SL", rows[1])


# ── Crypto bot: EUR pairs and paper accounting ─────────────
from scanner import is_quote_pair, quote_currency


class TestCryptoQuoteCurrency(unittest.TestCase):
    def test_eur_pairs(self):
        self.assertTrue(is_quote_pair({"quote": "ZEUR", "altname": "XBTEUR"}, "EUR"))
        self.assertTrue(is_quote_pair({"quote": "EUR", "altname": "SOLEUR"}, "EUR"))
        self.assertFalse(is_quote_pair({"quote": "ZUSD", "altname": "XBTUSD"}, "EUR"))
        self.assertFalse(is_quote_pair({"quote": "ZEUR", "altname": "XBTEUR.d"}, "EUR"))

    def test_quote_currency_default_and_fallback(self):
        old = os.environ.pop("QUOTE_CURRENCY", None)
        try:
            self.assertEqual(quote_currency(), "EUR")
            os.environ["QUOTE_CURRENCY"] = "usd"
            self.assertEqual(quote_currency(), "USD")
            os.environ["QUOTE_CURRENCY"] = "GBP"
            self.assertEqual(quote_currency(), "EUR")
        finally:
            os.environ.pop("QUOTE_CURRENCY", None)
            if old is not None:
                os.environ["QUOTE_CURRENCY"] = old


class TestCryptoPaperOrders(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        if "krakenex" not in sys.modules:
            try:
                import krakenex  # noqa: F401
            except ImportError:
                k = types.ModuleType("krakenex")
                class API:
                    def query_private(self, *a, **k):
                        raise AssertionError("paper mode must not call Kraken's private API")
                k.API = API
                sys.modules["krakenex"] = k
        os.environ["PAPER"] = "true"
        cls.old_cwd = os.getcwd()
        cls.tmp = tempfile.TemporaryDirectory()
        os.chdir(cls.tmp.name)
        import importlib
        cls.cb = importlib.import_module("crypto_bot")

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls.old_cwd)
        cls.tmp.cleanup()

    def test_paper_round_trip_includes_fees(self):
        cb = self.cb
        cb.paper_cash = 10_000.0
        cb.PAIR_INFO["XXBTZEUR"] = {"price_dec": 1, "lot_dec": 8, "ordermin": 0.00005}
        q, p = cb.place_order("XXBTZEUR", "buy", 0.01, 100000.04)
        self.assertEqual(p, 100000.0)               # price rounded to the pair's decimals
        cb.place_order("XXBTZEUR", "sell", q, 101000.0)
        # +1% move minus 0.80% fees each way (Kraken tier 1 taker): a "win" that loses money
        self.assertAlmostEqual(cb.paper_cash - 10_000, 10 - 8 - 8.08, places=1)

    def test_below_minimum_is_skipped(self):
        cb = self.cb
        cb.PAIR_INFO["XXBTZEUR"] = {"price_dec": 1, "lot_dec": 8, "ordermin": 0.00005}
        self.assertEqual(cb.place_order("XXBTZEUR", "buy", 0.00001, 100000.0), (0.0, 0.0))



# ── Runtime: safe shutdown, heartbeat, state, broker check ──
class TestFeesVsTarget(unittest.TestCase):
    def test_kraken_tier1_taker_makes_1pct_target_a_loser(self):
        self.assertIsNone(rules.breakeven_win_rate(0.01, 0.005, 0.008))
        self.assertIn("every 'winning' trade loses money", rules.fee_warning(0.01, 0.005, 0.008))

    def test_breakeven_matches_readme_table(self):
        self.assertAlmostEqual(rules.breakeven_win_rate(0.01, 0.005, 0.004), 0.8667, places=3)
        self.assertAlmostEqual(rules.breakeven_win_rate(0.02, 0.005, 0.004), 0.52, places=3)
        self.assertAlmostEqual(rules.breakeven_win_rate(0.02, 0.005, 0.008), 0.84, places=3)

    def test_no_warning_when_costs_are_small(self):
        self.assertIsNone(rules.fee_warning(0.01, 0.005, 0.0005))


class TestOps(unittest.TestCase):
    def setUp(self):
        import ops
        self.ops = ops
        self.old_cwd = os.getcwd()
        self.tmp = tempfile.TemporaryDirectory()
        os.chdir(self.tmp.name)

    def tearDown(self):
        os.chdir(self.old_cwd)
        self.tmp.cleanup()

    def test_heartbeat_and_healthcheck(self):
        import healthcheck
        self.assertIsNone(self.ops.heartbeat_age("crypto"))
        self.assertEqual(healthcheck.main(["crypto"]), 1)            # no heartbeat yet
        self.ops.beat("crypto", now=time.time() - 30)
        self.assertAlmostEqual(self.ops.heartbeat_age("crypto"), 30, delta=2)
        self.assertEqual(healthcheck.main(["crypto", "--max-age", "60"]), 0)
        self.assertEqual(healthcheck.main(["crypto", "--max-age", "10"]), 1)

    def test_stopper_wakes_early_and_beats(self):
        st = self.ops.Stopper()
        calls = []
        def sleeper(sec):
            calls.append(sec)
            if len(calls) == 3:
                st.stop("test")
        t0 = time.monotonic()
        self.assertTrue(st.wait(600, sleeper=sleeper, beat=lambda: calls.append("beat")))
        self.assertLess(time.monotonic() - t0, 2)
        self.assertEqual(calls[:2], [1.0, "beat"])            # beats after the first second
        self.assertTrue(all(c == "beat" or c <= 1.0 for c in calls))

    def test_stopper_signal_sets_flag(self):
        import signal
        st = self.ops.Stopper()
        st._handle(signal.SIGTERM, None)
        self.assertTrue(st.stopping)
        self.assertEqual(st.reason, "SIGTERM")

    def test_watchdog_exits_when_frozen(self):
        exits = []
        self.ops.beat("frozen", now=time.time() - 100)
        t = self.ops.start_watchdog("frozen", max_age=50, exit_fn=exits.append, check_every=0.01)
        t.join(2)
        self.assertEqual(exits, [3])
        self.assertIsNone(self.ops.start_watchdog("x", 0))   # 0 = off

    def test_json_roundtrip_and_corrupt_file(self):
        self.ops.save_json("s.json", {"a": 1, "junk": 2})
        self.assertEqual(self.ops.load_json("s.json", {"a": 0, "b": []}), {"a": 1, "b": []})
        with open("s.json", "w") as f:
            f.write("{half")
        self.assertEqual(self.ops.load_json("s.json", {"a": 0}), {"a": 0})

    def test_notify_is_optional_and_never_raises(self):
        self.assertFalse(self.ops.notify("x", url=""))
        sent = []
        class Resp:
            def __enter__(self): return self
            def __exit__(self, *a): return False
        def opener(req, timeout):
            sent.append(req.data)
            return Resp()
        self.assertTrue(self.ops.notify("hello", url="https://ntfy.sh/t", opener=opener))
        self.assertEqual(sent, [b"hello"])
        def broken(req, timeout):
            raise OSError("offline")
        self.assertFalse(self.ops.notify("hello", url="https://ntfy.sh/t", opener=broken))


class TestCryptoRestart(unittest.TestCase):
    """The crypto bot must pick up its positions after a restart and stop safely."""
    setUpClass = classmethod(TestCryptoPaperOrders.setUpClass.__func__)
    tearDownClass = classmethod(TestCryptoPaperOrders.tearDownClass.__func__)

    def setUp(self):
        for f in ("crypto_state.json", "trade_journal.csv", "heartbeat_crypto"):
            if os.path.exists(f):
                os.remove(f)

    def _run_once(self, price, scan=None, stopper=None):
        cb = self.cb
        saved = (cb.get_price, cb.load_pair_info, cb.top_pairs_with_liquidity, cb.time)
        cb.get_price = lambda pair: price
        cb.load_pair_info = lambda: cb.PAIR_INFO.setdefault(
            "XXBTZEUR", {"price_dec": 1, "lot_dec": 8, "ordermin": 0.00005, "base": "XXBT"}) and []
        cb.top_pairs_with_liquidity = scan or (lambda: [])
        cb.time = NS(sleep=lambda s: None, time=time.time)
        try:
            cb.run(stopper=stopper or OnePass())
        finally:
            cb.get_price, cb.load_pair_info, cb.top_pairs_with_liquidity, cb.time = saved
        import ops
        return ops.load_json(cb.STATE_FILE, cb.DEFAULT_STATE)

    def test_restored_position_is_still_managed(self):
        import ops
        ops.save_json("crypto_state.json", {
            "positions": {"XXBTZEUR": {"qty": 0.01, "entry": 100000.0, "base": "XXBT"}},
            "paper_cash": 9000.0, "day": None, "trades_today": 0, "last_trade": {}})
        st = self._run_once(price=101500.0)                 # +1.5%: take profit
        self.assertEqual(st["positions"], {})
        self.assertGreater(st["paper_cash"], 9000.0)        # paper cash survived the restart
        with open("trade_journal.csv") as f:
            self.assertIn("TP +1%", f.read())
        self.assertIsNotNone(ops.heartbeat_age("crypto"))

    def test_untouched_position_and_counters_are_saved(self):
        import ops
        ops.save_json("crypto_state.json", {
            "positions": {"XXBTZEUR": {"qty": 0.01, "entry": 100000.0, "base": "XXBT"}},
            "trades_today": 2, "day": utcnow_iso_date(), "paper_cash": 9000.0})
        st = self._run_once(price=100100.0)                 # +0.1%: hold
        self.assertIn("XXBTZEUR", st["positions"])
        self.assertEqual(st["trades_today"], 2)             # the daily cap survives a restart

    def test_no_new_entry_once_stopping(self):
        called = []
        st0 = OnePass(); st0.stop("SIGTERM")
        self._run_once(price=100.0, scan=lambda: called.append(1) or [], stopper=st0)
        self.assertEqual(called, [])                        # loop never starts a scan


def utcnow_iso_date():
    from datetime import datetime as _dt, timezone as _tz
    return _dt.now(_tz.utc).date().isoformat()


class TestReconcile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        import importlib
        cls.R = importlib.import_module("reconcile")

    def test_kraken_asset_names(self):
        R = self.R
        self.assertEqual(R.asset_balance({"XXBT": "0.5", "XBT.F": "0.1"}, "XXBT"), 0.6)
        self.assertEqual(R.asset_balance({"SOL": "3"}, "SOL"), 3.0)
        self.assertIsNone(R.asset_balance({"SOL": "3"}, "XETH"))

    def test_crypto_phantom_position_is_an_error(self):
        f = self.R.check_crypto({"XXBTZEUR": {"qty": 0.01, "base": "XXBT"}}, {"XXBT": "0.004"})
        self.assertEqual([x["level"] for x in f], ["ERROR"])

    def test_crypto_match_and_extra_coins(self):
        R = self.R
        self.assertEqual(R.check_crypto({"XXBTZEUR": {"qty": 0.01, "base": "XXBT"}},
                                        {"XXBT": "0.00999"})[0]["level"], "OK")   # within 0.5%
        self.assertEqual(R.check_crypto({"XXBTZEUR": {"qty": 0.01, "base": "XXBT"}},
                                        {"XXBT": "0.5"})[0]["level"], "INFO")      # the rest is yours
        self.assertEqual(R.check_crypto({"SOLEUR": {"qty": 1, "base": "SOL"}}, {})[0]["level"], "ERROR")

    def test_ibkr_protected_position_is_ok(self):
        f = self.R.check_ibkr(["QDVE"], {"QDVE": 20},
                              {"QDVE": [("SELL", "LMT", 20), ("SELL", "STP", 20)]})
        self.assertEqual([x["level"] for x in f], ["OK"])

    def test_ibkr_missing_stop_and_oversold(self):
        R = self.R
        levels = [x["level"] for x in R.check_ibkr(["QDVE"], {"QDVE": 20}, {"QDVE": [("SELL", "LMT", 20)]})]
        self.assertEqual(levels, ["ERROR"])                              # no stop
        levels = [x["level"] for x in R.check_ibkr(
            ["QDVE"], {"QDVE": 10}, {"QDVE": [("SELL", "LMT", 20), ("SELL", "STP", 20)]})]
        self.assertEqual(levels, ["ERROR"])                              # would go short

    def test_ibkr_orphan_sell_and_your_own_holding(self):
        R = self.R
        f = R.check_ibkr(["ZPRR"], {"SXR8": 5}, {"ZPRR": [("SELL", "STP", 3)]})
        by = {x["symbol"]: x["level"] for x in f}
        self.assertEqual(by, {"ZPRR": "ERROR", "SXR8": "INFO"})

    def test_report_and_next_run(self):
        from datetime import datetime as _dt, timezone as _tz
        R = self.R
        txt = R.format_report([R.finding("OK", "etf", "-", "fine"),
                               R.finding("ERROR", "crypto", "X", "bad")], _dt(2026, 12, 27, tzinfo=_tz.utc))
        self.assertIn("1 problem(s)", txt)
        self.assertLess(txt.index("bad"), txt.index("fine"))             # problems first
        now = _dt(2026, 12, 27, 22, 0, tzinfo=_tz.utc)
        self.assertEqual(R.next_run(now, "21:00"), _dt(2026, 12, 28, 21, 0, tzinfo=_tz.utc))
        self.assertEqual(R.next_run(now, "nonsense").hour, 21)

    def test_paper_crypto_needs_no_keys(self):
        old = os.getcwd(); tmp = tempfile.TemporaryDirectory(); os.chdir(tmp.name)
        try:
            os.environ["PAPER"] = "true"
            f = self.R.run_crypto_check()
            self.assertEqual(f[0]["level"], "INFO")
        finally:
            os.chdir(old); tmp.cleanup()



# ── Bitvavo: the low-fee exchange option ────────────────────
class FakeBitvavo:
    """Stands in for api.bitvavo.com. Records every request; fills orders as told."""
    def __init__(self, fill="full"):
        self.fill = fill                  # full | partial | none
        self.calls = []                   # (method, path_with_query, headers, body)
        self.orders = {}
        self.n = 0
        self.balances = [{"symbol": "EUR", "available": "40.00", "inOrder": "10.00"},
                         {"symbol": "BTC", "available": "0.001", "inOrder": "0"}]

    def __call__(self, method, url, headers, body):
        import urllib.parse as up
        u = up.urlparse(url)
        q = dict(up.parse_qsl(u.query))
        path = u.path.replace("/v2", "", 1)
        self.calls.append((method, u.path + (("?" + u.query) if u.query else ""), headers, body))
        if path == "/markets":
            return 200, [
                {"market": "BTC-EUR", "status": "trading", "base": "BTC", "quote": "EUR",
                 "tickSize": "1", "quantityDecimals": 8, "minOrderInBaseAsset": "0.00001",
                 "minOrderInQuoteAsset": "5", "orderTypes": ["market", "limit"]},
                {"market": "ETH-EUR", "status": "trading", "base": "ETH", "quote": "EUR",
                 "tickSize": "0.01", "quantityDecimals": 4, "minOrderInBaseAsset": "0.001",
                 "minOrderInQuoteAsset": "5", "orderTypes": ["market", "limit"]},
                {"market": "BTC-USDC", "status": "trading", "base": "BTC", "quote": "USDC", "tickSize": "1"},
                {"market": "OLD-EUR", "status": "halted", "base": "OLD", "quote": "EUR", "tickSize": "0.1"}]
        if path == "/ticker/24h":
            return 200, [
                {"market": "BTC-EUR", "last": "80000", "bid": "79990", "ask": "80010", "volumeQuote": "90000000"},
                {"market": "ETH-EUR", "last": "3000", "bid": None, "ask": None, "volumeQuote": "0"},
                {"market": "BTC-USDC", "last": "80000", "bid": "1", "ask": "2", "volumeQuote": "1"}]
        if path == "/ticker/book":
            return 200, {"market": q["market"], "bid": "79990", "ask": "80010"}
        if path.endswith("/candles"):
            return 200, [[3000, "1", "1", "1", "103", "7"], [2000, "1", "1", "1", "102", "6"],
                         [1000, "1", "1", "1", "101", "5"]]          # newest first, as Bitvavo sends
        if path == "/balance":
            return 200, self.balances
        if path == "/order" and method == "POST":
            b = json.loads(body)
            if b.get("operatorId") is None:
                return 400, {"errorCode": 203, "error": "operatorId missing"}
            self.n += 1
            oid = f"o{self.n}"
            amount = float(b["amount"])
            price = float(b.get("price") or 80000)
            filled = {"full": amount, "partial": amount / 2, "none": 0.0}[self.fill]
            status = {"full": "filled", "partial": "partiallyFilled", "none": "new"}[self.fill]
            self.orders[oid] = {"orderId": oid, "market": b["market"], "status": status,
                                "amount": b["amount"], "filledAmount": str(filled),
                                "filledAmountQuote": str(filled * price)}
            return 200, self.orders[oid]
        if path == "/order" and method == "GET":
            if q["orderId"] not in self.orders:
                return 404, {"errorCode": 240, "error": "No order found."}
            return 200, self.orders[q["orderId"]]
        if path == "/order" and method == "DELETE":
            if "operatorId" not in q:
                return 400, {"errorCode": 203, "error": "operatorId missing"}
            o = self.orders.get(q["orderId"])
            if o is None or o["status"] not in ("new", "partiallyFilled"):
                return 404, {"errorCode": 240, "error": "No order found."}
            o["status"] = "canceled"
            return 200, {"orderId": q["orderId"]}
        if path == "/ordersOpen":
            return 200, [o for o in self.orders.values() if o["status"] in ("new", "partiallyFilled")]
        return 404, {"errorCode": 110, "error": "not found"}


class TestBitvavo(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        _install_stubs()
        import exchanges
        cls.X = exchanges

    def make(self, fill="full"):
        fake = FakeBitvavo(fill)
        ex = self.X.Bitvavo(transport=fake, key="k" * 64, secret="bitvavo", operator_id=4242,
                            clock=lambda: 1548172481.125)
        return ex, fake

    def test_signature_matches_bitvavo_docs(self):
        ex, _ = self.make()
        body = json.dumps({"market": "BTC-EUR", "side": "buy", "price": "5000", "amount": "1.23",
                           "orderType": "limit"}, separators=(",", ":"))
        self.assertEqual(ex.signature(1548172481125, "POST", "/v2/order", body),
                         "44d022723a20973a18f7ee97398b9fdd405d2d019c8d39e24b8cc0dcb39ca016")

    def test_signed_requests_carry_a_valid_signature_public_ones_none(self):
        ex, fake = self.make()
        ex.markets("EUR")
        ex.balances()
        (_, _, pub_headers, _), (m, path, h, body) = fake.calls
        self.assertNotIn("Bitvavo-Access-Key", pub_headers)
        self.assertEqual(h["Bitvavo-Access-Timestamp"], "1548172481125")
        self.assertEqual(h["Bitvavo-Access-Signature"], ex.signature(1548172481125, m, path, ""))

    def test_markets_rules_and_rounding(self):
        ex, _ = self.make()
        self.assertEqual(sorted(ex.markets("EUR")), ["BTC-EUR", "ETH-EUR"])   # no USDC, no halted
        self.assertEqual(ex.round_price("ETH-EUR", 3000.126), 3000.13)          # tick 0.01
        self.assertEqual(ex.round_price("BTC-EUR", 80000.6), 80001.0)           # tick 1
        self.assertEqual(ex.round_qty("ETH-EUR", 0.123456), 0.1234)             # 4 decimals, rounded down
        self.assertTrue(ex.too_small("BTC-EUR", 0.00005, 80000))                # €4 < €5 minimum
        self.assertFalse(ex.too_small("BTC-EUR", 0.0001, 80000))                # €8

    def test_older_markets_without_tick_size_use_significant_digits(self):
        X = self.X
        self.assertEqual(X.round_significant(80123.456, 5), 80123.0)
        self.assertEqual(X.round_significant(0.000123456, 5), 0.00012346)
        ex, _ = self.make()
        ex.info["OLD-EUR"] = {"tick": None, "sig": 5, "lot_dec": 8, "ordermin": 0, "min_quote": 5, "base": "OLD"}
        self.assertEqual(ex.round_price("OLD-EUR", 1.234567), 1.2346)

    def test_tickers_skip_markets_without_a_book(self):
        ex, _ = self.make()
        rows = ex.tickers(ex.markets("EUR"))
        self.assertEqual([r["pair"] for r in rows], ["BTC-EUR"])
        self.assertEqual(rows[0]["vol"], 90_000_000.0)

    def test_candles_come_out_oldest_first(self):
        ex, _ = self.make()
        df = ex.candles("BTC-EUR", 240)
        self.assertEqual(df["close"].tolist(), [101.0, 102.0, 103.0])
        self.assertEqual(df["volume"].tolist(), [5.0, 6.0, 7.0])

    def test_order_body_has_operator_id_and_plain_numbers(self):
        ex, fake = self.make()
        ex.limit_order("BTC-EUR", "buy", 0.00001, 80000.0)
        body = json.loads(fake.calls[-1][3])
        self.assertEqual(body["operatorId"], 4242)          # a number, as Bitvavo requires
        self.assertEqual(body["amount"], "0.00001")         # never "1e-05"
        self.assertEqual(body["price"], "80000")

    def test_balances_and_reconcile(self):
        ex, _ = self.make()
        b = ex.balances()
        self.assertEqual(b["EUR"], 50.0)                    # available + in orders
        self.assertEqual(ex.quote_balance("EUR"), 50.0)
        import importlib
        R = importlib.import_module("reconcile")
        f = R.check_crypto({"BTC-EUR": {"qty": 0.01, "base": "BTC"}}, b,
                           balance_of=ex.asset_balance, exchange="Bitvavo")
        self.assertEqual(f[0]["level"], "ERROR")            # bot thinks 0.01, Bitvavo has 0.001
        self.assertIn("Bitvavo", f[0]["message"])

    def test_errors_are_clear(self):
        ex, _ = self.make()
        with self.assertRaises(self.X.BitvavoError) as cm:
            ex._request("GET", "/nothing")
        self.assertEqual(cm.exception.code, 110)

    def test_cancelling_an_order_that_just_filled_is_not_an_error(self):
        ex, fake = self.make("full")
        oid = ex.limit_order("BTC-EUR", "buy", 0.001, 80000)
        ex.cancel("BTC-EUR", oid)                           # Bitvavo refuses; the order is filled
        self.assertEqual(ex.get_order("BTC-EUR", oid)["filled"], 0.001)
        with self.assertRaises(self.X.BitvavoError):
            ex.cancel("BTC-EUR", "never-existed")           # a real problem is still raised

    def test_missing_keys_stop_live_mode(self):
        ex = self.X.Bitvavo(transport=FakeBitvavo(), key="", secret="")
        with self.assertRaises(SystemExit):
            ex.check_keys()

    def test_bitvavo_fee_makes_the_1pct_target_workable(self):
        self.assertAlmostEqual(rules.breakeven_win_rate(0.01, 0.005, self.X.Bitvavo.default_fee), 0.6667, places=3)
        self.assertAlmostEqual(rules.breakeven_win_rate(0.01, 0.005, 0.0015), 0.5333, places=3)
        self.assertIsNone(rules.fee_warning(0.01, 0.005, self.X.Bitvavo.default_fee))

    def test_choosing_the_exchange(self):
        old = os.environ.get("CRYPTO_EXCHANGE")
        try:
            os.environ["CRYPTO_EXCHANGE"] = "Bitvavo"
            self.assertEqual(self.X.exchange_name(), "bitvavo")
            os.environ["CRYPTO_EXCHANGE"] = "binance"
            self.assertEqual(self.X.exchange_name(), "kraken")      # unknown → the default
        finally:
            if old is None:
                os.environ.pop("CRYPTO_EXCHANGE", None)
            else:
                os.environ["CRYPTO_EXCHANGE"] = old


class TestCryptoBotOnBitvavo(unittest.TestCase):
    """The crypto bot's live order path, run against the fake Bitvavo."""
    setUpClass = classmethod(TestCryptoPaperOrders.setUpClass.__func__)
    tearDownClass = classmethod(TestCryptoPaperOrders.tearDownClass.__func__)

    def _live(self, fill):
        import exchanges
        cb = self.cb
        fake = FakeBitvavo(fill)
        ex = exchanges.Bitvavo(transport=fake, key="k" * 64, secret="s", operator_id=7)
        ex.markets("EUR")
        clock = {"t": 0.0}
        def tick():
            clock["t"] += 1.0
            return clock["t"]
        saved = (cb.EX, cb.PAPER, cb.time)
        cb.EX, cb.PAPER = ex, False
        cb.time = NS(sleep=lambda s: clock.__setitem__("t", clock["t"] + s), time=tick)
        try:
            return cb.place_order("BTC-EUR", "buy", 0.0001234567, 80000.4), fake
        finally:
            cb.EX, cb.PAPER, cb.time = saved

    def test_full_fill(self):
        (filled, avg), fake = self._live("full")
        self.assertEqual(filled, 0.00012345)              # rounded down to 8 decimals
        self.assertEqual(avg, 80000.0)                    # rounded to the tick, then filled there
        self.assertFalse(any(c[0] == "DELETE" for c in fake.calls))

    def test_partial_fill_cancels_the_rest(self):
        (filled, _), fake = self._live("partial")
        self.assertAlmostEqual(filled, 0.000061725)
        deletes = [c for c in fake.calls if c[0] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertIn("operatorId=7", deletes[0][1])

    def test_no_fill_means_no_position(self):
        (filled, _), _ = self._live("none")
        self.assertEqual(filled, 0.0)

    def test_positions_from_another_exchange_block_the_start(self):
        cb = self.cb
        st = {"exchange": "bitvavo", "positions": {"BTC-EUR": {"qty": 1, "entry": 1, "base": "BTC"}}}
        self.assertIn("bitvavo", cb.exchange_mismatch(st) or "")     # the bot here runs on Kraken
        self.assertIsNone(cb.exchange_mismatch({"exchange": "bitvavo", "positions": {}}))
        self.assertIsNone(cb.exchange_mismatch({"exchange": cb.EXCHANGE, "positions": {"X": {}}}))


class TestScannerOnBitvavo(unittest.TestCase):
    def test_scan_uses_the_chosen_exchange(self):
        _install_stubs()
        import exchanges
        import scanner
        fake = FakeBitvavo()
        saved = exchanges.get
        exchanges.get = lambda name=None, transport=None: exchanges.Bitvavo(transport=fake)
        saved_sleep = scanner.time.sleep
        scanner.time.sleep = lambda s: None
        try:
            scanner.scan_crypto(exchange="bitvavo")
        finally:
            exchanges.get = saved
            scanner.time.sleep = saved_sleep
        paths = [c[1] for c in fake.calls]
        self.assertIn("/v2/markets", paths)
        self.assertTrue(any(p.startswith("/v2/BTC-EUR/candles") for p in paths))


if __name__ == "__main__":
    unittest.main(verbosity=2)
