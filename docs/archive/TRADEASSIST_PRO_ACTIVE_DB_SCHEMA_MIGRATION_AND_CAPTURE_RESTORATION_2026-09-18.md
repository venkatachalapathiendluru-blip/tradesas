# TRADEASSIST PRO — ACTIVE DATABASE SCHEMA BLOCKER
## SAFE MIGRATION DECISION + OISNAPSHOT CAPTURE RESTORATION

**Session:** 2026-09-18, Asia/Kolkata (applied ~08:25 IST / 02:55 UTC). Market CLOSED.
**Authorisation:** Owner approved **Option 1** (fake `traps 0005` + normal `traps 0006`); testing/dev
environment, no backup required.
**Predecessor:** `TRADEASSIST_PRO_FINAL_DATA_FOUNDATION_INTEGRITY_2026-09-18.md`

### Final status

| Result | Value |
|---|---|
| **SQLITE_SCHEMA_RECONCILED** | **YES — fully canonical** — `traps.0005` + `traps.0006` `[X]`; all six identity columns present; every canonical index present; no stray `ix_*`; `migrate --check` exit 0 |
| **OISNAPSHOT_CAPTURE_RESTORED** | **YES** — `take_snapshot` persisted a row with correct identity + premiums against the active schema (mocked payload), test row cleaned up |
| **VALIDATION_PASSED** | **YES** — data fingerprints unchanged, 103 targeted tests passed, `manage.py check` clean, PostgreSQL unaffected |

> The OrderFlowBar index-name discrepancy (canonical index absent / out-of-band `ix_` present) that
> `0006` did not normalise was **reconciled in an authorised follow-up SQL-only step — see §22**. The
> SQLite schema is now fully canonical on both captured tables.

---

## 1. Database intent determination (Phase 0)

| Question | Answer | Evidence |
|---|---|---|
| Active DB | **SQLite `db.sqlite3`** | Runtime `settings.DATABASES`: `ENGINE=sqlite3`, `NAME=/home/venkat/trade/db.sqlite3`; no `DATABASE_URL`/`PRODUCTION_LIKE` in any service env |
| Why `DATABASE_URL` unset | SQLite is the default local dev DB | `settings.py:375-382` `dj_database_url.config(default="sqlite:///…/db.sqlite3")` |
| SQLite intentional active runtime DB | **Yes** | `settings.py:395-400`; services run on it |
| PostgreSQL role | **Future production target** | `settings.py:383-388` refuses SQLite when `DEBUG=False` |
| Capture expected on SQLite until PG cutover | **Yes** | traps beat tasks run via the SQLite-backed Celery worker |
| Config prohibiting normal migrations on SQLite | **None — opposite** | `start_trading.sh:64-66` runs `manage.py migrate --noinput` on the active DB every startup |
| 0005/0006 data vs schema | **Schema only** | Pure `AddField`; no `RunSQL`, no data migration |

**Intent not ambiguous → proceed.** Prior reports' "SQLite NOT migrated" was a prior read-only
phase's scope, not a standing prohibition; `start_trading.sh` is current source evidence that
migration of the active DB is intended.

---

## 2. SQLite pre-migration state (Phase 1)

| Property | Value |
|---|---|
| `db.sqlite3` / `-wal` / `-shm` | 65,929,216 / 4,161,232 / 32,768 bytes |
| `PRAGMA integrity_check` | **`ok`** |
| `PRAGMA journal_mode` | `wal` |
| `PRAGMA foreign_keys` | `0` (connection-local; app sets WAL/busy_timeout on connect) |
| `PRAGMA page_count` / `freelist_count` | 16,106 / 0 |
| `django_migrations` (traps) | only `0001…0004`; `0005`,`0006` `[ ]` |

Pre-migration value fingerprint (raw SQL over existing physical columns, ordered by `id`):
```
traps_oisnapshot    count=32658 fp=b867364ac7645a11
traps_orderflowbar  count=41752 fp=49a5d72b7bfd0ceb
```
(No backup taken per owner instruction; a disposable copy remains in `/tmp/opencode/`.)

---

## 3. Exact migration graph (Phase 2)

```
traps.0001_initial
 └ 0002_orderflowbar
    └ 0003_rename_traps_ofbar_idx_ist_traps_order_index_81db4a_idx_and_more
       └ 0004_capturesession_oisnapshot_provenance_and_more
          └ 0005_oisnapshot_expiry_oisnapshot_instrument_key_and_more
             └ 0006_oisnapshot_call_put_instrument_keys
```
- `0005` = 4 × `AddField`: `oisnapshot.expiry`, `oisnapshot.instrument_key`,
  `orderflowbar.expiry`, `orderflowbar.instrument_key` (all with `db_index=True`).
