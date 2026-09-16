# TRADEASSIST PRO — CAI FORWARD HISTORICAL DATA COLLECTION: CAPTURE RELIABILITY AUDIT

**Date:** 2026-09-16 · **Mode:** READ-ONLY AUDIT · `REAL_BROKER_CALLS = 0`
**Scope:** Does the existing capture pipeline **reliably accumulate** a genuine
≥10–20-session 1-minute option tape for NIFTY + SENSEX? **No implementation, no
schema change, no backfill, no Git staging/commit.**

Inputs read: `TRADEASSIST_PRO_LATE_SESSION_ACCELERATION_CAI_COMPLETION_AUDIT_2026-09-16.md`,
`TRADEASSIST_PRO_CAI_DATA_READINESS_AUDIT_2026-09-16.md`,
`TRADEASSIST_PRO_CAI_DATA_SUFFICIENCY_MATRIX_2026-09-16.md`,
`TRADEASSIST_PRO_MARKET_DATA_PROVIDER_RELIABILITY_2026-09-16.md`,
`TRADEASSIST_PRO_MARKET_DATA_LIVE_VALIDATION_2026-09-16.md`.

---

## 1. Existing Capture Architecture (traced, not assumed)

### Tape path A — OrderFlowBar (1-min)
```
Upstox REST v2 chain  ──►  optionchain/data_cache (L1 in-process + L2 Redis 60s TTL)
                                 │  refresh daemon thread lives in the DAPHNE process ONLY
                                 ▼
Celery worker: traps.capture_orderflow  (->scheduled by Beat every 1 min, hour 9–15, Mon–Fri)
                                 ▼
traps/cvd_engine.capture_orderflow(index)  [NIFTY, BANKNIFTY, SENSEX]
   • reads data_cache.get(idx)        — raises 0 rows if None (Redis empty + no L1 in worker)
   • rejects source=="synthetic"      — YES (only guard)
   • ATM ± ATM_RADIUS(8)×step strikes → per (strike, CE/PE) row
   • `now = timezone.now()`           — worker-received UTC timestamp
   • skip row if ltp falsy
   • prev-volume baseline from last 15 min of stored bars
   • OrderFlowBar.objects.bulk_create(...)
   • per-index try/except → logs warning only, no retry
```

### Path B — OISnapshot (5-min)
```
Upstox REST v2 chain (same data_cache) → traps.snapshot_oi_flow (Beat every 5 min, 9–15, Mon–Fri)
   → traps/oi_flow.take_snapshot(index)
   • reads data_cache.get(idx)         — 0 rows if None
   • NO synthetic-source guard          ← GAP (see §7)
   • stores ALL chain strikes (not just ATM±8)
   • `now = timezone.now()`
   • OISnapshot.objects.bulk_create(...)
   • per-index try/except → warning only
```

### Supporting / competing tasks (Beat)
| Task | Schedule | Note |
|---|---|---|
| `traps.capture_orderflow` | every 1 min, hour 9–15, Mon–Fri | tape A |
| `traps.snapshot_oi_flow` | every 5 min, hour 9–15, Mon–Fri | tape B |
| `traps.fetch_intraday_candles` | every 2 min, 9–15 | VWAP cache only, not persisted |
| `traps.detect_traps` | every 2 min, 9–15 | derived signals |
| `traps.compute_daily_levels` | 08:45 Mon–Fri | derived |
| **`traps.cleanup_old_snapshots`** | **daily 01:30** | **DELETES OFB + OISnapshot older than 3 days** |

### Producer / process map
- **Chain producer (refresh thread): DAPHNE-only**, written to L1 + L2(Redis, 60 s
  TTL). In Celery workers L1 is empty/stale; `data_cache.get()` therefore serves
  Redis L2 (≤60 s old) and returns `None` when Redis is cold.
- **Capture consumer: CELERY worker** (separate process). It has no independent
  fetch; it depends entirely on the Daphne-maintained chain cache.
- **Consequence:** if Daphne is down (observed NOT running at ~07:28 IST on
  2026-09-16, see live-validation report §19), Redis L2 ages out in 60 s and the
  capture tasks write **nothing** for as long as Daphne is down — no rows, no
  error record, no session marker.

