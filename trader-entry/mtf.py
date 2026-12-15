"""Multi-timeframe read from MT5 5-minute bars: M5, M15, H1, H4, D1.

    python mt5/export_candles.py && python trader-entry/mtf.py XAUUSDm


EMA 20/50/200, RSI 14, MACD 12/26/9, ATR 14, Fibonacci of the last H1 swing,
S/R from H1/H4 pivots, daily pivot points, H1 trendlines, last-candle price action."""
import csv, datetime as dt, sys, time
UTC = dt.timezone.utc

def load(sym):
    now = time.time()
    return [(int(float(r["time"])), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]))
            for r in csv.DictReader(open("trader/mt5/%s-5m.csv" % sym)) if int(float(r["time"])) + 300 <= now]

def resample(bars, mins):
    out = {}
    for t, o, h, l, c in bars:
        k = t // (mins * 60)
        if k not in out: out[k] = [k * mins * 60, o, h, l, c]
        else:
            b = out[k]; b[2] = max(b[2], h); b[3] = min(b[3], l); b[4] = c
    return [tuple(v) for v in out.values()]

def ema_series(v, n):
    k, e, out = 2 / (n + 1), v[0], []
    for x in v:
        e = x * k + e * (1 - k); out.append(e)
    return out

def rsi(c, n=14):
    g = l = 0.0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]; g = (g * (n - 1) + max(d, 0)) / n; l = (l * (n - 1) + max(-d, 0)) / n
    return 100 if l == 0 else 100 - 100 / (1 + g / l)

def macd(c):
    m = [a - b for a, b in zip(ema_series(c, 12), ema_series(c, 26))]
    s = ema_series(m, 9)
    return m[-1], s[-1], m[-1] - s[-1], m[-2] - s[-2]

def atr(b, n=14):
    tr = [max(b[i][2] - b[i][3], abs(b[i][2] - b[i-1][4]), abs(b[i][3] - b[i-1][4])) for i in range(1, len(b))]
    a = sum(tr[:n]) / n
    for x in tr[n:]: a = (a * (n - 1) + x) / n
    return a

def pivots(b, w):
    hi = [(b[i][0], b[i][2]) for i in range(w, len(b) - w) if b[i][2] == max(x[2] for x in b[i-w:i+w+1])]
    lo = [(b[i][0], b[i][3]) for i in range(w, len(b) - w) if b[i][3] == min(x[3] for x in b[i-w:i+w+1])]
    return hi, lo

def candle(b):
    t, o, h, l, c = b; body, rng = abs(c - o), h - l
    if not rng: return "flat"
    tags = ["bull" if c > o else "bear"]
    if body < 0.2 * rng: tags = ["doji"]
    if min(o, c) - l > 2 * body: tags.append("hammer/pin-low")
    if h - max(o, c) > 2 * body: tags.append("shooting-star/pin-high")
    return " ".join(tags)

def hm(t): return dt.datetime.fromtimestamp(t, UTC).strftime("%m-%d %H:%M")

sym = sys.argv[1]
m5 = load(sym); px = m5[-1][4]
tfs = {"M5": m5[-1500:], "M15": resample(m5, 15), "H1": resample(m5, 60), "H4": resample(m5, 240), "D1": resample(m5, 1440)}
print("=== %s  price %.2f  (last closed M5 %s UTC)" % (sym, px, hm(m5[-1][0])))
print("TF    EMA20     EMA50     EMA200    RSI   MACD-hist (prev)   ATR      bias   last candle")
for name, b in tfs.items():
    c = [x[4] for x in b]
    e20, e50 = ema_series(c, 20)[-1], ema_series(c, 50)[-1]
    e200 = ema_series(c, 200)[-1] if len(c) >= 200 else float("nan")
    r = rsi(c); m, s, hist, ph = macd(c); a = atr(b)
    score = (e20 > e50) + (c[-1] > e20) + (hist > 0) + (r > 50) + (len(c) < 200 or c[-1] > e200)
    bias = "BULL" if score >= 4 else "BEAR" if score <= 1 else "mixed"
    print("%-4s %9.2f %9.2f %9.2f  %5.1f  %+8.2f (%+8.2f) %8.2f  %-5s  %s"
          % (name, e20, e50, e200, r, hist, ph, a, bias, candle(b[-1])))
h1 = tfs["H1"]; a1 = atr(h1)
# Fibonacci of the last H1 swing (48 bars)
win = h1[-48:]
ih = max(range(len(win)), key=lambda i: win[i][2]); il = min(range(len(win)), key=lambda i: win[i][3])
H, L = win[ih][2], win[il][3]
up = il < ih   # low came first: an up-swing, retracements are supports
print("Fib of H1 swing %s %.2f -> %s %.2f (%s):" % (hm(win[il][0] if up else win[ih][0]), L if up else H,
      hm(win[ih][0] if up else win[il][0]), H if up else L, "up-swing" if up else "down-swing"))
print("   " + "  ".join("%.1f%% %.2f" % (f * 100, (H - f * (H - L)) if up else (L + f * (H - L)))
                       for f in (0.236, 0.382, 0.5, 0.618, 0.786)))
# S/R: H1 + H4 pivots, clustered within half an H1 ATR
hi1, lo1 = pivots(h1[-240:], 3); hi4, lo4 = pivots(tfs["H4"][-90:], 2)
pts = sorted(p for _, p in hi1 + lo1 + hi4 + lo4); zones = []
for p in pts:
    if zones and p - zones[-1][-1] <= 0.5 * a1: zones[-1].append(p)
    else: zones.append([p])
zones = [(sum(z) / len(z), len(z)) for z in zones]
print("resistance:", ", ".join("%.2f(x%d)" % z for z in sorted([z for z in zones if z[0] > px])[:4]))
print("support:   ", ", ".join("%.2f(x%d)" % z for z in sorted([z for z in zones if z[0] < px], reverse=True)[:4]))
# Daily classic pivots from the previous UTC day
d = tfs["D1"][-2]; P = (d[2] + d[3] + d[4]) / 3
print("daily pivots: S2 %.2f  S1 %.2f  P %.2f  R1 %.2f  R2 %.2f   (prev day H %.2f L %.2f)"
      % (P - (d[2] - d[3]), 2 * P - d[2], P, 2 * P - d[3], P + (d[2] - d[3]), d[2], d[3]))
# H1 trendlines from the last two swing lows / highs
for label, pv in (("H1 support line (swing lows)", lo1), ("H1 resistance line (swing highs)", hi1)):
    if len(pv) >= 2:
        (t1, p1), (t2, p2) = pv[-2], pv[-1]; sl = (p2 - p1) / (t2 - t1); now = p2 + sl * (m5[-1][0] - t2)
        print("%s %s %.2f -> %s %.2f %s, now %.2f (price %+.2f)" % (label, hm(t1), p1, hm(t2), p2,
              "rising" if sl > 0 else "falling", now, px - now))
print("last 4 M15 candles:", " | ".join("%s %s" % (hm(b[0])[6:], candle(b)) for b in tfs["M15"][-4:]))
