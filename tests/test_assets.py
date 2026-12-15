"""Gold (XAUUSD, Mon-Fri) and bitcoin (BTCUSD, 24/7) in the risk check."""

import datetime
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
       "no_entries_before": "00:00", "no_entries_after": "23:59",
       "gold_hours": "01:00-23:00"}    # a test value, not Exness's real hours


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
        self.assertTrue(any("outside its trading hours" in r for r in v["reasons"]), v["reasons"])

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
    WED_NOON = datetime.datetime(2026, 10, 21, 12, 0)      # Wed 12:00 server time (UTC)
    WED_LATE = datetime.datetime(2026, 10, 21, 23, 30)     # Wed 23:30 server time

    def run_with(self, hours, now):
        cfg = dict(CFG, gold_hours=hours)
        res = check.check([gold()], cfg, prices={"XAUUSD": 2652.0}, price_times={"XAUUSD": now},
                          state={"orders": []}, now=now)
        return res["results"][0]

    def test_gold_is_refused_until_its_hours_are_set(self):
        v = self.run_with(None, self.WED_NOON)
        self.assertEqual(v["verdict"], "BLOCK")
        self.assertTrue(any("set \"gold_hours\"" in r for r in v["reasons"]), v["reasons"])

    def test_gold_outside_its_hours_is_refused(self):
        v = self.run_with("01:00-23:00", self.WED_LATE)
        self.assertEqual(v["verdict"], "BLOCK")
        self.assertTrue(any("outside its trading hours" in r for r in v["reasons"]), v["reasons"])

    def test_gold_inside_its_hours_passes(self):
        self.assertEqual(self.run_with("01:00-23:00", self.WED_NOON)["verdict"], "PASS")

    def test_hours_that_cross_midnight(self):
        self.assertTrue(check.gold_hours_open(datetime.datetime(2026, 10, 21, 23, 30), "22:00-21:00"))
        self.assertFalse(check.gold_hours_open(datetime.datetime(2026, 10, 21, 21, 30), "22:00-21:00"))

    def test_unreadable_hours_count_as_not_set(self):
        for bad in ("", "9-5", "25:00-26:00", "10:00-10:00"):
            self.assertIsNone(check.gold_hours_open(self.WED_NOON, bad), bad)
