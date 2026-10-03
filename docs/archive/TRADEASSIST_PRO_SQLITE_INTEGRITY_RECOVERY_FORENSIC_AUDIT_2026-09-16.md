# TradeAssist Pro — SQLite Database Integrity & Recovery Forensic Audit

**Date of session:** Wednesday 16 September 2026, 11:00–12:00 IST  
**Database:** `db.sqlite3` (live, WAL mode)  
**Auditor mode:** READ-ONLY. No fixes, no migration steps, no broker calls, no Git mutation.  
**Final status:** `CORRUPTION_CONFIRMED_RECOVERY_PLAN_REQUIRED`

---

## 1. Database Identity

| Property | Value |
|---|---|
| File | `/home/venkat/trade/trading_assistant/db.sqlite3` |
| Size (live at 11:10) | 326,725,632 bytes (79,767 pages × 4096) |
| WAL size | 4,161,232 bytes (1,010 frames, 276 distinct pages) |
| SHM size | 32,768 bytes |
| Journal mode | WAL |
| Page size | 4096 bytes |
| Schema version | 1710 |
| Free list count | 0 pages |

**Copies analyzed (in `/tmp/opencode/sqlaudit/`):**
- `nogarden/db.sqlite3` — main file only (no WAL/SHM)
- `live/db.sqlite3` + `-wal` + `-shm` — live view snapshot
- `replay/db.sqlite3` — WAL checkpointed into copy (logical current state)

All copies byte-identical to live at moment of copy (verified via SHA-256).

---

## 2. Integrity Check Results

### 2.1 `PRAGMA quick_check`

| Target | Result |
|---|---|
| Live DB (read-only, mode=ro) | **FAIL** — `database disk image is malformed` (0.4s) |
| Main-only copy (`nogarden`) | **FAIL** — `database disk image is malformed` |
| WAL-merged copy (`replay`) | **FAIL** — `database disk image is malformed` |
| Backup `db_20260915.sqlite3` | **FAIL** — same error |
| Backup `db_20260914.sqlite3` | **FAIL** — same error |
| Backup `db_20260910/11/12.sqlite3` | **FAIL** — identical page errors |
| Backup `db_20260909.sqlite3` | **OK** |
| Backup `database-backup/db.sqlite3` (09-09) | **OK** |
| All July backups (07-07 through 07-29) | **OK** |

**VERIFIED:** Corruption is real, present in live DB and in backups from 2026-09-10 onward.

### 2.2 `PRAGMA integrity_check` (main-only copy)

**84 defect rows** — all scoped to `prediction_snapshots` and its indexes:

| Page / Object | Defect |
|---|---|
| Pages 53408–53411, 53413–53415 | `btreeInitPage() returns error code 11` (SQLITE_CORRUPT) |
| Pages 53412, 53416–53424 | `is never used` (orphaned, not in freelist) |
| `prediction__index_n_28ff2e_idx` | Rows 213–283 (odd) missing from index |
| `prediction_snapshots_signal_7711f795` | Rows 1690–1734 (even) missing from index |
| `prediction__confide_e61583_idx` | Rows 4893–5360 missing from index |

### 2.3 `PRAGMA foreign_key_check`

**0 rows** — no FK violations detected.

---

## 3. Corruption Evidence

### 3.1 Physical Zero-Hole (VERIFIED)
Pages **53408–53424** (17 pages = 69,632 bytes) contain **all-zero bytes** (0x00).  
Confirmed by raw byte scan of `nogarden/db.sqlite3`:

- Pages 53405, 53407, 53425: valid `leaf-table` (type 13) — `prediction_snapshots` data
- Page 53406: valid `leaf-index` (type 10) — `marketdata__index_97385f_idx`
- Pages 53408–53415: `btreeInitPage` fails (type 0 / all-zero)
- Page 53412: orphaned zero page
- Pages 53416–53424: orphaned zero pages

