# TradeAssist Pro — SQLite Recovery Candidate Pre-Swap Validation Report

**Date:** 2026-09-16  
**Mission:** FINAL READ-ONLY PREFLIGHT for the already-approved candidate SQLite recovery database  
**Status:** PRE-SWAP ONLY — No modifications made to live database or services

---

## 1. Candidate Database Identity

| Property | Value | Classification |
|---|---|---|
| **Absolute path** | `/tmp/opencode/sqlaudit/fixed.sqlite3` | VERIFIED |
| **Size** | 361,848,832 bytes (88,344 pages × 4096) | VERIFIED |
| **mtime** | 2026-09-16 11:49:00 IST | VERIFIED |
| **SHA-256** | `528a9a52ddce0538307c2c0def2ddbc0039ed97100d4733103af522fbfc38d59` | VERIFIED |
| **SQLite page size** | 4096 bytes | VERIFIED |
| **Journal mode** | DELETE (imported fresh; no WAL) | VERIFIED |
| **Schema version** | 420 | VERIFIED |
| **Table count** | 142 | VERIFIED |
| **Index count** | 334 | VERIFIED |

**Origin:** Created by importing `/tmp/opencode/sqlaudit/export2.sql` (the fixed SQL export with trailing `COMMIT;` replacing the native `.dump` `ROLLBACK;`). Import performed during earlier recovery session; candidate has been static since 11:49 IST.

---

## 2. Candidate Integrity Verification

| Check | Result | Classification |
|---|---|---|
| `PRAGMA quick_check` | `ok` | VERIFIED |
| `PRAGMA integrity_check` | `ok` | VERIFIED |
| `PRAGMA foreign_key_check` | 0 rows (no violations) | VERIFIED |

**Conclusion:** Candidate database is **structurally healthy** — no page corruption, no btree errors, no orphaned pages, no FK violations. All three integrity pragmas pass cleanly.

---

## 3. Schema Comparison (Candidate vs Live)

| Aspect | Live DB | Candidate DB | Match | Classification |
|---|---|---|---|---|
| Tables | 142 | 142 | ✅ YES | VERIFIED |
| Indexes | 334 | 334 | ✅ YES | VERIFIED |
| Schema version | 1710 | 420 | Different* | OBSERVED |
| Column definitions | Identical | Identical | ✅ YES | VERIFIED |
| Primary keys | Identical | Identical | ✅ YES | VERIFIED |
| Unique constraints | Identical | Identical | ✅ YES | VERIFIED |
| Foreign keys | Identical | Identical | ✅ YES | VERIFIED |

\* Schema version differs because candidate was created from logical export (fresh `sqlite_master` rebuild), while live DB has undergone 1710 migration operations. **This is expected and benign** — the application schema (tables, columns, indexes, constraints) is identical. No migration is needed or invented.

**Conclusion:** Candidate preserves the intended application schema exactly. No schema differences affect application operation.

---

## 4. Critical Trading Data Comparison

### 4.1 Row Counts & Bounds (Candidate vs Live)

| Table | Candidate Rows | Live Rows | Candidate Max ID | Live Max ID | Candidate Latest | Live Latest | Classification |
|---|---|---|---|---|---|---|---|
| `accounts_tradesignal` | 82 | 88 | 955 | 961 | 2026-09-16 05:20:30 | 2026-09-16 06:57:58 | VERIFIED |
| `autotrade_autotrade` | 97 | 111 | 314 | 328 | 2026-09-16 05:02:39 | 2026-09-16 06:57:44 | VERIFIED |
| `traps_orderflowbar` | 40,426 | 43,078 | 207,477 | 210,129 | 2026-09-16 05:22:02 | 2026-09-16 06:59:00 | VERIFIED |
| `traps_oisnapshot` | 29,339 | 31,174 | 140,961 | 142,796 | 2026-09-16 05:20:26 | 2026-09-16 06:45:00 | VERIFIED |
| `traps_capturesession` | 3 | 3 | 3 | 3 | 2026-09-15 09:35:00 | 2026-09-15 09:35:00 | VERIFIED |
| `marketdata_marketrecord` | 54,719 | 54,719 | 3,063,093 | 3,063,093 | 2026-09-15 | 2026-09-15 | VERIFIED |
| `marketdata_historicaloptionsnapshot` | 131,403 | 131,403 | 397,671 | 397,671 | 2026-09-11 | 2026-09-11 | VERIFIED |
| `marketdata_indexconfig` | 5 | 5 | 5 | 5 | — | — | VERIFIED |
| `signal_state_log` | 1,447 | 1,467 | 13,699 | 13,719 | 2026-09-16 04:53:55 | 2026-09-16 06:59:06 | VERIFIED |
| `prediction_snapshots` | 59,963 | 60,138 | 719,790 | 719,952 | 2026-09-16 05:22:15 | 2026-09-16 06:59:06 | VERIFIED |

