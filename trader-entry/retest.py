"""Breakout-and-retest finder on 5-minute MT5 bars (long side only). It never places an order.

    python trader-entry/retest.py scan BTCUSDm              # every setup today (UTC day), closed bars only
    python trader-entry/retest.py watch BTCUSDm --until 20:30   # re-export MT5 each bar; plan the first fresh one

The pattern, bar by bar:
  1. Level    the highest high of the LOOKBACK bars before the breakout (a recent swing high).
  2. Breakout a bar CLOSES above the level.
  3. Retest   within WINDOW bars, a bar comes back to the level and holds it (is_retest).
              A close more than TOL under the level first means the breakout failed.
  4. Confirm  within WINDOW bars after the retest, a bar CLOSES above the retest bar's high.
              That close is the entry. The stop goes under the retest bar's low.
Then exit.py writes trader/plan.json with that stop and a 2R target.
"""

import argparse
import csv
import datetime as dt
import os
import subprocess
import sys
import time

UTC = dt.timezone.utc
BAR = 300
EXIT = os.path.join(os.path.expanduser("~"), ".claude", "skills", "trader-exit", "exit.py")


def load_bars(sym, now):
    """Closed 5-minute bars from trader/mt5/SYM-5m.csv: a bar still forming is dropped."""
    path = os.path.join("trader", "mt5", "%s-5m.csv" % sym)
    bars = []
    with open(path, newline="", encoding="utf-8") as fh:
        for row in csv.DictReader(fh):
            t = int(float(row["time"]))
            if t + BAR > now:
                continue
            bars.append({"t": t, "o": float(row["open"]), "h": float(row["high"]),
                         "l": float(row["low"]), "c": float(row["close"])})
    return bars


def atr(bars, i, n=14):
    """Average true range of the n bars before bar i."""
    trs = [max(bars[k]["h"] - bars[k]["l"], abs(bars[k]["h"] - bars[k - 1]["c"]),
               abs(bars[k]["l"] - bars[k - 1]["c"])) for k in range(max(1, i - n), i)]
    return sum(trs) / len(trs)


def is_retest(bar, level, tol):
    """True when this bar comes back to the broken level and holds it.

    bar: {"o","h","l","c"} of one closed 5-minute bar after the breakout.
    level: the price that was broken. tol: how close counts as "at the level", in dollars
    (a quarter of the 5-minute ATR by default, about $50 on bitcoin today).
    """
    touched = bar["l"] <= level + tol          # came back to the level
    not_broken = bar["l"] >= level - 2 * tol   # a dip far through it is a breakdown, not a retest
    held = bar["c"] > level                    # and closed back above: old resistance acting as support
    return touched and not_broken and held


def find_setups(bars, lookback=24, window=6, tol_atr=0.25):
    """Every breakout -> retest -> confirm sequence in bars, oldest first."""
    found, i = [], lookback
    while i < len(bars):
        level = max(b["h"] for b in bars[i - lookback:i])
        if bars[i]["c"] <= level:
            i += 1
            continue
        tol = tol_atr * atr(bars, i)
        setup = None
        for j in range(i + 1, min(i + 1 + window, len(bars))):
            if bars[j]["c"] < level - tol:
                break                                   # back inside: the breakout failed
            if is_retest(bars[j], level, tol):
                for k in range(j + 1, min(j + 1 + window, len(bars))):
                    if bars[k]["c"] < level - tol:
                        break
                    if bars[k]["c"] > bars[j]["h"]:
                        setup = {"level": level, "tol": tol, "breakout": bars[i],
                                 "retest": bars[j], "confirm": bars[k], "k": k}
                        break
                break
        if setup:
            found.append(setup)
            i = setup["k"] + 1                          # one setup at a time: start after its entry
        else:
            i += 1
    return found


def hm(t):
    return dt.datetime.fromtimestamp(t, UTC).strftime("%H:%M")


def describe(s):
    entry, stop = s["confirm"]["c"], s["retest"]["l"]
    return ("level %.2f  breakout %s UTC close %.2f  retest %s low %.2f  confirm %s UTC close %.2f  "
            "-> entry %.2f stop %.2f risk %.2f"
            % (s["level"], hm(s["breakout"]["t"]), s["breakout"]["c"], hm(s["retest"]["t"]),
               s["retest"]["l"], hm(s["confirm"]["t"]), s["confirm"]["c"], entry, stop, entry - stop))


def today(bars, now):
    start = int(dt.datetime.fromtimestamp(now, UTC).replace(hour=0, minute=0, second=0).timestamp())
    return [s for s in find_setups(bars) if s["confirm"]["t"] >= start]


def plan(sym, s):
    """Hand the setup to the Exit Planner: stop under the retest low, 2R target, written to plan.json."""
    cmd = [sys.executable, EXIT, "plan", "--symbol", sym, "--entry", "%.2f" % s["confirm"]["c"],
           "--setup", "level", "--stop", "price:%.2f" % s["retest"]["l"], "--target", "2R", "--write"]
    return subprocess.call(cmd)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["scan", "watch"])
    ap.add_argument("symbol")
    ap.add_argument("--until", default="20:30", help="UTC time to stop watching (20:30 = 15:30 ET in winter)")
    ap.add_argument("--offset", type=int, default=20, help="seconds after each bar closes to check (stagger two watches)")
    a = ap.parse_args()
    if a.cmd == "scan":
        now = int(time.time())
        setups = today(load_bars(a.symbol, now), now)
        for s in setups:
            print(describe(s))
        print("%d setup(s) today. Nothing was placed." % len(setups))
        return 0
    hh, mm = map(int, a.until.split(":"))
    end = int(dt.datetime.now(UTC).replace(hour=hh, minute=mm, second=0).timestamp())
    seen = {s["confirm"]["t"] for s in today(load_bars(a.symbol, int(time.time())), int(time.time()))}
    print("watching %s for a breakout and retest until %s UTC (%d earlier setup(s) ignored)"
          % (a.symbol, a.until, len(seen)), flush=True)
    while True:
        now = int(time.time())
        nxt = (now // BAR + 1) * BAR + a.offset         # a few seconds after the next bar closes
        if nxt > end + 20:
            print("EXPIRED: %s UTC, no fresh breakout and retest" % a.until)
            return 1
        time.sleep(nxt - now)
        if subprocess.call([sys.executable, os.path.join("mt5", "export_candles.py")],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL):
            print("%s UTC  MT5 export failed (is MT5 open and logged in?)" % hm(nxt), flush=True)
            continue
        now = int(time.time())
        bars = load_bars(a.symbol, now)
        fresh = [s for s in today(bars, now) if s["confirm"]["t"] not in seen
                 and s["confirm"]["t"] == bars[-1]["t"]]   # only the bar that just closed: never a late entry
        print("%s UTC  last close %.2f  %s" % (hm(bars[-1]["t"] + BAR), bars[-1]["c"],
                                               "SETUP" if fresh else "no setup"), flush=True)
        if fresh:
            print("TRIGGERED  " + describe(fresh[0]) + "\nNothing was placed.", flush=True)
            plan(a.symbol, fresh[0])
            return 0


if __name__ == "__main__":
    sys.exit(main())