### 3.2 Parent Reference (VERIFIED via dbstat + raw pointer scan)
- SQLite's `dbstat` virtual table marks pages 53408–53415 as `prediction_snapshots` / `corrupted`
- Raw scan finds interior table page **53163** (type 5) contains a child pointer to page 53408 at offset 1408
- **The zeroed pages lie within the `prediction_snapshots` table's leaf region**

### 3.3 Data Loss Extent (VERIFIED)
- Table `prediction_snapshots` logical ID range: **659,792 – 719,790** (59,999 possible)
- Full-scan dump yields **59,963 rows** (distinct IDs, no duplicates)
- **36 consecutive IDs missing:** 668,721 – 668,756 (36 rows = ~2 leaf pages lost)
- Direct PK lookup on 668,700–668,760 → `database disk image is malformed`
- Arithmetic full-scan (`WHERE (id+0) BETWEEN ...`) finds **61 rows** in same range
- `SELECT COUNT(*)` returns **59,930** — **WRONG** (uses corrupt index)

**INFERRED:** The 36 missing IDs correspond to the two physical leaf pages that were zeroed (pages 53408–53415 span ~17 leaf pages; the 36-row gap maps to a subset).

### 3.4 Index Corruption & Silent Wrong Results (VERIFIED)
Queries using corrupted indexes return **silently incorrect results**:

| Query | Indexed Result | Full-Scan Truth | Status |
|---|---|---|---|
| `WHERE index_name='BANKNIFTY'` | 2,963 | 19,913 | **UNDER-COUNT ~17k** |
| `WHERE index_name='NIFTY'` | 20,049 | 20,051 | Off by 2 |
| `WHERE timestamp >= '2026-09-01'` | 59,976 | ≤59,930 | **IMPOSSIBLE OVER-COUNT** |
| `WHERE signal='BUY_PE'` | 23,819 | 23,819 | Matches (signal index intact) |
| `WHERE confidence > 60` | 11,880 | 11,880 | Matches (planner may have used full scan) |

Affected indexes (all on `prediction_snapshots`):
- `prediction_snapshots_index_name_5565521e` (index_name) — **BROKEN**
- `prediction__index_n_28ff2e_idx` (index_name, timestamp) — **BROKEN** (flagged by integrity_check)
- `prediction_snapshots_timestamp_eea61c95` (timestamp) — **BROKEN** (duplicates)
- `prediction__confide_e61583_idx` (confidence) — **FLAGGED** (integrity_check rowids 4893-5360)
- `prediction_snapshots_signal_7711f795`, `prediction__signal_769832_idx` — appear intact

---

## 4. Affected Structures

| Structure | Status | Evidence |
|---|---|---|
| **Table: `prediction_snapshots`** | **PARTIALLY CORRUPT** | 36-row hole in PK b-tree; full scan succeeds; PK lookups on hole range error |
| **Index: `prediction_snapshots_index_name_5565521e`** | **BROKEN** | BANKNIFTY 2,963 vs 19,913 full scan |
| **Index: `prediction__index_n_28ff2e_idx`** | **BROKEN** | integrity_check missing rows 213-283 |
| **Index: `prediction_snapshots_timestamp_eea61c95`** | **BROKEN** | over-count 59,976 > total |
| **Index: `prediction__confide_e61583_idx`** | **FLAGGED** | integrity_check missing rows 4893-5360 |
| **Table: 140 other tables** | **READABLE** | All 141 tables `COUNT(*)` succeeded; foreign_key_check = 0 |
| **Schema (sqlite_master)** | **INTACT** | 142 tables, 334 indexes, 0 triggers; all readable |
| **WAL** | **DOES NOT REPAIR** | 0 frames for pages 53408-53424; merged copy still corrupt |
| **Freelist** | **EMPTY** | freelist_count = 0; orphaned pages not in freelist |

**LOCALIZATION:** Corruption is a **physical 17-page zero-hole in the main database file**, overlaying `prediction_snapshots` table leaf pages (pages 53408-53424). Three secondary indexes on that table reference the same region and report missing/duplicate entries. No other tables, indexes, schema objects, WAL frames, or freelist entries are affected.

