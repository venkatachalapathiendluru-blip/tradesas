# TradeAssist Pro — CAI First-Day Capture Validation (2026-09-16)

**Report date:** 2026-09-16 (Wed) · Session in progress at time of writing (~10:17 IST)
**Scope:** Read-only verification that the hardened CAI data-collection foundation captured + preserved trustworthy real 1-minute option-tape rows (`OrderFlowBar` + `OISnapshot`) for NIFTY/SENSEX/BANKNIFTY during the live session.
**Operative constraint:** `REAL_BROKER_CALLS = 0`; no CAI/signal/execution implementation; no git operations; no modification of providers, retention, or thresholds. Nothing was modified.

---

## 1. Snapshots

| Tab/table | 2026-09-16 so far | Notes |
|---|---|---|
| `OrderFlowBar` | 408 rows/index (12 distinct IST minutes: 09:31–09:35, 09:56–09:57, 10:12–10:16) | 34 rows/min (ATM±8 steps × CE/PE) |
| `OISnapshot` | NIFTY 288 / SENSEX 453 / BANKNIFTY 450 rows (3 five-min buckets: 09:31, 09:35, 09:56) | 5-min cadence |
| Provenance (today) | `100% REAL_LIVE` in both tables | 0 synthetic/placeholder ever |
| `CaptureSession` ledger | No 2026-09-16 row yet | Written at 15:40 IST by `record_session_coverage` |
| Redis L2 (optchain) | Present + fresh since 10:11:12 (TTL ~55–62s at 10:12); absent 09:58–10:11 | Feed recovered |
| Cache age at snapshot | NIFTY 19.6s / SENSEX 16.3s / BANKNIFTY 13.1s · source `upstox` | Live |

Coverage (compute_coverage, read-only) at 10:16:52 IST:

| Index | Status | Expected | Observed | Missing | % |
|---|---|---|---|---|---|
| NIFTY | PARTIAL | 375 | 12 | 363 | 3.2 |
| SENSEX | PARTIAL | 375 | 12 | 363 | 3.2 |
| BANKNIFTY | PARTIAL | 375 | 12 | 363 | 3.2 |

Gap ranges (interim; session ongoing): `09:15–09:30`, `09:36–09:55`, `09:58–10:11`, tail `10:17–15:30` not yet elapsed.

## 2. Workers & Infrastructure

| Component | PID | Started (IST) | State at 10:16 |
|---|---|---|---|
| Redis | 724 | 09:50 | UP, db0/1/2 OK |
| Daphne #1 | 8297 | 09:56 | **exited ~10:11** (feed frozen ~09:56:15–10:11) |
| Daphne #2 | 14774 | 10:11:12 | UP on 8002, feed fresh |
| Celery worker+beat | 8313 + pool 8321–8325 | 09:56 | UP (capture/snapshot tasks firing every minute) |
| FastAPI | 8335 | 09:56 | UP on 8003 |
| Guardian | 792 (pts/2) | — | Supervises; performed the 10:11 Daphne restart |

At 09:51 IST only Redis was running; Daphne+Celery+FastAPI were started 09:55:36/09:56. Upstox OAuth: valid (`ta:1:upstox_access_token` TTL ≈ 13.9 h; `upstox_token_valid_v1` TTL ≈ 75 s, rolling).

## 3. Heatmaps

OFB minutes captured per index (all three identical):
`09:31 09:32 09:33 09:34 09:35 | 09:56 09:57 | 10:12 10:13 10:14 10:15 10:16`

OI buckets captured: `09:31`, `09:35`, `09:56` (subsequent 5-min buckets skipped until feed recovered; next expected 10:15/10:16 run).
Recovered and live at snapshot time (last OFB minute 10:16:00, <52 s old).

## 4. Pipelines

Beat schedule (settings.py 798–828) — all firing on schedule:
- `traps.capture_orderflow` — every 1 min, 9–15h, Mon–Fri → `cvd_engine.capture_orderflow`
- `traps.snapshot_oi_flow` — every 5 min, 9–15h, Mon–Fri → `oi_flow.take_snapshot`
- `traps.fetch_intraday_candles` — every 2 min
- `traps.record_session_coverage` — 15:40 Mon–Fri (EOD ledger)
- `traps.cleanup_old_snapshots` — 01:30 daily (retention)

Heartbeats (`ta:1:hb:traps:*`, Redis db2, 600 s TTL) are live: capture_orderflow TTL observed re-set (540→585 across a 15 s gap), snapshot_oi_flow TTL ~470–585. Both capture consumers are running.

