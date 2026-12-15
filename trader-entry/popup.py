"""Trade window: an always-on-top window with live MT5 prices, your exit plan and every new signal.
It pops up a message (with a beep) the moment something needs you. It never places or closes a trade.

    pythonw trader-entry/popup.py          (no console window; runs until you close it)

It reads MT5 every tick (4 times a second) and the files every 5 seconds:
  MT5                        live bid and ask for every symbol in trader/live_zones.json
  trader/live_signals.jsonl  new setups written by trader-entry/live.py  -> popup "NEW SETUP"
  trader/plan.json           your trade (entry, stop, target, flat by)  -> popups at the stop,
                             at 1R (partial), at the target, 5 minutes before flat-by and at flat-by
It runs on its own: closing Claude Code does not stop it. Keep MT5 open and logged in.
"""
import datetime as dt
import json
import os
import time
import tkinter as tk
from tkinter import messagebox
import winsound

import MetaTrader5 as mt5

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
UTC = dt.timezone.utc
REFRESH_MS = 250        # prices: every tick, 4 times a second
FILES_EVERY = 5         # seconds between reads of the trader/*.json files


def load_json(name, default):
    try:
        with open(os.path.join(TRADER, name), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return default


def ny_offset(now):
    """New York's UTC offset in hours: -4 from the 2nd Sunday of March to the 1st Sunday of November."""
    y = now.year
    mar = dt.datetime(y, 3, 8, 7, tzinfo=UTC); mar += dt.timedelta(days=(6 - mar.weekday()) % 7)
    nov = dt.datetime(y, 11, 1, 6, tzinfo=UTC); nov += dt.timedelta(days=(6 - nov.weekday()) % 7)
    return -4 if mar <= now < nov else -5


def ny(now):
    return now + dt.timedelta(hours=ny_offset(now))


class App:
    def __init__(self, root):
        self.root = root
        root.title("Trade window: gold and bitcoin")
        root.attributes("-topmost", True)
        root.configure(bg="#111")
        self.status = tk.Label(root, font=("Consolas", 10), fg="#aaa", bg="#111", anchor="w")
        self.status.pack(fill="x", padx=8, pady=(6, 0))
        self.prices = tk.Label(root, font=("Consolas", 16, "bold"), fg="#fff", bg="#111", justify="left", anchor="w")
        self.prices.pack(fill="x", padx=8, pady=4)
        self.plan = tk.Label(root, font=("Consolas", 11), fg="#ffd27a", bg="#111", justify="left", anchor="w")
        self.plan.pack(fill="x", padx=8, pady=4)
        self.signal = tk.Label(root, font=("Consolas", 11), fg="#7fdc8c", bg="#111", justify="left", anchor="w",
                               wraplength=520)
        self.signal.pack(fill="x", padx=8, pady=(4, 8))
        self.seen_signals = self.count_signals()
        self.plan_key = None
        self.fired = set()
        self.ok = mt5.initialize()
        self.zones, self.plan_data, self.files_at, self.last = {}, None, 0.0, {}
        self.tick()

    def count_signals(self):
        try:
            with open(os.path.join(TRADER, "live_signals.jsonl"), encoding="utf-8") as fh:
                return sum(1 for _ in fh)
        except OSError:
            return 0

    def alert(self, title, text):
        winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
        self.root.deiconify(); self.root.lift()
        messagebox.showwarning(title, text, parent=self.root)

    def tick(self):
        now = dt.datetime.now(UTC)
        if time.time() - self.files_at >= FILES_EVERY:   # the files change rarely: read them every 5 s
            self.files_at = time.time()
            self.zones = load_json("live_zones.json", {})
            self.plan_data = load_json("plan.json", None)
            self.check_signals()
        if not self.ok:
            self.ok = mt5.initialize()
        bids, lines = {}, []
        for sym, z in self.zones.items():
            t = mt5.symbol_info_tick(sym) if self.ok else None
            if not t:
                lines.append("%-8s --" % sym)
                continue
            bids[sym.upper()] = t.bid
            prev = self.last.get(sym, t.bid)
            arrow = "\u25b2" if t.bid > prev else "\u25bc" if t.bid < prev else " "
            if t.bid != prev or sym not in self.last:
                self.last[sym] = t.bid
            when = dt.datetime.fromtimestamp(t.time_msc / 1000, UTC)
            lines.append("%-8s %s %.2f  ask %.2f  (%s)   zone %s-%s"
                         % (sym, arrow, t.bid, t.ask, ny(when).strftime("%H:%M:%S"), z.get("zlo"), z.get("zhi")))
        self.status.config(text="%s New York   (every tick, MT5 %s)"
                           % (ny(now).strftime("%I:%M:%S %p"), "connected" if self.ok else "NOT connected"))
        self.prices.config(text="\n".join(lines) or "no symbols in trader/live_zones.json")
        self.check_plan(now, bids)
        self.root.after(REFRESH_MS, self.tick)

    def check_plan(self, now, bids):
        p = self.plan_data
        if not p or "entry" not in p:
            self.plan.config(text="No trade plan (trader/plan.json)")
            return
        sym = str(p.get("symbol", "")).upper()
        entry, stop, target = float(p["entry"]), float(p["stop"]), float(p["target"])
        partial = round(entry + (entry - stop), 2)
        key = (sym, entry, stop, target)
        if key != self.plan_key:                      # a new plan: its alerts start fresh
            self.plan_key, self.fired = key, set()
        bid = bids.get(sym)
        hh, mm = map(int, str(p.get("flat_by", "15:55")).split(":"))
        ny_now = ny(now)
        flat = ny_now.replace(hour=hh, minute=mm, second=0, microsecond=0)
        mins = (flat - ny_now).total_seconds() / 60
        gap = ("  to stop %.2f | to target %.2f | %+.2fR" % (bid - stop, target - bid, (bid - entry) / (entry - stop))
               if bid else "")
        self.plan.config(text="TRADE %s long  entry %.2f\n  stop %.2f   partial (1R) %.2f   target %.2f\n"
                              "  now %s%s\n  flat by %s New York (%s)"
                         % (sym, entry, stop, partial, target, "%.2f" % bid if bid else "--", gap,
                            p.get("flat_by", "15:55"), "%d min left" % mins if mins > 0 else "time is up"))
        if bid is not None:
            if bid <= stop and "stop" not in self.fired:
                self.fired.add("stop")
                self.alert("STOP HIT", "%s %.2f is at or under your stop %.2f.\nThe plan says: get out now."
                           % (sym, bid, stop))
            if bid >= partial and "partial" not in self.fired:
                self.fired.add("partial")
                self.alert("1R reached", "%s %.2f reached 1R (%.2f).\nConsider taking part of the profit."
                           % (sym, bid, partial))
            if bid >= target and "target" not in self.fired:
                self.fired.add("target")
                self.alert("TARGET HIT", "%s %.2f reached your target %.2f." % (sym, bid, target))
        if 0 < mins <= 5 and "flat5" not in self.fired:
            self.fired.add("flat5")
            self.alert("5 minutes to flat-by", "Close %s by %s New York, win or lose." % (sym, p.get("flat_by")))
        if -30 < mins <= 0 and "flat" not in self.fired:   # only right after flat-by, not on a stale plan
            self.fired.add("flat")
            self.alert("FLAT-BY time", "It is %s New York: the plan says close %s now."
                       % (p.get("flat_by"), sym))

    def check_signals(self):
        path = os.path.join(TRADER, "live_signals.jsonl")
        try:
            with open(path, encoding="utf-8") as fh:
                rows = [json.loads(x) for x in fh if x.strip()]
        except (OSError, ValueError):
            return
        if rows:
            s = rows[-1]
            self.signal.config(text="Last setup: %s %s bar UTC  entry %.2f  stop %.2f  target %.2f"
                               % (s["symbol"], s["bar"], s["entry"], s["stop"], s["target_2r"]))
        for s in rows[self.seen_signals:]:
            self.alert("NEW SETUP %s" % s["symbol"],
                       "%s pullback long (%s bar UTC)\nentry %.2f\nstop %.2f\ntarget %.2f (2R)\n\n"
                       "Signal only: nothing was placed." % (s["symbol"], s["bar"], s["entry"], s["stop"],
                                                             s["target_2r"]))
        self.seen_signals = len(rows)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