- `0006` = 2 × `AddField`: `oisnapshot.call_instrument_key`, `oisnapshot.put_instrument_key`
  (both `db_index=True`).

---

## 4. `0005` physical-schema reconciliation (Phase 2/3)

All four columns were already physically present pre-migration (types/constraints matched). Indexes:

| Canonical index required by 0005 | Pre-migration |
|---|---|
| `traps_oisnapshot_expiry_1cdfb222` | present |
| `traps_oisnapshot_instrument_key_679a4c97` | **absent** (replaced by `ix_traps_oisnapshot_at_instrument_key`) |
| `traps_orderflowbar_expiry_a80f9be4` | present |
| `traps_orderflowbar_instrument_key_527a5cfe` | **absent** (replaced by `ix_traps_orderflowbar_at_instrument_key`) |

The `ix_*_at_instrument_key` names are not produced by any migration (repo-wide search found none);
they were applied out-of-band. Therefore the physical schema was **not exactly equivalent** to 0005,
which is why `--fake` required explicit owner approval.

---

## 5. `0006` physical-schema reconciliation (Phase 2/3)

`oisnapshot.call_instrument_key` and `oisnapshot.put_instrument_key` were genuinely **absent** — no
out-of-band collision. `0006` was a clean normal `AddField` pair.

---

## 6. Migration decision (Phase 3)

- **Normal `migrate traps 0005`** proven impossible on a disposable copy:
  `django.db.utils.OperationalError: duplicate column name: expiry` (exit 1).
- **`--fake 0005` + normal `0006`** proven to yield a canonical, internally consistent endpoint on
  the disposable copy (`migrate --check` exit 0, all six columns, canonical OISnapshot indexes).
- Because two 0005 indexes were non-canonical, `--fake` was **not** self-authorisable → the phase
  reported `BLOCKED_NEEDS_DECISION`.
- **Owner authorised Option 1**, accepting the index-name equivalence and the 0006-triggered
  OISnapshot table rebuild.

---

## 7. Exact migration operations performed (Phase 4)

Executed against the **active SQLite** DB (step 1 re-confirmed DB + unapplied state first):

```bash
venv/bin/python manage.py migrate traps 0005 --fake --noinput   # → FAKED, exit 0
venv/bin/python manage.py migrate traps 0006 --noinput          # → OK,    exit 0
```

- Only `traps` was targeted; no other app migrated; no broad `migrate`.
- No application code changed. No `DATABASE_URL` change. No PostgreSQL change.
- `/tmp/opencode/fp.py` and `/tmp/opencode/persist_test.py` were the only new scripts (outside the repo).

---

## 8. SQLite post-migration schema (Phase 5)

`PRAGMA table_info(traps_oisnapshot)` now:
```
id, index, strike, timestamp, spot, call_oi, put_oi, call_volume, put_volume,
call_iv, put_iv, call_ltp, put_ltp, pcr_overall, max_pain, call_bid, call_ask,
put_bid, put_ask, provenance, expiry, instrument_key, call_instrument_key, put_instrument_key
```
- All six identity columns present ✅ (`expiry`, `instrument_key`, `call_instrument_key`,
  `put_instrument_key` on OISnapshot; `expiry`, `instrument_key` on OrderFlowBar).
- OISnapshot canonical indexes: **all present**, out-of-band `ix_` **gone** ✅.
- OrderFlowBar: all canonical indexes present, including `traps_orderflowbar_instrument_key_527a5cfe`
  (created in the authorised follow-up reconciliation, §22); no stray `ix_*`.
- `PRAGMA integrity_check` → `ok`.

---

## 9. Django migration state (Phase 5)

| Check | Result |
|---|---|
| `showmigrations traps` (active SQLite) | `0005` `[X]`, `0006` `[X]` |
| `migrate --check` (active SQLite) | **exit 0** |
| `manage.py check` | **exit 0** — no issues |
| `makemigrations --check --dry-run` | **exit 0** — "No changes detected" |
| New `django_migrations` rows | exactly `traps.0005` (02:55:32 UTC) + `traps.0006` (02:55:37 UTC); total 170 |

---

## 10. OISnapshot capture verification (Phase 6/7 — active DB)