## 5. Capture Routes

- `cvd_engine.capture_orderflow` (traps/cvd_engine.py:38): rejects `source == "synthetic"` (line 67); enforces freshness ceiling (`data_cache.get_age` vs `OPTION_TAPE_MAX_FEED_AGE_SECONDS=180`, line 71–77); same-minute dedup via `timestamp__gte=minute_start` (lines 79–87); writes 34 rows/min tagged `REAL_LIVE` (lines 161–184). `delta = volume_delta * aggression` (line 152) — signed-volume order flow, NOT Greek delta (per mission warning).
- `oi_flow.take_snapshot` (traps/oi_flow.py:16): same synthetic/freshness guards (lines 37–41); same-bucket dedup (lines 49–60); writes `REAL_LIVE` (line 95).
- Feed producer: `optionchain.data_cache.start_background_feed()` — Upstox primary → Angel → synthetic fallback (`_refresh_one`, data_cache.py:359–488), L1 + Redis L2 (`optchain:*`) with 60 s TTL.

## 6. History (Comparison: 2026-09-14 / 2026-09-15)

`CaptureSession` ledger (authoritative):

| Date | Index | Status | Exp | Obs | Missing | % |
|---|---|---|---|---|---|---|
| 09-15 | NIFTY | PARTIAL | 375 | 272 | 103 | 72.53 |
| 09-15 | SENSEX | PARTIAL | 375 | 271 | 104 | 72.27 |
| 09-15 | BANKNIFTY | PARTIAL | 375 | 260 | 115 | 69.33 |

- 09-15 gap ranges exist (e.g., NIFTY `10:47–11:58`, `13:26–13:27`, `15:06–15:30`); **the readiness audit called 09-15 "full" — the ledger says PARTIAL (~72%)**. Fact recorded; discrepancies not modified.
- 09-14 has tape rows (154 observed minutes NIFTY) but NO ledger row (predates ledger); coverage_report() surfaces it as MISSING.
- **09-16 (today): PARTIAL at capture time, 3.2% and rising; feed healthy from 10:12.** Final completeness authoritative only after the 15:40 ledger run.

## 7. Naturally Occurring Interruptions (documented, not caused)