### Identified pipeline elements
| Element | Status |
|---|---|
| Celery task | `traps.capture_orderflow`, `traps.snapshot_oi_flow` |
| Beat schedule | 1 min / 5 min, hour 9–15 i.e. **09:00–15:59 IST**, Mon–Fri (includes 09:00–09:15 pre-open) |
| Producer | Daphne-only data_cache refresh thread (15 s interval, Upstox→Angel→synthetic fallback) |
| Provider | Upstox REST v2 primary (NIFTY/SENSEX/BANKNIFTY); Angel SmartAPI secondary **NIFTY-only** |
| Instruments | all option strikes present in the cached chain (not pre-subscribed) |
| Subscription | REST chain polling; WS feed unrelated to tape (separate path) |
| Polling interval | chain refresh ~15 s; capture persist 60 s (each full minute) |
| Timestamp generation | `timezone.now()` at **capture time in the Celery worker** (received time), UTC-aware |
| Persistence | `bulk_create`; no per-row dedupe constraint; no unique index on (index,strike,side,ts) |
| Error handling | task-level try/except + `logger.warning`; **no retry, no alert, no gap record** |
| Retry handling | none (no autoretry/max_retries) |
| Stale-data handling | only the `source=="synthetic"` rejection in Path A; stale-but-real L2 (≤60 s) is written as-is |
| Provenance assignment | implied (`REAL_LIVE`), **not stored per row** (no source/provenance column) |

## 2. NIFTY Capture (audited)

| Field | Persisted? | Where / notes |
|---|---|---|
| CE | ✅ | `OrderFlowBar.side`; OISnapshot `call_*` group |
| PE | ✅ | `OrderFlowBar.side`; OISnapshot `put_*` group |
| ATM + nearby | ✅ | ATM ± 8 strikes (28 distinct strikes stored 09-15); OISnapshot stores whole chain (92 strikes) |
| LTP | ✅ | OFB.ltp (66% rows >0 on NIFTY) / OISnapshot stores but rarely populated (8/6593 rows) |
| bid / ask / spread | ✅ | OFB bid/ask/spread (~66% rows non-zero); OISnapshot call/put bid/ask (~85% rows) |
| volume | ✅ | OFB.volume 100% non-zero (cumulative per-strike) |
| OI | ✅ | OFB.oi 100% non-zero; OISnapshot call/put_oi (~86–88% rows) |
| IV | ✅ | OFB.iv (~60% rows); OISnapshot call_iv/put_iv (~71%/48%) |
| timestamp | ✅ | OFB.timestamp/OISnapshot.timestamp — UTC-aware, `db_index` |
| source | ❌ | not stored per row (whole-table provenance only) |
| provenance | ❌ | not stored per row (see §7) |
| expiry/DTE | ⚠ | not stored per strike; derivable from canonical `expiry_calendar`/`IndexConfig` (Phase-B foundation) |

What is **not** persisted for NIFTY: Greek delta/gamma, order depth/bid-levels,
broker/exchange timestamps, per-row source/provenance, session status/coverage.

## 3. SENSEX Capture (audited — NOT assumed from NIFTY)

| Item | Verified |
|---|---|
| Instrument/chain retrieval | ✅ Upstox chain includes SENSEX strikes (31 distinct stored 09-15, CE/PE balanced) |
| 1-min tape | ✅ OFB 10,540 rows on 09-15 (310 distinct minutes ≈ same pattern as NIFTY) |
| 5-min OI snapshot | ✅ OISnapshot 9,769 rows, ~70 distinct timestamps |
| bid/ask/spread | ✅ ~99% rows non-zero (better fill than NIFTY) |
| volume / OI | ✅ 100% non-zero |
| IV | ✅ ~78–89% rows non-zero |
| timestamps | ✅ UTC-aware `timezone.now()` |
| provenance / source | ❌ not stored per row |

**SENSEX differs materially from NIFTY in two ways:** (a) the daily historical
record is completely empty (no EOD bhavcopy; SENSEX trades on BSE), so the
tape is the *only* SENSEX option history; (b) the Angel fallback cannot serve
SENSEX at all (`angelone.INDEX_NAME_MAP` is NIFTY-only), so any Upstox outage
leaves SENSEX with **zero** tape coverage while NIFTY still gets Angel rows.
SENSEX capture is therefore **more fragile** than NIFTY.

