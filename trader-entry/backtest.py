"""Backtest: the trade window's own rules over months of MT5 history, to see which setups win.

    python trader-entry/backtest.py          # gold and bitcoin, all the 5-minute history MT5 has

It replays every 5-minute bar with the same pieces the live window uses:
  zones      levels.py's S/R (M15, H1 and H4 swing points clustered by one 5-minute ATR), recomputed
             every hour, kept while the level stays the same, two ways side by side:
               strong  the most-touched level in the closest band (what the window uses today)
               near    simply the closest level (more setups, weaker levels)
  setups     live.py's rule: a bar reaches the zone, holds the stop, closes bullish (buy) or bearish
             (sell) back over/under the level; one setup per visit to a zone
  checks     the 1-hour trend (close vs EMA 50), confirm.py's 15 indicator checks, a high-impact US
             release within 30 minutes before / 15 after (MT5 calendar), and the session
  grade      A = with the trend + indicators 70%+ + no news close; B = two of those; C = fewer
             (the live grade also asks the time machine; 10,000 replays per past setup is too slow here)
  outcome    entered at the setup bar's close, followed on 5-minute bars to Target 2, the stop or the
             market's flat-by (gold 16:55, bitcoin 23:55 New York); a bar with both counts as the stop

Results go to trader/backtest.csv (every trade) and trader/backtest.json (the summary). No spread or
commission: real results are somewhat worse. Past results do not promise future ones.
"""
import bisect
import csv
import datetime as dt
import json
import os
import statistics
import sys

import MetaTrader5 as mt5

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import confirm                                      # noqa: E402
import levels                                       # noqa: E402
import news                                         # noqa: E402
from market_stats import ny                         # noqa: E402
from results import flat_time                       # noqa: E402

UTC = dt.timezone.utc
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_CSV = os.path.join(ROOT, "trader", "backtest.csv")
OUT_JSON = os.path.join(ROOT, "trader", "backtest.json")


def session(t_utc):
    """The trading session a moment belongs to, by New York clock."""
    h = ny(t_utc).hour
    if 3 <= h < 8:
        return "London"
    if 8 <= h < 12:
        return "New York"
    if 12 <= h < 17:
        return "NY afternoon"
    return "Asia"


def resample(m5, secs):
    """5-minute bars -> bars of `secs` seconds: [(start, high, low, close)], and their end times."""
    out = {}
    for t, o, h, l, c in m5:
        k = t - t % secs
        if k in out:
            b = out[k]
            b[1], b[2], b[3] = max(b[1], h), min(b[2], l), c
        else:
            out[k] = [k, h, l, c]
    bars = [tuple(out[k]) for k in sorted(out)]
    return bars, [b[0] + secs for b in bars]


def hlc(bars):
    return [(b[1], b[2], b[3]) for b in bars]


def pick_zone(px, a1, a5, zs, how):
    """(buy zone, sell zone, buy band, sell band) for one selection method, or None."""
    below = [z for z in zs if z[0] < px - 0.25 * a5]
    above = [z for z in zs if z[0] > px + 0.25 * a5]
    if not below or not above:
        return None
    nb, na = max(z[0] for z in below), min(z[0] for z in above)
    bband = [z[0] for z in below if z[0] >= nb - 0.75 * a1]
    sband = [z[0] for z in above if z[0] <= na + 0.75 * a1]
    if how == "strong":
        sup = max([z for z in below if z[0] >= nb - 0.75 * a1], key=lambda z: (z[1], z[0]))[0]
        res = max([z for z in above if z[0] <= na + 0.75 * a1], key=lambda z: (z[1], -z[0]))[0]
    else:
        sup, res = nb, na
    buy = {"zlo": sup - 0.5 * a5, "zhi": sup + 0.5 * a5, "floor": sup, "stop": levels.down(sup - 1.5 * a5)}
    sell = {"zlo": res - 0.5 * a5, "zhi": res + 0.5 * a5, "ceil": res, "stop": levels.up(res + 1.5 * a5)}
    return buy, sell, bband, sband


