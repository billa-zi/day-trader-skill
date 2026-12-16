"""US economic news that moves gold, the dollar and bitcoin: this week's calendar.

    python trader-entry/news.py          # the coming US events, high and medium impact

The calendar is the free weekly feed at nfs.faireconomy.media (the Forex Factory calendar as JSON:
title, country, date with its UTC offset, impact, forecast, previous; no actual figures). It is
fetched at most once an hour and kept in trader/calendar.json, so the trade window and a restart
do not hit the site again. Only USD events count: CPI, PPI, jobs (NFP), retail sales, the Fed.

A high-impact US release often moves gold $10-30 in seconds and can jump past a stop. The window
shows the next one with a countdown, warns 15 minutes before, and marks the entries while one is
close (30 minutes before to 15 minutes after).
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CACHE = os.path.join(ROOT, "trader", "calendar.json")
URL = "https://nfs.faireconomy.media/ff_calendar_thisweek.json"
REFETCH = 3600                     # seconds between downloads
BEFORE, AFTER = 30, 15             # minutes around a high-impact event that count as "news time"


def fetch():
    """This week's events, from the cache when it is under an hour old."""
    try:
        if time.time() - os.path.getmtime(CACHE) < REFETCH:
            with open(CACHE, encoding="utf-8") as fh:
                return json.load(fh)
    except (OSError, ValueError):
        pass
    try:
        req = urllib.request.Request(URL, headers={"User-Agent": "Mozilla/5.0 (trade-window)"})
        data = json.load(urllib.request.urlopen(req, timeout=20))
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        tmp = CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh)
        os.replace(tmp, CACHE)
        archive(data)
        return data
    except Exception:                                 # noqa: BLE001 - offline: use the old copy
        try:
            with open(CACHE, encoding="utf-8") as fh:
                return json.load(fh)
        except (OSError, ValueError):
            return []


def archive(data):
    """Keep every USD event ever fetched in trader/calendar_history.jsonl (one per line, no repeats),
    so each release builds its own history: how gold and bitcoin moved the last times it came out."""
    path = os.path.join(os.path.dirname(CACHE), "calendar_history.jsonl")
    seen = set()
    try:
        with open(path, encoding="utf-8") as fh:
            seen = {(r.get("date"), r.get("title")) for r in map(json.loads, fh) if r}
    except (OSError, ValueError):
        pass
    new = [e for e in data if e.get("country") == "USD" and (e.get("date"), e.get("title")) not in seen]
    if new:
        with open(path, "a", encoding="utf-8") as fh:
            for e in new:
                fh.write(json.dumps(e) + "\n")


def us_events(data, impacts=("High", "Medium")):
    """[(utc time, impact, title, forecast, previous)] for USD events, oldest first."""
    out = []
    for e in data:
        if e.get("country") != "USD" or e.get("impact") not in impacts:
            continue
        try:
            t = dt.datetime.fromisoformat(e["date"]).astimezone(dt.timezone.utc)
        except (KeyError, ValueError):
            continue
        out.append((t, e["impact"], e.get("title", "?"), e.get("forecast") or "", e.get("previous") or ""))
    return sorted(out)


def upcoming(now, data=None):
    """US events from AFTER minutes ago on; the first is the next (or the one just out)."""
    data = fetch() if data is None else data
    return [e for e in us_events(data) if e[0] >= now - dt.timedelta(minutes=AFTER)]


def news_time(now, events):
    """The high-impact event inside the danger window around now, or None."""
    for e in events:
        if e[1] == "High" and -BEFORE <= (now - e[0]).total_seconds() / 60 <= AFTER:
            return e
    return None


if __name__ == "__main__":
    now = dt.datetime.now(dt.timezone.utc)
    evs = upcoming(now)
    if not evs:
        sys.exit("no US events left this week (or the calendar could not be fetched)")
    for t, imp, title, fc, prev in evs:
        mins = (t - now).total_seconds() / 60
        print("%s UTC  %-6s %-40s forecast %-6s previous %-6s  in %+.0f min"
              % (t.strftime("%a %H:%M"), imp, title, fc, prev, mins))