## 4. Session Completeness

There is **no session-status concept in the pipeline** — no
FULL/PARTIAL/MISSING marker, no expected-minutes ledger, no coverage check.
Completeness can only be inferred by counting rows after the fact.

**Measured against actual data (09-15, which prior audits called a "full" session):**

| 09-15 session | Schedule minutes (09:00–15:59 IST) | Bar-minutes stored | Trading minutes (09:15–15:30 IST) stored |
|---|---|---|---|
| NIFTY OFB | 420 | 311 (74%) | **272 / 375 = 73%** |
| SENSEX OFB | 420 | 310 (74%) | **271 / 375 = 72%** |

Largest single gap: **10:47–11:59 IST (72 min)**, identical on NIFTY and SENSEX
(platform-wide ho hole), plus a 16–17-min gap ~14:24 IST and an 8-min gap
~15:31 IST. Even the “full” session has ~27% of trading minutes missing.

→ The pipeline **cannot** currently detect or record market-open failures,
midday interruptions, producer restarts, provider failover, Redis failures,
Celery drops, or DB write failures. All of these manifest only as **absent
rows** indistinguishable from a normal session.

## 5. Data-Loss Risk (silent incomplete⇒complete)

Confirmed risk: a temporary outage **silently degrades a session**; nothing
marks it incomplete. Observed evidence:
- 09-15 was recorded as a *full* session in prior audits while actually missing
  10:47–11:59 IST and ~14:24–14:41 IST. No row, log, or counter flags this.
- If Daphne is down, Redis L2 (60 s TTL) evaporates and capture persists 0 rows
  with no gap record (observed this morning: Daphne not running).
- OISnapshot has **no synthetic guard** → a broker outage that drops to the
  synthetic BS chain persists model-estimated `call_oi`/`put_oi`/`pcr` rows
  labelled undistinguished from live OI (§7).

→ Decidedly **not** safe to assert a session is complete based on “rows exist”.
A gap-filling/coverage ledger is a required (future, out-of-scope) change.
**This is a reported gap, not fixed here.**

## 6. Timestamp Integrity

| Check | Result |
|---|---|
| timezone | ✅ `USE_TZ=True`, `TIME_ZONE=Asia/Kolkata`; stored UTC (`tzinfo=UTC`), rendered IST |
| UTC storage | ✅ SQLite stores UTC datetimes |
| broker timestamp | ❌ not used — bar timestamp is `timezone.now()` *at worker capture time*, not the exchange/WS tick time; chain row age ≤ ~15 s, persist skew ≤ ~60 s (schedule granularity) |
| received timestamp | ✅ = `timestamp` field (received time) |
| ordering | ✅ monotone per session (single writer `bulk_create`), out-of-order minutes observed only as *absence* |
| duplicate timestamps | ✅ none found (0 duplicate (index,strike,side,ts) OFB rows; 0 duplicate (index,strike,ts) OISnapshot rows) |
| clock skew | ⚠ single host; no NTP check; skew would shift the whole tape uniformly |

**T−10/T−5/T−3/T−1 feasibility:** possible **within** stored sessions using the
UTC received timestamps (bars align to whole minutes; index spot from
`MarketRecord` is `date+hour` and aligns to the same minute). Reconstruction
across *history* is blocked only by the missing-session problem (§4/§5), not by
timestamp format.

## 7. Provenance Integrity

- Provenance vocabulary exists and is enforced at the *tick* layer
  (`live_ticks`, provider abstraction), but **the persistence layer does not
  record it**: neither `OrderFlowBar` nor `OISnapshot` has a `source` or
  `provenance` column. Provenance is **implied by construction** (task wrote it
  → "REAL_LIVE"), which cannot be asserted after the fact.
- **Path A (OFB)** rejects `source=="synthetic"` → live-only, good.
- **Path B (OISnapshot)** has NO synthetic guard → can persist fake OI/IV/pcr
  rows from the synthetic BS fallback without any marker. **Gap.**
- Per-row `REAL_LIVE / FRESH_CACHE / STALE_CACHE / HISTORICAL / THEORETICAL /
  ESTIMATED / SYNTHETIC / PLACEHOLDER / UNKNOWN` is NOT preserved by the tape
  tables today.