def follow(m5, i, side, entry, stop, t1, t2, end_t):
    """Outcome of a trade entered at bar i's close: (result, r, t1 touched)."""
    risk = abs(entry - stop)
    t1_hit, last = False, entry
    for t, o, h, l, c in m5[i + 1:]:
        if t + 300 > end_t:
            break
        last = c
        if (l <= stop) if side == "buy" else (h >= stop):
            return "LOSS", -1.0, t1_hit
        if (h >= t1) if side == "buy" else (l <= t1):
            t1_hit = True
        if (h >= t2) if side == "buy" else (l <= t2):
            return "WIN T2", 2.0, True
    r = ((last - entry) if side == "buy" else (entry - last)) / risk if risk else 0.0
    return "FLAT", r, t1_hit


def run(sym, cal_high):
    r = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 1, 99000)
    if r is None or len(r) < 5000:
        return []
    m5 = [(int(x["time"]), float(x["open"]), float(x["high"]), float(x["low"]), float(x["close"])) for x in r]
    m15, e15 = resample(m5, 900)
    h1, e1 = resample(m5, 3600)
    h4, e4 = resample(m5, 14400)
    news_t = [t for t in cal_high]
    trades = []
    zone = {"strong": None, "near": None}
    armed = {(m, s): True for m in zone for s in ("buy", "sell")}
    for i in range(300, len(m5)):
        t, o, h, l, c = m5[i]
        tc = t + 300                                       # this bar's close
        if i % 12 == 0:                                    # zones every hour, as in levels.py
            k1, k4, k15 = bisect.bisect_right(e1, tc), bisect.bisect_right(e4, tc), bisect.bisect_right(e15, tc)
            if k1 < 30:
                continue
            H1, H4, M15 = hlc(h1[max(0, k1 - 240):k1]), hlc(h4[max(0, k4 - 90):k4]), hlc(m15[max(0, k15 - 96):k15])
            a1, a5 = levels.atr(H1), levels.atr([(x[2], x[3], x[4]) for x in m5[i - 60:i + 1]])
            zs = levels.zones(levels.pivots(M15, 3) + levels.pivots(H1, 3) + levels.pivots(H4, 2), a5)
            for how in zone:
                z = pick_zone(c, a1, a5, zs, how)
                if not z:
                    continue
                old = zone[how]
                buy, sell, bband, sband = z
                if old:                                    # keep a level while it is the same S/R
                    ob, osl = old[0], old[1]
                    if abs(ob["floor"] - buy["floor"]) <= a5 or (any(abs(ob["floor"] - x) <= a5 for x in bband)
                                                                and ob["floor"] < c):
                        buy = ob
                    if abs(osl["ceil"] - sell["ceil"]) <= a5 or (any(abs(osl["ceil"] - x) <= a5 for x in sband)
                                                                and osl["ceil"] > c):
                        sell = osl
                    if buy is not ob:
                        armed[(how, "buy")] = True
                    if sell is not osl:
                        armed[(how, "sell")] = True
                zone[how] = (buy, sell)
        body, rng = abs(c - o), h - l
        bull = c > o or (rng > 0 and min(o, c) - l > 2 * body)
        bear = c < o or (rng > 0 and h - max(o, c) > 2 * body)
        for how, zz in zone.items():
            if not zz:
                continue
            for side, zn in (("buy", zz[0]), ("sell", zz[1])):
                key = (how, side)
                if side == "buy":
                    hit = l <= zn["zhi"] and l >= zn["stop"] and bull and c > zn["floor"]
                    reset = l > zn["zhi"] + (zn["zhi"] - zn["zlo"]) or c < zn["stop"]
                else:
                    hit = h >= zn["zlo"] and h <= zn["stop"] and bear and c < zn["ceil"]
                    reset = h < zn["zlo"] - (zn["zhi"] - zn["zlo"]) or c > zn["stop"]
                if not armed[key] and reset:
                    armed[key] = True
                if not (hit and armed[key]):
                    continue
                armed[key] = False
                entry, stop = c, zn["stop"]
                risk = abs(entry - stop)
                if risk <= 0:
                    continue
                sign = 1 if side == "buy" else -1
                t1, t2 = entry + sign * risk, entry + sign * 2 * risk
                # the checks, as of this bar's close
                k1, k15 = bisect.bisect_right(e1, tc), bisect.bisect_right(e15, tc)
                h1c = [b[3] for b in h1[max(0, k1 - 120):k1]]
                trend_up = len(h1c) >= 50 and h1c[-1] > levels.ema(h1c, 50)
                ch = confirm.checks_bars({"5m": [(x[2], x[3], x[4]) for x in m5[i - 119:i + 1]],
                                          "15m": hlc(m15[max(0, k15 - 120):k15]), "1h": hlc(h1[max(0, k1 - 120):k1])})
                n, tot, _ = confirm.score(sym, side, ch)
                when = dt.datetime.fromtimestamp(tc, UTC)
                j = bisect.bisect_left(news_t, when - dt.timedelta(minutes=15))
                hot = j < len(news_t) and news_t[j] <= when + dt.timedelta(minutes=30)
                with_trend = trend_up == (side == "buy")
                good = sum([with_trend, tot and n >= 0.7 * tot, not hot])
                grade = "A" if good == 3 else "B" if good == 2 else "C"
                res, rr, t1_hit = follow(m5, i, side, entry, stop, t1, t2, flat_time(sym, when).timestamp())
                trades.append({"symbol": sym, "method": how, "side": side, "time_ny": ny(when).strftime("%Y-%m-%d %H:%M"),
                               "session": session(when), "grade": grade, "trend": "with" if with_trend else "against",
                               "score": "%d/%d" % (n, tot), "news": hot, "entry": round(entry, 2),
                               "stop": round(stop, 2), "result": res, "r_t2": round(rr, 2), "t1": t1_hit,
                               "r_t1": 1.0 if t1_hit else (-1.0 if res == "LOSS" else round(max(-1.0, min(1.0, rr)), 2))})
    return trades


