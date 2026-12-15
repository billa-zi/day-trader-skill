#!/usr/bin/env bash
# Offline smoke run of the Day Trader tools against the bundled fixtures.
# Run from the repo root:  bash .claude/skills/run-day-trader-skill/smoke.sh
# Nothing is written into the repo; all output goes to a temp folder.
set -u
ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
FIX="$ROOT/tests/fixtures"
W="$(mktemp -d)"
trap 'rm -rf "$W"' EXIT
fails=0

run() {  # run <label> <expected-exit> <command...>
  local label="$1" want="$2"; shift 2
  local out code
  out="$("$@" 2>&1)"; code=$?
  if [ "$code" -eq "$want" ]; then
    echo "ok    $label (exit $code)"
  else
    echo "FAIL  $label (exit $code, wanted $want)"; echo "$out" | tail -5; fails=$((fails+1))
  fi
  LAST="$out"
}

PY="python3 -I"

run "alerts clock (early close day)" 0 \
  $PY "$ROOT/trader-alerts/alerts.py" clock --now "2026-11-27 12:30"
echo "$LAST" | grep -q "early close" || { echo "FAIL  alerts clock did not report the early close"; fails=$((fails+1)); }

run "risk check, fixture orders" 0 \
  $PY "$ROOT/trader-risk/check.py" --orders "$FIX/trader-risk/orders-tsla.json" \
  --config "$ROOT/trader-budget/config.example.json" --portfolio "$W/none" --prices "$W/none" \
  --state "$W/trader/state/broker.json" --now "2026-10-19 10:15" --out "$W/risk.json"
echo "$LAST" | grep -q "1 passed" || { echo "FAIL  risk check did not pass the fixture order"; fails=$((fails+1)); }

run "timemachine replay, TSLA fixture" 0 \
  $PY "$ROOT/trader-timemachine/timemachine.py" run --symbol TSLA --date 2026-10-19 --entry 364.18 \
  --stop 358.32 --target 370.04 --entry-time 10:15 --offline "$FIX/trader-timemachine/TSLA-60d5m.json.gz" \
  --now "2026-10-19 10:15" --replays 300

run "scanner universe, offline symbol lists" 0 \
  $PY "$ROOT/trader-scanner/scan.py" universe --offline "$FIX/trader-scanner/symdir" --out "$W/uni.json"

echo
if [ "$fails" -eq 0 ]; then echo "smoke: all passed"; else echo "smoke: $fails failed"; exit 1; fi
