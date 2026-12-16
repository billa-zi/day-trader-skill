"""Live 5-second setup watch for gold and bitcoin, straight from MT5.

The trade window (popup.py) runs this itself, every 5 seconds, in its own thread: there is
nothing else to start. It can also run alone, in a console:

    python trader-entry/live.py                     # until 23:59 UTC
    python trader-entry/live.py --until 21:00 --zones my_zones.json

Zones come from trader/live_zones.json, which levels.py rewrites as the chart moves:
    {"XAUUSDm": {"zlo": 3711, "zhi": 3715, "floor": 3711, "stop": 3706.5,
                 "s_zlo": 3726, "s_zhi": 3730, "s_ceiling": 3728, "s_stop": 3734,
                 "up15": 3727.3, "dn15": 3706, "dn60": null, "trend": "up"}}
  BUY   a closed 5m bar whose low reaches zlo-zhi, stays above stop and closes bullish above floor
  SELL  a closed 5m bar whose high reaches s_zlo-s_zhi, stays under s_stop and closes bearish under
        s_ceiling (only when trader/config.json has "allow_short": true)
  Both are entered at that close with a 2R target. One setup per visit to a zone.

Before a setup is reported, the time machine replays it 10,000 times to the 1R and the 2R target
(to the market's flat-by): the win % (target first) and the loss % (stop first) go with it.
Every line goes to trader/live_watch.log; each setup is also appended to trader/live_signals.jsonl
(the window turns it into a popup) with whether it is with or against the 1-hour trend and
whether a high-impact US release is close. It never places an order.
"""
import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

import MetaTrader5 as mt5

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import news                                         # noqa: E402
import confirm                                      # noqa: E402
from backtest import session                        # noqa: E402 - Asia / London / New York / NY afternoon

UTC = dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
SIGNALS = os.path.join(TRADER, "live_signals.jsonl")
LOGFILE = os.path.join(TRADER, "live_watch.log")
TM = os.path.join(os.path.expanduser("~"), ".claude", "skills", "trader-timemachine", "timemachine.py")
NOWIN = 0x08000000 if os.name == "nt" else 0       # no console flashes from the subprocesses
FLAT_BY = {"XAUUSDm": "16:55", "BTCUSDm": "23:55"}  # same as levels.py: each market's own day


def ny_clock(t):
    """A UTC time as New York 12-hour clock text (EDT from the 2nd Sunday of March to the 1st of November)."""
    y = t.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=UTC); mar += dt.timedelta(days=(6 - mar.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 6, tzinfo=UTC); nov += dt.timedelta(days=(6 - nov.weekday()) % 7)
    n = t + dt.timedelta(hours=-4 if mar <= t < nov else -5)
    return n.strftime("%I:%M %p").lstrip("0")


def time_machine(sym, side, entry, stop, target, entry_time, until):
    """10,000 replays of one setup: (p_target, p_stop, p_neither), or the reason it could not run."""
    cmd = [sys.executable, TM, "run", "--symbol", sym, "--side", side, "--entry", "%.2f" % entry,
           "--stop", "%.2f" % stop, "--target", "%.2f" % target, "--entry-time", entry_time,
           "--setup", "level", "--until", until, "--replays", "10000", "--json"]
    out = None
    try:
        out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=90, creationflags=NOWIN)
        mc = json.loads(out.stdout)["mc"]
        return mc["p_target"], mc["p_stop"], mc["p_neither"]
    except Exception:                                   # noqa: BLE001 - say why, keep the setup
        text = ((out.stdout or out.stderr) if out else "") or "time machine failed"
        return text.strip().splitlines()[-1].replace("timemachine.py: ", "")[:120]


def hm(t):
    return dt.datetime.fromtimestamp(int(t), UTC).strftime("%H:%M")


def closed(sym, tf, n, secs):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    now = time.time()
    return [x for x in r if int(x["time"]) + secs <= now] if r is not None else []