def stats(rows):
    n = len(rows)
    if not n:
        return None
    return {"n": n, "t1": round(100 * sum(r["t1"] for r in rows) / n), "t2": round(100 * sum(r["result"] == "WIN T2" for r in rows) / n),
            "stop": round(100 * sum(r["result"] == "LOSS" for r in rows) / n),
            "avg_r_t2": round(statistics.mean(r["r_t2"] for r in rows), 2),
            "avg_r_t1": round(statistics.mean(r["r_t1"] for r in rows), 2)}


def summary(trades):
    out = {}
    for name, key in (("grade", "grade"), ("session", "session"), ("side", "side"), ("trend", "trend")):
        for m in ("strong", "near"):
            for sym in ("XAUUSDm", "BTCUSDm", "all"):
                rows = [t for t in trades if t["method"] == m and (sym == "all" or t["symbol"] == sym)]
                for v in sorted({t[key] for t in rows}):
                    s = stats([t for t in rows if t[key] == v])
                    if s:
                        out.setdefault(name, []).append(dict(method=m, symbol=sym, value=v, **s))
    for m in ("strong", "near"):
        for sym in ("XAUUSDm", "BTCUSDm", "all"):
            s = stats([t for t in trades if t["method"] == m and (sym == "all" or t["symbol"] == sym)])
            if s:
                out.setdefault("total", []).append(dict(method=m, symbol=sym, value="all", **s))
    return out


if __name__ == "__main__":
    if not mt5.initialize():
        sys.exit("MT5 is not running or not logged in")
    cal = news.mt5_calendar(max_age_h=24 * 30) or []
    high = sorted(t for t, imp, *_ in cal if imp == "High")
    trades = []
    for sym in ("XAUUSDm", "BTCUSDm"):
        got = run(sym, high)
        print(sym, len(got), "setups", file=sys.stderr)
        trades += got
    if not trades:
        sys.exit("no setups found")
    with open(OUT_CSV, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(trades[0]))
        w.writeheader()
        w.writerows(trades)
    summ = summary(trades)
    first = min(t["time_ny"] for t in trades)
    summ["meta"] = {"from": first, "to": max(t["time_ny"] for t in trades), "trades": len(trades),
                    "made": dt.datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")}
    with open(OUT_JSON, "w", encoding="utf-8") as fh:
        json.dump(summ, fh, indent=1)
    print("from", first, "to", summ["meta"]["to"], "|", len(trades), "trades")
    print("%-7s %-8s %-6s %-13s %5s %5s %5s %5s %8s %8s" % ("method", "symbol", "by", "value", "n", "T1%", "T2%",
                                                          "stop%", "avgR T2", "avgR T1"))
    for name in ("total", "grade", "session", "side", "trend"):
        for s in summ.get(name, []):
            print("%-7s %-8s %-6s %-13s %5d %5d %5d %5d %8.2f %8.2f" % (s["method"], s["symbol"], name[:6], s["value"],
                  s["n"], s["t1"], s["t2"], s["stop"], s["avg_r_t2"], s["avg_r_t1"]))
