"""The asset calendar block is copied into each skill (they install separately).
Every copy must match, or gold and bitcoin would be judged differently by different tools."""

import os
import unittest

from _load import ROOT

MARK_START = "# --- asset calendar"
MARK_END = "# --- end asset calendar ---"
FILES = ["trader-risk/check.py", "trader-alerts/alerts.py", "trader-news/news.py",
         "trader-analyst/facts.py", "trader-broker/ticket.py", "trader-budget/size.py",
         "trader-entry/entry.py", "trader-exit/exit.py", "trader-scanner/scan.py",
         "trader-timemachine/timemachine.py"]


def block(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        text = fh.read()
    start = text.index(MARK_START)
    end = text.index(MARK_END) + len(MARK_END)
    return text[start:end]


class CalendarSync(unittest.TestCase):
    def test_every_copy_of_the_asset_calendar_matches(self):
        first = block(FILES[0])
        for rel in FILES[1:]:
            self.assertEqual(block(rel), first, "%s differs from %s" % (rel, FILES[0]))


if __name__ == "__main__":
    unittest.main()