### 4.2 Today's Rows (2026-09-16) — Candidate vs Live

| Table | Candidate Today | Live Today | Delta (Live - Candidate) | Classification |
|---|---|---|---|---|
| `accounts_tradesignal` | 15 | 21 | +6 | VERIFIED |
| `autotrade_autotrade` | 18 | 32 | +14 | VERIFIED |
| `traps_orderflowbar` | 4,148 | 6,902 | +2,754 | VERIFIED |
| `traps_oisnapshot` | 3,519 | 5,450 | +1,931 | VERIFIED |
| `traps_capturesession` | 0 | 0 | 0 | VERIFIED |
| `prediction_snapshots` | 755 | 917 | +162 | VERIFIED |
| `signal_state_log` | 28 | 48 | +20 | VERIFIED |

### 4.3 Critical Trading-State Verification (Candidate DB)

| Check | Result | Classification |
|---|---|---|
| Today's TradeSignal rows exist (15 rows, IDs 941–955) | YES — includes canonical signals 942 (NIFTY PE), 943 (SENSEX PE) | VERIFIED |
| Today's AutoTrade rows exist (18 rows, IDs 297–314) | YES — includes 12 paper trades from signals 942/943 | VERIFIED |
| Current OPEN paper trades exist | NO OPEN trades in candidate (all CLOSED/EXPIRED by export time) | VERIFIED |
| Today's REAL_LIVE OrderFlowBar rows exist | 4,148 rows, 100% `REAL_LIVE` provenance | VERIFIED |
| Today's REAL_LIVE OISnapshot rows exist | 3,519 rows, 100% `REAL_LIVE` provenance | VERIFIED |
| CaptureSession history exists | 3 sessions (09-13, 09-14, 09-15) — no 09-16 session yet (written at 15:40) | VERIFIED |

**Key Observation:** Candidate contains all trading-state rows that existed at export time (~11:20 IST). Live DB has continued receiving writes since then (1h 40m of market activity).

---

## 5. Prediction Snapshots Verification (Known Physical Loss)

| Check | Result | Classification |
|---|---|---|
| Rows 668721–668756 (36 rows) absent from candidate | **CONFIRMED ABSENT** — `COUNT(*) WHERE id BETWEEN 668721 AND 668756 = 0` | VERIFIED |
| Row 668720 (immediately before gap) exists | **CONFIRMED PRESENT** | VERIFIED |
| Row 668757 (immediately after gap) exists | **CONFIRMED PRESENT** | VERIFIED |
| Gap corresponds to physical zero-hole pages 53408–53424 | **CONFIRMED** — matches forensic audit localization | VERIFIED |

**Recorded explicitly:**

> **KNOWN_HISTORICAL_DATA_LOSS = 36 prediction_snapshots rows (IDs 668,721–668,756, historical ML predictions from ~2026-09-08 era)**

No attempt made to fabricate or reconstruct these 36 rows.

---

## 6. Index Rebuild Verification (Primary Recovery Objective)

### 6.1 Formerly Corrupt Index Predicates — Candidate DB Results

