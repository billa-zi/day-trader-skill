"""Gold (XAUUSD, Mon-Fri) and bitcoin (BTCUSD, 24/7) in the risk check."""

import datetime
import json
import unittest

from _load import load

check = load("trader-risk", "check")


def gold(price=2650.0):
    # a bracket entry on XAUUSD, 1 unit, stop 2630, target 2680 (1.5:1 reward:risk)
    return {"symbol": "XAUUSD", "side": "buy", "qty": "1", "type": "limit", "limit_price": str(price),
            "time_in_force": "day", "order_class": "bracket", "stop_loss_stop_price": "2630",
            "take_profit_limit_price": "2680"}


def btc(price=60000.0):
    return {"symbol": "BTCUSD", "side": "buy", "qty": "0.05", "type": "limit", "limit_price": str(price),
            "time_in_force": "gtc", "order_class": "bracket", "stop_loss_stop_price": str(price - 1000),
            "take_profit_limit_price": str(price + 2000)}


CFG = {"paper": True, "budget": 10000, "max_loss_per_trade_usd": 500, "max_daily_loss_usd": 1000,
       "no_entries_before": "00:00", "no_entries_after": "23:59"}


def verdict(order, price, now_utc):
    res = check.check([order], CFG, prices={order["symbol"]: price},
                      price_times={order["symbol"]: now_utc}, state={"orders": []}, now=now_utc)
    return res["results"][0]


class AssetClass(unittest.TestCase):
    def test_classes(self):
        self.assertEqual(check.asset_class("XAUUSD"), "gold")
        self.assertEqual(check.asset_class("btcusd"), "btc")
        self.assertEqual(check.asset_class("BTC-USD"), "btc")
        self.assertEqual(check.asset_class("GLD"), "stock")
        self.assertEqual(check.asset_class("TSLA"), "stock")

    def test_calendars(self):
        sat = datetime.date(2026, 10, 17)      # Saturday
        wed = datetime.date(2026, 10, 21)      # Wednesday
        self.assertEqual(check.trading_day_for(sat, "gold")[0], False)
        self.assertEqual(check.trading_day_for(wed, "gold")[0], True)
        self.assertEqual(check.trading_day_for(sat, "btc")[0], True)
        self.assertEqual(check.trading_day_for(sat, "stock")[0], False)


class GoldAndBtcOrders(unittest.TestCase):
    def test_gold_on_a_weekday_passes_the_asset_check(self):
        # Wed 2026-10-21 11:00 New York = 15:00 UTC
        v = verdict(gold(), 2652.0, datetime.datetime(2026, 10, 21, 15, 0))
        self.assertEqual(v["verdict"], "PASS", v["reasons"])
        self.assertTrue(any("Exness CFD" in w for w in v["warnings"]), v["warnings"])

    def test_gold_on_a_saturday_is_refused(self):
        # Sat 2026-10-17 11:00 New York
        v = verdict(gold(), 2652.0, datetime.datetime(2026, 10, 17, 15, 0))
        self.assertEqual(v["verdict"], "BLOCK")
        self.assertTrue(any("XAUUSD is closed now" in r for r in v["reasons"]), v["reasons"])

    def test_btc_on_a_saturday_passes(self):
        v = verdict(btc(), 60100.0, datetime.datetime(2026, 10, 17, 15, 0))
        self.assertEqual(v["verdict"], "PASS", v["reasons"])

    def test_a_stock_on_a_saturday_is_still_refused(self):
        tsla = {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "limit", "limit_price": "364",
                "time_in_force": "day", "order_class": "bracket", "stop_loss_stop_price": "358.32",
                "take_profit_limit_price": "370.04"}
        v = verdict(tsla, 364.0, datetime.datetime(2026, 10, 17, 15, 0))
        self.assertEqual(v["verdict"], "BLOCK")

    def test_an_unknown_slash_pair_is_still_refused(self):
        bad = dict(btc(), symbol="BTC/USD")
        v = verdict(bad, 60100.0, datetime.datetime(2026, 10, 21, 15, 0))
        self.assertEqual(v["verdict"], "BLOCK")


