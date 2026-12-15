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
live price enters or leaves a buy zone, a pullback-long setup confirms, a sell setup confirms at
resistance (when trader/config.json has "allow_short": true), or a 15m/1h level breaks.
On a setup it only prints a signal: nothing is written, planned or placed. Before any order,
run trader-budget (size) and trader-risk (checks), then give your yes. It never places an order."""
import argparse, datetime as dt, json, os, sys, time
import MetaTrader5 as mt5

UTC = dt.timezone.utc
ap = argparse.ArgumentParser()
ap.add_argument("--zones", default=os.path.join("trader", "live_zones.json"))
ap.add_argument("--until", default="20:30", help="UTC time to stop (20:30 = 15:30 ET in winter)")
args = ap.parse_args()
_h, _m = map(int, args.until.split(":"))
END = dt.datetime.now(UTC).replace(hour=_h, minute=_m, second=0, microsecond=0)
try:
    CFG = json.load(open(args.zones))
except OSError:
    sys.exit("no zones file at %s: write one (see the top of this file)" % args.zones)

try:                                               # sells only when the user allowed them
    ALLOW_SHORT = bool(json.load(open(os.path.join("trader", "config.json"))).get("allow_short"))
except (OSError, ValueError):
    ALLOW_SHORT = False


def say(msg):
    print("%s UTC  %s" % (dt.datetime.now(UTC).strftime("%H:%M:%S"), msg), flush=True)

LOG = os.path.join("trader", "live_signals.jsonl")

def log_signal(**fields):
    """Append one setup to trader/live_signals.jsonl (local, one JSON object per line)."""
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    fields["at"] = dt.datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(fields) + "\n")

def hm(t): return dt.datetime.fromtimestamp(int(t), UTC).strftime("%H:%M")

def closed(sym, tf, n, secs):
    r = mt5.copy_rates_from_pos(sym, tf, 0, n)
    now = time.time()
    return [x for x in r if int(x["time"]) + secs <= now] if r is not None else []

if not mt5.initialize():
    say("MT5 not running or not logged in: %s" % (mt5.last_error(),)); sys.exit(2)
state = {s: {"bar": None, "inzone": False, "flags": set(), "armed": True} for s in CFG}
for s_ in CFG:                                     # don't re-announce a bar already reported
    _b = closed(s_, mt5.TIMEFRAME_M5, 3, 300)
    state[s_]["bar"] = _b[-1]["time"] if len(_b) else None
for s_ in os.environ.get("LIVE_DISARMED", "").split(","):   # symbols whose current setup was already reported
    if s_ in state: state[s_]["armed"] = False
say("live watch on %s every 5 s until %s UTC" % (", ".join(CFG), args.until))
while dt.datetime.now(UTC) < END:
    try:                                           # levels.py moves the zones as the chart changes
        new = json.load(open(args.zones))
    except (OSError, ValueError):
        new = CFG
    for s_, c_ in new.items():
        old = CFG.get(s_, {})
        if s_ not in state:
            state[s_] = {"bar": None, "inzone": False, "flags": set(), "armed": True}
        else:
            if (old.get("zlo"), old.get("zhi")) != (c_.get("zlo"), c_.get("zhi")):
                state[s_]["armed"] = True          # a new zone is a new setup
                say("%s buy zone moved to %.2f-%.2f, stop %.2f" % (s_, c_["zlo"], c_["zhi"], c_["stop"]))
            if "s_zlo" in c_ and (old.get("s_zlo"), old.get("s_zhi")) != (c_.get("s_zlo"), c_.get("s_zhi")):
                state[s_]["s_armed"] = True
                say("%s sell zone moved to %.2f-%.2f, stop %.2f" % (s_, c_["s_zlo"], c_["s_zhi"], c_["s_stop"]))
    CFG = new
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
        # one setup per visit to the zone: re-arm once a bar trades clear above it, or closes under the stop
        if not st["armed"] and (l > c["zhi"] + (c["zhi"] - c["zlo"]) or cl < c["stop"]):
            st["armed"] = True
            say("%s zone reset: the next bullish close in %.2f-%.2f is a new setup" % (sym, c["zlo"], c["zhi"]))
        if setup and not st["armed"]:
            setup = False
            say("%s %s bar closed bullish in the zone again: same setup, already reported" % (sym, hm(b["time"])))
        say("%s %s bar closed O%.2f H%.2f L%.2f C%.2f %s%s" % (sym, hm(b["time"]), o, h, l, cl,
            "bull" if bull else "bear", "  -> SETUP" if setup else ""))
        if setup:
            st["armed"] = False
            risk = cl - c["stop"]
            log_signal(symbol=sym, side="buy", bar=hm(b["time"]), entry=round(cl, 2), stop=c["stop"],
                       target_2r=round(cl + 2 * risk, 2), risk=round(risk, 2))
            say("SETUP %s pullback long: entry %.2f stop %.2f target %.2f (2R, risk %.2f). Signal only: "
                "nothing written or placed. Next: trader-budget, then trader-risk, then your yes."
                % (sym, cl, c["stop"], cl + 2 * risk, risk))
        if "s_zlo" in c and ALLOW_SHORT:
            # SELL, the mirror image: the bar reaches the sell zone, stays under the sell stop,
            # and closes bearish (or as a shooting star) back under the resistance (s_ceiling)
            st.setdefault("s_armed", True)
            bear = cl < o or (rng > 0 and h - max(o, cl) > 2 * body)
            sell = h >= c["s_zlo"] and h <= c["s_stop"] and bear and cl < c["s_ceiling"]
            if not st["s_armed"] and (h < c["s_zlo"] - (c["s_zhi"] - c["s_zlo"]) or cl > c["s_stop"]):
                st["s_armed"] = True
                say("%s sell zone reset: the next bearish close in %.2f-%.2f is a new setup"
                    % (sym, c["s_zlo"], c["s_zhi"]))
            if sell and not st["s_armed"]:
                sell = False
                say("%s %s bar closed bearish in the sell zone again: same setup, already reported" % (sym, hm(b["time"])))
            if sell:
                st["s_armed"] = False
                risk = c["s_stop"] - cl
                log_signal(symbol=sym, side="sell", bar=hm(b["time"]), entry=round(cl, 2), stop=c["s_stop"],
                           target_2r=round(cl - 2 * risk, 2), risk=round(risk, 2))
                say("SETUP %s SELL at resistance: entry %.2f stop %.2f target %.2f (2R, risk %.2f). Signal only: "
                    "nothing written or placed." % (sym, cl, c["s_stop"], cl - 2 * risk, risk))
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
