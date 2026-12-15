"""Export 5-minute candles for XAUUSDm and BTCUSDm from the MetaTrader 5 terminal that is
open and logged in on this computer. Run on Windows, with Python 3 and:  pip install MetaTrader5

    python export_candles.py            (writes trader/mt5/XAUUSDm-5m.csv and BTCUSDm-5m.csv)

Exness server time is GMT+0, so the MT5 timestamps are read as UTC. The tools read these files
instead of Yahoo for gold and bitcoin. Not tested in the cloud session (MT5 is Windows-only)."""

import csv
import datetime
import os
import sys

SYMBOLS = ["XAUUSDm", "BTCUSDm"]
DAYS = 60
OUT = os.path.join("trader", "mt5")


def main():
    try:
        import MetaTrader5 as mt5
    except ImportError:
        print("Install it first: pip install MetaTrader5 (Windows)")
        return 2
    if not mt5.initialize():
        print("MT5 is not running or not logged in. Open MetaTrader 5, log in, then run this again.")
        print("last error:", mt5.last_error())
        return 1
    os.makedirs(OUT, exist_ok=True)
    # Timezone-aware on purpose: MetaTrader5 reads a naive datetime as LOCAL time, so a naive
    # utcnow() on a UTC+3 PC cut the range 3 hours short (the export stopped at 9:35 ET).
    now = datetime.datetime.now(datetime.timezone.utc)
    code = 0
    for sym in SYMBOLS:
        if not mt5.symbol_select(sym, True):
            print("%s: not in your Market Watch. Add it in MT5 (Ctrl+M) and run again." % sym)
            code = 1
            continue
        rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M5, now - datetime.timedelta(days=DAYS), now)
        if rates is None or len(rates) == 0:
            print("%s: no candles returned (%s)" % (sym, mt5.last_error()))
            code = 1
            continue
        path = os.path.join(OUT, "%s-5m.csv" % sym)
        with open(path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["time", "open", "high", "low", "close", "volume"])
            for r in rates:
                w.writerow([int(r["time"]), r["open"], r["high"], r["low"], r["close"], int(r["tick_volume"])])
        print("wrote %s (%d candles)" % (path, len(rates)))
    mt5.shutdown()
    return code


if __name__ == "__main__":
    sys.exit(main())
