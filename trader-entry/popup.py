"""Trade window: live gold, the US Dollar Index (DXY) and bitcoin on every tick, a CURRENT ENTRIES
table with the time machine's odds for each target, and a popup (with a beep) the moment something
needs you. It never places or closes a trade.

    pythonw trader-entry/popup.py          (no console window; runs until you close it)

Layout, top to bottom:
  GOLD     live bid / ask on every tick (4 times a second), 1-hour change, buy zone
  DXY      the dollar index (DXYm on Exness), 1-hour change, and how it lines up with gold:
           gold usually moves against the dollar, so DXY falling while gold rises backs the gold
           move, and both rising is a warning. The 2-hour correlation of their 5-minute returns
           says how tightly they are moving opposite each other right now (-1 = mirror image).
  BITCOIN  live bid / ask, 1-hour change, buy zone
  CURRENT ENTRIES  one row per symbol (gold, then bitcoin) from trader/entries.json:
           status, entry, stop, 1R and 2R targets, live R, and the time machine's
           target-first % for each target, stop-first % and neither %, rerun non-stop (about every 6 s)
  last setup from trader/live_signals.jsonl

Levels move by themselves: every minute (each closed 1-minute bar), levels.py recomputes each buy zone and each
"watch" row from the live S/R. An "open" row (a trade you are in) is never changed.

trader/entries.json, one entry per symbol (edit it when you take or plan a trade):
    {"XAUUSDm": {"status": "open", "entry": 3717, "stop": 3706.5, "targets": [3727.5, 3738],
                 "flat_by": "15:55", "note": "..."}}
  status "open" = you are in it: popups at the stop, each target, 5 minutes before flat-by and at it.
  status "watch" = a planned entry not taken: odds only, no popups.

The time machine replays the rest of the session (to flat_by) 10,000 times from the symbol's own
5-minute bars, starting from the live price for an open trade and from the entry for a watched one.
It needs MT5 open; it re-exports the candles before each run. Closing Claude Code does not stop it.
"""
import datetime as dt
import json
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
import tkinter as tk
from tkinter import messagebox
import winsound

import MetaTrader5 as mt5

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import levels                                       # noqa: E402 - fresh zones and watch entries
import news                                         # noqa: E402 - US economic calendar
import live                                         # noqa: E402 - the 5-second setup watch
import market_stats                                 # noqa: E402 - volume, volatility, heat map, news moves
import results                                      # noqa: E402 - what each reported setup did

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRADER = os.path.join(ROOT, "trader")
TM = os.path.join(os.path.expanduser("~"), ".claude", "skills", "trader-timemachine", "timemachine.py")
UTC = dt.timezone.utc
REFRESH_MS = 250        # prices: every tick, 4 times a second
FILES_EVERY = 5         # seconds between reads of the trader/*.json files and the 1-hour stats
TM_EVERY = 0            # seconds between time machine runs: 0 = non-stop, about every 6 s
NOWIN = 0x08000000      # CREATE_NO_WINDOW: no console flashes from the subprocesses
DXY = "DXYm"

# --- look -------------------------------------------------------------------------------------
BG, CARD, CARD2, LINE = "#0d1117", "#161b22", "#1c2330", "#30363d"
FG, DIM, MUTED = "#e6edf3", "#8b949e", "#6e7681"
GREEN, RED, AMBER, BLUE = "#3fb950", "#f85149", "#d29922", "#58a6ff"
ACCENT = {"XAUUSDM": "#f0b429", "DXYM": BLUE, "BTCUSDM": "#f7931a"}
NAMES = {"XAUUSDM": "GOLD", "DXYM": "DXY", "BTCUSDM": "BITCOIN"}
SUB = {"XAUUSDM": "XAUUSDm", "DXYM": "US Dollar Index", "BTCUSDM": "BTCUSDm"}
F = "Segoe UI"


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


REOPEN = {"XAUUSDM": 18 * 60}   # New York minute a market's next day starts (others: midnight)
ROWS = ("XAUUSDM", "XAUUSDM:SELL", "BTCUSDM", "BTCUSDM:SELL")   # gold buy, gold sell, bitcoin buy, sell


def ordered(d):
    """Gold first, then bitcoin; the buy row before the sell row."""
    return sorted(d.items(), key=lambda kv: ROWS.index(kv[0].upper()) if kv[0].upper() in ROWS else 9)


def side_of(row_key, e):
    return e.get("side") or ("sell" if row_key.upper().endswith(":SELL") else "buy")


def closed_closes(sym, n):
    """Closes of the last n CLOSED 5-minute bars, oldest first."""
    r = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 1, n)
    return [float(x["close"]) for x in r] if r is not None and len(r) else []


def correlation(a, b):
    """Pearson correlation of two return series of the same length."""
    n = min(len(a), len(b))
    if n < 5:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    va = sum((x - ma) ** 2 for x in a); vb = sum((y - mb) ** 2 for y in b)
    if not va or not vb:
        return None
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / math.sqrt(va * vb)


