"""Regression tests for five bugs found in review of day-trader-skill.

1. A yes for one stock must not approve an order for another, even with a batch of one.
2. A market or limit entry whose live price is already through its stop must be blocked.
3. A yes given yesterday must not carry over to today (guard: it already held; kept so it stays so).
4. An entry placed today with no recorded max loss must block new entries under a daily loss limit,
   not be counted as $0.
5. A plan's flat-by already moved to 12:55 on a 1:00 p.m. close must ring at 12:55, not 9:55.
"""

import datetime
import unittest

from _load import load

ticket = load("trader-broker", "ticket")
check = load("trader-risk", "check")
alerts = load("trader-alerts", "alerts")
exitm = load("trader-exit", "exit")

AAPL = {"symbol": "AAPL", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day"}
TSLA = {"symbol": "TSLA", "side": "buy", "qty": "8", "type": "market", "time_in_force": "day",
        "order_class": "bracket", "take_profit_limit_price": "370.04", "stop_loss_stop_price": "358.32"}


class Bug1WrongStockYes(unittest.TestCase):
    def yes(self, reply, order=AAPL, batch=("AAPL",)):
        return ticket.parse_yes(reply, order, list(batch))[0]

    def test_yes_naming_another_stock_is_refused_even_for_a_batch_of_one(self):
        self.assertFalse(self.yes("yes, buy TSLA"))
        self.assertFalse(self.yes("yes buy tsla"))
        self.assertFalse(self.yes("yes TSLA"))

    def test_yes_naming_this_stock_still_counts(self):
        self.assertTrue(self.yes("yes AAPL"))
        self.assertTrue(self.yes("yes, buy it"))
        self.assertTrue(self.yes("yes", TSLA, ["TSLA"]))

    def test_yes_with_the_words_a_reply_normally_uses_still_counts(self):
        for r in ("y", "yes place it", "yes 8 TSLA"):
            self.assertTrue(self.yes(r, TSLA, ["TSLA"]), r)


class Bug2StopAlreadyPassed(unittest.TestCase):
    NOW = datetime.datetime(2026, 10, 19, 15, 0)

    def order(self, typ="market", extra=None):
        o = {"symbol": "TSLA", "side": "buy", "qty": "8", "type": typ, "time_in_force": "day",
             "order_class": "bracket", "take_profit_limit_price": "370.00", "stop_loss_stop_price": "360.00",
             "plan": {"symbol": "TSLA", "entry": 364.0, "stop": 360.0, "target": 370.0}}
        if typ == "limit":
            o["limit_price"] = "364.00"
        o.update(extra or {})
        return o

    def verdict(self, order, live):
        res = check.check([order], {"paper": True, "budget": 10000}, prices={"TSLA": live},
                          price_times={"TSLA": self.NOW}, state={"orders": []},
                          today="2026-10-19", now=self.NOW)
        return res["results"][0]

    def test_market_buy_below_its_stop_is_blocked(self):
        r = self.verdict(self.order("market"), 355.0)
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("already at or through the stop" in x for x in r["reasons"]), r["reasons"])

    def test_limit_buy_below_its_stop_is_blocked(self):
        r = self.verdict(self.order("limit"), 355.0)
        self.assertEqual(r["verdict"], "BLOCK")

    def test_price_above_the_stop_still_passes(self):
        self.assertEqual(self.verdict(self.order("market"), 364.0)["verdict"], "PASS")


class Bug3YesDoesNotCarryOver(unittest.TestCase):
    def test_yesterdays_approval_is_not_today_s(self):
        fp = ticket.fingerprint(AAPL)
        state = {"orders": [{"at": "2026-10-18T14:00:00Z", "date": "2026-10-18", "fingerprint": fp,
                             "status": "approved", "symbol": "AAPL"}]}
        self.assertIsNone(ticket.latest(state, fp, "2026-10-19"))
        self.assertIsNotNone(ticket.latest(state, fp, "2026-10-18"))


class Bug4UnknownPriorLoss(unittest.TestCase):
    NOW = datetime.datetime(2026, 10, 19, 15, 0)

    def placed_without_loss(self):
        return {"orders": [{"at": "2026-10-19T14:00:00Z", "date": "2026-10-19", "status": "placed",
                            "side": "buy", "symbol": "AAPL", "kind": "entry", "max_loss": None}]}

    def new_entry(self):
        return {"symbol": "TSLA", "side": "buy", "qty": "1", "type": "limit", "limit_price": "100",
                "time_in_force": "day", "stop_loss_stop_price": "99", "take_profit_limit_price": "110",
                "order_class": "bracket"}

    def test_unknown_prior_loss_blocks_new_entries_under_a_daily_limit(self):
        res = check.check([self.new_entry()], {"paper": True, "budget": 10000, "max_daily_loss_usd": 150,
                                               "max_loss_per_trade_usd": 50},
                          prices={"TSLA": 100.0}, state=self.placed_without_loss(),
                          today="2026-10-19", now=self.NOW)
        r = res["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("cannot be checked" in x for x in r["reasons"]), r["reasons"])

    def test_no_daily_limit_means_unknown_loss_does_not_block(self):
        # the default daily limit is $150: switch it off (0) to test "no limit set"
        res = check.check([self.new_entry()], {"paper": True, "budget": 10000, "max_loss_per_trade_usd": 50,
                                               "max_daily_loss_usd": 0},
                          prices={"TSLA": 100.0}, state=self.placed_without_loss(),
                          today="2026-10-19", now=self.NOW)
        self.assertEqual(res["results"][0]["verdict"], "PASS")

    def test_known_prior_loss_is_still_summed(self):
        st = {"orders": [{"at": "2026-10-19T14:00:00Z", "date": "2026-10-19", "status": "placed", "side": "buy",
                          "symbol": "AAPL", "kind": "entry", "max_loss": 149.5}]}
        res = check.check([self.new_entry()], {"paper": True, "budget": 10000, "max_daily_loss_usd": 150,
                                               "max_loss_per_trade_usd": 50},
                          prices={"TSLA": 100.0}, state=st, today="2026-10-19", now=self.NOW)
        r = res["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("daily loss limit" in x for x in r["reasons"]), r["reasons"])


class Bug5HalfDayAlertTime(unittest.TestCase):
    EARLY = {"early_close": "day after Thanksgiving"}

    def test_a_plan_flat_by_already_moved_to_1255_rings_at_1255(self):
        day = datetime.date(2026, 11, 27)
        t, _ = exitm.resolve_flat_by(day, None, {"flat_by": "15:55"}, None)
        self.assertEqual(t, "12:55")
        rules = alerts.rules_from_plan({"symbol": "TSLA", "stop": 350, "target": 370, "flat_by": t,
                                        "date": "2026-11-27"})
        flat = [r for r in rules if r["id"].endswith("flat-by")][0]
        self.assertEqual(alerts.ring_time(flat, self.EARLY).strftime("%H:%M"), "12:55")

    def test_a_1555_flat_by_still_moves_to_1255_on_an_early_close(self):
        rule = {"id": "x", "type": "time", "at": "15:55", "before_close": True}
        self.assertEqual(alerts.ring_time(rule, self.EARLY).strftime("%H:%M"), "12:55")

    def test_a_normal_day_is_unchanged(self):
        rule = {"id": "x", "type": "time", "at": "15:55", "before_close": True}
        self.assertEqual(alerts.ring_time(rule, {}).strftime("%H:%M"), "15:55")


if __name__ == "__main__":
    unittest.main()
