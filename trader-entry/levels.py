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

It never touches an entry whose status is "open": once you are in a trade, its entry and stop stay
as they are (a stop is never moved further away). Long side only, like the rest of the pack.
"""
import json
import math
import os
import sys

import MetaTrader5 as mt5

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
SYMBOLS = ("XAUUSDm", "BTCUSDm")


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


def compute(sym):
    """The new levels for one symbol, or None without data."""
    tick = mt5.symbol_info_tick(sym)
    h1, h4, m5 = bars(sym, mt5.TIMEFRAME_H1, 240), bars(sym, mt5.TIMEFRAME_H4, 90), bars(sym, mt5.TIMEFRAME_M5, 60)
    m15 = bars(sym, mt5.TIMEFRAME_M15, 96)                # today's swings, which H1 has not confirmed yet
    if not tick or not tick.bid or len(h1) < 20 or len(m5) < 15:
        return None
    px, a1, a5 = tick.bid, atr(h1), atr(m5)
    zs = zones(pivots(m15, 3) + pivots(h1, 3) + pivots(h4, 2), a5)
    below = [z for z in zs if z[0] < px - 0.25 * a5]
    above = [z for z in zs if z[0] > px + 0.25 * a5]
    if not below:
        return None
    # the closest band under the price (within 3/4 of an H1 ATR of the nearest), most touches wins
    near = max(z[0] for z in below)
    band = [z for z in below if z[0] >= near - 0.75 * a1]
    sup = max(band, key=lambda z: (z[1], z[0]))[0]
    zlo, zhi = round(sup - 0.5 * a5, 2), round(sup + 0.5 * a5, 2)
    stop = down(zlo - a5)
    res = min(z[0] for z in above) if above else None
    entry = zhi
    risk = entry - stop
    return {
        "price": round(px, 2), "support": round(sup, 2), "resistance": round(res, 2) if res else None,
        "zone": {"zlo": zlo, "zhi": zhi, "floor": round(sup, 2), "stop": stop,
                 "up15": round(res, 2) if res else round(px + 3 * a1, 2), "dn15": round(zlo, 2), "dn60": None},
        "watch": {"status": "watch", "entry": entry, "stop": stop,
                  "targets": [round(entry + risk, 2), round(entry + 2 * risk, 2)], "flat_by": "15:55",
                  "note": "auto: bullish close in %.2f-%.2f (support %.2f)" % (zlo, zhi, sup)},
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
            zf[sym] = lv["zone"]
            if ef.get(sym, {}).get("status") != "open":          # an open trade is never changed
                ef[sym] = lv["watch"]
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
