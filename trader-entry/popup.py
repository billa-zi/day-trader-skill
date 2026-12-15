"""Trade window: live gold and bitcoin on every tick, a CURRENT ENTRIES table with the time machine's
odds for each target, and a popup (with a beep) the moment something needs you.
It never places or closes a trade.

    pythonw trader-entry/popup.py          (no console window; runs until you close it)

Layout, top to bottom:
  GOLD     live bid / ask on every tick (4 times a second), buy zone
  BITCOIN  the same
  CURRENT ENTRIES  one row per symbol (gold on top, bitcoin under it) from trader/entries.json:
           status, entry, stop, 1R and 2R targets, live R, and the time machine's
           target-first % for each target, stop-first % and neither %, rerun every minute
  last setup from trader/live_signals.jsonl

trader/entries.json, one entry per symbol (edit it when you take or plan a trade):
    {"XAUUSDm": {"status": "open", "entry": 3717, "stop": 3706.5, "targets": [3727.5, 3738],
                 "flat_by": "15:55", "note": "..."}}
  status "open" = you are in it: popups at the stop, each target, 5 minutes before flat-by and at it.
  status "watch" = a planned entry not taken: odds only, no popups.

The time machine replays the rest of the session (to flat_by) 5,000 times from the symbol's own
5-minute bars, starting from the live price for an open trade and from the entry for a watched one.
It needs MT5 open; it re-exports the candles before each run. Closing Claude Code does not stop it.
"""
import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import messagebox
import winsound

import MetaTrader5 as mt5

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
TM = os.path.join(os.path.expanduser("~"), ".claude", "skills", "trader-timemachine", "timemachine.py")
UTC = dt.timezone.utc
REFRESH_MS = 250        # prices: every tick, 4 times a second
FILES_EVERY = 5         # seconds between reads of the trader/*.json files
TM_EVERY = 60           # seconds between time machine runs
NOWIN = 0x08000000      # CREATE_NO_WINDOW: no console flashes from the subprocesses
BG, FG, DIM = "#111", "#fff", "#999"
NAMES = {"XAUUSDM": "GOLD", "BTCUSDM": "BITCOIN"}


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


def ordered(d):
    """Gold first, then bitcoin, then anything else."""
    rank = {"XAUUSDM": 0, "BTCUSDM": 1}
    return sorted(d.items(), key=lambda kv: rank.get(kv[0].upper(), 9))


def run_time_machine(sym, entry, stop, target, entry_time, until):
    """One time machine run. Returns (p_target, p_stop, p_neither), or the error text."""
    cmd = [sys.executable, TM, "run", "--symbol", sym, "--entry", "%.2f" % entry, "--stop", "%.2f" % stop,
           "--target", "%.2f" % target, "--entry-time", entry_time, "--setup", "level", "--until", until,
           "--replays", "5000", "--json"]
    out = None
    try:
        out = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, timeout=90, creationflags=NOWIN)
        mc = json.loads(out.stdout)["mc"]
        return mc["p_target"], mc["p_stop"], mc["p_neither"]
    except Exception:                                   # noqa: BLE001 - show it under the table, keep running
        text = ((out.stdout or out.stderr) if out else "") or "time machine failed"
        return text.strip().splitlines()[-1].replace("timemachine.py: ", "")[:90]