def run_time_machine(sym, entry, stop, target, entry_time, until, side="buy"):
    """One time machine run. Returns (p_target, p_stop, p_neither), or the error text."""
    cmd = [sys.executable, TM, "run", "--symbol", sym, "--side", side, "--entry", "%.2f" % entry,
           "--stop", "%.2f" % stop,
           "--target", "%.2f" % target, "--entry-time", entry_time, "--setup", "level", "--until", until,
           "--replays", "10000", "--json"]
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
        root.title("Trade window")
        root.attributes("-topmost", True)
        root.configure(bg=BG)
        root.minsize(820, 0)

        head = tk.Frame(root, bg=BG)
        head.pack(fill="x", padx=14, pady=(12, 4))
        tk.Label(head, text="TRADE WINDOW", font=(F, 12, "bold"), fg=FG, bg=BG).pack(side="left")
        self.dot = tk.Label(head, text="●", font=(F, 12), fg=GREEN, bg=BG)
        self.dot.pack(side="right")
        self.clock = tk.Label(head, font=(F, 11), fg=DIM, bg=BG)
        self.clock.pack(side="right", padx=6)
        tk.Button(head, text="RESULTS", font=(F, 9, "bold"), fg=FG, bg=CARD2, activebackground=LINE,
                  activeforeground=FG, relief="flat", padx=10, command=self.open_results).pack(side="right", padx=4)
        tk.Button(head, text="HEAT MAP", font=(F, 9, "bold"), fg=FG, bg=CARD2, activebackground=LINE,
                  activeforeground=FG, relief="flat", padx=10, command=self.open_heatmap).pack(side="right", padx=10)

        self.cards = {}
        row = tk.Frame(root, bg=BG)                       # gold, its dollar and bitcoin side by side
        row.pack(fill="x", padx=11, pady=2)
        for key in ("XAUUSDM", "DXYM", "BTCUSDM"):
            self.cards[key] = self.make_card(key, row)

        nh = tk.Frame(root, bg=BG)                       # high-impact US releases, as a table
        nh.pack(fill="x", padx=14, pady=(8, 2))
        tk.Label(nh, text="US NEWS (high impact)", font=(F, 10, "bold"), fg=AMBER, bg=BG).pack(side="left")
        tk.Label(nh, text="what happened in the 30 minutes after this report came out before (MT5 calendar)", font=(F, 7),
                 fg=MUTED, bg=BG).pack(side="right")
        self.news_tbl = tk.Frame(root, bg=LINE)
        self.news_tbl.pack(fill="x", padx=14)
        self.news_key = None
        self.events, self.news_at = [], 0.0

        sec = tk.Frame(root, bg=BG)
        sec.pack(fill="x", padx=14, pady=(14, 4))
        tk.Label(sec, text="CURRENT ENTRIES", font=(F, 10, "bold"), fg=FG, bg=BG).pack(side="left")
        self.tm_stamp = tk.Label(sec, text="time machine: first run...", font=(F, 9), fg=MUTED, bg=BG)
        self.tm_stamp.pack(side="right")

        self.table = tk.Frame(root, bg=LINE)
        self.table.pack(fill="x", padx=14)
        heads = ["", "status", "given", "entry", "stop", "Target 1", "Target 2", "price now", "profit now",
                 "Target 1 first", "Target 2 first", "Stop first", "nothing hit"]
        for c, h in enumerate(heads):
            tk.Label(self.table, text=h, font=(F, 8, "bold"), fg=DIM, bg=CARD2, padx=5, pady=3,
                     anchor="w").grid(row=0, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
        self.cells = {}
        for r, key in enumerate(ROWS, start=1):
            row = []
            for c in range(len(heads)):
                lbl = tk.Label(self.table, font=(F, 9, "bold" if c in (0, 7, 8) else "normal"), fg=FG,
                               bg=CARD, padx=5, pady=3, anchor="w")
                lbl.grid(row=r, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
                row.append(lbl)
            row[0].config(fg=ACCENT[key.split(":")[0]])
            self.cells[key] = row

        self.tm_note = tk.Label(root, font=(F, 7), fg=MUTED, bg=BG, anchor="w", justify="left", wraplength=800,
                                text="HOW TO READ: the computer played the rest of today 10,000 times. 'Target 1 first' = how often the "
                                     "price reached Target 1 before the stop (you win). 'Stop first' = how often the stop came "
                                     "first (you lose). 'nothing hit' = neither by the end of the day. Green = good for this "
                                     "trade, red = bad. Target 2 is twice as far as Target 1, so it wins less often.")
        self.tm_note.pack(fill="x", padx=14, pady=(6, 0))
        self.signal = tk.Label(root, font=(F, 9), fg=GREEN, bg=BG, anchor="w", justify="left", wraplength=800)
        self.signal.pack(fill="x", padx=14, pady=(6, 2))
        lg = tk.Frame(root, bg=BG)
        lg.pack(fill="x", padx=14, pady=(10, 2))
        tk.Label(lg, text="TRADING LOG", font=(F, 10, "bold"), fg=FG, bg=BG).pack(side="left")
        tk.Label(lg, text="every setup, had you taken it  \u2022  RESULTS button for all", font=(F, 9),
                 fg=MUTED, bg=BG).pack(side="right")
        self.score = tk.Label(root, font=(F, 8, "bold"), fg=DIM, bg=BG, anchor="w", justify="left", wraplength=800)
        self.score.pack(fill="x", padx=14)
        self.log_lbl = tk.Label(root, font=("Consolas", 8), fg=DIM, bg=CARD, anchor="w", justify="left", padx=8, pady=3)
        self.log_lbl.pack(fill="x", padx=14, pady=(4, 12))
        self.rows_done, self.score_at = [], 0.0

        self.zones, self.entries, self.files_at, self.last = {}, {}, 0.0, {}
        self.bids, self.asks, self.tm, self.tm_at, self.tm_busy = {}, {}, {}, None, False
        self.change, self.corr = {}, None
        self.vv, self.vv_at, self.vv_state, self.vv_alert_at = {}, 0.0, {}, {}
        self.flow, self.flow_alert_at = {}, {}             # sym -> (15-minute flow, 1-hour flow)
        self.reactions = {}                              # (hour, minute) -> {sym: news_reaction}
        self.release_rx = {}                             # report name -> {sym: release_reaction}
        self.seen_signals = self.count_signals()
        self.fired = {}
        self.ok = mt5.initialize()
        if self.ok:
            mt5.symbol_select(DXY, True)
        threading.Thread(target=self.watch_loop, daemon=True).start()
        self.tick()

    def watch_loop(self):
        """The setup watch (live.py), every 5 seconds, for as long as the window is open."""
        w = live.Watcher()
        w.say("live watch started inside the trade window")
        while True:
            try:
                if self.ok:
                    w.step()
            except Exception as exc:                    # noqa: BLE001 - log it, keep watching
                w.say("watch error: %s" % exc)
            time.sleep(5)

    def make_card(self, key, parent):
        outer = tk.Frame(parent, bg=ACCENT[key])
        outer.pack(side="left", fill="both", expand=True, padx=3)
        card = tk.Frame(outer, bg=CARD)
        card.pack(fill="both", expand=True, padx=(4, 0))   # a coloured strip down the left edge only
        top = tk.Frame(card, bg=CARD)
        top.pack(fill="x", padx=12, pady=(8, 0))
        tk.Label(top, text=NAMES[key], font=(F, 9, "bold"), fg=ACCENT[key], bg=CARD).pack(side="left")
        chip = tk.Label(top, font=(F, 8, "bold"), fg=BG, bg=MUTED, padx=4)
        chip.pack(side="right")
        mid = tk.Frame(card, bg=CARD)
        mid.pack(fill="x", padx=12)
        arrow = tk.Label(mid, font=(F, 12, "bold"), fg=FG, bg=CARD, width=2, anchor="w")
        arrow.pack(side="left")                            # its own fixed slot: the price never shifts
        price = tk.Label(mid, font=(F, 16, "bold"), fg=FG, bg=CARD)
        price.pack(side="left")
        side = tk.Label(mid, font=(F, 7), fg=DIM, bg=CARD, justify="left")
        side.pack(side="left", padx=12)
        info = tk.Label(card, font=(F, 8), fg=DIM, bg=CARD, anchor="w", justify="left", wraplength=270)
        cells = {}
        if key == "DXYM":
            info.pack(fill="x", padx=12, pady=(0, 2))
        if True:                                           # zones (DXY: dollar move), volume, buyers vs sellers
            tb = tk.Frame(card, bg=LINE)
            tb.pack(fill="x", padx=8, pady=(2, 8))

            def cell(r, c, text="", fg=DIM, bold=False, span=1):
                lb = tk.Label(tb, text=text, font=(F, 8, "bold" if bold else "normal"), fg=fg, bg=CARD2 if bold else CARD,
                              padx=3, pady=1, anchor="w")
                lb.grid(row=r, column=c, columnspan=span, sticky="nsew", padx=(0, 1), pady=(0, 1))
                return lb
            dx = key == "DXYM"
            cell(0, 0, "Dollar, last hour" if dx else "Buy zone", bold=True, span=2)
            cell(0, 2, "Gold vs dollar" if dx else "Sell zone", bold=True, span=2)
            cells["buy"] = cell(1, 0, span=2); cells["sell"] = cell(1, 2, span=2)
            cell(2, 0, "Volume", bold=True, span=2); cell(2, 2, "Candle size", bold=True, span=2)
            cells["vol"] = cell(3, 0, span=2); cells["vlt"] = cell(3, 2, span=2)
            cell(4, 0, "Buyers  1 min", bold=True); cell(4, 1, "5 min", bold=True)
            cell(4, 2, "15 min", bold=True); cell(4, 3, "1 hour", bold=True)
            for i, m in enumerate((1, 5, 15, 60)):
                cells["f%d" % m] = cell(5, i)
            for c in range(4):
                tb.grid_columnconfigure(c, weight=1)
        return {"price": price, "arrow": arrow, "side": side, "chip": chip, "info": info, "cells": cells}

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
        if not self.ok:
            self.ok = mt5.initialize()
            if self.ok:
                mt5.symbol_select(DXY, True)
        if time.time() - self.files_at >= FILES_EVERY:
            self.files_at = time.time()
            self.zones = load_json("live_zones.json", {})
            self.entries = load_json("entries.json", {})
            self.check_signals()
            self.update_stats()
        self.clock.config(text=ny(now).strftime("%I:%M:%S %p") + " New York")
        self.dot.config(fg=GREEN if self.ok else RED)
        syms = {k.upper(): k for k in list(self.zones) + list(self.entries)}
        syms["DXYM"] = DXY
        for key, sym in syms.items():
            self.draw_price(key, sym)
        self.draw_dxy()
        self.draw_news(now)
        self.draw_entries(now)
        if not self.tm_busy and (self.tm_at is None or time.time() - self.tm_at >= TM_EVERY):
            self.tm_busy = True
            threading.Thread(target=self.tm_worker, daemon=True).start()
        self.root.after(REFRESH_MS, self.tick)

    def draw_news(self, now):
        if time.time() - self.news_at >= 600 and not getattr(self, "news_busy", False):
            self.news_at, self.news_busy = time.time(), True    # download off the UI thread

            def load():
                try:
                    self.events = news.upcoming(dt.datetime.now(UTC))
                    cal = news.mt5_calendar()
                    if cal and self.ok:                  # each report's own past releases (MT5 calendar)
                        for t, imp, title, fc, prev in [e for e in self.events if e[1] == "High"][:6]:
                            if title not in self.release_rx:
                                rel = news.past_releases(title, t, cal)[-24:]
                                self.release_rx[title] = {sym: market_stats.release_reaction(sym, rel)
                                                          for sym in ("XAUUSDm", "BTCUSDm")}
                    for t in {ny(e[0]).replace(second=0, microsecond=0) for e in self.events}:
                        k = (t.hour, t.minute - t.minute % 5)
                        if k not in self.reactions and self.ok:
                            self.reactions[k] = {sym: market_stats.news_reaction(sym, *k)
                                                 for sym in ("XAUUSDm", "BTCUSDm")}
                finally:
                    self.news_busy = False
            threading.Thread(target=load, daemon=True).start()
        evs = [e for e in self.events if e[0] >= now - dt.timedelta(minutes=news.AFTER) and e[1] == "High"]
        self.draw_news_table(now, evs)
        if not evs:
            return
        parts = []
        for t, imp, title, fc, prev in []:
            mins = (t - now).total_seconds() / 60
            when = ("in %dh %02dm" % divmod(int(mins), 60)) if mins >= 0 else ("%d min ago" % -mins)
            parts.append("%s %s  %s New York (%s)%s" % ("\u25cf" if imp == "High" else "\u25cb", title,
                         ny(t).strftime("%a %I:%M %p"), when, ("  f %s / p %s" % (fc, prev)) if fc or prev else ""))
            rel = self.release_rx.get(title, {})
            if any(rel.values()):                        # this report's own record
                bits = []
                for sym, nm, f in (("XAUUSDm", "gold", "$%.1f"), ("BTCUSDm", "btc", "$%.0f")):
                    r = rel.get(sym)
                    if not r:
                        continue
                    extra = ""
                    if r["beat_up"] is not None and r["miss_up"] is not None:
                        extra = " [beat forecast \u25b2%.0f%% of %d, missed \u25b2%.0f%% of %d]" % (
                            100 * r["beat_up"], r["beat_n"], 100 * r["miss_up"], r["miss_n"])
                    bits.append("%s \u25b2%.0f%% \u25bc%.0f%% (~%s)%s" % (nm, 100 * r["up"], 100 * r["down"],
                                                                     f % r["median"], extra))
                parts.append("      this report, next 30 min, last %d releases:  %s"
                             % (max(r["n"] for r in rel.values() if r), "   ".join(bits)))
                continue
            n = ny(t)
            rx = self.reactions.get((n.hour, n.minute - n.minute % 5), {})
            bits = []
            for sym, nm, fmt in (("XAUUSDm", "gold", "$%.1f"), ("BTCUSDm", "btc", "$%.0f")):
                r = rx.get(sym)
                if r:
                    bits.append("%s \u25b2%.0f%% \u25bc%.0f%% (~%s)" % (nm, 100 * r["up"], 100 * r["down"], fmt % r["median"]))
            if bits:
                parts.append("      next 30 min at this time, last %d days:  %s" % (
                    max(r["n"] for r in rx.values() if r), "   ".join(bits)))
        t, imp, title = evs[0][:3]
        mins = (t - now).total_seconds() / 60
        if imp == "High" and 0 < mins <= 15:
            self.once("news %s %s" % (title, t.isoformat()), "US NEWS in %d min" % mins,
                      "%s at %s New York.\nGold and bitcoin can jump past a stop in seconds."
                      % (title, ny(t).strftime("%I:%M %p")))

    def open_heatmap(self):
        """A second window: average 5-minute range by New York hour and weekday, last 40 days."""
        win = tk.Toplevel(self.root, bg=BG)
        win.title("Heat map")
        win.attributes("-topmost", True)
        tk.Label(win, text="HEAT MAP  \u2022  how much gold and bitcoin move, by New York hour (last 40 days)",
                 font=(F, 12, "bold"), fg=FG, bg=BG).pack(anchor="w", padx=14, pady=(12, 4))
        holder = tk.Frame(win, bg=BG)
        holder.pack(fill="x", padx=14)
        tk.Label(holder, text="loading from MT5...", font=(F, 10), fg=MUTED, bg=BG).pack(anchor="w")
        guide = ("HOW TO READ IT\n"
                 "\u2022 Each square is one hour of one weekday, in New York time. The number is the average size of "
                 "a 5-minute candle (high minus low, in dollars) in that hour.\n"
                 "\u2022 Bright red = the market moves a lot: news hours (8:30 AM, 10:00 AM), the London and New York "
                 "opens. Targets come faster there, but stops get hit faster too.\n"
                 "\u2022 Dark = quiet: small candles, fake breakouts are common, targets take longer.\n"
                 "\u2022 The white box is now. A trade in a bright hour needs a wider stop; in a dark hour a "
                 "tight stop is fine, but expect slower moves.\n"
                 "\u2022 The small % under each number is how often that hour closed UP. Near 50% means no edge.\n"
                 "\u2022 Gold is closed 5-6 PM New York and from Friday 5 PM to Sunday 6 PM (empty squares).\n"
                 "\u2022 Volume on the cards is tick volume (price changes per bar): a CFD broker has no real "
                 "exchange volume, but ticks rise and fall with real activity.")
        tk.Label(win, text=guide, font=(F, 9), fg=DIM, bg=BG, justify="left", anchor="w",
                 wraplength=1100).pack(fill="x", padx=14, pady=(8, 12))

        def load():
            data = {}
            if self.ok:
                for sym in ("XAUUSDm", "BTCUSDm"):
                    data[sym] = market_stats.heatmap(sym)
            self.root.after(0, lambda: draw(data))

        def draw(data):
            for w in holder.winfo_children():
                w.destroy()
            n = ny(dt.datetime.now(UTC))
            days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
            for sym, cells in data.items():
                if not cells:
                    continue
                tk.Label(holder, text=NAMES[sym.upper()], font=(F, 11, "bold"), fg=ACCENT[sym.upper()],
                         bg=BG).pack(anchor="w", pady=(8, 2))
                cw, ch, lw = 44, 30, 40
                cv = tk.Canvas(holder, width=lw + 24 * cw, height=ch * 8 + 4, bg=BG, highlightthickness=0)
                cv.pack(anchor="w")
                top = max(v[0] for v in cells.values()) or 1
                for hr in range(24):
                    cv.create_text(lw + hr * cw + cw / 2, ch / 2, text="%d%s" % (hr % 12 or 12, "a" if hr < 12 else "p"),
                                   fill=MUTED, font=(F, 8))
                for wd in range(7):
                    y = ch * (wd + 1)
                    cv.create_text(lw / 2, y + ch / 2, text=days[wd], fill=DIM, font=(F, 8))
                    for hr in range(24):
                        x = lw + hr * cw
                        v = cells.get((wd, hr))
                        if not v:
                            cv.create_rectangle(x + 1, y + 1, x + cw - 1, y + ch - 1, fill=CARD, outline="")
                            continue
                        f = v[0] / top
                        col = "#%02x%02x%02x" % (int(30 + 210 * f), int(40 + 60 * (1 - f)), int(60 * (1 - f) + 30))
                        cv.create_rectangle(x + 1, y + 1, x + cw - 1, y + ch - 1, fill=col, outline="")
                        cv.create_text(x + cw / 2, y + ch / 2 - 5,
                                       text=("%.1f" % v[0]) if v[0] < 100 else "%.0f" % v[0], fill=FG, font=(F, 8))
                        cv.create_text(x + cw / 2, y + ch / 2 + 7, text="%.0f%%" % (100 * v[1]), fill=FG,
                                       font=(F, 7))
                        if (wd, hr) == (n.weekday(), n.hour):
                            cv.create_rectangle(x, y, x + cw, y + ch, outline="#ffffff", width=2)
        threading.Thread(target=load, daemon=True).start()

    def draw_news_table(self, now, evs):
        """One row per high-impact release: when, forecast/previous, and what gold and bitcoin did after
        it before: up/down share, the typical up and down move, and up share when it beat/missed."""
        rows = []
        for t, imp, title, fc, prev in evs[:4]:
            mins = (t - now).total_seconds() / 60
            when = ("in %dh %02dm" % divmod(int(mins), 60)) if mins >= 0 else ("%d min ago" % -mins)
            rel = self.release_rx.get(title, {})
            cells = [ny(t).strftime("%a %I:%M %p"), when, title[:30], fc or "-", prev or "-"]
            for sym, f in (("XAUUSDm", "$%.1f"), ("BTCUSDm", "$%.0f")):
                r = rel.get(sym)
                if r:
                    cells.append("%.0f%% of times, ~+%s" % (100 * r["up"], f % r["up_size"]))
                    cells.append("%.0f%% of times, ~-%s" % (100 * r["down"], f % r["down_size"]))
                    if sym == "XAUUSDm":                  # what gold did when the figure came out high / low
                        for share in (r["beat_up"], r["miss_up"]):
                            if share is None:
                                cells.append("-")
                            elif share > 0.5:
                                cells.append("gold mostly UP (%.0f%%)" % (100 * share))
                            elif share < 0.5:
                                cells.append("gold mostly DOWN (%.0f%%)" % (100 * (1 - share)))
                            else:
                                cells.append("50 / 50")
                else:
                    cells += ["no record", "no record"] + (["-", "-"] if sym == "XAUUSDm" else [])
            rows.append((cells, news.news_time(now, [(t, imp, title, fc, prev)]) is not None))
        key = repr(rows)
        if key == self.news_key:                         # rebuild only when something changed
            return
        self.news_key = key
        for w in self.news_tbl.winfo_children():
            w.destroy()
        heads = ["New York", "when", "report", "forecast", "previous", "GOLD went UP", "GOLD went DOWN",
                 "number ABOVE forecast", "number BELOW forecast", "BTC went UP", "BTC went DOWN"]
        for c, h in enumerate(heads):
            tk.Label(self.news_tbl, text=h, font=(F, 7, "bold"), fg=DIM, bg=CARD2, padx=4, pady=2,
                     anchor="w").grid(row=0, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
        if not rows:
            tk.Label(self.news_tbl, text="no high-impact US release in the next 7 days", font=(F, 8), fg=MUTED,
                     bg=CARD, padx=4, pady=2, anchor="w").grid(row=1, column=0, columnspan=11, sticky="nsew")
        for r, (cells, hot) in enumerate(rows, start=1):
            for c, v in enumerate(cells):
                up = None
                if c in (7, 8):                            # the word says the direction; the colour follows it
                    up = True if "UP" in v else False if "DOWN" in v else None
                col = GREEN if c in (5, 9) or up is True else RED if c in (6, 10) or up is False else FG
                tk.Label(self.news_tbl, text=v, font=(F, 8, "bold" if c == 2 else "normal"),
                         fg=AMBER if hot and c < 5 else col, bg=CARD, padx=4, pady=2,
                         anchor="w").grid(row=r, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))

    def draw_price(self, key, sym):
        card = self.cards.get(key)
        t = mt5.symbol_info_tick(sym) if self.ok else None
        if not t or not t.bid:
            if card:
                card["price"].config(text="--", fg=MUTED)
            return
        self.bids[key] = t.bid
        self.asks[key] = t.ask
        prev = self.last.get(key, t.bid)
        arrow, color = ("▲", GREEN) if t.bid > prev else ("▼", RED) if t.bid < prev else ("", FG)
        self.last[key] = t.bid
        if not card:
            return
        digits = 3 if key == "DXYM" else 2
        card["price"].config(text=("%." + str(digits) + "f") % t.bid, fg=color)
        if arrow:                                          # keep the last arrow until the price turns
            card["arrow"].config(text=arrow, fg=color)
        when = ny(dt.datetime.fromtimestamp(t.time_msc / 1000, UTC)).strftime("%H:%M:%S")
        card["side"].config(text=("ask %." + str(digits) + "f\nlast tick %s") % (t.ask, when))
        ch = self.change.get(key)
        if ch is not None:
            card["chip"].config(text="1h %+.2f%%" % ch, bg=GREEN if ch > 0 else RED if ch < 0 else MUTED)
        if key != "DXYM":
            z = self.zones.get(sym, {})
            v = self.vv.get(sym)
            c = card["cells"]
            c["buy"].config(text=("%s - %s" % (z["zlo"], z["zhi"])) if z else "-", fg=GREEN)
            c["sell"].config(text=("%s - %s" % (z["s_zlo"], z["s_zhi"])) if z.get("s_zlo") else "-", fg=RED)
            if v:
                for k, x, lab in (("vol", v["volume"], v["vol_label"]), ("vlt", v["volatility"], v["vlt_label"])):
                    c[k].config(text="%.1fx usual  %s" % (x, lab.upper()),
                                fg=AMBER if lab == "HIGH" else MUTED if lab == "LOW" else FG)
            fl = self.flow.get(sym, {})
            for m in (1, 5, 15, 60):
                f = fl.get(m)
                c["f%d" % m].config(text=("%.0f%% %s" % (100 * f["buy"], "\u25ae" * round(5 * f["buy"]) + "\u25af" * (5 - round(5 * f["buy"])))) if f else "-",
                                    fg=(GREEN if f["buy"] > 0.5 else RED if f["buy"] < 0.5 else FG) if f else DIM)

    def update_vv(self):
        """Volume and volatility against the same time of day, every 30 s, off the UI thread."""
        if time.time() - self.vv_at < 30 or getattr(self, "vv_busy", False) or not self.ok:
            return
        self.vv_at, self.vv_busy = time.time(), True

        def load():
            try:
                for sym in ("XAUUSDm", "BTCUSDm"):
                    v = market_stats.volume_volatility(sym)
                    if v:
                        self.vv[sym] = v
                if True:                                 # DXY too, for its card's table
                    v = market_stats.volume_volatility(DXY)
                    if v:
                        self.vv[DXY] = v
                    self.flow[DXY] = {m: market_stats.flow(DXY, m) for m in (1, 5, 15, 60)}
                for sym in ("XAUUSDm", "BTCUSDm"):
                    self.flow[sym] = {m: market_stats.flow(sym, m) for m in (1, 5, 15, 60)}
            finally:
                self.vv_busy = False
        threading.Thread(target=load, daemon=True).start()

    def flow_text(self, sym):
        fl = self.flow.get(sym, {})
        f15, f60 = fl.get(15), fl.get(60)
        if not (f15 and f60):
            return ""
        return ("flow (tick volume in up vs down 1-min candles):\n  last 15 min  buy %.0f%%  sell %.0f%%\n"
                "  last hour    buy %.0f%%  sell %.0f%%\n" % (100 * f15["buy"], 100 * f15["sell"],
                                                            100 * f60["buy"], 100 * f60["sell"]))

    def check_vv(self):
        """A popup when a symbol's volume or volatility turns HIGH or LOW (at most every 30 min each),
        and when the last 15 minutes' flow is 70% or more on one side."""
        for sym, fl in list(self.flow.items()):
            f15 = fl.get(15)
            v = self.vv.get(sym)
            if not f15 or (v and v["vol_label"] == "LOW") or max(f15["buy"], f15["sell"]) < 0.70:
                continue
            if time.time() - self.flow_alert_at.get(sym, 0) < 1800:
                continue
            self.flow_alert_at[sym] = time.time()
            side = "BUYERS" if f15["buy"] > f15["sell"] else "SELLERS"
            self.alert("%s: %s in control" % (NAMES[sym.upper()], side),
                       "%s, last 15 minutes: %.0f%% of the volume in %s candles.\n\n%s\n"
                       "One-sided flow often pushes the price on; against it, a setup is weaker."
                       % (NAMES[sym.upper()], 100 * max(f15["buy"], f15["sell"]),
                          "up" if side == "BUYERS" else "down", self.flow_text(sym)))
        for sym, v in list(self.vv.items()):
            state = (v["vol_label"], v["vlt_label"])
            old = self.vv_state.get(sym)
            self.vv_state[sym] = state
            if old is None or state == old or state == ("normal", "normal"):
                continue
            if time.time() - self.vv_alert_at.get(sym, 0) < 1800:
                continue
            self.vv_alert_at[sym] = time.time()
            nm = NAMES[sym.upper()]
            self.alert("%s volume %s / volatility %s" % (nm, v["vol_label"], v["vlt_label"]),
                       "%s, %s bar New York:\nvolume %.1fx its usual for this time (%d ticks vs %.0f)\n"
                       "volatility %.1fx its usual\n\n%s\n%s" % (
                           nm, v["bar"], v["volume"], v["ticks"], v["avg_ticks"], v["volatility"], self.flow_text(sym),
                           "HIGH: big players are active, moves run further and stops get hit faster."
                           if "HIGH" in state else
                           "LOW: a quiet market, breakouts often fail and targets take longer."))

    def update_score(self):
        """Every minute, off the UI thread: how each reported setup did (results.py)."""
        if time.time() - self.score_at < 60 or getattr(self, "score_busy", False) or not self.ok:
            return
        self.score_at, self.score_busy = time.time(), True

        def load():
            try:
                self.rows_done = results.record()
            except Exception:                            # noqa: BLE001 - keep the last record
                pass
            finally:
                self.score_busy = False
        threading.Thread(target=load, daemon=True).start()

    def draw_score(self):
        if not self.rows_done:
            self.score.config(text="RESULTS: no setups reported yet")
            return
        lines = []
        for sg, o in reversed(self.rows_done[-3:]):          # the latest three setups
            lines.append("%s NY  %-8s %-4s entry %-10s stop %-10s %-7s %+.2fR  T1 %s" % (
                ny(results.bar_time(sg)).strftime("%m-%d %H:%M"), NAMES.get(sg["symbol"].upper(), sg["symbol"]),
                sg.get("side", "buy").upper(), sg["entry"], sg["stop"], o["result"], o["r"],
                "touched" if o["t1"] else "-"))
        self.log_lbl.config(text="\n".join(lines))
        m = results.summary(self.rows_done)
        if not m["n"]:
            self.score.config(text="RESULTS: %d setup(s), all still open" % m["open"], fg=DIM)
            return
        n = m["n"]
        self.score.config(fg=GREEN if m["r"] > 0 else RED if m["r"] < 0 else DIM, text=(
            "%d finished   \u2022   Target 1 reached %d (%.0f%%)   \u2022   Target 2 reached %d (%.0f%%)   \u2022   "
            "Stop hit %d (%.0f%%)   \u2022   day ended %d   \u2022   total %+.1f x risk%s" % (
                n, m["t1"], 100 * m["t1"] / n, m["win"], 100 * m["win"] / n, m["loss"], 100 * m["loss"] / n,
                m["flat"], m["r"], ("   \u2022   %d still open" % m["open"]) if m["open"] else "")))

    def open_results(self):
        """A window listing every reported setup and what it did."""
        win = tk.Toplevel(self.root, bg=BG)
        win.title("Results")
        win.attributes("-topmost", True)
        tk.Label(win, text="RESULTS  \u2022  every setup the watch reported, had you taken it",
                 font=(F, 12, "bold"), fg=FG, bg=BG).pack(anchor="w", padx=14, pady=(12, 4))
        grid = tk.Frame(win, bg=LINE)
        grid.pack(fill="x", padx=14)
        heads = ["bar (NY)", "symbol", "side", "grade", "entry", "stop", "Target 1", "Target 2", "trend", "replay WIN T2",
                 "result", "R", "T1 touched"]
        for c, h in enumerate(heads):
            tk.Label(grid, text=h, font=(F, 9, "bold"), fg=DIM, bg=CARD2, padx=6, pady=4,
                     anchor="w").grid(row=0, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
        for r, (sg, o) in enumerate(reversed(self.rows_done[-40:]), start=1):
            col = {"WIN T2": GREEN, "LOSS": RED}.get(o["result"], AMBER if o["result"] == "OPEN" else FG)
            vals = [ny(results.bar_time(sg)).strftime("%m-%d %H:%M"), NAMES.get(sg["symbol"].upper(), sg["symbol"]),
                    sg.get("side", "buy").upper(), sg.get("grade", "-"), sg["entry"], sg["stop"], sg.get("target_1r", "-"),
                    sg["target_2r"],
                    {True: "with", False: "against"}.get(sg.get("trend"), "-"),
                    ("%.0f%%" % (100 * sg["win_2r"])) if sg.get("win_2r") is not None else "-",
                    o["result"], "%+.2f" % o["r"], "yes" if o["t1"] else "no"]
            for c, v in enumerate(vals):
                tk.Label(grid, text=v, font=(F, 9), fg=col if c in (10, 11) else FG, bg=CARD, padx=6, pady=3,
                         anchor="w").grid(row=r, column=c, sticky="nsew", padx=(0, 1), pady=(0, 1))
        tk.Label(win, font=(F, 9), fg=MUTED, bg=BG, justify="left", anchor="w", wraplength=1000, text=(
            "Each setup is entered at its candle's close and followed on 1-minute bars: WIN T2 = Target 2 before the "
            "stop (+2R), LOSS = stop first (-1R), FLAT = neither by flat-by (closed there), OPEN = still running. "
            "'T1 touched' = Target 1 came before the stop (a Target 1 trader's win). A candle that reaches both counts "
            "as the stop. No spread or commission: real results are a bit worse. Saved in trader/results.csv."
        )).pack(fill="x", padx=14, pady=(8, 12))

    def update_stats(self):
        """1-hour change for each card and the gold-DXY correlation (every 5 s: bars change slowly)."""
        self.update_vv()
        self.update_score()
        self.draw_score()
        self.check_vv()
        if not self.ok:
            return
        series = {}
        for key, sym in (("XAUUSDM", "XAUUSDm"), ("DXYM", DXY), ("BTCUSDM", "BTCUSDm")):
            c = closed_closes(sym, 25)
            series[key] = c
            bid = self.bids.get(key)
            if len(c) >= 12 and bid:
                self.change[key] = (bid / c[-12] - 1) * 100       # vs the close 12 bars (1 hour) ago
        g, d = series.get("XAUUSDM", []), series.get("DXYM", [])
        rg = [b / a - 1 for a, b in zip(g, g[1:])]
        rd = [b / a - 1 for a, b in zip(d, d[1:])]
        self.corr = correlation(rg, rd)

    def draw_dxy(self):
        g, d = self.change.get("XAUUSDM"), self.change.get("DXYM")
        if g is None or d is None:
            self.cards["DXYM"]["info"].config(text="waiting for bars...")
            return
        if d < -0.02 and g > 0:
            read, col = "DXY falling, gold rising: the dollar backs the gold move  ✔", GREEN
        elif d > 0.02 and g < 0:
            read, col = "DXY rising, gold falling: dollar pressure on gold", RED
        elif d > 0.02 and g > 0:
            read, col = "Both rising: gold is moving against the dollar, unusual, be careful", AMBER
        elif d < -0.02 and g < 0:
            read, col = "Both falling: gold is weak even with a softer dollar", AMBER
        else:
            read, col = "DXY flat: no signal from the dollar", DIM
        corr = ("   |   gold-DXY correlation, 2 hours of 5-min bars: %+.2f (%s)"
                % (self.corr, "moving opposite" if self.corr < -0.3 else "moving together" if self.corr > 0.3
                   else "loosely linked")) if self.corr is not None else ""
        self.cards["DXYM"]["info"].config(fg=col, text="Dollar %s %+.2f%%   Gold %s %+.2f%%  (last hour)\n%s" % (
            "\u25b2" if d > 0 else "\u25bc", d, "\u25b2" if g > 0 else "\u25bc", g, read))
        c = self.cards["DXYM"]["cells"]
        c["buy"].config(text="%+.3f%%  %s" % (d, "UP" if d > 0.02 else "DOWN" if d < -0.02 else "flat"),
                        fg=GREEN if d > 0.02 else RED if d < -0.02 else FG)
        if self.corr is not None:
            c["sell"].config(text="%s (%+.2f)" % ("move opposite" if self.corr < -0.3 else "move together"
                                                  if self.corr > 0.3 else "loose link", self.corr),
                             fg=GREEN if self.corr < -0.3 else AMBER if self.corr > 0.3 else FG)
        v = self.vv.get(DXY)
        if v:
            for k, x, lab in (("vol", v["volume"], v["vol_label"]), ("vlt", v["volatility"], v["vlt_label"])):
                c[k].config(text="%.1fx usual  %s" % (x, lab.upper()),
                            fg=AMBER if lab == "HIGH" else MUTED if lab == "LOW" else FG)
        fl = self.flow.get(DXY, {})
        for m in (1, 5, 15, 60):
            f = fl.get(m)
            c["f%d" % m].config(text=("%.0f%% %s" % (100 * f["buy"], "\u25ae" * round(5 * f["buy"]) + "\u25af" * (5 - round(5 * f["buy"])))) if f else "-",
                                fg=(GREEN if f["buy"] > 0.5 else RED if f["buy"] < 0.5 else FG) if f else DIM)

    # --- current entries ----------------------------------------------------------------------
    def draw_entries(self, now):
        for key, row in self.cells.items():
            sym_key = key.split(":")[0]
            label = "%s %s" % (NAMES[sym_key], "SELL" if key.endswith(":SELL") else "BUY")
            e = next((v for k, v in self.entries.items() if k.upper() == key), None)
            if not e:
                for lbl in row[1:]:
                    lbl.config(text="")
                row[0].config(text=label)
                row[1].config(text="no entry", fg=MUTED)
                continue
            side = side_of(key, e)
            entry, stop = float(e["entry"]), float(e["stop"])
            t1, t2 = (list(map(float, e.get("targets", []))) + [None, None])[:2]
            # a buy is closed at the bid and a sell at the ask: the price its stop and targets see
            px = self.bids.get(sym_key) if side == "buy" else self.asks.get(sym_key)
            risk = (entry - stop) if side == "buy" else (stop - entry)
            r_now = (((px - entry) if side == "buy" else (entry - px)) / risk) if px and risk > 0 else None
            tm = self.tm.get(key, {})
            status = e.get("status", "?").upper()
            if news.news_time(now, self.events):           # a high-impact US release is close
                status += "  \u26a0 NEWS"
            if e.get("trend") and status != "OPEN":          # with or against the 1-hour trend
                status += "  \u2714 trend" if e["trend"] == "with" else "  \u2716 trend"
            if e.get("tools") and status != "OPEN":          # EMA / RSI / MACD on 5m, 15m, 1h
                status += "  score " + e["tools"]
            given = "-"
            if e.get("since"):                                # how long ago this entry was set
                try:
                    age = (now - dt.datetime.strptime(e["since"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC))
                    m = int(age.total_seconds() // 60)
                    given = ("%d min ago" % m) if m < 60 else ("%dh %02dm ago" % divmod(m, 60))
                except ValueError:
                    pass
            vals = [label, status, given, "%.2f" % entry, "%.2f" % stop,
                    "%.2f" % t1 if t1 else "-", "%.2f" % t2 if t2 else "-",
                    "%.2f" % px if px else "--", (("%+.1f x risk" % r_now) if e.get("status") == "open" else
                     ("%.2f to entry" % abs(px - entry))) if r_now is not None else "--",
                    *[("wait" if tm.get(k) == "err" else tm.get(k, "running...")) for k in ("t1", "t2", "stop", "neither")]]
            for lbl, v in zip(row, vals):
                lbl.config(text=v, fg=FG)
            row[0].config(fg=GREEN if side == "buy" else RED)
            row[1].config(fg=GREEN if e.get("status") == "open" else MUTED if e.get("trend") == "against" else AMBER)
            row[2].config(fg=DIM)
            row[4].config(fg=RED)
            row[5].config(fg=GREEN); row[6].config(fg=GREEN)
            if r_now is not None:
                row[8].config(fg=(GREEN if r_now > 0 else RED if r_now < 0 else FG) if e.get("status") == "open" else DIM)
            row[9].config(fg=GREEN); row[10].config(fg=GREEN); row[11].config(fg=RED); row[12].config(fg=DIM)
            if e.get("status") == "open" and px:
                self.check_exits(key, label, side, e, entry, stop, t1, t2, px, now)

    def check_exits(self, key, name, side, e, entry, stop, t1, t2, px, now):
        tag = "%s %.2f %.2f" % (key, entry, stop)        # a changed entry starts its alerts fresh
        if (px <= stop) if side == "buy" else (px >= stop):
            self.once(tag + " stop", "STOP HIT %s" % name, "%s %.2f reached your stop %.2f.\n"
                      "The plan says: get out now." % (name, px, stop))
        for t, label in ((t1, "Target 1"), (t2, "Target 2")):
            if t and ((px >= t) if side == "buy" else (px <= t)):
                self.once(tag + label, "%s HIT %s" % (label.upper(), name), "%s %.2f reached %s %.2f."
                          % (name, px, label, t))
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
            bar = mt5.copy_rates_from_pos("XAUUSDm", mt5.TIMEFRAME_M5, 1, 1)
            bar_t = int(bar[0]["time"]) if bar is not None and len(bar) else None
            if bar_t != getattr(self, "exported_bar", None):   # re-export only when a new bar has closed
                subprocess.run([sys.executable, os.path.join(ROOT, "mt5", "export_candles.py")], cwd=ROOT,
                               capture_output=True, timeout=120, creationflags=NOWIN)
                self.exported_bar = bar_t
            m1 = mt5.copy_rates_from_pos("XAUUSDm", mt5.TIMEFRAME_M1, 1, 1)
            m1_t = int(m1[0]["time"]) if m1 is not None and len(m1) else None
            if m1_t != getattr(self, "levels_bar", None):   # every minute: move the zones and watch rows
                self.levels_bar = m1_t
                try:
                    levels.update(write=True)          # (an open trade is never touched)
                    self.entries = load_json("entries.json", {})
                    self.zones = load_json("live_zones.json", {})
                except Exception:                      # noqa: BLE001 - keep the old levels
                    pass
            jobs, results = [], {}
            for row_key, e in ordered(self.entries):
                key = row_key.upper()
                sym = row_key.split(":")[0]
                side = side_of(row_key, e)
                res = results.setdefault(key, {})
                rates = mt5.copy_rates_from_pos(sym, mt5.TIMEFRAME_M5, 1, 1)   # the last CLOSED bar
                if rates is None or not len(rates):
                    res["t1"] = "no bars"
                    continue
                closes = dt.datetime.fromtimestamp(int(rates[0]["time"]) + 300, UTC)
                entry_time = ny(closes).strftime("%I:%M %p").lstrip("0")
                until = e.get("flat_by", "15:55")
                hh, mm = map(int, until.split(":"))
                now_min = ny(closes).hour * 60 + ny(closes).minute
                reopen = REOPEN.get(sym.upper(), 24 * 60)   # gold's next day starts at 18:00 New York
                if hh * 60 + mm <= now_min < reopen:
                    res.update(t1="market", t2="break")       # between flat-by and the next session
                    continue
                stop = float(e["stop"])
                start = float(e["entry"])
                if e.get("status") == "open":            # in the trade: replay from the live price (bid for
                    tick = mt5.symbol_info_tick(sym)     # a buy, ask for a sell), not an old bar close
                    live = (tick.bid if side == "buy" else tick.ask) if tick else 0
                    start = float(live) if live else float(rates[0]["close"])
                for slot, t in zip(("t1", "t2"), e.get("targets", [])[:2]):
                    t = float(t)
                    if (start <= stop) if side == "buy" else (start >= stop):
                        res[slot] = "stop hit"
                        continue
                    if (start >= t) if side == "buy" else (start <= t):
                        res[slot] = "hit"
                        continue
                    jobs.append((key, slot, (sym, start, stop, t, entry_time, until, side)))
            # every run at once: one process each, so a full refresh takes about as long as one run
            with ThreadPoolExecutor(max_workers=max(1, len(jobs))) as pool:
                outs = list(pool.map(lambda j: run_time_machine(*j[2]), jobs))
            for (key, slot, _), out in sorted(zip(jobs, outs), key=lambda x: x[0][1]):   # t1 before t2
                res = results[key]
                if isinstance(out, str):
                    res[slot], res["err"] = "err", out
                    continue
                res[slot] = "%.0f%%" % (out[0] * 100)
                res["stop"], res["neither"] = "%.0f%%" % (out[1] * 100), "%.0f%%" % (out[2] * 100)
            self.tm.update(results)
            errs = ["%s: %s" % (NAMES.get(k, k), v["err"]) for k, v in self.tm.items() if "err" in v]
            stamp = "time machine (non-stop) updated %s New York" % ny(dt.datetime.now(UTC)).strftime("%I:%M:%S %p")
            self.root.after(0, lambda: self.tm_stamp.config(text=stamp + ("  |  " + "; ".join(errs) if errs else "")))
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
            self.signal.config(text="Last setup  •  %s %s  %s bar UTC  •  entry %.2f  stop %.2f  target %.2f%s"
                               % (s["symbol"], s.get("side", "buy").upper(), s["bar"], s["entry"], s["stop"],
                                  s["target_2r"],
                                  ("  •  WIN %.0f%% / LOSS %.0f%%" % (100 * s["win_2r"], 100 * s["loss"]))
                                  if s.get("win_2r") is not None else ""))
        for s in rows[self.seen_signals:]:
            what = "SELL at resistance" if s.get("side") == "sell" else "pullback BUY"
            if s.get("win_2r") is not None:          # the time machine ran before the setup was reported
                odds = ("10,000 replays to flat-by:\n  WIN  Target 1 first  %.0f%%\n  WIN  Target 2 first  %.0f%%\n"
                        "  LOSS stop first      %.0f%%\n  neither              %.0f%%\n\n"
                        % (100 * (s.get("win_1r") or 0), 100 * s["win_2r"], 100 * s["loss"], 100 * s["neither"]))
            elif s.get("tm_error"):
                odds = "time machine could not run: %s\n\n" % s["tm_error"]
            else:
                odds = ""
            self.alert("NEW %s SETUP %s%s" % (s.get("side", "buy").upper(), s["symbol"],
                                              ("  \u2022  GRADE %s" % s["grade"]) if s.get("grade") else ""),
                       "%s %s (%s bar UTC)\nentry %.2f\nstop %.2f\nTarget 1 %s\nTarget 2 %.2f\n\n"
                       "%s%s%sSignal only: nothing was placed." % (s["symbol"], what, s["bar"], s["entry"], s["stop"],
                                                                 ("%.2f" % s["target_1r"]) if s.get("target_1r") else "-",
                                                                 s["target_2r"],
                       {True: "WITH the 1-hour trend\n", False: "AGAINST the 1-hour trend\n"}.get(s.get("trend"), ""),
                       (("US NEWS close: %s\n" % s["news"]) if s.get("news") else "")
                       + (("Indicators: %s  (%s)\n" % (s["tools"], s.get("tools_detail", ""))) if s.get("tools") else "")
                       + (("Session: %s\n" % s["session"]) if s.get("session") else "")
                       + (("Grade %s: A = with the trend, indicators 70%%+ agree, Target 2 first 34%%+, no news "
                           "close; B = three of those; C = fewer. A+ = A in the New York morning (8-12): the best "
                           "group in the 17-month backtest, +0.20 x risk a trade before spread.\n" % s["grade"])
                          if s.get("grade") else ""),
                       odds))
        self.seen_signals = len(rows)


if __name__ == "__main__":
    root = tk.Tk()
    App(root)
    root.mainloop()