class PdtCountsStocksOnly(unittest.TestCase):
    def test_btc_round_trips_do_not_count_as_day_trades(self):
        state = {"orders": [
            {"status": "placed", "side": "buy", "symbol": "BTCUSD", "date": "2026-10-21", "kind": "entry"},
            {"status": "placed", "side": "sell", "symbol": "BTCUSD", "date": "2026-10-21", "kind": "exit"},
        ]}
        n, hits = check.day_trades(state, "2026-10-21")
        self.assertEqual((n, hits), (0, []))


if __name__ == "__main__":
    unittest.main()


alerts = load("trader-alerts", "alerts")


class AlertsForGoldAndBtc(unittest.TestCase):
    RULE_GOLD = {"id": "g", "symbol": "XAUUSD", "type": "time", "at": "10:00", "label": "gold check"}
    RULE_BTC = {"id": "b", "symbol": "BTCUSD", "type": "time", "at": "10:00", "label": "btc check"}
    NOW_SAT = datetime.datetime(2026, 10, 17, 14, 30)   # Sat 10:30 New York
    NOW_WED = datetime.datetime(2026, 10, 21, 14, 30)   # Wed 10:30 New York

    def rings(self, rule, now):
        rings, _ = alerts.evaluate([rule], {}, alerts.market_status(now), {}, now)
        return rings

    def test_a_gold_time_alert_does_not_ring_on_a_saturday(self):
        self.assertEqual(self.rings(self.RULE_GOLD, self.NOW_SAT), [])

    def test_a_gold_time_alert_rings_on_a_weekday(self):
        self.assertEqual(len(self.rings(self.RULE_GOLD, self.NOW_WED)), 1)

    def test_a_bitcoin_time_alert_rings_on_a_saturday(self):
        self.assertEqual(len(self.rings(self.RULE_BTC, self.NOW_SAT)), 1)

    def test_gold_and_bitcoin_get_no_plan_flat_by_alert(self):
        for sym in ("XAUUSD", "BTCUSD"):
            plan = {"symbol": sym, "stop": 1.0, "target": 2.0, "flat_by": "15:55"}
            ids = [r["id"] for r in alerts.rules_from_plan(plan)]
            self.assertFalse(any(i.endswith("flat-by") for i in ids), ids)

    def test_gold_and_bitcoin_yahoo_symbols(self):
        self.assertIn("GC=F", alerts.yahoo_url("XAUUSD"))
        self.assertIn("BTC-USD", alerts.yahoo_url("BTCUSD"))
        self.assertIn("/AAPL?", alerts.yahoo_url("AAPL"))


import io
import os
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX

facts = load("trader-analyst", "facts")


class AnalystRefusesGoldAndBtc(unittest.TestCase):
    def test_gold_and_bitcoin_are_not_companies(self):
        err, out = io.StringIO(), io.StringIO()
        with redirect_stderr(err), redirect_stdout(out):
            code = facts.main(["XAUUSD", "BTCUSD", "--offline", os.path.join(FIX, "trader-analyst"),
                               "--user-agent", "test test@example.com"])
        self.assertNotEqual(code, 0)
        self.assertIn("XAUUSD is gold, not a company", err.getvalue())
        self.assertIn("BTCUSD is bitcoin, not a company", err.getvalue())


class GoldTradingHours(unittest.TestCase):
    """Exness XAUUSD hours, as the user's Exness timetable gives them in UTC."""

    def gold_at(self, now_utc):
        res = check.check([gold()], CFG, prices={"XAUUSD": 2652.0}, price_times={"XAUUSD": now_utc},
                          state={"orders": []}, now=now_utc)
        return res["results"][0]["verdict"]

    def open_utc(self, *args):
        return check.gold_open_et(check.to_eastern(datetime.datetime(*args)))

    def test_summer_table(self):
        # summer: week opens Sun 22:05 UTC, daily break 21:00-22:05 UTC, week closes Fri 20:58 UTC
        self.assertFalse(self.open_utc(2026, 10, 18, 22, 4))    # Sun, a minute before the open
        self.assertTrue(self.open_utc(2026, 10, 18, 22, 5))     # Sun, the open
        self.assertTrue(self.open_utc(2026, 10, 21, 20, 59))    # Wed, before the break
        self.assertFalse(self.open_utc(2026, 10, 21, 21, 0))    # Wed, the break starts
        self.assertFalse(self.open_utc(2026, 10, 21, 22, 4))    # Wed, still in the break
        self.assertTrue(self.open_utc(2026, 10, 21, 22, 5))     # Wed, trading again
        self.assertTrue(self.open_utc(2026, 10, 23, 20, 57))    # Fri, before the close
        self.assertFalse(self.open_utc(2026, 10, 23, 20, 58))   # Fri, the weekly close
        self.assertFalse(self.open_utc(2026, 10, 24, 12, 0))    # Sat

    def test_winter_table(self):
        # winter: week opens Sun 23:05 UTC, daily break 22:00-23:05 UTC, week closes Fri 21:58 UTC
        self.assertFalse(self.open_utc(2026, 12, 13, 23, 4))
        self.assertTrue(self.open_utc(2026, 12, 13, 23, 5))
        self.assertTrue(self.open_utc(2026, 12, 16, 21, 59))
        self.assertFalse(self.open_utc(2026, 12, 16, 22, 0))
        self.assertTrue(self.open_utc(2026, 12, 16, 23, 5))
        self.assertTrue(self.open_utc(2026, 12, 18, 21, 57))
        self.assertFalse(self.open_utc(2026, 12, 18, 21, 58))

    def test_the_risk_check_blocks_gold_in_the_daily_break(self):
        self.assertEqual(self.gold_at(datetime.datetime(2026, 12, 16, 22, 30)), "BLOCK")   # winter break
        self.assertEqual(self.gold_at(datetime.datetime(2026, 12, 16, 15, 0)), "PASS")     # Wed 10:00 ET