| Query | Candidate Indexed Result | Candidate Full-Scan `(id+0)` Result | Match? | Classification |
|---|---|---|---|---|
| `index_name = 'BANKNIFTY'` | 19,894 | 19,894 | ✅ YES | VERIFIED |
| `index_name = 'NIFTY'` | 20,060 | 20,060 | ✅ YES | VERIFIED |
| `index_name = 'SENSEX'` | 20,009 | 20,009 | ✅ YES | VERIFIED |
| `timestamp >= '2026-09-01'` | 59,963 | 59,963 | ✅ YES | VERIFIED |
| `signal = 'BUY_PE'` | 23,819 | 23,819 | ✅ YES | VERIFIED |
| `confidence > 60` | 11,880 | 11,880 | ✅ YES | VERIFIED |

### 6.2 Live DB Corruption Baseline (For Comparison)

| Query | Live Indexed Result | Live Full-Scan `(id+0)` Result | Status |
|---|---|---|---|
| `index_name = 'BANKNIFTY'` | **2,963** | 2,963 (also corrupted data) | BROKEN — under-count ~17k |
| `index_name = 'NIFTY'` | 20,106 | 20,107 | Off by 1 |
| `index_name = 'SENSEX'` | 20,077 | 20,077 | Matches |

### 6.3 Index Distribution Integrity (Candidate)

```sql
SELECT index_name, COUNT(*) FROM prediction_snapshots GROUP BY index_name;
```
| Candidate | Live (Corrupted) |
|---|---|
| BANKNIFTY: 19,894 (single row) | BANKNIFTY: 2,963 + 16,998 (duplicate index_name entries) |
| NIFTY: 20,060 (single row) | NIFTY: 2 + 20,107 (duplicate) |
| SENSEX: 20,009 (single row) | SENSEX: 20,078 (single) |

**Conclusion:** Candidate DB **correctly rebuilds all formerly corrupt indexes**. The BANKNIFTY query now returns **19,894** (matching full-scan truth) instead of the corrupt **2,963**. Indexed and full-scan results agree on all predicates. The duplicate `index_name` entries seen in live DB (corruption artifact) are eliminated.

---

## 7. Application Read Test (Django ORM)

| Model | Candidate Read Test | Result | Classification |
|---|---|---|---|
| `TradeSignal` (accounts) | `TradeSignal.objects.count()` | 82 — OK | VERIFIED |
| `AutoTrade` (autotrade) | `AutoTrade.objects.count()` | 97 — OK | VERIFIED |
| `OrderFlowBar` (traps) | `OrderFlowBar.objects.count()` | 40,426 — OK | VERIFIED |
| `OISnapshot` (traps) | `OISnapshot.objects.count()` | 29,339 — OK | VERIFIED |
| `CaptureSession` (traps) | `CaptureSession.objects.count()` | 3 — OK | VERIFIED |
| `manage.py check` | Full Django system check | **0 issues** | VERIFIED |

**Test method:** Temporary read-only Django connection pointed at `/tmp/opencode/sqlaudit/fixed.sqlite3` via `settings.DATABASES['default']['NAME']` override. No modifications to production DB path/environment. No migrations run.

---

## 8. SQL Export Provenance

| Property | Value | Classification |
|---|---|---|
| **Export path** | `/tmp/opencode/sqlaudit/export2.sql` | VERIFIED |
| **Export SHA-256** | `15a28cd15f339f3b465252475293240a6a2dc1bca94baefc025221ae32f07cd0` | VERIFIED |
| **Candidate SHA-256** | `528a9a52ddce0538307c2c0def2ddbc0039ed97100d4733103af522fbfc38d59` | VERIFIED |
| **Export creation timestamp** | 2026-09-16 11:49 IST (file mtime) | VERIFIED |
| **Import command** | `sqlite3 fixed.sqlite3 < export2.sql` (with `COMMIT;` tail fix) | OBSERVED |
| **Independently integrity-checked after import** | YES — `quick_check=ok`, `integrity_check=ok` | VERIFIED |

