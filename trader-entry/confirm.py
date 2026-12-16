"""Do the indicators agree with a buy or a sell right now? Nine checks on MT5's live bars.

    python trader-entry/confirm.py          # the score for a buy and a sell on gold and bitcoin

On each of the 5-minute, 15-minute and 1-hour charts (closed bars):
  EMA    buy: EMA 20 above EMA 50 (the trend points up)          sell: below
  RSI    buy: RSI 14 between 45 and 70 (strength, not exhausted)  sell: between 30 and 55
  MACD   buy: histogram above zero or rising                      sell: below zero or falling
  STOCH  buy: Stochastic %K above its 3-bar average, under 80      sell: below it, above 20
  BOLL   buy: close above the Bollinger middle band (20)            sell: below it

The score is how many of the fifteen agree: 70%+ strong, 45%+ mixed, less weak. It is a second opinion on
the S/R zones and the time machine, never an order.
"""
import sys

import MetaTrader5 as mt5

TFS = (("5m", mt5.TIMEFRAME_M5), ("15m", mt5.TIMEFRAME_M15), ("1h", mt5.TIMEFRAME_H1))


def ema(v, n):
    k, e, out = 2 / (n + 1), v[0], []
    for x in v:
        e += k * (x - e)
        out.append(e)
    return out


def rsi(c, n=14):
    g = l = 0.0
    for a, b in zip(c[-n - 1:-1], c[-n:]):
        d = b - a
        g, l = g + max(d, 0), l + max(-d, 0)
    return 100.0 if l == 0 else 100 - 100 / (1 + g / l)


def checks(sym):
    """{tf: indicator values} from MT5's closed bars."""
    got = {}
    for name, tf in TFS:
        r = mt5.copy_rates_from_pos(sym, tf, 1, 120)
        if r is not None and len(r) >= 60:
            got[name] = [(float(x["high"]), float(x["low"]), float(x["close"])) for x in r]
    return checks_bars(got)


def checks_bars(bars):
    """{tf: indicator values} from {tf: [(high, low, close), ...] oldest first} (the backtest uses this)."""
    out = {}
    for name, _ in TFS:
        r = bars.get(name)
        if not r or len(r) < 60:
            continue
        c = [x[2] for x in r]
        e20, e50 = ema(c, 20), ema(c, 50)
        macd = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
        sig = ema(macd, 9)
        hi = [x[0] for x in r]
        lo = [x[1] for x in r]
        ks = []                                            # Stochastic %K (14) over the last 3 bars
        for i in range(len(c) - 3, len(c)):
            h14, l14 = max(hi[i - 13:i + 1]), min(lo[i - 13:i + 1])
            ks.append(100 * (c[i] - l14) / (h14 - l14) if h14 > l14 else 50)
        mid = sum(c[-20:]) / 20                            # Bollinger middle band (20)
        out[name] = {"ema": 1 if e20[-1] > e50[-1] else -1, "rsi": rsi(c),
                     "hist": macd[-1] - sig[-1], "hist_prev": macd[-2] - sig[-2],
                     "k": ks[-1], "d": sum(ks) / 3, "above_mid": c[-1] > mid}
    return out


def score(sym, side, ch=None):
    """(agreeing checks, total checks, short text like '5m E R M  15m E . M  1h . . M')."""
    ch = ch if ch is not None else checks(sym)
    n = tot = 0
    parts = []
    for name, _ in TFS:
        x = ch.get(name)
        if not x:
            continue
        buy = side == "buy"
        ok = [x["ema"] == (1 if buy else -1),
              (45 <= x["rsi"] <= 70) if buy else (30 <= x["rsi"] <= 55),
              (x["hist"] > 0 or x["hist"] > x["hist_prev"]) if buy else (x["hist"] < 0 or x["hist"] < x["hist_prev"]),
              (x["k"] > x["d"] and x["k"] < 80) if buy else (x["k"] < x["d"] and x["k"] > 20),
              x["above_mid"] if buy else not x["above_mid"]]
        n += sum(ok)
        tot += 5
        parts.append("%s %s" % (name, " ".join(t if o else "." for t, o in zip("ERMSB", ok))))
    return n, tot, "  ".join(parts)


def label(n, tot):
    if not tot:
        return "-"
    return "%d/%d %s" % (n, tot, "strong" if n >= 0.7 * tot else "mixed" if n >= 0.45 * tot else "weak")


if __name__ == "__main__":
    if not mt5.initialize():
        sys.exit("MT5 is not running or not logged in")
    for sym in ("XAUUSDm", "BTCUSDm"):
        ch = checks(sym)
        for side in ("buy", "sell"):
            n, tot, txt = score(sym, side, ch)
            print("%-8s %-4s %-12s %s" % (sym, side, label(n, tot), txt))