size = load("trader-budget", "size")
ticket = load("trader-broker", "ticket")

SIZE_CFG = {"budget": 10000, "max_loss_per_trade_usd": 50, "max_position_pct": 100, "max_order_usd": 0,
            "cash_buffer_pct": 0, "min_reward_risk": 1.0, "min_order_usd": 0}


class ExnessSymbolsAndLots(unittest.TestCase):
    def test_standard_account_symbols(self):
        self.assertEqual(check.asset_class("XAUUSDm"), "gold")
        self.assertEqual(check.asset_class("BTCUSDm"), "btc")
        self.assertEqual(check.yahoo_symbol("XAUUSDm"), "GC=F")
        self.assertEqual(check.yahoo_symbol("BTCUSDm"), "BTC-USD")
        self.assertEqual(check.exness_name("xauusdm"), "XAUUSDm")
        self.assertEqual(check.exness_name("BTCUSDM"), "BTCUSDm")

    def test_lots_use_the_account_contract_sizes(self):
        self.assertEqual(check.lots_of("XAUUSDm", 2), 0.02)      # 100 oz a lot
        self.assertEqual(check.lots_of("BTCUSDm", 0.05), 0.05)   # 1 BTC a lot
        self.assertIsNone(check.lots_of("AAPL", 8))


class BudgetSizesInLotSteps(unittest.TestCase):
    def test_bitcoin_is_sized_in_hundredths(self):
        plan = {"symbol": "BTCUSDm", "entry": 60000, "stop": 59000, "target": 62000}
        s = size.size_trade(plan, SIZE_CFG)
        self.assertEqual(s["qty"], 0.05)                       # $50 / $1,000 risk a BTC
        o = size.bracket_order(s)
        self.assertEqual(o["qty"], "0.05")
        self.assertIn("0.05 lots", o["why"])

    def test_gold_is_sized_in_whole_ounces(self):
        plan = {"symbol": "XAUUSDm", "entry": 2650, "stop": 2630, "target": 2680}
        s = size.size_trade(plan, SIZE_CFG)
        self.assertEqual(s["qty"], 2)                          # $50 / $20 = 2.5, down to 2 oz
        self.assertIn("0.02 lots", size.bracket_order(s)["why"])

    def test_stocks_still_size_in_whole_shares(self):
        plan = {"symbol": "TSLA", "entry": 364.18, "stop": 358.32, "target": 370.04}
        self.assertEqual(size.size_trade(plan, SIZE_CFG)["qty"], 8)