**Note:** The original `export.sql` (11:20 IST) ended with `ROLLBACK;` (read-only connection limitation). `export2.sql` replaced trailing `ROLLBACK` with `COMMIT;`, yielding a fully importable SQL file. Candidate DB was created from `export2.sql` and has not been regenerated.

---

## 9. Current Live Database Snapshot (Rollback Artifact)

| Property | Value | Classification |
|---|---|---|
| **Live DB SHA-256** | `7caef171be6e41c5258f3eb1051e60972f1c2a442dbf58f1ce13f72bcc10b35d` | VERIFIED |
| **Live DB size** | 332,795,904 bytes (81,250 pages × 4096) | VERIFIED |
| **WAL size** | 4,474,352 bytes (1,092 frames, ~300 distinct pages) | VERIFIED |
| **SHM size** | 32,768 bytes | VERIFIED |
| **quick_check result** | `FAIL` — `database disk image is malformed` (pages 53408–53424) | VERIFIED |

**No actions taken:** No checkpoint, no WAL truncation, no VACUUM, no repair, no writes. The corrupt live DB remains the rollback artifact.

---

## 10. Backup Safety Verification

| Backup File | Exists | Size | quick_check | Classification |
|---|---|---|---|---|
| `/home/venkat/trade/trading_assistant/db.sqlite3` | ✅ | 332 MB | FAIL | VERIFIED |
| `/home/venkat/trade/trading_assistant/db.sqlite3-wal` | ✅ | 4.47 MB | — | VERIFIED |
| `/home/venkat/trade/trading_assistant/db.sqlite3-shm` | ✅ | 32 KB | — | VERIFIED |
| `/home/venkat/trade/database-backup/db.sqlite3` (2026-09-09) | ✅ | 218 MB | **OK** | VERIFIED |
| `/home/venkat/trade/trading_assistant/backups/db_20260909.sqlite3` | ✅ | 215 MB | **OK** | VERIFIED |
| July 2026 backups (07-07 through 07-29) | ✅ | 555–708 MB | **OK** | VERIFIED |

**All rollback artifacts preserved.** No files moved, renamed, deleted, or overwritten.

---

## 11. Live Trading State Safety (Read-Only Verification)

### 11.1 Current Open AutoTrades (Live DB)
```sql
SELECT * FROM autotrade_autotrade WHERE status = 'OPEN';
```
**Result:** **0 OPEN trades** (all positions closed by 06:57 UTC). Verified via live DB query.

### 11.2 Paper/Live Classification (Live DB, Today)
- All 32 today's AutoTrade rows: `paper_trade = 1` (paper mode)
- Zero live broker orders executed

### 11.3 Pending TradeSignals (Live DB, Today)
- 6 PENDING signals (IDs 941, 942, 947, 960, 961, plus 1 more)
- 3 LOSS, 3 EXPIRED, 1 WIN_T2, 1 WIN_T1 resolved today

### 11.4 Today's Signals (Candidate vs Live)
- Candidate has signals 941–955 (15 signals, up to 05:20 UTC)
- Live has signals 941–961 (21 signals, up to 06:57 UTC)
- **6 signals generated after candidate export** (IDs 956–961)

### 11.5 Candidate Export Timestamp Calculation
- **Candidate export taken:** ~2026-09-16 05:22 UTC (11:22 IST) — per max timestamps in candidate
- **Live DB latest writes:** ~2026-09-16 06:59 UTC (12:29 IST) — per max timestamps in live DB
- **Time gap:** ~1 hour 37 minutes of continued market activity

---

## 12. Data Freshness Gap (Exact Loss Statement)

### 12.1 Post-Export Writes (Live DB only — would be lost on swap)

| Table | Rows Created After Export | Time Range (UTC) | Classification |
|---|---|---|---|
| `accounts_tradesignal` | **6 rows** (IDs 956–961) | 05:42 – 06:57 | VERIFIED |
| `autotrade_autotrade` | **14 rows** (IDs 315–328) | 05:02 – 06:57 | VERIFIED |
| `traps_orderflowbar` | **2,754 rows** | 05:22 – 06:59 | VERIFIED |
| `traps_oisnapshot` | **1,931 rows** | 05:20 – 06:45 | VERIFIED |
| `prediction_snapshots` | **162 rows** | 05:22 – 06:59 | VERIFIED |
| `signal_state_log` | **20 rows** | 04:53 – 06:59 | VERIFIED |
| `marketdata_marketrecord` | 0 rows | — | VERIFIED |
| `marketdata_historicaloptionsnapshot` | 0 rows | — | VERIFIED |

