# Local paper-trading validation — 7 consecutive calendar days

Local only. Paper only. No step below places a real order, and none needs one.
Evidence comes from `manage.py paper_validation` (read-only) and
`manage.py service_health`; files land in `logs/paper_validation/`.

A day counts only when its **complete-day** report (generated after 15:30 IST)
is saved and lists **no NO-GO item**. `paper_validation summary` reports
`COMPLETE` only after 7 such consecutive calendar days. Weekends and holidays
count as calendar days; save their report too (it should show 0 signals and
0 trades). Backtests and replays never substitute for a day.

## Day 0 — once, before the first session (owner)

1. Decide what to do with the 12 test messages left in the runtime `celery`
   queue on 2026-10-13 (origin: an un-isolated pytest run). Workers started
   with `start_trading.sh` consume the `celery` queue, so these tasks will run.
2. `venv/bin/python manage.py paper_validation preflight` → must end `GO (no FAIL)`.
   A FAIL on `live_profiles`, `live_futures`, `live_deployments`,
   `engine_live_switch` or `engine_stages` means a real order is possible.
3. `ENGINE_LIVE` unset in `.env`; `EXIT_V2_LIVE` irrelevant while everything is paper.
4. Decide the EOD time (15:24 uncommitted vs 15:15) and migration 0041
   (see the audit report, "Owner decisions").
5. Optional: add `HEALTHCHECK_AUTORESTART=1` to `.env` so the 2-minute cron
   health check restarts a crashed Celery role (flock-guarded; it reaps an
   orphaned beat first and never starts a second one).

## Every calendar day

| Time (IST) | Action | Pass |
|---|---|---|
| 08:30 | Host, Redis, Postgres up; disk > 20 % free | yes |
| 08:40 | `manage.py paper_validation preflight` | `GO (no FAIL)` |
| 08:45 | `bash start_trading.sh` (once; no restarts until 15:35). Note git SHA + time in `logs/deploy.log` | starts main + exits workers |
| 08:50 | `bash scripts/celery_ctl.sh status` | `main=1 exits=1 exit_queue=1 orphans=0` |
| 09:00–09:10 | Staff login → `/marketdata/upstox/auth/` (data feed). War Room banner "Live data" | preflight `data_NIFTY` = FRESH |
| 09:30, hourly | `manage.py service_health --no-web` | `HEALTHY`; `exit_tasks` shows no expired/late/failed |
| 15:30–15:45 | No OPEN paper trades after the EOD close | `trades.open == 0` |
| 16:00 | `manage.py paper_validation day --save` | `no_go: []` |
| 16:05 | `manage.py paper_validation summary` | progress `n/7` |

Weekend / holiday: run only the 16:00 and 16:05 steps (services may stay stopped).

## What the daily report records (never invented)

- Signals per engine: count, CE/PE, duplicate-contract tags, missing contract
  identity, quote provenance (fresh ≤ 30 s / stale / missing), outcomes.
- Paper trades: engine (UNKNOWN when unattributable — never TREND), entry/exit,
  exit reason, duration, entry-quote provenance, **gross P&L**, **estimated
  charges** (brokerage, STT, exchange, SEBI, stamp, GST via
  `backtesting/signal_replay.round_trip_charges`), **net after estimated
  charges** — per account and one-per-signal (paper accounts copy signals).
- Grade conflicts (signal graded WIN while its trade lost, or LOSS while it won).
- Exit-task counters (dropped/expired, late > 2 s, failed) and health alerts
  from `logs/healthcheck.log` (`null` = log missing = not observed).

## NO-GO conditions (any one → the day does not count; investigate before continuing)

| Condition | Source |
|---|---|
| Stale data: a signal priced on a quote older than 30 s | `signals_by_engine.*.quote_stale` |
| Unverified fill: paper trade without entry-quote provenance | `trades.rows[].entry_quote_provenance` |
| Attribution gap: trade of UNKNOWN engine | `trades.unattributed` |
| Inconsistent grading | `grade_conflicts` |
| Exit checks dropped, late (> 2 s) or failed | `exit_task_counters` |
| Crash / stall / backlog / orphan alert | `health_alerts` |
| Unexplained P&L: closed trade without exit price or P&L | `trades.closed_missing_fields` |
| Open paper trade after 15:30 | `trades.open` |
| Missing contract identity on a signal | `signals_by_engine.*.missing_contract_identity` |
| Preflight FAIL (any live path enabled) | `paper_validation preflight` |
| Broken risk limit (daily loss / max open trades exceeded) | AutoTrade page + `trades.rows` — **manual check, not automated** |

## Failure drills (once each, paper mode, outside 15:00–15:35)

1. `kill -9` the exits worker master → within 2 min the cron health check
   alerts "EXITS worker is DOWN" (and restarts it if auto-restart is on).
2. `kill -9` the main worker master → alert "Celery worker is DOWN" plus
   "orphaned Celery process" (the embedded beat survives and keeps
   publishing); `bash scripts/celery_ctl.sh start` reaps it and starts one main.
3. Stop the Upstox feed → preflight/data rows show STALE/UNAVAILABLE and the
   banner shows estimated prices; signals pause ("No live option LTP").
4. Restart mid-trade → the open paper trade is still monitored and exits.

Seven days cannot establish an edge; the outcome of this validation is
"the system behaved correctly and observably for 7 days", not "it is profitable".