class TicketYesAndExnessLine(unittest.TestCase):
    GOLD = {"symbol": "XAUUSDm", "side": "buy", "qty": "2", "type": "market", "time_in_force": "day"}
    AAPL = {"symbol": "AAPL", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day"}

    def yes(self, reply, order):
        return ticket.parse_yes(reply, order, [order["symbol"]])[0]

    def test_a_yes_for_the_other_asset_is_refused(self):
        self.assertFalse(self.yes("yes BTCUSDm", self.GOLD))
        self.assertFalse(self.yes("yes XAUUSDm", self.AAPL))

    def test_a_yes_naming_the_same_asset_counts(self):
        for r in ("yes", "yes XAUUSDm", "yes xauusd", "yes 2 XAUUSDm"):
            self.assertTrue(self.yes(r, self.GOLD), r)

    def test_the_exness_line_gives_lots(self):
        self.assertEqual(ticket.exness_line(self.GOLD), "Exness symbol XAUUSDm, volume 0.02 lots (2 units).")


entry = load("trader-entry", "entry")
exitm = load("trader-exit", "exit")
scan = load("trader-scanner", "scan")
tm = load("trader-timemachine", "timemachine")


def minute_chart(sym, day_utc_start, n, price):
    """n five-minute bars from day_utc_start (naive UTC), flat at price."""
    bars = []
    for k in range(n):
        dt = day_utc_start + datetime.timedelta(minutes=5 * k)
        ep = int((dt - datetime.datetime(1970, 1, 1)).total_seconds())
        bars.append({"t": ep, "o": price, "h": price + 10, "l": price - 10, "c": price + 5, "v": 1000})
    return {"symbol": sym, "bars": bars, "meta": {}, "prev_close": price, "data_time": None}


class EntryWatchesGoldAndBtc(unittest.TestCase):
    def test_bitcoin_session_runs_all_day(self):
        now = datetime.datetime(2026, 10, 21, 4, 40)          # 00:40 New York (EDT is UTC-4)
        c = minute_chart("BTCUSDm", datetime.datetime(2026, 10, 21, 4, 0), 12, 60000.0)
        r = entry.evaluate(c, now, setup="orb", or_minutes=15, interval="5m", cfg=dict(entry.DEFAULTS))
        self.assertEqual((r["opens"], r["closes"]), ("00:00", "23:59"))
        self.assertEqual(r["status"], "waiting")

    def test_gold_session_is_monday_to_thursday_to_1700(self):
        now = datetime.datetime(2026, 10, 21, 4, 40)
        c = minute_chart("XAUUSDm", datetime.datetime(2026, 10, 21, 4, 0), 12, 2650.0)
        r = entry.evaluate(c, now, setup="orb", or_minutes=15, interval="5m", cfg=dict(entry.DEFAULTS))
        self.assertEqual((r["opens"], r["closes"]), ("00:00", "17:00"))

    def test_gold_is_closed_on_a_weekend_and_says_so(self):
        now = datetime.datetime(2026, 10, 24, 16, 0)          # Saturday
        c = minute_chart("XAUUSDm", datetime.datetime(2026, 10, 24, 4, 0), 3, 2650.0)
        r = entry.evaluate(c, now, setup="orb", or_minutes=15, interval="5m", cfg=dict(entry.DEFAULTS))
        self.assertEqual(r["status"], "no-data")
        self.assertIn("XAUUSDm is closed today", r["reason"])
        self.assertEqual(r["next_open"], "2026-10-26 00:00")


class ExitFlatByForGoldAndBtc(unittest.TestCase):
    def test_bitcoin_flat_by_is_its_session_close_by_default(self):
        t, note = exitm.resolve_flat_by(datetime.date(2026, 10, 21), None, {}, None, "btc")
        self.assertEqual(t, "23:59")
        self.assertIn("no overnight hold", note)

    def test_gold_flat_by_is_1700_by_default_and_1658_on_friday(self):
        self.assertEqual(exitm.resolve_flat_by(datetime.date(2026, 10, 21), None, {}, None, "gold")[0], "17:00")
        self.assertEqual(exitm.resolve_flat_by(datetime.date(2026, 10, 23), None, {}, None, "gold")[0], "16:58")

    def test_stock_flat_by_is_unchanged(self):
        self.assertEqual(exitm.resolve_flat_by(datetime.date(2026, 10, 21), None, {}, None)[0], "15:55")


class ScannerAndTimeMachineForGoldAndBtc(unittest.TestCase):
    def test_scanner_maps_gold_and_bitcoin_to_yahoo_symbols(self):
        self.assertEqual(scan.to_yahoo("XAUUSDm"), "GC=F")
        self.assertEqual(scan.to_yahoo("BTCUSDm"), "BTC-USD")
        self.assertEqual(scan.to_yahoo("brk.b"), "BRK-B")

    def test_time_machine_sets_the_session_per_asset_class(self):
        tm.normalize_plan({"symbol": "BTCUSDm", "side": "buy", "date": "2026-10-21", "entry": 60000,
                           "stop": 59500, "target": 60500, "entry_time": "12:35 AM"})
        self.assertEqual((tm.OPEN_MIN, tm.CLOSE_MIN, tm.SESSION_BARS), (0, 1440, 288))
        tm.normalize_plan({"symbol": "TSLA", "side": "buy", "date": "2026-10-19", "entry": 364.18,
                           "stop": 358.32, "target": 370.04, "entry_time": "10:15 AM"})
        self.assertEqual((tm.OPEN_MIN, tm.CLOSE_MIN, tm.SESSION_BARS), (570, 960, 78))



class ScannerOrbForGoldAndBtc(unittest.TestCase):
    DAY = datetime.date(2026, 10, 21)

    def series(self, path):
        t, c, h, l, v = [], [], [], [], []
        base = datetime.datetime(2026, 10, 21, 4, 0)          # 00:00 New York, EDT = 04:00 UTC
        for k, (cl, hi, lo) in enumerate(path):
            when = base + datetime.timedelta(minutes=5 * k)
            t.append(int((when - datetime.datetime(1970, 1, 1)).total_seconds()))
            c.append(cl)
            h.append(hi)
            l.append(lo)
            v.append(1000)
        return {"t": t, "c": c, "h": h, "l": l, "v": v}

    def test_gold_breakout_from_its_own_opening_range(self):
        path = [(2650, 2652, 2648), (2651, 2653, 2649), (2650, 2652, 2648),   # 00:00-00:14: range high 2653
                (2651, 2652, 2649), (2660, 2661, 2655),                        # 00:15, 00:20 (closes 2660)
                (2662, 2663, 2658), (2664, 2665, 2660)]
        cutoff = datetime.datetime(2026, 10, 21, 0, 30)
        hits, _, _ = scan.scan_orb({"XAUUSDm": self.series(path)}, ["XAUUSDm"], self.DAY, cutoff,
                                   15, 0, 0, None, None, "gold")
        self.assertEqual([h["symbol"] for h in hits], ["XAUUSDm"])

    def test_gold_orb_is_refused_on_a_weekend(self):
        with self.assertRaises(scan.ScanError) as ctx:
            scan.orb_window(datetime.datetime(2026, 10, 24, 14, 30), None, 15, None,
                            datetime.date(2026, 10, 24), "gold")
        self.assertIn("market is closed", str(ctx.exception))

    def test_stock_orb_window_still_uses_nine_thirty(self):
        day, cutoff = scan.orb_window(datetime.datetime(2026, 10, 21, 15, 0), datetime.time(10, 15), 15, None,
                                      datetime.date(2026, 10, 21), "stock")
        self.assertEqual(cutoff.strftime("%H:%M"), "10:15")
        self.assertEqual(scan.slot(day, 0).strftime("%H:%M"), "09:30")



class TimeMachineForBitcoin(unittest.TestCase):
    """A synthetic 24-hour market: full days of 288 five-minute bars, New York midnight to midnight."""

    def chart(self, days, plan_day_bars):
        import random
        rnd = random.Random(7)
        stamps, o, h, l, c, v = [], [], [], [], [], []
        price = 60000.0
        start = datetime.datetime(2026, 9, 1, 4, 0)          # 00:00 New York (EDT) = 04:00 UTC
        total = days * 288 + plan_day_bars
        for k in range(total):
            when = start + datetime.timedelta(minutes=5 * k)
            step = rnd.gauss(0, 20)
            op = price
            price = max(1000.0, price + step)
            stamps.append(int((when - datetime.datetime(1970, 1, 1)).total_seconds()))
            o.append(round(op, 2))
            h.append(round(max(op, price) + 5, 2))
            l.append(round(min(op, price) - 5, 2))
            c.append(round(price, 2))
            v.append(100)
        result = {"meta": {"symbol": "BTC-USD"}, "timestamp": stamps,
                  "indicators": {"quote": [{"open": o, "high": h, "low": l, "close": c, "volume": v}]}}
        return json.dumps({"chart": {"result": [result], "error": None}}), c, h, l

    def test_a_bitcoin_replay_uses_full_days_and_gives_odds(self):
        # 25 full past days, then the plan day up to 00:40 New York (08 slots + the entry bar)
        text, c, h, l = self.chart(days=25, plan_day_bars=9)
        raw = {"symbol": "BTCUSDm", "side": "buy", "date": "2026-09-26", "entry": c[-2],
               "stop": round(c[-2] - 400, 2), "target": round(c[-2] + 400, 2), "entry_time": "12:35 AM",
               "opening_range": {"high": h[-3], "low": l[-3], "minutes": 15}, "risk_per_share": 400.0,
               "reward_risk": 1.0, "setup": "orb", "stop_rule": "pct", "target_r": 1.0}
        plan = tm.normalize_plan(raw)
        now = datetime.datetime(2026, 9, 26, 4, 40)           # 00:40 New York on the plan day
        doc = tm.time_machine(text, plan, now, replays=200, seed=19)
        self.assertGreaterEqual(doc["mc"]["pool_sessions"], 20)
        self.assertEqual(doc["data"]["short_sessions_left_out"], [])


class TimeMachineClock(unittest.TestCase):
    def test_the_end_of_a_24_hour_day_reads_midnight(self):
        self.assertEqual(tm.clock12(24 * 60), "midnight")
        self.assertEqual(tm.clock12(9 * 60 + 30), "9:30 AM")


class MT5CandlesForGoldAndBtc(unittest.TestCase):
    """Gold and bitcoin candles come from the MT5 export (trader/mt5/SYMBOL-5m.csv), never from Yahoo."""

    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        base = 1793000000 - (1793000000 % 300)          # a 5-minute boundary
        with open(os.path.join(self.dir, "XAUUSDm-5m.csv"), "w", encoding="utf-8") as fh:
            fh.write("time,open,high,low,close,volume\n")
            for k in range(6):
                fh.write("%d,2650,2652,2648,%d,100\n" % (base + 300 * k, 2650 + k))
        self.old = os.environ.get("MT5_DIR")
        os.environ["MT5_DIR"] = self.dir

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir)
        if self.old is None:
            os.environ.pop("MT5_DIR", None)
        else:
            os.environ["MT5_DIR"] = self.old

    def test_the_reader_gives_yahoo_shape_with_the_last_price(self):
        doc = json.loads(check.mt5_chart_text("XAUUSDm"))
        res = doc["chart"]["result"][0]
        self.assertEqual(res["meta"]["symbol"], "GC=F")
        self.assertEqual(res["meta"]["regularMarketPrice"], 2655.0)
        self.assertEqual(len(res["timestamp"]), 6)

    def test_alerts_reads_the_price_from_mt5_not_yahoo(self):
        text = alerts.fetch_yahoo("XAUUSDm")
        quote = alerts.parse_yahoo(text, "XAUUSDm")
        self.assertEqual(quote["price"], 2655.0)

    def test_the_time_machine_fetch_uses_mt5_for_gold(self):
        tm_text = tm.fetch_chart("XAUUSDm")
        self.assertEqual(json.loads(tm_text)["chart"]["result"][0]["meta"]["symbol"], "GC=F")

    def test_a_missing_export_says_how_to_make_it(self):
        with self.assertRaises(OSError) as ctx:
            check.mt5_chart_text("BTCUSDm")
        self.assertIn("export_candles.py", str(ctx.exception))


class ScannerFromMT5(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.dir = tempfile.mkdtemp()
        base = 1793000000 - (1793000000 % 300)
        with open(os.path.join(self.dir, "XAUUSDm-5m.csv"), "w", encoding="utf-8") as fh:
            fh.write("time,open,high,low,close,volume\n")
            for k in range(6):
                fh.write("%d,2650,2652,2648,%d,100\n" % (base + 300 * k, 2650 + k))
        self.old = os.environ.get("MT5_DIR")
        os.environ["MT5_DIR"] = self.dir

    def tearDown(self):
        import shutil
        shutil.rmtree(self.dir)
        if self.old is None:
            os.environ.pop("MT5_DIR", None)
        else:
            os.environ["MT5_DIR"] = self.old

    def test_the_scanner_downloads_gold_from_mt5_not_yahoo(self):
        data, failed = scan.fetch_spark(["XAUUSDm"], "5d", "5m", 0)
        self.assertEqual(failed, {})
        self.assertEqual(len(data["XAUUSDm"]["c"]), 6)
        self.assertEqual(data["XAUUSDm"]["c"][-1], 2655.0)
