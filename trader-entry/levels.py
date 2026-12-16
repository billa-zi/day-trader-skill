"""Fresh buy zones and planned (watch) entries from the live chart, for gold and bitcoin.

    python trader-entry/levels.py           # print the new levels
    python trader-entry/levels.py --write   # also write trader/live_zones.json and the watch rows of
                                            # trader/entries.json

For each symbol, from MT5:
  support     the nearest S/R zone UNDER the price: swing highs and lows (pivots) of the M15, H1 and
              H4 bars, clustered within half an H1 ATR, the most-touched cluster in the closest band
  buy zone    support +- half a 5-minute ATR (zlo-zhi); floor = support (a setup must close above it)
  stop        a full 5-minute ATR under the zone, rounded down to the cent
  up15        the nearest S/R zone ABOVE the price (a 15m close over it is flagged)
  watch entry entry at the top of the zone, that stop, targets at 1R and 2R
  SELL, the mirror image at the nearest resistance ABOVE the price: sell zone resistance +- half a
              5-minute ATR (s_zlo-s_zhi, s_ceiling = resistance), stop a full ATR over it (s_stop),
              entry at the bottom of the zone, targets 1R and 2R under it. trader/entries.json gets
              a buy row "SYMBOL" and a sell row "SYMBOL:sell". Sells need "allow_short": true.

It never touches an entry whose status is "open": once you are in a trade, its entry and stop stay
as they are (a stop is never moved further away).
"""
import json
import math
import os
import sys
import time

import MetaTrader5 as mt5

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import confirm                                      # noqa: E402 - EMA / RSI / MACD second opinion

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
SYMBOLS = ("XAUUSDm", "BTCUSDm")
# out by this New York time, inside each market's own day: gold's Exness day ends at 17:00 New York,
# bitcoin never closes (the time machine replays it midnight to midnight)
FLAT_BY = {"XAUUSDm": "16:55", "BTCUSDm": "23:55"}
STICK = 1.0          # a level within this many 5-minute ATRs of the old one is the same level


def bars(sym, tf, n):
    r = mt5.copy_rates_from_pos(sym, tf, 1, n)          # closed bars only
    return [(float(x["high"]), float(x["low"]), float(x["close"])) for x in r] if r is not None else []


def atr(b, n=14):
    tr = [max(b[i][0] - b[i][1], abs(b[i][0] - b[i - 1][2]), abs(b[i][1] - b[i - 1][2])) for i in range(1, len(b))]
    if len(tr) < n:
        return sum(tr) / max(1, len(tr))
    a = sum(tr[:n]) / n
    for x in tr[n:]:
        a = (a * (n - 1) + x) / n
    return a


def pivots(b, w):
    pts = []
    for i in range(w, len(b) - w):
        if b[i][0] == max(x[0] for x in b[i - w:i + w + 1]):
            pts.append(b[i][0])
        if b[i][1] == min(x[1] for x in b[i - w:i + w + 1]):
            pts.append(b[i][1])
    return pts


def zones(points, width):
    """Cluster prices: a cluster never spans more than width from its lowest point."""
    out = []
    for p in sorted(points):
        if out and p - out[-1][0] <= width:
            out[-1].append(p)
        else:
            out.append([p])
    return [(sum(z) / len(z), len(z)) for z in out]


def down(x):
    return math.floor(x * 100) / 100


def ema(xs, n):
    k, e = 2 / (n + 1), xs[0]
    for x in xs[1:]:
        e += k * (x - e)
    return e


def up(x):
    return math.ceil(x * 100) / 100


def compute(sym):
    """The new levels for one symbol, or None without data."""
    tick = mt5.symbol_info_tick(sym)
    h1, h4, m5 = bars(sym, mt5.TIMEFRAME_H1, 240), bars(sym, mt5.TIMEFRAME_H4, 90), bars(sym, mt5.TIMEFRAME_M5, 60)
    m15 = bars(sym, mt5.TIMEFRAME_M15, 96)                # today's swings, which H1 has not confirmed yet
    if not tick or not tick.bid or len(h1) < 20 or len(m5) < 15:
        return None
    px, a1, a5 = tick.bid, atr(h1), atr(m5)
    e50 = ema([x[2] for x in h1], 50)
    trend = "up" if h1[-1][2] > e50 else "down"           # the 1-hour trend: last close vs its 50 EMA
    zs = zones(pivots(m15, 3) + pivots(h1, 3) + pivots(h4, 2), a5)
    below = [z for z in zs if z[0] < px - 0.25 * a5]
    above = [z for z in zs if z[0] > px + 0.25 * a5]
    if not below or not above:
        return None
    # the closest band on each side (within 3/4 of an H1 ATR of the nearest level), most touches wins
    near = max(z[0] for z in below)
    buy_band = [z for z in below if z[0] >= near - 0.75 * a1]        # the closest levels under the price
    sup = max(buy_band, key=lambda z: (z[1], z[0]))[0]
    near = min(z[0] for z in above)
    sell_band = [z for z in above if z[0] <= near + 0.75 * a1]       # the closest levels over the price
    res = max(sell_band, key=lambda z: (z[1], -z[0]))[0]
    # BUY: a bullish close back above support; stop a full 5-minute ATR under the zone
    zlo, zhi = round(sup - 0.5 * a5, 2), round(sup + 0.5 * a5, 2)
    stop = down(zlo - a5)
    risk = zhi - stop
    # SELL: a bearish close back under resistance; stop a full 5-minute ATR over the zone
    szlo, szhi = round(res - 0.5 * a5, 2), round(res + 0.5 * a5, 2)
    sstop = up(szhi + a5)
    srisk = sstop - szlo
    return {
        "price": round(px, 2), "support": round(sup, 2), "resistance": round(res, 2), "trend": trend,
        "atr5": round(a5, 2),
        "below": [round(z[0], 2) for z in buy_band], "above": [round(z[0], 2) for z in sell_band],
        "zone": {"zlo": zlo, "zhi": zhi, "floor": round(sup, 2), "stop": stop,
                 "s_zlo": szlo, "s_zhi": szhi, "s_ceiling": round(res, 2), "s_stop": sstop,
                 "up15": round(res, 2), "dn15": round(zlo, 2), "dn60": None, "trend": trend},
        "buy": {"side": "buy", "status": "watch", "entry": zhi, "stop": stop,
                "targets": [round(zhi + risk, 2), round(zhi + 2 * risk, 2)], "flat_by": FLAT_BY[sym],
                "trend": "with" if trend == "up" else "against",
                "note": "auto: bullish close in %.2f-%.2f (support %.2f)" % (zlo, zhi, sup)},
        "sell": {"side": "sell", "status": "watch", "entry": szlo, "stop": sstop,
                 "targets": [round(szlo - srisk, 2), round(szlo - 2 * srisk, 2)], "flat_by": FLAT_BY[sym],
                 "trend": "with" if trend == "down" else "against",
                 "note": "auto: bearish close in %.2f-%.2f (resistance %.2f)" % (szlo, szhi, res)},
    }