class App:
    def __init__(self, root):
        self.root = root
        root.title("Trade window: gold and bitcoin")
        root.attributes("-topmost", True)
        root.configure(bg=BG)
        self.status = tk.Label(root, font=("Consolas", 10), fg=DIM, bg=BG, anchor="w")
        self.status.pack(fill="x", padx=8, pady=(6, 2))
        self.price_box = {}
        for key, color in (("XAUUSDM", "#ffd27a"), ("BTCUSDM", "#f7931a")):   # gold on top, bitcoin under it
            f = tk.Frame(root, bg="#1c1c1c", highlightbackground=color, highlightthickness=1)
            f.pack(fill="x", padx=8, pady=3)
            tk.Label(f, text=NAMES[key], font=("Consolas", 10, "bold"), fg=color, bg="#1c1c1c",
                     anchor="w").pack(fill="x", padx=6)
            lbl = tk.Label(f, font=("Consolas", 17, "bold"), fg=FG, bg="#1c1c1c", anchor="w", justify="left")
            lbl.pack(fill="x", padx=6, pady=(0, 4))
            self.price_box[key] = lbl
        tk.Label(root, text="CURRENT ENTRIES", font=("Consolas", 11, "bold"), fg=FG, bg=BG,
                 anchor="w").pack(fill="x", padx=8, pady=(8, 0))
        self.table = tk.Frame(root, bg=BG)
        self.table.pack(fill="x", padx=8, pady=2)
        heads = ["", "status", "entry", "stop", "1R target", "2R target", "now", "R",
                 "1R first", "2R first", "stop first", "neither"]
        for c, h in enumerate(heads):
            tk.Label(self.table, text=h, font=("Consolas", 9, "bold"), fg=DIM, bg=BG).grid(row=0, column=c, padx=4)
        self.cells = {}
        for r, key in enumerate(("XAUUSDM", "BTCUSDM"), start=1):
            row = []
            for c in range(len(heads)):
                lbl = tk.Label(self.table, font=("Consolas", 10), fg=FG, bg=BG)
                lbl.grid(row=r, column=c, padx=4, pady=2, sticky="w")
                row.append(lbl)
            self.cells[key] = row
        self.tm_note = tk.Label(root, font=("Consolas", 9), fg=DIM, bg=BG, anchor="w", justify="left",
                                wraplength=760, text="Time machine: first run in progress...")
        self.tm_note.pack(fill="x", padx=8)
        self.signal = tk.Label(root, font=("Consolas", 10), fg="#7fdc8c", bg=BG, anchor="w", justify="left",
                               wraplength=760)
        self.signal.pack(fill="x", padx=8, pady=(4, 8))
        self.zones, self.entries, self.files_at, self.last = {}, {}, 0.0, {}
        self.bids, self.tm, self.tm_at, self.tm_busy = {}, {}, None, False
        self.seen_signals = self.count_signals()
        self.fired = {}
        self.ok = mt5.initialize()
        self.tick()

    # --- alerts -----------------------------------------------------------------------------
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

    def once(self, key, title, text):
        if key not in self.fired:
            self.fired[key] = True
            self.alert(title, text)

    # --- the loop ---------------------------------------------------------------------------
    def tick(self):
        now = dt.datetime.now(UTC)
        if time.time() - self.files_at >= FILES_EVERY:
            self.files_at = time.time()
            self.zones = load_json("live_zones.json", {})
            self.entries = load_json("entries.json", {})
            self.check_signals()
        if not self.ok:
            self.ok = mt5.initialize()
        syms = {k.upper(): k for k in list(self.zones) + list(self.entries)}
        for key, sym in syms.items():
            t = mt5.symbol_info_tick(sym) if self.ok else None
            box = self.price_box.get(key)
            if not t:
                if box:
                    box.config(text="--")
                continue
            self.bids[key] = t.bid
            prev = self.last.get(key, t.bid)
            if t.bid > prev:
                arrow, color = "▲", "#7fdc8c"
            elif t.bid < prev:
                arrow, color = "▼", "#ff7a7a"
            else:
                arrow, color = " ", FG
            self.last[key] = t.bid
            when = ny(dt.datetime.fromtimestamp(t.time_msc / 1000, UTC)).strftime("%H:%M:%S")
            z = self.zones.get(sym, {})
            if box:
                box.config(fg=color, text="%s %.2f   ask %.2f   (%s)" % (arrow, t.bid, t.ask, when) +
                           ("\nbuy zone %s-%s" % (z["zlo"], z["zhi"]) if z else ""))
        self.status.config(text="%s New York   every tick   MT5 %s   time machine every %d s"
                           % (ny(now).strftime("%I:%M:%S %p"), "connected" if self.ok else "NOT connected",
                              TM_EVERY))
        self.draw_entries(now)
        if not self.tm_busy and (self.tm_at is None or time.time() - self.tm_at >= TM_EVERY):
            self.tm_busy = True
            threading.Thread(target=self.tm_worker, daemon=True).start()
        self.root.after(REFRESH_MS, self.tick)

    # --- current entries ----------------------------------------------------------------------
    def draw_entries(self, now):
        for key, row in self.cells.items():
            e = next((v for k, v in self.entries.items() if k.upper() == key), None)
            if not e:
                for lbl in row:
                    lbl.config(text="")
                row[0].config(text=NAMES[key])
                row[1].config(text="no entry", fg=DIM)
                continue
            entry, stop = float(e["entry"]), float(e["stop"])
            t1, t2 = (list(map(float, e.get("targets", []))) + [None, None])[:2]
            bid = self.bids.get(key)
            r_now = (bid - entry) / (entry - stop) if bid else None
            tm = self.tm.get(key, {})
            vals = [NAMES[key], e.get("status", "?"), "%.2f" % entry, "%.2f" % stop,
                    "%.2f" % t1 if t1 else "-", "%.2f" % t2 if t2 else "-",
                    "%.2f" % bid if bid else "--", "%+.2fR" % r_now if r_now is not None else "--",
                    tm.get("t1", "..."), tm.get("t2", "..."), tm.get("stop", "..."), tm.get("neither", "...")]
            for lbl, v in zip(row, vals):
                lbl.config(text=v, fg=FG)
            row[1].config(fg="#7fdc8c" if e.get("status") == "open" else DIM)
            if r_now is not None:
                row[7].config(fg="#7fdc8c" if r_now > 0 else "#ff7a7a" if r_now < 0 else FG)
            if e.get("status") == "open" and bid:
                self.check_exits(key, e, entry, stop, t1, t2, bid, now)

    def check_exits(self, key, e, entry, stop, t1, t2, bid, now):
        tag = "%s %.2f %.2f" % (key, entry, stop)        # a changed entry starts its alerts fresh
        name = NAMES[key]
        if bid <= stop:
            self.once(tag + " stop", "STOP HIT %s" % name, "%s %.2f is at or under your stop %.2f.\n"
                      "The plan says: get out now." % (name, bid, stop))
        for t, label in ((t1, "1R"), (t2, "2R")):
            if t and bid >= t:
                self.once(tag + label, "%s TARGET %s" % (label, name), "%s %.2f reached the %s target %.2f."
                          % (name, bid, label, t))
        hh, mm = map(int, str(e.get("flat_by", "15:55")).split(":"))
        n = ny(now)
        mins = (n.replace(hour=hh, minute=mm, second=0, microsecond=0) - n).total_seconds() / 60
        if 0 < mins <= 5:
            self.once(tag + " flat5", "5 minutes to flat-by", "Close %s by %s New York, win or lose."
                      % (name, e.get("flat_by", "15:55")))
        if -30 < mins <= 0:
            self.once(tag + " flat", "FLAT-BY time", "It is %s New York: the plan says close %s now."
                      % (e.get("flat_by", "15:55"), name))

    # --- time machine (background thread, so the prices never freeze) --------------------------
    def tm_worker(self):
        try:
            subprocess.run([sys.executable, os.path.join(ROOT, "mt5", "export_candles.py")], cwd=ROOT,
                           capture_output=True, timeout=120, creationflags=NOWIN)
            for sym, e in ordered(self.entries):
                key = sym.upper()
                res = {}
                rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 1, 1)   # the last CLOSED bar
                if rates is None or not len(rates):
                    self.tm[key] = {"t1": "no bars"}
                    continue
                closes = dt.datetime.fromtimestamp(int(rates[0]["time"]) + 300, UTC)
                entry_time = ny(closes).strftime("%I:%M %p").lstrip("0")
                until = e.get("flat_by", "15:55")
                hh, mm = map(int, until.split(":"))
                if ny(closes).hour * 60 + ny(closes).minute >= hh * 60 + mm:
                    self.tm[key] = {"t1": "session", "t2": "over"}
                    continue
                stop = float(e["stop"])
                start = float(rates[0]["close"]) if e.get("status") == "open" else float(e["entry"])
                for slot, t in zip(("t1", "t2"), e.get("targets", [])[:2]):
                    t = float(t)
                    if start <= stop:
                        res[slot] = "stop hit"
                        continue
                    if start >= t:
                        res[slot] = "hit"
                        continue
                    out = run_time_machine(sym, start, stop, t, entry_time, until)
                    if isinstance(out, str):
                        res[slot], res["err"] = "err", out
                        continue
                    res[slot] = "%.0f%%" % (out[0] * 100)
                    res["stop"], res["neither"] = "%.0f%%" % (out[1] * 100), "%.0f%%" % (out[2] * 100)
                self.tm[key] = res
            errs = ["%s: %s" % (NAMES.get(k, k), v["err"]) for k, v in self.tm.items() if "err" in v]
            stamp = ny(dt.datetime.now(UTC)).strftime("%I:%M %p")
            note = ("Time machine %s New York: 5,000 replays to flat-by, from the live price (open) or the "
                    "entry (watch). 'stop first' and 'neither' are for the 2R target." % stamp)
            if errs:
                note += "\n" + "\n".join(errs)
            self.root.after(0, lambda: self.tm_note.config(text=note))
        finally:
            self.tm_at = time.time()
            self.tm_busy = False

    # --- signals ------------------------------------------------------------------------------
    def check_signals(self):
        try:
            with open(os.path.join(TRADER, "live_signals.jsonl"), encoding="utf-8") as fh:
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