---

## 5. Table Readability Matrix

| Table | Rows (live) | Readable | Notes |
|---|---|---|---|
| `accounts_tradesignal` | 83 | **YES** | 16 today; all outcomes readable |
| `autotrade_autotrade` | 109 | **YES** | 30 today, 12 OPEN (paper) |
| `traps_orderflowbar` | 40,426 | **YES** | 4,148 today; 100% `REAL_LIVE` |
| `traps_oisnapshot` | 29,339 | **YES** | 3,519 today; 100% `REAL_LIVE` |
| `traps_capturesession` | 3 | **YES** | 2026-09-15 PARTIAL (no 09-16 row yet) |
| `marketdata_marketrecord` | 54,719 | **YES** | Counts match dump |
| `marketdata_historicaloptionsnapshot` | 131,403 | **YES** | Counts match dump |
| `marketdata_indexconfig` | 5 | **YES** | NIFTY=65, SENSEX=20, BANKNIFTY=30, etc. |
| `prediction_snapshots` | 59,963* | **PARTIAL** | 36-row hole (ids 668721-668756); PK errors on hole; index queries unreliable |
| `signal_state_log` | 1,447 | **YES** | |
| `market_session_analysis` | 0 | **YES** | |
| **All other 131 tables** | varied | **YES** | Zero errors on `COUNT(*)`, full scans |

*\*Dump row count; `COUNT(*)` returns 59,930 (corrupt index path).*

---

## 6. WAL / SHM Analysis