Deterministic mocked canonical payload (no broker call), NIFTY 25000:
```
take_snapshot('NIFTY') → returned 1 ; rows created = 1
OK call_instrument_key   = 'NSE_FO|TEST-CE-KEY'
OK put_instrument_key    = 'NSE_FO|TEST-PE-KEY'
OK expiry                = 2026-09-25
OK call_ltp              = 123.4      (from cache 'ce')
OK put_ltp               = 111.1      (from cache 'pe')
OK legacy instrument_key = ''         (dual-sided row)
OK provenance            = 'REAL_LIVE'
OK index/strike          = NIFTY / 25000
```
Test row deleted immediately; `OISnapshot.count` returned to **32,658**; **0 residual test rows**;
fingerprint returned to `b867364ac7645a11`. **No `OperationalError`.** ✅

---

## 11. OrderFlowBar capture verification (Phase 6)

`traps.capture_orderflow` writes `expiry_date` + per-side `instrument_key` verbatim
(`traps/cvd_engine.py:127-173`); both columns were already present and remain intact. Mocked tests
confirm CE→key / PE→key / expiry preservation. No blocker. ✅

---

## 12. Premium verification (Phase 6)

`traps/oi_flow.py:95-96` uses cache `ce`/`pe` first, legacy `ce_ltp`/`pe_ltp` fallback only; no
reconstruction. Confirmed live in §10 (`call_ltp=123.4` ← `ce`, `put_ltp=111.1` ← `pe`). Existing
zero-LTP historical rows untouched. ✅

---

## 13. Synthetic rejection verification (Phase 6)

`traps/oi_flow.py:37` and `traps/cvd_engine.py:67` reject `source == "synthetic"`. Pre-market probe:
all three indices synthetic → both capture functions returned 0. ✅

---

## 14. Dedup / freshness verification (Phase 6)

Same-bucket dedup (`traps/oi_flow.py:56-62`), feed-freshness ceiling
(`OPTION_TAPE_MAX_FEED_AGE_SECONDS`, default 180s), `_capture_with_retry` (2 × 5s), and beat cadence
`traps-snapshot-oi-flow` = `crontab(minute="*/5", hour="9-15", day_of_week="1-5")`
(`settings.py:820-823`) are all **unchanged**. ✅

---

## 15. PostgreSQL regression verification (Phase 9)

Container `tradeassist-pg-test`, DB `tradeassist_validation` (read-only):
`showmigrations traps` → `0001…0006` all `[X]`; `migrate --check` → **exit 0**.
No PG migration applied; `drishi-pg` (5434) and production untouched. ✅

---

## 16. Test results (Phase 10)

```
tests/test_traps_contract_identity.py
tests/test_historical_data_collection_enablement.py
tests/test_forensic_collection_fixes.py
tests/test_optionchain_producer_watchdog.py
tests/test_realtime_startup_context.py
tests/test_reliability.py
→ 103 passed, 3 warnings in 23.61s
```
`manage.py check` exit 0; `makemigrations --check` exit 0. No unrelated test modified.

---

## 17. REAL_LIVE status (Phase 11)

**`LIVE_CAPTURE_PENDING`** — market closed; no genuine (`source != synthetic`) session observed. The
persistence test in §10 used a mocked payload and is **not** REAL_LIVE validation. Next live session
should confirm a genuine REAL_LIVE OISnapshot row with populated expiry/keys.

---

## 18. Historical row-count / value comparison (Phase 12)

| Table | Before | After | Value fingerprint |
|---|---|---|---|
| `traps_oisnapshot` | 32,658 | **32,658** | `b867364ac7645a11` → **unchanged** |
| `traps_orderflowbar` | 41,752 | **41,752** | `49a5d72b7bfd0ceb` → **unchanged** |
| `traps_capturesession` | 3 | 3 | — |
| `marketdata_historicaloptionsnapshot` | 5,246 | 5,246 | — |
| `marketdata_marketrecord` | 6,381 | 6,381 | — |
| `accounts_tradesignal` | 33 | 33 | — |
| `autotrade_autotrade` | 25 | 25 | — |
| `mbie_tradememory` | 23 | 23 | — |

The full-row fingerprint over every pre-existing column is **byte-identical** before vs after for
both captured tables → **no historical data/value change**. ✅

---

## 19. Safety accounting (Phase 13)