class Watcher:
    """Call step() every few seconds; it reads the zones and reports what changed."""

    def __init__(self, zones_path=None, echo=False):
        self.zones_path = zones_path or os.path.join(TRADER, "live_zones.json")
        self.echo = echo
        self.cfg, self.state, self.events, self.events_at = {}, {}, [], 0.0

    def say(self, msg):
        line = "%s UTC  %s" % (dt.datetime.now(UTC).strftime("%H:%M:%S"), msg)
        if self.echo:
            print(line, flush=True)
        try:
            with open(LOGFILE, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
        except OSError:
            pass

    def allow_short(self):
        try:
            with open(os.path.join(TRADER, "config.json"), encoding="utf-8") as fh:
                return bool(json.load(fh).get("allow_short"))
        except (OSError, ValueError):
            return False

    def context(self, side, c):
        """With or against the 1-hour trend, and the high-impact US release that is close."""
        if time.time() - self.events_at > 600:
            self.events_at = time.time()
            try:
                self.events = news.upcoming(dt.datetime.now(UTC))
            except Exception:                         # noqa: BLE001 - no calendar: no news flag
                self.events = []
        trend = c.get("trend")
        with_trend = None if not trend else (trend == "up") == (side == "buy")
        hot = news.news_time(dt.datetime.now(UTC), self.events)
        return with_trend, (hot[2] if hot else None)

    def odds(self, sym, side, bar, entry, stop, t1, t2):
        """Before the setup is reported: 10,000 replays to the 1R and the 2R target, side by side."""
        subprocess.run([sys.executable, os.path.join(ROOT, "mt5", "export_candles.py")], cwd=ROOT,
                       capture_output=True, timeout=120, creationflags=NOWIN)   # the bar that just closed
        entry_time = ny_clock(dt.datetime.fromtimestamp(int(bar) + 300, UTC))
        until = FLAT_BY.get(sym, "15:55")
        with ThreadPoolExecutor(max_workers=2) as pool:
            r1, r2 = pool.map(lambda t: time_machine(sym, side, entry, stop, t, entry_time, until), (t1, t2))
        return r1, r2

    def signal(self, sym, side, bar, entry, stop, c):
        risk = abs(entry - stop)
        sign = 1 if side == "buy" else -1
        t1, target = entry + sign * risk, entry + sign * 2 * risk
        with_trend, hot = self.context(side, c)
        self.say("%s %s setup at %.2f: running 10,000 replays first..." % (sym, side.upper(), entry))
        r1, r2 = self.odds(sym, side, bar, entry, stop, round(t1, 2), round(target, 2))
        tn, ttot, tdetail = confirm.score(sym, side)          # the indicators' second opinion
        rec = {"symbol": sym, "side": side, "bar": hm(bar), "entry": round(entry, 2), "stop": stop,
               "target_1r": round(t1, 2), "target_2r": round(target, 2), "risk": round(risk, 2),
               "trend": with_trend, "news": hot,
               "win_1r": r1[0] if isinstance(r1, tuple) else None,
               "win_2r": r2[0] if isinstance(r2, tuple) else None,
               "loss": r2[1] if isinstance(r2, tuple) else None,
               "neither": r2[2] if isinstance(r2, tuple) else None,
               "tm_error": None if isinstance(r2, tuple) else r2,
               "tools": confirm.label(tn, ttot), "tools_detail": tdetail,
               # the grade: four checks that each raise the odds; A = all four, B = three, C = fewer
               #   with the 1-hour trend / indicators 7 of 9 or more / the time machine's Target 2 first at
               #   34% or more (above the 33% that breaks even at 2R) / no high-impact US release close
               "grade": "ABCC"[min(3, 4 - sum([with_trend is True, ttot and tn >= 0.7 * ttot,
                                               isinstance(r2, tuple) and r2[0] >= 0.34, not hot]))],
               "session": session(dt.datetime.fromtimestamp(int(bar) + 300, UTC)),
               "at": dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
        if rec["grade"] == "A" and rec["session"] == "New York":
            rec["grade"] = "A+"      # the backtest's best group: A-grade in the New York morning
        os.makedirs(TRADER, exist_ok=True)
        with open(SIGNALS, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(rec) + "\n")
        odds = ("time machine: %s" % r2) if rec["tm_error"] else (
            "WIN 1R %.0f%% / WIN 2R %.0f%% / LOSS %.0f%% / neither %.0f%%"
            % (100 * (rec["win_1r"] or 0), 100 * rec["win_2r"], 100 * rec["loss"], 100 * rec["neither"]))
        self.say("SETUP %s %s: entry %.2f stop %.2f target %.2f (2R, risk %.2f), %s%s%s. Signal only: nothing placed."
                 % (sym, "pullback BUY" if side == "buy" else "SELL at resistance", entry, stop, target, risk, odds,
                    "" if with_trend is None else ", WITH the 1h trend" if with_trend else ", AGAINST the 1h trend",
                    ", US NEWS: %s" % hot if hot else ""))

    def reported(self, sym, side, zlo, zhi, stop):
        """Was this zone's setup already reported in the last 3 hours (say, before a restart)? Then the
        watch starts disarmed for it, as if it had never stopped: one setup per visit to a zone."""
        if zlo is None:
            return False
        try:
            with open(SIGNALS, encoding="utf-8") as fh:
                rows = [json.loads(x) for x in fh if x.strip()][-50:]
        except (OSError, ValueError):
            return False
        cut = (dt.datetime.now(UTC) - dt.timedelta(hours=3)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return any(r.get("symbol") == sym and r.get("side", "buy") == side and r.get("at", "") >= cut
                   and r.get("stop") == stop for r in rows)

    def reload(self):
        try:
            with open(self.zones_path, encoding="utf-8") as fh:
                new = json.load(fh)
        except (OSError, ValueError):
            return
        for s, c in new.items():
            old = self.cfg.get(s)
            if s not in self.state:
                b = closed(s, mt5.TIMEFRAME_M5, 3, 300)        # don't re-announce a bar already closed
                self.state[s] = {"bar": b[-1]["time"] if len(b) else None, "inzone": False, "flags": set(),
                                 "armed": not self.reported(s, "buy", c.get("zlo"), c.get("zhi"), c.get("stop")),
                                 "s_armed": not self.reported(s, "sell", c.get("s_zlo"), c.get("s_zhi"),
                                                              c.get("s_stop"))}
            elif old:
                if (old.get("zlo"), old.get("zhi")) != (c.get("zlo"), c.get("zhi")):
                    self.state[s]["armed"] = True              # a new zone is a new setup
                    self.say("%s buy zone moved to %.2f-%.2f, stop %.2f" % (s, c["zlo"], c["zhi"], c["stop"]))
                if "s_zlo" in c and (old.get("s_zlo"), old.get("s_zhi")) != (c.get("s_zlo"), c.get("s_zhi")):
                    self.state[s]["s_armed"] = True
                    self.say("%s sell zone moved to %.2f-%.2f, stop %.2f" % (s, c["s_zlo"], c["s_zhi"], c["s_stop"]))
        self.cfg = new

    def step(self):
        self.reload()
        shorts = self.allow_short()
        for sym, c in self.cfg.items():
            st = self.state[sym]
            tick = mt5.symbol_info_tick(sym)
            if tick is None:
                continue
            bid = tick.bid
            buf = 0.25 * (c["zhi"] - c["zlo"] + 4)            # hysteresis: leave only once clearly outside
            inzone = (c["zlo"] - buf <= bid <= c["zhi"] + buf) if st["inzone"] else (c["zlo"] <= bid <= c["zhi"])
            if inzone != st["inzone"]:
                st["inzone"] = inzone
                self.say("%s price %.2f %s buy zone %.2f-%.2f (live, not a signal until a bar closes)"
                         % (sym, bid, "ENTERED" if inzone else "left", c["zlo"], c["zhi"]))
            m5 = closed(sym, mt5.TIMEFRAME_M5, 3, 300)
            if not len(m5) or m5[-1]["time"] == st["bar"]:
                continue
            b = m5[-1]
            st["bar"] = b["time"]
            o, h, l, cl = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
            body, rng = abs(cl - o), h - l
            # BUY: low reaches the zone, holds above the stop, closes bullish (or a hammer) above floor
            bull = cl > o or (rng > 0 and min(o, cl) - l > 2 * body)
            setup = l <= c["zhi"] and l >= c["stop"] and bull and cl > c["floor"]
            if not st["armed"] and (l > c["zhi"] + (c["zhi"] - c["zlo"]) or cl < c["stop"]):
                st["armed"] = True
                self.say("%s zone reset: the next bullish close in %.2f-%.2f is a new setup" % (sym, c["zlo"], c["zhi"]))
            if setup and not st["armed"]:
                setup = False
                self.say("%s %s bar closed bullish in the zone again: same setup, already reported" % (sym, hm(b["time"])))
            self.say("%s %s bar closed O%.2f H%.2f L%.2f C%.2f %s%s" % (sym, hm(b["time"]), o, h, l, cl,
                     "bull" if bull else "bear", "  -> SETUP" if setup else ""))
            if setup:
                st["armed"] = False
                self.signal(sym, "buy", b["time"], cl, c["stop"], c)
            # SELL, the mirror image: high reaches the sell zone, stays under its stop, closes bearish
            # (or a shooting star) back under the resistance
            if "s_zlo" in c and shorts:
                bear = cl < o or (rng > 0 and h - max(o, cl) > 2 * body)
                sell = h >= c["s_zlo"] and h <= c["s_stop"] and bear and cl < c["s_ceiling"]
                if not st["s_armed"] and (h < c["s_zlo"] - (c["s_zhi"] - c["s_zlo"]) or cl > c["s_stop"]):
                    st["s_armed"] = True
                    self.say("%s sell zone reset: the next bearish close in %.2f-%.2f is a new setup"
                             % (sym, c["s_zlo"], c["s_zhi"]))
                if sell and not st["s_armed"]:
                    sell = False
                    self.say("%s %s bar closed bearish in the sell zone again: same setup, already reported"
                             % (sym, hm(b["time"])))
                if sell:
                    st["s_armed"] = False
                    self.signal(sym, "sell", b["time"], cl, c["s_stop"], c)
            m15 = closed(sym, mt5.TIMEFRAME_M15, 2, 900)
            h1 = closed(sym, mt5.TIMEFRAME_H1, 2, 3600)
            flags = set()
            if len(m15) and c.get("up15") and m15[-1]["close"] > c["up15"]:
                flags.add("15m close %.2f ABOVE %.2f" % (m15[-1]["close"], c["up15"]))
            if len(m15) and c.get("dn15") and m15[-1]["close"] < c["dn15"]:
                flags.add("15m close %.2f BELOW %.2f" % (m15[-1]["close"], c["dn15"]))
            if len(h1) and c.get("dn60") and h1[-1]["close"] < c["dn60"]:
                flags.add("1h close %.2f BELOW %.2f (bearish)" % (h1[-1]["close"], c["dn60"]))
            for f in flags - st["flags"]:
                self.say("LEVEL %s %s" % (sym, f))
            st["flags"] = flags


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--zones", default=None)
    ap.add_argument("--until", default="23:59", help="UTC time to stop")
    a = ap.parse_args()
    hh, mm = map(int, a.until.split(":"))
    end = dt.datetime.now(UTC).replace(hour=hh, minute=mm, second=0, microsecond=0)
    if not mt5.initialize():
        sys.exit("MT5 not running or not logged in: %s" % (mt5.last_error(),))
    w = Watcher(a.zones, echo=True)
    w.say("live watch every 5 s until %s UTC" % a.until)
    while dt.datetime.now(UTC) < end:
        w.step()
        time.sleep(5)
    w.say("%s UTC reached: live watch stopped" % a.until)
    mt5.shutdown()
