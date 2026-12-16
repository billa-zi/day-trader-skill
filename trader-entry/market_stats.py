"""Numbers from MT5's own 5-minute bars for the trade window: volume and volatility now, the hour-by-
hour heat map, and how gold and bitcoin moved at a news release's clock time in the past.

    python trader-entry/market_stats.py          # print all three for gold and bitcoin

Volume. Exness is a CFD broker: there is no exchange and so no real traded volume. MT5's volume for
XAUUSDm and BTCUSDm is TICK volume, the number of price changes in the bar. It rises and falls with
real activity, so it is used here as the measure, always against the same time of day (gold at
03:00 New York is always quieter than at 08:30).

  volume x      the last closed bar's ticks / the average ticks of that same 5-minute slot over the
                last 20 sessions. HIGH from 1.8x, LOW under 0.5x.
  volatility x  the last 12 bars' average range (high-low) / the average range of the same twelve
                slots over the last 20 sessions. HIGH from 1.6x, LOW under 0.6x.

Flow. Buying vs selling pressure: of the tick volume in the last 15 (and 60) closed 1-minute
candles, the share in candles that closed up (buyers in charge) and down (sellers in charge).

Heat map. Average 5-minute range (dollars) by New York hour and weekday over the last 40 days,
and the share of those hours that closed up.

News reaction. For a release at, say, 8:30 AM New York: on each of the last 40 weekdays, the move
from the open of the 8:30 bar to the close 30 minutes later. Up % and down %, and the median size.
This is the same clock time, not the same release: most US releases come out at 8:30 or 10:00, so
it says how that half hour usually behaves, not what this report will do.
"""
import datetime as dt
import statistics
import sys

import MetaTrader5 as mt5

UTC = dt.timezone.utc
VOL_HIGH, VOL_LOW = 1.8, 0.5
VLT_HIGH, VLT_LOW = 1.6, 0.6


def ny(t):
    """UTC -> New York (EDT from the 2nd Sunday of March to the 1st Sunday of November)."""
    y = t.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=UTC); mar += dt.timedelta(days=(6 - mar.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 6, tzinfo=UTC); nov += dt.timedelta(days=(6 - nov.weekday()) % 7)
    return t + dt.timedelta(hours=-4 if mar <= t < nov else -5)


def bars(sym, n):
    """The last n CLOSED 5-minute bars as (ny_time, open, high, low, close, ticks), oldest first."""
    r = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 1, n)
    if r is None:
        return []
    return [(ny(dt.datetime.fromtimestamp(int(x["time"]), UTC)), float(x["open"]), float(x["high"]),
             float(x["low"]), float(x["close"]), int(x["tick_volume"])) for x in r]


def label(x, hi, lo):
    return "HIGH" if x >= hi else "LOW" if x <= lo else "normal"


def volume_volatility(sym):
    """{'volume': x, 'vol_label', 'volatility': x, 'vlt_label', 'ticks', 'avg_ticks'} or None."""
    b = bars(sym, 288 * 22)
    if len(b) < 300:
        return None
    last = b[-1]
    slot = (last[0].hour, last[0].minute)
    same = [x[5] for x in b[:-1] if (x[0].hour, x[0].minute) == slot][-20:]
    recent = b[-12:]
    slots = {(x[0].hour, x[0].minute) for x in recent}
    past = [x[2] - x[3] for x in b[:-12] if (x[0].hour, x[0].minute) in slots][-20 * 12:]
    if not same or not past:
        return None
    vol = last[5] / max(1.0, statistics.mean(same))
    vlt = statistics.mean(x[2] - x[3] for x in recent) / max(1e-9, statistics.mean(past))
    return {"volume": vol, "vol_label": label(vol, VOL_HIGH, VOL_LOW), "volatility": vlt,
            "vlt_label": label(vlt, VLT_HIGH, VLT_LOW), "ticks": last[5], "avg_ticks": statistics.mean(same),
            "bar": last[0].strftime("%H:%M")}