| Item | Value |
|---|---|
| `REAL_BROKER_CALLS` | **0** |
| `AI_CALLS` | **0** |
| `STRATEGY_CHANGED` | **NO** |
| `SIGNAL_GENERATION_CHANGED` | **NO** |
| `EXECUTION_CHANGED` | **NO** |
| `OUTCOME_SEMANTICS_CHANGED` | **NO** |
| `CE_PE_RULE_CHANGED` | **NO** |
| `THRESHOLDS_CHANGED` | **NO** |
| `FORMULAS_CHANGED` | **NO** |
| `AI_CHANGED` | **NO** |
| `SLI_IMPLEMENTED` | **NO** |
| `HISTORICAL_ROWS_REWRITTEN` | **NO** |
| `HISTORICAL_DATA_BACKFILLED` | **NO** |
| `SQLITE_SCHEMA_CHANGE` | **YES** — 0005 recorded (no SQL) + 0006 added 2 columns / OISnapshot table rebuild |
| `SQLITE_DATA_REWRITE` | **NO** — identical row fingerprints |
| `SQLITE_MIGRATED` | **YES** — only `traps 0005` (faked) + `traps 0006` |
| `SQLITE_INDEX_DDL` | **YES** — follow-up §22: created canonical OrderFlowBar index, dropped obsolete `ix_` (SQL-only) |
| `MIGRATION_FILES_CHANGED` | **NO** |
| `PRODUCTION_DATABASE_CHANGED` | **NO** |
| `POSTGRES_VALIDATION_CHANGED` | **NO** |
| `APPLICATION_CODE_CHANGED` | **NO** (working-tree `M` files are pre-existing WIP, untouched by this phase) |
| `GIT_STAGED` | **NO** |
| `GIT_COMMITTED` | **NO** |

---

## 20. Remaining gaps

1. ~~OrderFlowBar canonical index missing~~ — **RESOLVED** in §22; both captured tables are now fully canonical.
2. Live REAL_LIVE confirmation still pending (market closed). At next market open, confirm a genuine
   REAL_LIVE `OISnapshot` row (`provenance=REAL_LIVE`, non-null `expiry`, populated per-side keys, real
   `call_ltp`/`put_ltp`) and a genuine `OrderFlowBar` row with `expiry`/`instrument_key`.
3. Prior deferred items (producer-health-on-synthetic monitoring gap; F1/F2 outcome freshness/identity
   guard) unchanged.

---

## 21. Exact next phase

**Owner decision only — do not auto-proceed. No SLI/liquidity/autonomous work; no
signal/execution/outcome changes.**

- At next market open, observe (read-only) the first genuine (`source != synthetic`) capture cycle and
  confirm a REAL_LIVE `OISnapshot` row with populated `expiry` / `call_instrument_key` /
  `put_instrument_key` and real `call_ltp`/`put_ltp`, plus a REAL_LIVE `OrderFlowBar` row.
- Optionally resolve the prior deferred items (producer-health-on-synthetic; F1/F2 guard) as their own
  authorised phases.

---

## 22. Follow-up: OrderFlowBar index reconciliation (authorised, SQL-only)

Executed after the two-migration phase, on the active SQLite `db.sqlite3`. No application code or
migration file was modified; no other migration was run.

1. Pre-state re-confirmed: canonical `traps_orderflowbar_instrument_key_527a5cfe` **absent**;
   `ix_traps_orderflowbar_at_instrument_key` **present**.
2. `CREATE INDEX "traps_orderflowbar_instrument_key_527a5cfe" ON "traps_orderflowbar" ("instrument_key")` → **OK**
3. Verified canonical now present **and** old `ix_` still present (pre-drop check).
4. `DROP INDEX "ix_traps_orderflowbar_at_instrument_key"` → **OK**
5. Final OrderFlowBar indexes: `traps_order_index_81db4a_idx`, `traps_order_index_ae918c_idx`,
   `traps_orderflowbar_expiry_a80f9be4`, `traps_orderflowbar_index_fd8589ff`,
   `traps_orderflowbar_instrument_key_527a5cfe`, `traps_orderflowbar_timestamp_73ba6c0d`
   → no obsolete `ix_*_at_instrument_key`.
6. Full audit: both `traps_oisnapshot` and `traps_orderflowbar` have **no missing canonical index and
   no stray `ix_*`** → `FULLY_CANONICAL = True`. `PRAGMA integrity_check` = `ok`.
7. `migrate --check` **exit 0**; `manage.py check` **exit 0**; targeted tests **103 passed**.
8. Row counts and full-row value fingerprints **unchanged**:
   `traps_oisnapshot` 32,658 / `b867364ac7645a11`; `traps_orderflowbar` 41,752 / `49a5d72b7bfd0ceb`.
9. `REAL_BROKER_CALLS = 0`, `AI_CALLS = 0`; nothing staged/committed.

Index DDL is metadata-only; it cannot alter row values, and the unchanged fingerprints confirm no
data change.