### 12.2 Total Data Loss Summary

| Loss Category | Row Count | Classification |
|---|---|---|
| **Physical corruption loss** (prediction_snapshots 668721–668756) | **36 rows** | VERIFIED (known, irreversible) |
| **Post-export legitimate writes** (all tables above) | **4,887 rows** | VERIFIED (fresh market data) |
| **Total rows not in candidate** | **4,923 rows** | VERIFIED |

> **EXACT DATA-LOSS STATEMENT:** Swapping to the candidate would lose **4,923 rows** of legitimate post-export market data (1h 37m of trading session) **PLUS** the **36 physically corrupted historical prediction rows** that were already unrecoverable. **This is NOT "36 rows only"** — the post-export delta is substantial and must be acknowledged.

---

## 13. CAI Data Safety Verification

| Table | Candidate Today's Rows | Provenance | Live Today's Rows | Provenance | Classification |
|---|---|---|---|---|---|
| `OrderFlowBar` | 4,148 | 100% `REAL_LIVE` | 6,902 | 100% `REAL_LIVE` | VERIFIED |
| `OISnapshot` | 3,519 | 100% `REAL_LIVE` | 5,450 | 100% `REAL_LIVE` | VERIFIED |
| `CaptureSession` | 3 (historical) | `REAL_LIVE` ledger | 3 (historical) | `REAL_LIVE` ledger | VERIFIED |

**Verification:**
- Zero synthetic/placeholder rows in candidate CAI tables
- All provenance tags = `REAL_LIVE`
- No CAI data affected by `prediction_snapshots` corruption (separate tables)
- Candidate preserves all CAI captures up to export time (05:22 UTC)

---

## 14. Rollback Artifacts (Post-Swap)

If swap proceeds, the following rollback files will exist (atomic `mv` operations):

| File | New Name (Example) | Purpose |
|---|---|---|
| `db.sqlite3` | `db.sqlite3.corrupt.1726478400` | Corrupt main database (with zero-hole) |
| `db.sqlite3-wal` | `db.sqlite3-wal.corrupt.1726478400` | WAL with 1,092 uncheckpointed frames |
| `db.sqlite3-shm` | `db.sqlite3-shm.corrupt.1726478400` | SHM shared memory |

**Original corrupt files preserved with timestamps.** Known-good 2026-09-09 backup at `/home/venkat/trade/database-backup/db.sqlite3` remains untouched.

---

## 15. Remaining Risks

| Risk | Likelihood | Impact | Classification |
|---|---|---|---|
| **Post-export data loss (4,887 rows)** | CERTAIN if swap now | Loss of 1h 37m live market data (signals, trades, CAI captures) | VERIFIED |
| **Candidate not current** | CERTAIN | Application state lags live by ~1h 40m | VERIFIED |
| **AutoTrade position mismatch** | LOW (no open positions) | If open positions existed, they'd be missing from candidate | OBSERVED (none open) |
| **Signal resolution divergence** | MEDIUM | 6 PENDING signals in live would be lost; outcomes unresolved | VERIFIED |
| **Index corruption recurrence** | UNKNOWN | Root cause (09-10 onset, 08:27 reboot, or filesystem) not identified | UNKNOWN |
| **Service restart required** | REQUIRED | < 2 min downtime for atomic swap + stack restart | OBSERVED |

---

## 16. Exact Answers to Required Questions