## 8. Delta / Gamma Clarification

`OrderFlowBar.delta` = `volume_delta × aggression` (`traps/cvd_engine.py`),
a **signed order-flow volume delta** (buyer/seller aggression per bar).
It is **NOT** the option Greek delta.

```
OPTION_GREEK_DELTA:   NOT_CAPTURED — only the order-flow scalar exists; no Greek delta recorded.
OPTION_GREEK_GAMMA:   NOT_CAPTURED — gamma is never stored anywhere in the tape.
```

Theoretical/estimated Greeks (upstox `optionGreek`, `option_reversal`/BS
helpers) are **NOT** acceptable as measured historical evidence and are not
counted here.

## 9. Current Session Counts (from DB, measured 2026-09-16)

| Bucket | NIFTY | SENSEX |
|---|---|---|
| Full sessions (all trading minutes present) | **0** | **0** |
| "Near-full" (rows exist, ≥70% trading minutes) | 1 (09-15, ~73%) | 1 (09-15, ~72%) |
| Partial (late-session/large holes) | 1 (09-14, captured from ~11:50 IST; 5,270 OFB rows) | 1 (09-14, 735 OIS rows only) |
| Sessions adequate for CAI (≥10–20, expiry+non-expiry mix, complete minutes) | **0** | **0** |

Even the best session (09-15) lacks the 10:47–11:59 IST window → no session
currently qualifies as "complete" for CAI event reconstruction.

## 10. Storage Observations (measured rates, no invented assumptions)

Observed per-session row rates (from DB):

| Store | NIFTY/day | SENSEX/day | BANKNIFTY/day |
|---|---|---|---|
| `OrderFlowBar` | 10,574 | 10,540 | 9,894 |
| `OISnapshot` | 5,858 | 9,034 | 8,723 |
| Combined | 16,432 | 19,574 | 18,617 |

Projection using **these measured rates** (NIFTY+SENSEX combined, ≈36k rows/day):

| Sessions | Rows (N+S only) | Rows (N+S+BANKNIFTY) |
|---|---|---|
| 10 | ~360,000 | ~545,000 |
| 20 | ~720,000 | ~1,090,000 |
| 30 | ~1,080,000 | ~1,640,000 |

SQLite can hold this (bulk_create batches; realistic DB growth ~1.5–2.5 MB per
50k rows ⇒ 30 sessions ≈ 50–80 MB). **Bottleneck is NOT storage — it is
retention + completeness (§11).**

## 11. Long-Run Reliability

| Concern | Status |
|---|---|
| Beat/worker availability | Celery worker+beat running (observed 2026-09-16). Tasks fire per schedule. |
| Producer startup | ❌ manual only — Daphne (the chain cache producer) has **no watchdog**; observed down at 07:28 IST; while down the tape is empty |
| Producer shutdown | ❌ silent — nothing records that the cache stopped |
| Reconnect | ✅ chain REST loop reconnects per 15 s; WS independent and irrelevant to the tape |
| Token expiry | ⚠ Upstox token dies at IST midnight; if not re-authed before 09:15 the session's first bars are missing (no recovery marker) |
| Provider failover | ⚠ Angel fallback covers **NIFTY only** → SENSEX/BANKNIFTY tapes gap during Upstox outages |
| Redis | ⚠ L2 TTL 60 s; an outage >60 s → captures return 0 rows (matches the observed 72-min hole) |
| DB writes | ✅ batched `bulk_create`; SQLite handles the volume; no retention pressure from volume itself (the 3-day cleanup caps it) |
| Process duplication | ⚠ no lock on the capture tasks; a duplicate beat would create duplicate rows (none observed in current data — 0 exact dupes) |
| Stale producer detection | ❌ none — `startup_context` gates the WS feed, not the chain-refresh thread used by capture |
| **Retention** | ❌ **`traps.cleanup_old_snapshots` (Beat, daily 01:30) DELETES all OFB/OISnapshot older than 3 days** → the forward corpus can **never** grow beyond ~3 sessions. This is the decisive blocker for the forward-acquisition plan. |

## 12. Futures Status