| Window (IST) | Component | Observable effect | Missing capture |
|---|---|---|---|
| 09:15–09:30 | Feed/consumer warmup | No bars until first bar 09:31:32 | 16 min |
| ~09:36–09:55 | Option-chain feed stale; worker death | 0-row logs 09:42–09:45; WATCHDOG 09:42 "16 min stale"; only Redis at 09:51 | 20 min |
| 09:58–10:11 | Daphne #1 feed loop frozen (silent) | Per-minute skips "feed 999s old"; Redis L2 keys absent; MBIE observed_at frozen 09:56:05 | 14 min |
| 10:11:12 | Guardian restarted Daphne (#2, PID 14774) | Fresh feed; L2 keys reappear | — (recovery) |

Total missing before recovery: ~50 min. **Correctness guards held throughout**: no stale/fabricated bars were written (0 rows instead of bad rows).

## 8. No-Op Visits

All checks were read-only: PostgreSQL-in-shell queries, `redis-cli` GET/TTL/SCAN, `/proc` thread inspection, log reads (`logs/celery.log`, `/tmp/daphne.log`), `ss`/`ps` process inspection, and the Django test suite (separate test DB). No DB/Redis writes, no API order calls, no code edits, no git operations. `REAL_BROKER_CALLS = 0`.

## 9. Integration Delta (foundation spec vs live reality)

- Foundation claim "full 09-15 session" is not upheld by the ledger we verified (PARTIAL ~72%). Minor spec/history discrepancy.
- Feed self-healing (watchdog) did not operate as designed in practice (see §15).
- Everything else in the foundation behaved as specified: same-minute/bucket dedup (0 dup groups), provenance tagging, freshness ceiling, 0-row-on-stale behavior, heartbeat TTL, beat schedule, retention untouched.

## 10. Retention Ownership

- `RETAIN_OPTION_TAPE_DAYS = 45` (settings; env-overridable). `cleanup_old_snapshots` (traps/tasks.py:122–139) deletes only rows older than cutoff (01:30 daily). No deletions observed; all 09-14/09-15/09-16 tape rows intact. Nothing in today's run touches retention.

## 11. Logging

- Every minute of the frozen window produced a celery WARNING + INFO: e.g. `10:05–10:11 "Orderflow capture skipped for NIFTY — feed 999s old (> ceiling 180.0s)"` and `"Orderflow bars saved: 0 rows across 3 indices"`.
- daphne.log shows feed start logs (`09:55:36`, `10:11:11`) but **zero** `Cache feed stalled … restarted as gen N` lines — the in-process recovery path never logged.
- MBIE market-state also exposed freshness `MISSING` (`observed_at 09:56:05`).

## 12. Threshold Policy

- Freshness ceiling `OPTION_TAPE_MAX_FEED_AGE_SECONDS = 180` honored (verified: bars only while feed ≤ 180s; skips beyond).
- Signal/other thresholds untouched. `FEED_STALL_THRESHOLD = 120.0` (data_cache.py:902) is the producer-side watchdog bar.

## 13. CAI Gate

- Qualifying sessions for CAI research (docx: "At least 10–20 recent trading sessions where adequate data exists", expiry + non-expiry, NIFTY + SENSEX):
  - Sessions meeting `AssetStatus`/ledger `COMPLETE` (≥99.9%): **0** (09-15 is PARTIAL 72%; 09-14 missing ledger row; 09-16 in progress ~3%).
  - Fully-adequate qualifying count: **0 of 10–20 required** → **CAI is NOT ready**. `CAI_NOT_READY_DATA_ACCUMULATION_CONTINUES`.
- Accumulation continues (capture healthy as of snapshot; EOD ledger at 15:40 is authoritative).

## 14. Ranks / Prioritization

1. **HIGH** — producer feed loop silent freeze + non-functional internal watchdog (§15). Starves capture (~50 min lost today) with no in-band alert until EOD ledger.
2. **LOW** — readiness-audit vs ledger "full/partial" mismatch; cosmetic.
3. **INFO** — pre-09:31 warmup window and `Internal Server Error: /option-chain/` (10:11:14, transient after restart).

## 15. Design Decisions — FOUND_DEFECT (recorded, NOT fixed)

- **File:** `optionchain/data_cache.py`
- **Lines:** `_feed_watchdog` 955–988; `start_background_feed` 991–1011; design intent comment 958–963.
- **Behavior:** the round-robin option-chain feed loop can silently freeze (a blocking call in `_refresh_one`) and the internal watchdog does NOT recover it as designed — no `Cache feed stalled … restarted as gen N` log was ever emitted during either today's freeze (~09:36–09:55 pre-restart, and 09:58–10:11 on Daphne #1). Recovery required an external guardian restart (Daphne PID 8297 → 14774, 10:11:12). Capture is starved silently; only the correctness guards (freshness ceiling → 0 rows) prevented fabrication; nothing alerts operators before the 15:40 EOD ledger.
- **Evidence:** (1) celery.log per-minute skips `feed 999s old (> ceiling 180.0s)` 09:58–10:11; (2) MBIE observed_at frozen at 09:56:05/09:56:09, freshness MISSING at 10:05; (3) Redis `ta:1:optchain:*` absent when scanned (~10:04), present again after 10:11; (4) `data_cache.get_age()` = 999.0 at 10:04 vs 13–20 s after recovery; (5) daphne.log shows feed-start at 09:55:36 and 10:11:11 with no stall-warning in between; (6) process table: daphne 8297 (09:56) gone, daphne 14774 (10:11) listening.
- **Severity:** HIGH (silent producer freeze → tape-minute data loss; alert gap until EOD).
- **Proposed next task (do NOT auto-start):** instrument feed-loop liveness (last-progress telemetry + thread-stack dump on stall) and add an out-of-process/heartbeat-based alert that fires when option-chain feed age exceeds the ceiling for N consecutive minutes, independent of the in-process watchdog; verify watchdog restarts actually log and restart reliably.

## 16. Generated Artifacts

- Foundation test suite `tests/test_cai_data_collection_foundation.py`: **16 passed** (pytest, separate test DB, no broker calls).
- This report.


## Final Status

`FOUND_DEFECT` (silent option-chain feed freeze with non-recovering in-process watchdog, evidenced 2026-09-16 09:58–10:11 IST) — CAI readiness: `CAI_NOT_READY_DATA_ACCUMULATION_CONTINUES` (0 of 10–20 qualifying sessions; today PARTIAL 3.2% and climbing at snapshot; final coverage pending 15:40 ledger run).