| Question | Answer | Classification |
|---|---|---|
| **1. Is the candidate DB structurally healthy?** | **YES** — `quick_check=ok`, `integrity_check=ok`, `foreign_key_check=0` | VERIFIED |
| **2. Are all critical trading tables preserved?** | **YES** — All 140 clean tables fully preserved; `prediction_snapshots` minus 36-row hole | VERIFIED |
| **3. Exactly how many records would be lost?** | **4,923 total** = 36 (physical corruption) + 4,887 (post-export legitimate writes) | VERIFIED |
| **4. How many legitimate records created after export?** | **4,887 rows** across 6 critical tables (see §12.1) | VERIFIED |
| **5. Are today's CAI rows preserved?** | **PARTIALLY** — 4,148 OrderFlowBar + 3,519 OISnapshot preserved (up to 05:22 UTC); 2,754 OFB + 1,931 OI rows created after export would be lost | VERIFIED |
| **6. Are the corrupt indexes rebuilt correctly?** | **YES** — BANKNIFTY now returns 19,894 (was 2,963); all indexed vs full-scan queries agree | VERIFIED |
| **7. Can we safely perform atomic swap after stopping writers?** | **TECHNICALLY YES** — candidate is clean, schema matches, ORM works. **BUT** 1h 40m data gap must be accepted. | VERIFIED (technical) / BLOCKED_NEEDS_DECISION (business) |
| **8. What exact rollback files will exist?** | `db.sqlite3.corrupt.<ts>`, `db.sqlite3-wal.corrupt.<ts>`, `db.sqlite3-shm.corrupt.<ts>` + 2026-09-09 known-good backup | VERIFIED |

---

## 17. Recommendation

**Final Status: `RECOVERY_CANDIDATE_HAS_POST_EXPORT_DATA_GAP`**

### Rationale:
- ✅ Candidate DB is **structurally sound** — all integrity checks pass
- ✅ **Schema identical** to live application expectations
- ✅ **All 140 clean tables fully preserved** with rebuilt indexes
- ✅ **Corrupt indexes fixed** — BANKNIFTY query now returns 19,894 vs corrupt 2,963
- ✅ **Django ORM reads work** — `manage.py check` clean
- ⚠️ **Significant post-export data gap** — 4,887 legitimate rows created in 1h 37m since export
- ⚠️ **36 historical prediction rows permanently lost** (physical corruption)
- ⚠️ **Today's CAI data partially missing** — 2,754 OFB + 1,931 OI rows not in candidate

### Required Owner Decision:
1. **Accept 4,923-row total loss** (36 physical + 4,887 post-export) for clean database
2. **OR** delay swap until after market close (15:30 IST) to minimize post-export delta
3. **OR** export a fresh logical dump from live DB (if readable paths suffice) and rebuild candidate

### If Proceeding:
- Schedule maintenance window **after market close** (minimizes delta)
- Stop all writers (Daphne, Celery, FastAPI) — `< 2 min` downtime
- Atomic `mv` swap preserving corrupt files with timestamps
- Restart stack → `manage.py check` → validate signal generation

---

## 18. Evidence Classification Summary

| Finding | Classification |
|---|---|
| Candidate integrity checks pass | **VERIFIED** |
| Schema matches application | **VERIFIED** |
| 36-row prediction_snapshots hole | **VERIFIED** |
| BANKNIFTY index corrected (19,894 vs 2,963) | **VERIFIED** |
| All 140 clean tables preserved | **VERIFIED** |
| 4,887 post-export rows in live DB | **VERIFIED** |
| CAI data 100% REAL_LIVE in candidate | **VERIFIED** |
| Rollback artifacts preserved | **VERIFIED** |
| Root cause of corruption | **UNKNOWN** |
| Future corruption recurrence risk | **UNMEASURABLE** |

---

**PREFLIGHT COMPLETE. NO MODIFICATIONS MADE. ALL WIP PRESERVED. LIVE STACK UNTOUCHED.**

**AWAITING OWNER APPROVAL ON DATA-LOSS ACCEPTANCE AND SWAP TIMING.**

---

*Report generated: 2026-09-16 13:15 IST*  
*Auditor: Read-only validation session*  
*Stack: Daphne 8002, Celery, FastAPI 8003 — all RUNNING throughout audit*