```
FUTURES price:   DATA_NOT_CAPTURED
FUTURES volume:  DATA_NOT_CAPTURED
FUTURES OI:      DATA_NOT_CAPTURED
```
The pipeline has no futures path; only `autotrade_futuresposition` (2 rows) /
`autotrade_futuresauditlog` (4 rows) exist as order records, not market data.

## 13. Greek Status

```
OPTION_GREEK_DELTA (measured):  NOT_CAPTURED
OPTION_GREEK_GAMMA (measured):  NOT_CAPTURED
```
Only order-flow delta and live `optionGreek` IV-related values exist; neither
is a measured historical Greek series.

## 14. Depth Status

```
DEPTH bid levels:  DATA_NOT_CAPTURED
DEPTH ask levels:  DATA_NOT_CAPTURED
DEPTH market depth: DATA_NOT_CAPTURED
```
`OrderFlowBar` stores only best bid/ask; no level-2/order-book depth anywhere.

## 15. Data-Readiness Gate (checklist for eventually starting CAI research)

Factual, non-trading gate — all items must be **verifiably true** per index:

- [ ] ≥ 10–20 sessions for **NIFTY** with *measured minute-coverage ≥ 90%* of
      09:15–15:30 IST AND ≥ 1 weekly-expiry + ≥ 2 non-expiry sessions
- [ ] ≥ 10–20 sessions for **SENSEX** with measured minute-coverage ≥ 90% AND
      ≥ 1 expiry + ≥ 2 non-expiry representation (SENSEX expiry = Thursday)
- [ ] Every session carries a **coverage/completeness record** (currently absent)
- [ ] Required fields present: timestamp UTC, strike, CE/PE, LTP, bid, ask,
      spread, volume, OI, IV
- [ ] Timestamp integrity: single UTC clock, no duplicate (index,strike,side,ts);
      broker-timestamp cross-check where available
- [ ] Provenance integrity: every row tagged `source` + `provenance`; no
      unlabelled synthetic/OISnapshot rows
- [ ] No "looks-complete-but-has-hole" sessions (gap detection in place)
- [ ] No duplicate-row corruption in the corpus
- [ ] No synthetic/theoretical/BS values included as historical evidence

Items 1–2 require **removing/delaying the 3-day retention cleanup** (an ops
decision), and items 3 & 6 require **schema additions** (a separate
model-change task) — both are explicit future decisions, not made here.

## 16. Exact Remaining Blockers

1. **Retention cleanup erases the corpus**: `traps.cleanup_old_snapshots`
   (Beat 01:30 daily) deletes OFB + OISnapshot older than 3 days → forward
   accumulation is capped at ~3 sessions and can never reach 10–20.
2. **No session-completeness/coverage bookkeeping** → incomplete sessions are
   indistinguishable from complete ones (09-15 already has a 72-min silent hole).
3. **No per-row source/provenance in `OrderFlowBar`/`OISnapshot`** → provenance
   cannot be asserted post-hoc; OISnapshot lacks a synthetic-chain guard.
4. **Capture depends on Daphne-held cache**: Daphne down ⇒ 0 tape rows with no
   alert (Daphne was down 2026-09-16 07:28 IST).
5. **SENSEX is doubly fragile**: no EOD history and no Angel fallback (NIFTY-only
   token map) → Upstox outage kills SENSEX entirely.
6. **No retry/alert on task failure**, no Redis-outage recovery marker.
7. **Futures, Greek delta/gamma, depth** are not captured by any path.

---

## Final Status

```
FORWARD_CAPTURE_PARTIALLY_READY
```

The tape pipe **can** capture genuine live 1-minute NIFTY and SENSEX option
rows (proven on 09-14/09-15; REAL_LIVE provenance implied) and storage is a
non-issue. But it **cannot reliably accumulate a 10–20-session CAI corpus in
its current state**: the 3-day retention delete caps the corpus at ~3 sessions,
session completeness cannot be attested (09-15 already has a silent 72-min
hole), provenance/source is not stored per row, and an unproduced Daphne
silently empties the tape. The remaining fixes (retention policy, coverage
ledger, source/provenance columns, session markers) are all explicit
future decisions — **not performed in this read-only audit**. CAI research
remains not-ready.