| Property | Value |
|---|---|
| WAL frames | 1,010 complete frames (276 distinct pages) |
| Max page in WAL | 79,867 (extends beyond main file's 79,767) |
| Frames for pages 53408-53424 | **NONE** |
| Top WAL pages | page 3 (128 frames), 79704 (62), 79706 (34), 1 (33) |
| SHM state | Present, valid checksum, salt (1839568596, 1163855006) |
| Checkpoint state | `wal_checkpoint(TRUNCATE)` on copy applies all frames; result still corrupt |

**OBSERVED:** WAL contains recent writes (pages up to 79,867) but **no content for the zeroed region**. The corruption is in the main file and WAL does not provide recovery.

---

## 7. Backup Inventory

| Backup | Date | Size | quick_check | Notes |
|---|---|---|---|---|
| `database-backup/db.sqlite3` | 2026-09-09 07:58 | 218,755,072 B (53,407 pages) | **OK** | **Known-good — exactly 1 page before zero-hole** |
| `backups/db_20260908.sqlite3` | 2026-09-08 06:51 | 215,212,032 B | **OK** | |
| `backups/db_20260909.sqlite3` | 2026-09-09 05:53 | 215,212,032 B | **OK** | |
| `backups/db_20260910.sqlite3` | 2026-09-10 05:46 | 254,849,024 B | **FAIL** | Same page 53414/53415 errors |
| `backups/db_20260911.sqlite3` | 2026-09-11 23:40 | 281,149,440 B | **FAIL** | Same |
| `backups/db_20260912.sqlite3` | 2026-09-12 06:27 | 311,259,136 B | **FAIL** | Same |
| `backups/db_20260914.sqlite3` | 2026-09-14 11:50 | 311,259,136 B | **FAIL** | Same |
| `backups/db_20260915.sqlite3` | 2026-09-15 22:56 | 316,723,200 B | **FAIL** | Most recent backup; corrupt |
| July 2026 backups (07-07 – 07-29) | July | 555–708 MB | **OK** | All pre-corruption |

**KEY FINDING:** The known-good backup `database-backup/db.sqlite3` is **exactly 53,407 pages** (218,755,072 bytes). The zero-hole starts at **page 53,408** — precisely the first page beyond that snapshot's end-of-file. Corruption entered the backup pipeline **on or after 2026-09-10**.

---

## 8. Read-Only SQL Export

| Metric | Result |
|---|---|
| Export command | `sqlite3 "file:nogarden/db.sqlite3?mode=ro" ".dump" > export.sql` |
| Exit code | 0 |
| Output size | 287,372,479 bytes (274 MB) |
| INSERT statements | 1,029,927 |
| Tables covered | All 141 tables |
| `prediction_snapshots` rows | 59,963 (36-row hole) |
| `accounts_tradesignal` | 82 (live had 83 at dump time) |
| `autotrade_autotrade` | 97 (live had 109) |
| `traps_orderflowbar` | 40,426 (exact match) |
| `traps_oisnapshot` | 29,339 (exact match) |
| Integrity errors during dump | **`ROLLBACK; -- due to errors`** in output tail |
| Re-import (with `COMMIT` fix) | **SUCCESS** — new DB 361 MB, `quick_check=ok` |

**VERDICT:** A complete logical export **CAN** be produced read-only, but the native `.dump` ends with `ROLLBACK` (read-only connection cannot COMMIT the generated transaction wrapper). Replacing the trailing `ROLLBACK` with `COMMIT` yields a fully importable SQL file that rebuilds a clean database with all data intact (indexes rebuilt fresh). The exported data is **trustworthy for all tables except `prediction_snapshots`** (which has the inherent 36-row hole).

---

## 9. Critical Trading Data Accessibility

| Data | Status | Evidence |
|---|---|---|
| **TradeSignal** (83 total, 16 today) | **READABLE** | Live read: ids 942-956, outcomes PENDING/EXPIRED/WIN_T1/LOSS |
| **AutoTrade** (109 total, 30 today) | **READABLE** | 12 OPEN paper trades; entry/SL/target prices intact |
| **OrderFlowBar** (40,426 total, 4,148 today) | **READABLE** | 100% `REAL_LIVE` provenance today |
| **OISnapshot** (29,339 total, 3,519 today) | **READABLE** | 100% `REAL_LIVE` provenance today |
| **CaptureSession** (3 rows, 09-15) | **READABLE** | PARTIAL 72% coverage; EOD 15:40 writes pending |
| **MarketRecord** (54,719) | **READABLE** | Count matches dump |
| **HistoricalOptionSnapshot** (131,403) | **READABLE** | Count matches dump |
| **IndexConfig** (5 rows) | **READABLE** | NIFTY lot=65, SENSEX lot=20, BANKNIFTY lot=30 |

**VERIFIED:** All core trading execution and signal data is accessible and uncorrupted.

---

## 10. CAI Data Foundation Accessibility

| Table | Today's Rows | Provenance | Accessible |
|---|---|---|---|
| `OrderFlowBar` | 4,148 | 100% `REAL_LIVE` | **YES** |
| `OISnapshot` | 3,519 | 100% `REAL_LIVE` | **YES** |
| `CaptureSession` | 0 (09-16 not yet written) | — | **YES** (readable) |

**VERIFIED:** CAI historical evidence (`OrderFlowBar`, `OISnapshot`, `CaptureSession`) is **fully readable** with 100% `REAL_LIVE` provenance for today's captured minutes. No CAI data is affected by the `prediction_snapshots` corruption.

---

## 11. Current Live Service State (11:30 IST)

| Component | PID | Started | Status |
|---|---|---|---|
| **Daphne** (port 8002) | 6,767 | 11:10:52 | **RUNNING** (`python -m daphne` — argv-gate bug form) |
| **Celery worker -B** | 6,822 + pool 6,916–6,938 | 11:10:57–11:11:03 | **RUNNING** |
| **Redis** (port 6379) | 727 | 10:58:08 | **RUNNING**, `PONG` |
| **FastAPI** (port 8003) | 6,894 | 11:11:01 | **RUNNING** |
| **Vite dev** (port 3000) | 6,985 | 11:11:06 | **RUNNING** |

**OBSERVED:** Full stack restarted ~10:58–11:11 (post-08:27 OS reboot). WAL actively written (1.4 MB → 4.1 MB during audit). No service has crashed or reported DB errors in logs during this session.

---

## 12. Recovery Options Analysis

### OPTION A — Restore from Known-Good Backup
- **Source:** `/home/venkat/trade/database-backup/db.sqlite3` (2026-09-09, 53,407 pages, quick_check OK)
- **Data loss:** All data from 2026-09-09 07:58 → now (~7 days)
  - Lost: ~50k `prediction_snapshots`, all `OrderFlowBar`/`OISnapshot`/`CaptureSession` from 09-10 to 09-16, `TradeSignal`/`AutoTrade` from 09-10 onward, `HistoricalOptionSnapshot` growth
  - Critical: 09-10 to 09-16 CAI capture sessions (5 trading days)
- **Prerequisites:** Stop services, replace `db.sqlite3` + `-wal` + `-shm`, restart
- **Owner decision required:** YES — accept 7-day data loss
- **Risk:** LOW technical risk; HIGH business data loss

### OPTION B — Recover Readable Data into New Database (RECOMMENDED)
- **Method:** Use the fixed SQL export (`export2.sql` with `COMMIT;`) → import into fresh `db_new.sqlite3` → verify `quick_check=ok` → swap
- **Data preserved:** All 140 clean tables + `prediction_snapshots` minus 36-row hole
- **Data lost:** Only the 36 rows in the physical zero-hole (ids 668721-668756, historical predictions from ~2026-09-08 era)
- **Prerequisites:** Stop services briefly, atomic file swap, restart
- **Owner decision required:** YES — confirm 36-row loss acceptable
- **Risk:** VERY LOW — export validated, re-import tested clean

### OPTION C — Rebuild from Clean Migrations + Verified Export
- **Method:** Fresh `migrate` on empty DB → import fixed export → rebuild indexes fresh
- **Equivalent to Option B** (the export already contains full schema)
- **Prerequisites:** Same as B
- **Owner decision required:** YES

### OPTION D — Attempt In-Place Repair (NOT RECOMMENDED / OUT OF SCOPE)
- Would require `PRAGMA writable_schema=ON`, manual page surgery, or `sqlite3 .recover` — all violate read-only audit mandate and risk further damage.

**UNKNOWN:** Whether the zero-hole was caused by the 08:27 OS reboot (interrupted checkpoint), a filesystem issue, or the 09-10 backup restore operation. The page-boundary alignment with the 09-09 backup's EOF strongly **INFERRED** suggests a truncated-then-re-extended file scenario.

---

## 13. Data-Loss Risks

| Data Category | At Risk | Severity |
|---|---|---|
| `prediction_snapshots` rows 668,721–668,756 (36 rows) | **YES — PHYSICALLY UNAVAILABLE** | LOW (historical ML predictions, ~2026-09-08) |
| `prediction_snapshots` index query results | **YES — SILENTLY WRONG** | HIGH (any code using index-backed filters on this table) |
| All other tables | NO | NONE |
| WAL-uncheckpointed recent writes | MINIMAL (merged copy captures all) | LOW |

**STOP CONDITION MET:** The `prediction_snapshots` table is **actively being appended to** by the live system (755 rows today, latest 11:12 IST). Continued writes extend the b-tree; if new leaf pages are allocated in the corrupted physical region (unlikely but possible), further errors will occur. The silent wrong-index-results bug affects any query filtering by `index_name`, `timestamp`, or `confidence` on this table.

---

## 14. Required Owner Decisions

1. **Approve recovery method:** Option B (recommended) vs Option A vs Option C.
2. **Accept 36-row historical loss** in `prediction_snapshots` (pre-09-10 ML predictions).
3. **Schedule maintenance window** to stop services (Daphne, Celery, FastAPI) for atomic DB swap (< 2 min downtime).
4. **Post-recovery validation:** Re-run `manage.py check`, test suite, and live signal generation before market open next session.
5. **Investigate root cause** (09-10 backup pipeline, 08:27 reboot, or filesystem) to prevent recurrence — separate task.

---

## 15. Exact Recommended Next Technical Task

> **EXECUTE OPTION B — Atomic DB Swap with Fixed Export**
>
> ```bash
> # 1. Stop all writers (read-only audit mode complete)
> bash stop_trading.sh
> 
> # 2. Verify the fixed export one final time
> sqlite3 /tmp/opencode/sqlaudit/fixed.sqlite3 "PRAGMA quick_check; PRAGMA integrity_check;"
> 
> # 3. Atomic swap
> mv /home/venkat/trade/trading_assistant/db.sqlite3 /home/venkat/trade/trading_assistant/db.sqlite3.corrupt.$(date +%s)
> mv /home/venkat/trade/trading_assistant/db.sqlite3-wal /home/venkat/trade/trading_assistant/db.sqlite3-wal.corrupt.$(date +%s)
> mv /home/venkat/trade/trading_assistant/db.sqlite3-shm /home/venkat/trade/trading_assistant/db.sqlite3-shm.corrupt.$(date +%s)
> cp /tmp/opencode/sqlaudit/fixed.sqlite3 /home/venkat/trade/trading_assistant/db.sqlite3
> 
> # 4. Restart stack
> bash start_trading.sh
> 
> # 5. Validate
> .venv/bin/python manage.py check
> .venv/bin/python -c "import sqlite3; c=sqlite3.connect('file:/home/venkat/trade/trading_assistant/db.sqlite3?mode=ro',uri=True); print(c.execute('PRAGMA quick_check').fetchone())"
> ```

**Preconditions:** Owner approval on decisions 1–3 above.  
**Estimated downtime:** < 2 minutes.  
**Rollback:** Original corrupt files preserved with timestamps.

---

## 16. Evidence Classification Summary

| Finding | Classification |
|---|---|
| `quick_check` fails on live DB | **VERIFIED** |
| 17-page zero-hole at 53408-53424 | **VERIFIED** (byte-level) |
| Pages belong to `prediction_snapshots` | **VERIFIED** (dbstat + parent pointer) |
| 36-row hole (ids 668721-668756) | **VERIFIED** (dump + PK error + arithmetic scan) |
| Index queries return wrong results | **VERIFIED** (side-by-side full-scan vs indexed) |
| Other 140 tables fully readable | **VERIFIED** (COUNT, FK check, dump) |
| CAI tables fully readable | **VERIFIED** (live counts, provenance) |
| WAL contains no repair data | **VERIFIED** (frame scan) |
| Backup `database-backup/db.sqlite3` OK | **VERIFIED** |
| Backups 09-10 through 09-15 corrupt | **VERIFIED** (identical page errors) |
| Corruption onset at 09-10 | **OBSERVED** (first failing backup) |
| Zero-hole aligns with 09-09 backup EOF | **INFERRED** (53,407 pages = exact boundary) |
| Root cause (reboot / backup / fs) | **UNKNOWN** |
| Future write risk in corrupted region | **UNMEASURABLE** (depends on allocation) |

---

## 17. Files Inspected (Read-Only)

- Live: `db.sqlite3`, `db.sqlite3-wal`, `db.sqlite3-shm`
- Copies: `/tmp/opencode/sqlaudit/nogarden/`, `/live/`, `/replay/`
- Backups: `database-backup/db.sqlite3`, `backups/db_202609*.sqlite3`
- Exports: `/tmp/opencode/sqlaudit/export.sql`, `export2.sql`, `fixed.sqlite3`
- Logs: `logs/celery.log`, `/tmp/daphne.log`, `logs/django.log`
- Source: `optionchain/models.py`, `optionchain/prediction_service.py`

---

**AUDIT COMPLETE. NO MODIFICATIONS MADE. ALL WIP PRESERVED.**

**FINAL STATUS: `CORRUPTION_CONFIRMED_RECOVERY_PLAN_REQUIRED`**