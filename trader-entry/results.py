"""What happened to every setup the watch reported: had you taken it, did it win or lose?

    python trader-entry/results.py          # print the record and write trader/results.csv

Each setup in trader/live_signals.jsonl is entered at its bar's close and followed on MT5's 1-minute
bars until Target 2, the stop, or its market's flat-by (gold 16:55, bitcoin 23:55 New York):

  WIN T2    Target 2 came before the stop                   +2R
  LOSS      the stop came first                              -1R
  FLAT      neither by flat-by: closed there                 the R at that close
  OPEN      neither yet, flat-by still ahead                 the R right now
  t1        whether Target 1 was touched before the stop (the result a Target 1 trader would get: +1R)

A bar that reaches both the stop and a target counts as the stop (the same conservative rule as the
time machine). Prices are MT5 bid bars, with no spread or commission, so real fills are a bit worse.
"""
import csv
import datetime as dt
import json
import os
import sys

import MetaTrader5 as mt5

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from market_stats import ny                         # noqa: E402

UTC = dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIGNALS = os.path.join(ROOT, "trader", "live_signals.jsonl")
OUT = os.path.join(ROOT, "trader", "results.csv")
FLAT_BY = {"XAUUSDm": (16, 55), "BTCUSDm": (23, 55)}


def flat_time(sym, entry_utc):
    """The first flat-by moment after the entry, in UTC."""
    hh, mm = FLAT_BY.get(sym, (15, 55))
    n = ny(entry_utc)
    f = n.replace(hour=hh, minute=mm, second=0, microsecond=0)
    if f <= n:
        f += dt.timedelta(days=1)
    return entry_utc + (f - n)


def bar_time(s):
    """The UTC open time of the setup's 5-minute bar (from 'at' and the bar's HH:MM)."""
    at = dt.datetime.strptime(s["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    hh, mm = map(int, s["bar"].split(":"))
    t = at.replace(hour=hh, minute=mm, second=0)
    return t - dt.timedelta(days=1) if t > at else t


def follow(s, now):
    """One setup's outcome: a dict with result, r, t1, exit_time."""
    sym, side = s["symbol"], s.get("side", "buy")
    entry, stop = float(s["entry"]), float(s["stop"])
    risk = abs(entry - stop)
    sign = 1 if side == "buy" else -1
    t1 = s.get("target_1r") or entry + sign * risk
    t2 = s["target_2r"]
    start = bar_time(s) + dt.timedelta(minutes=5)                # entered at the bar's close
    end = flat_time(sym, start)
    rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, start, min(end, now))
    t1_hit = False
    last = entry
    for x in (rates if rates is not None else []):
        hi, lo, last = float(x["high"]), float(x["low"]), float(x["close"])
        when = dt.datetime.fromtimestamp(int(x["time"]), UTC)
        hit_stop = lo <= stop if side == "buy" else hi >= stop
        if hit_stop:                                             # stop first when a bar has both
            return {"result": "LOSS", "r": -1.0, "t1": t1_hit, "exit": when}
        if (hi >= t1) if side == "buy" else (lo <= t1):
            t1_hit = True
        if (hi >= t2) if side == "buy" else (lo <= t2):
            return {"result": "WIN T2", "r": 2.0, "t1": True, "exit": when}
    r = sign * (last - entry) / risk if risk else 0.0
    return {"result": "FLAT" if now >= end else "OPEN", "r": r, "t1": t1_hit, "exit": min(end, now)}


def record(now=None):
    """[(setup, outcome)] for every reported setup, oldest first; also written to trader/results.csv."""
    now = now or dt.datetime.now(UTC)
    try:
        with open(SIGNALS, encoding="utf-8") as fh:
            sigs = [json.loads(x) for x in fh if x.strip()]
    except (OSError, ValueError):
        return []
    rows = []
    for s in sigs:
        try:
            rows.append((s, follow(s, now)))
        except (KeyError, ValueError, TypeError):
            continue
    tmp = OUT + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["bar_ny", "symbol", "side", "entry", "stop", "target_1", "target_2", "trend", "pred_win_t2",
                    "pred_loss", "result", "r", "target_1_touched", "exit_ny"])
        for s, o in rows:
            w.writerow([ny(bar_time(s)).strftime("%Y-%m-%d %H:%M"), s["symbol"], s.get("side", "buy"), s["entry"],
                        s["stop"], s.get("target_1r", ""), s["target_2r"],
                        {True: "with", False: "against"}.get(s.get("trend"), ""),
                        s.get("win_2r", ""), s.get("loss", ""), o["result"], round(o["r"], 2), o["t1"],
                        ny(o["exit"]).strftime("%Y-%m-%d %H:%M")])
    os.replace(tmp, OUT)
    return rows


def summary(rows):
    """Counts over the finished setups (not OPEN)."""
    done = [o for _, o in rows if o["result"] != "OPEN"]
    n = len(done)
    return {"n": n, "open": len(rows) - n, "win": sum(o["result"] == "WIN T2" for o in done),
            "loss": sum(o["result"] == "LOSS" for o in done), "flat": sum(o["result"] == "FLAT" for o in done),
            "t1": sum(o["t1"] for o in done), "r": sum(o["r"] for o in done)}  # win = Target 2 first


if __name__ == "__main__":
    if not mt5.initialize():
        sys.exit("MT5 is not running or not logged in")
    rows = record()
    for s, o in rows:
        print("%s NY  %-8s %-4s entry %-10s stop %-10s -> %-6s %+.2fR  T1 touched: %s"
              % (ny(bar_time(s)).strftime("%m-%d %H:%M"), s["symbol"], s.get("side", "buy"), s["entry"], s["stop"],
                 o["result"], o["r"], "yes" if o["t1"] else "no"))
    print(summary(rows))