def flow(sym, minutes=15):
    """Buying vs selling pressure: the tick volume of the last `minutes` CLOSED 1-minute candles that
    closed up (buyers) against those that closed down (sellers). {'buy': share, 'sell': share,
    'buy_ticks', 'sell_ticks'} or None. Like the volume, a proxy: a CFD has no real buy/sell tape."""
    r = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M1, 1, minutes)
    if r is None or not len(r):
        return None
    up = sum(int(x["tick_volume"]) for x in r if x["close"] > x["open"])
    dn = sum(int(x["tick_volume"]) for x in r if x["close"] < x["open"])
    if up + dn == 0:
        return None
    return {"buy": up / (up + dn), "sell": dn / (up + dn), "buy_ticks": up, "sell_ticks": dn}


def release_reaction(sym, releases, span_min=30):
    """How sym moved in the span_min minutes after each past release of one report.
    releases: [(utc time, actual, forecast)]. Returns {'up', 'down', 'median', 'n', 'beat_up', 'beat_n',
    'miss_up', 'miss_n'} (beat = actual above forecast) or None with under 4 usable releases."""
    moves = []
    for t, act, fc in releases:
        r = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M5, t - dt.timedelta(minutes=1),
                                 t + dt.timedelta(minutes=span_min - 1))
        if r is None or len(r) < 2:
            continue
        mv = float(r[-1]["close"]) - float(r[0]["open"])
        moves.append((mv, None if act is None or fc is None or act == fc else act > fc))
    if len(moves) < 4:
        return None
    beat = [m for m, b in moves if b is True]
    miss = [m for m, b in moves if b is False]
    ups = [m for m, _ in moves if m > 0]
    dns = [-m for m, _ in moves if m < 0]
    return {"up": sum(m > 0 for m, _ in moves) / len(moves), "down": sum(m < 0 for m, _ in moves) / len(moves),
            "median": statistics.median(abs(m) for m, _ in moves), "n": len(moves),
            "up_size": statistics.median(ups) if ups else 0.0, "down_size": statistics.median(dns) if dns else 0.0,
            "up_max": max(ups) if ups else 0.0, "down_max": max(dns) if dns else 0.0,
            "beat_up": (sum(m > 0 for m in beat) / len(beat)) if beat else None, "beat_n": len(beat),
            "miss_up": (sum(m > 0 for m in miss) / len(miss)) if miss else None, "miss_n": len(miss)}


def heatmap(sym, days=40):
    """{(weekday, hour): (avg range, up share, bars)} in New York time."""
    cells = {}
    for t, o, h, l, c, _ in bars(sym, 288 * days):
        cells.setdefault((t.weekday(), t.hour), []).append((h - l, c > o))
    return {k: (statistics.mean(r for r, _ in v), sum(u for _, u in v) / len(v), len(v)) for k, v in cells.items()}


def news_reaction(sym, hour, minute, days=40, span=6):
    """The move from the HH:MM bar's open to the close `span` bars later, on past weekdays:
    {'up': share, 'down': share, 'median': median absolute move, 'n': days} or None."""
    b = bars(sym, 288 * (days + 15))
    moves = []
    for i, x in enumerate(b[:-span]):
        if x[0].weekday() < 5 and (x[0].hour, x[0].minute) == (hour, minute):
            moves.append(b[i + span - 1][4] - x[1])
    moves = moves[-days:]
    if len(moves) < 5:
        return None
    return {"up": sum(m > 0 for m in moves) / len(moves), "down": sum(m < 0 for m in moves) / len(moves),
            "median": statistics.median(abs(m) for m in moves), "n": len(moves)}


if __name__ == "__main__":
    if not mt5.initialize():
        sys.exit("MT5 is not running or not logged in")
    for sym in ("XAUUSDm", "BTCUSDm"):
        print(sym, "volume/volatility:", volume_volatility(sym))
        print(sym, "flow 15m:", flow(sym, 15), " 60m:", flow(sym, 60))
        r = news_reaction(sym, 8, 30)
        print(sym, "8:30 AM New York, next 30 min:", r)
        hm = heatmap(sym)
        top = sorted(hm.items(), key=lambda kv: -kv[1][0])[:5]
        print(sym, "busiest hours (weekday, NY hour) -> avg 5m range:",
              [(k, round(v[0], 2)) for k, v in top])