def update(write=False):
    """Compute every symbol; with write, save the zones and replace only the watch rows."""
    out = {}
    for sym in SYMBOLS:
        lv = compute(sym)
        if lv:
            out[sym] = lv
    if write and out:
        zpath, epath = os.path.join(TRADER, "live_zones.json"), os.path.join(TRADER, "entries.json")
        try:
            zf = json.load(open(zpath, encoding="utf-8"))
        except (OSError, ValueError):
            zf = {}
        try:
            ef = json.load(open(epath, encoding="utf-8"))
        except (OSError, ValueError):
            ef = {}
        for sym, lv in out.items():
            ch = confirm.checks(sym)                         # the indicators, once per symbol
            for side in ("buy", "sell"):
                n, tot, txt = confirm.score(sym, side, ch)
                lv[side + "_tools"] = {"tools": confirm.label(n, tot), "tools_n": n, "tools_detail": txt}
            old, z, keep = zf.get(sym, {}), lv["zone"], STICK * lv["atr5"]
            # a zone stays put while its level is the same S/R (within STICK 5-minute ATRs), so it
            # does not drift with every bar's ATR, and the one-setup-per-visit rule keeps working
            # ...and also while the old level is still one of the CLOSEST S/R levels on its side (the band
            # the choice is made from): two levels of about equal strength must not take turns every
            # minute, but once the price moves on and the band changes, the zone moves with it
            def alive(level, side):
                return level is not None and any(abs(level - x) <= keep for x in lv[side])
            if old.get("floor") is not None and (abs(old["floor"] - z["floor"]) <= keep
                                                 or (alive(old["floor"], "below") and old["floor"] < lv["price"])):
                for k in ("zlo", "zhi", "floor", "stop", "dn15"):
                    z[k] = old[k]
                lv["buy"] = dict(lv["buy"], note="auto: bullish close in %.2f-%.2f (support %.2f)"
                                 % (old["zlo"], old["zhi"], old["floor"]), entry=old["zhi"], stop=old["stop"],
                                 targets=[round(old["zhi"] + (old["zhi"] - old["stop"]) * r, 2) for r in (1, 2)])
            if old.get("s_ceiling") is not None and (abs(old["s_ceiling"] - z["s_ceiling"]) <= keep
                                                     or (alive(old["s_ceiling"], "above")
                                                         and old["s_ceiling"] > lv["price"])):
                for k in ("s_zlo", "s_zhi", "s_ceiling", "s_stop", "up15"):
                    z[k] = old[k]
                lv["sell"] = dict(lv["sell"], note="auto: bearish close in %.2f-%.2f (resistance %.2f)"
                                  % (old["s_zlo"], old["s_zhi"], old["s_ceiling"]), entry=old["s_zlo"], stop=old["s_stop"],
                                  targets=[round(old["s_zlo"] - (old["s_stop"] - old["s_zlo"]) * r, 2) for r in (1, 2)])
            zf[sym] = z
            for row, side in ((sym, "buy"), (sym + ":sell", "sell")):   # one buy row, one sell row
                prev = ef.get(row, {})
                if prev.get("status") != "open":                       # an open trade is never changed
                    new = dict(lv[side], **lv[side + "_tools"])
                    same = (prev.get("entry"), prev.get("stop")) == (new["entry"], new["stop"])
                    # when this entry was first given: kept while it stays the same, reset when it moves
                    new["since"] = prev.get("since") if same and prev.get("since") else \
                        time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
                    ef[row] = new
        for path, data in ((zpath, zf), (epath, ef)):
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, path)                                # never a half-written file
    return out


if __name__ == "__main__":
    if not mt5.initialize():
        sys.exit("MT5 is not running or not logged in")
    for sym, lv in update(write="--write" in sys.argv).items():
        print(sym, json.dumps(lv))
