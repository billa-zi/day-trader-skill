"""Live 5-second market watch for gold and bitcoin straight from MT5.

    python trader-entry/live.py                     # zones from trader/live_zones.json, until 20:30 UTC
    python trader-entry/live.py --until 21:00 --zones my_zones.json

trader/live_zones.json, one entry per symbol (prices from your own chart read):
    {"XAUUSDm": {"zlo": 3711, "zhi": 3715, "floor": 3711, "stop": 3706.5,
                 "up15": 3727.3, "dn15": 3706, "dn60": null}}
  zlo-zhi   the buy zone; a closed 5m bar whose low reaches it and that closes bullish above
            floor is a pullback-long setup, entered at that close
  stop      the stop for that setup (target is 2R); up15 / dn15 / dn60 are 15m and 1h closes to flag

Prints a line only when something changes: a 5-minute bar closes (one summary per symbol),
live price enters or leaves a buy zone, a pullback-long setup confirms, or a 15m/1h level breaks.
On a setup it runs exit.py to write trader/plan.json. It never places an order."""
import argparse, datetime as dt, json, os, subprocess, sys, time
import MetaTrader5 as mt5

UTC = dt.timezone.utc
ap = argparse.ArgumentParser()
ap.add_argument("--zones", default=os.path.join("trader", "live_zones.json"))
ap.add_argument("--until", default="20:30", help="UTC time to stop (20:30 = 15:30 ET in winter)")
args = ap.parse_args()
_h, _m = map(int, args.until.split(":"))
END = dt.datetime.now(UTC).replace(hour=_h, minute=_m, second=0, microsecond=0)
EXIT = os.path.join(os.path.expanduser("~"), ".claude", "skills", "trader-exit", "exit.py")
try:
    CFG = json.load(open(args.zones))
except OSError:
    sys.exit("no zones file at %s: write one (see the top of this file)" % args.zones)

def say(msg):
    print("%s UTC  %s" % (dt.datetime.now(UTC).strftime("%H:%M:%S"), msg), flush=True)

def hm(t): return dt.datetime.fromtimestamp(int(t), UTC).strftime("%H:%M")

def closed(sym, tf, n, secs):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    now = time.time()
    return [x for x in r if int(x["time"]) + secs <= now] if r is not None else []

if not mt5.initialize():
    say("MT5 not running or not logged in: %s" % (mt5.last_error(),)); sys.exit(2)
state = {s: {"bar": None, "inzone": False, "flags": set()} for s in CFG}
for s_ in CFG:                                     # don't re-announce a bar already reported
    _b = closed(s_, mt5.TIMEFRAME_M5, 3, 300)
    state[s_]["bar"] = _b[-1]["time"] if len(_b) else None
say("live watch on %s every 5 s until %s UTC" % (", ".join(CFG), args.until))
while dt.datetime.now(UTC) < END:
    for sym, c in CFG.items():
        st = state[sym]
        tick = mt5.symbol_info_tick(sym)
        if tick is None:
            continue
        bid = tick.bid
        buf = 0.25 * (c["zhi"] - c["zlo"] + 4)        # hysteresis: leave only once clearly outside
        inzone = (c["zlo"] - buf <= bid <= c["zhi"] + buf) if st["inzone"] else (c["zlo"] <= bid <= c["zhi"])
        if inzone != st["inzone"]:
            st["inzone"] = inzone
            say("%s price %.2f %s buy zone %.2f-%.2f (live, not a signal until a bar closes)"
                % (sym, bid, "ENTERED" if inzone else "left", c["zlo"], c["zhi"]))
        m5 = closed(sym, mt5.TIMEFRAME_M5, 3, 300)
        if not len(m5) or m5[-1]["time"] == st["bar"]:
            continue
        b = m5[-1]; st["bar"] = b["time"]
        o, h, l, cl = float(b["open"]), float(b["high"]), float(b["low"]), float(b["close"])
        body, rng = abs(cl - o), h - l
        bull = cl > o or (rng > 0 and min(o, cl) - l > 2 * body)
        setup = l <= c["zhi"] and l >= c["stop"] and bull and cl > c["floor"]
        say("%s %s bar closed O%.2f H%.2f L%.2f C%.2f %s%s" % (sym, hm(b["time"]), o, h, l, cl,
            "bull" if bull else "bear", "  -> SETUP" if setup else ""))
        if setup:
            risk = cl - c["stop"]
            say("SETUP %s pullback long: entry %.2f stop %.2f target %.2f (2R, risk %.2f). Nothing placed."
                % (sym, cl, c["stop"], cl + 2 * risk, risk))
            subprocess.call([sys.executable, EXIT, "plan", "--symbol", sym, "--entry", "%.2f" % cl,
                             "--setup", "level", "--stop", "price:%.2f" % c["stop"], "--target", "2R", "--write"])
        m15 = closed(sym, mt5.TIMEFRAME_M15, 2, 900); h1 = closed(sym, mt5.TIMEFRAME_H1, 2, 3600)
        flags = set()
        if len(m15) and m15[-1]["close"] > c["up15"]: flags.add("15m close %.2f ABOVE %.2f" % (m15[-1]["close"], c["up15"]))
        if len(m15) and c["dn15"] and m15[-1]["close"] < c["dn15"]: flags.add("15m close %.2f BELOW %.2f" % (m15[-1]["close"], c["dn15"]))
        if len(h1) and c["dn60"] and h1[-1]["close"] < c["dn60"]: flags.add("1h close %.2f BELOW %.2f (bearish)" % (h1[-1]["close"], c["dn60"]))
        for f in flags - st["flags"]:
            say("LEVEL %s %s" % (sym, f))
        st["flags"] = flags
    time.sleep(5)
say("%s UTC reached: live watch stopped" % args.until)
mt5.shutdown()
