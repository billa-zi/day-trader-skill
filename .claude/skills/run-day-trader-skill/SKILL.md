---
name: run-day-trader-skill
description: Run, smoke-test, or drive the Day Trader tools (scanner, entry timer, exit planner, risk check, time machine, alerts, broker tickets) from the repo. Use when asked to run, start, test, check, or screenshot the day trader tools, or to confirm a change works.
---

# Run the Day Trader tools

Paths below are relative to the repo root (`/home/user/day-trader-skill`).

The tools are plain Python 3.8+ scripts from the standard library. There is no
GUI and no server. "Driving" means running each script with arguments and checking
its output and exit code. Nothing needs installing.

## Prerequisites

- Python 3.8 or newer (verified with 3.13).
- Nothing to `pip install`.
- Network is not needed for the offline path below. Live data (Yahoo, SEC, Nasdaq)
  needs internet access.

## Agent path: run the smoke script first

```bash
bash .claude/skills/run-day-trader-skill/smoke.sh
```

Expected last line: `smoke: all passed` (exit 0). It runs four tools against the
bundled fixtures in `tests/fixtures/`, writes only to a temp folder, and deletes it
on exit.

## Run the test suite

```bash
python3 -I -m unittest discover -s tests -p "test_*.py"
```

Expected: `Ran 328 tests` and `OK`. The `-I` flag is needed so a stray local file
cannot shadow a standard-library module.

## Run one tool

Each tool is a script with subcommands. Use `--help` to see the options:

```bash
python3 -I trader-alerts/alerts.py clock --now "2026-11-27 12:30"
python3 -I trader-scanner/scan.py universe --offline tests/fixtures/trader-scanner/symdir --out /tmp/uni.json
python3 -I trader-timemachine/timemachine.py run --symbol TSLA --date 2026-10-19 --entry 364.18 \
  --stop 358.32 --target 370.04 --entry-time 10:15 \
  --offline tests/fixtures/trader-timemachine/TSLA-60d5m.json.gz --now "2026-10-19 10:15" --replays 300
python3 -I trader-risk/check.py --orders tests/fixtures/trader-risk/orders-tsla.json \
  --config trader-budget/config.example.json --portfolio /tmp/none --prices /tmp/none \
  --state /tmp/trader/state/broker.json --now "2026-10-19 10:15" --out /tmp/risk.json
```

Each run prints a plain-English result. `--offline` points a tool at fixture data
instead of the network. Pass `--now` to pin the clock, so output is repeatable.

Pass `--out` (risk check) or `--write` (time machine) to a path under `/tmp` while you
explore, so no state is left behind in the repo.

## Human path

Not applicable. There is no long-running process to start. Each tool is a one-shot
command.

## Gotchas

- Run the tools from the repo root, or pass absolute paths. The `--offline`
  fixture paths are relative to the repo.
- `--now` takes a New York time like `"2026-10-19 10:15"` for the risk check and the
  time machine. It defaults to the real clock, so results change between runs unless
  you pin it.
- The NYSE calendar (holidays, early closes) is hard-coded for 2026 and 2027, in
  `trader-alerts/alerts.py`, `trader-exit/exit.py` and `trader-entry/entry.py`. Check
  those lists before trusting a schedule in another year.
- The risk check reads `trader/portfolio.json` or a `budget` from the config. With
  neither, it refuses to run.
- `ticket.py` never places orders. It records your yes and prints the exact call to
  make. Keep the broker disconnected while testing.

## Troubleshooting

- `timemachine.py: with --symbol also give --stop, --target, --entry-time`
  The `run --symbol` form needs all three levels. Add `--stop`, `--target` and
  `--entry-time` (for example `--entry-time 10:15`).
- `check.py: no trader/portfolio.json and no budget in the config: nothing to check the orders against`
  Pass `--config trader-budget/config.example.json`, or give the folder a
  `trader/portfolio.json`.
