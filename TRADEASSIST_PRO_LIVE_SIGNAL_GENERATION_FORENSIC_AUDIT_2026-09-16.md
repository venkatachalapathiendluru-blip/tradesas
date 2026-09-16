# TradeAssist Pro — 2026-09-16 Live Signal Generation Forensic Audit

**Date of session:** Wednesday 16 September 2026, 09:15–10:20 IST (audit closed 10:20)
**Server:** http://127.0.0.1:8002 (Daphne 4.0 / Django 4.2.11) · SQLite · Redis · Celery 5.3.4
**Auditor mode:** READ-ONLY. No fixes, no migration steps, no broker calls, no Git mutation.
**Final status:** `FOUND_DATA_QUALITY_DEFECT`
**Sub-classifications:** `BLOCKED_INFRASTRUCTURE` (feed stall 09:57–10:10, SQLite corruption, mid-session stack restart), `FOUND_UI_DATA_MISMATCH` *conditional* (see §11).

---

## 1. Objective

Forensically verify whether TradeAssist Pro generated **live** option-buyer signals today, exactly what it produced vs. suppressed vs. lost, and whether every persisted signal and paper/live execution can be footnoted to authentic live data. The audit ran against the live running system (market OPEN, 09:15–10:20 IST), reading DB rows, Redis, process state, and full log layers. No configuration, code, strategy, threshold, instrument, or order was changed.

## 2. Mandate & scope

- **Authority documents** read:
  - `TRADEASSIST_PRO_CANONICAL_IMPLEMENTATION_2026-09-14.md` — signal provenance contract (REAL_LIVE / FRESH_CACHE / STALE_CACHE / SYNTHETIC…), canonical population rules.
  - `TRADEASSIST_PRO_SIGNAL_LOG_PERFORMANCE_SEMANTICS_2026-09-15.md` — TREND = canonical trading population; SCALP/VOLPROFILE/SMARTMONEY/NIGHTPLAN = supporting; HARMONICS = research; EXPIRED stays in the resolved denominator (never converted to LOSS); PENDING excluded from denominator.
  - `TRADEASSIST_PRO_CAI_DATA_COLLECTION_FOUNDATION_2026-09-16.md` — capture foundations (no change).
  - `TRADEASSIST_PRO_MARKET_DATA_LIVE_VALIDATION_FINAL_2026-09-16.md` — prior session; reported the WS tick-leg gap and an initial daphne restore at 08:39 (pid 8023).
- **WS-repair document** `TRADEASSIST_PRO_UPSTOX_WS_TICK_PATH_REPAIR_AND_VALIDATION_2026-09-16.md` → **DOES NOT EXIST.** WS repair is therefore **NOT verified as completed**. Runtime evidence is audited directly (§12).
- **Red lines honoured:** `REAL_BROKER_CALLS = 0` (all executions are `paper=True`); zero changes made; no `git` stage/commit/destructive ops; WIP untouched; no fabricated market data used as evidence.

## 3. System landscape at audit time (~10:15 IST)

| Component | PID | Started | Notes |
|---|---|---|---|
| Redis (127.0.0.1:6379) | 724 | **09:52:42** | uptime 1396s at 10:15:14; db2 cache prefix `ta:1:`; celery broker db0 |
| Daphne (port 8002) | 8297 → **14774** | 09:55:36 → **10:11:10** | **TWO daphne restarts in session**; `/tmp/daphne.log` truncated at 10:11:10 |
| Celery worker `-B` | 8313–8325 | 09:56:32–34 | `--loglevel=warning`, logfile `logs/celery.log` (append; INFO present via Django handlers) |
| FastAPI (8003) | 8335 | 09:56 | `/ws/stream/*` bridge active |
| Vite dev (3000) | 8394 | ~09:56 | frontend dev server |

`logs/django.log` only covers post-09:56 events (fresh log at restart). Pre-09:56 evidence taken from `logs/signal_audit.log`, `logs/celery.log`, and SQLite rows.

## 4. Infrastructure timeline (09:15 → 10:20 IST)

| Time | Event | Evidence |
|---|---|---|
| 09:15:50 | First genuine live spot in engine evaluations (NIFTY 23225.5) | `signal_audit.log` |
| 09:19:55 | NIFTY `PE BUY_PE 45 PASS` (view-driven audit); **no persistence** — 9:30 window gate | audit log / celery |
| 09:28:47–09:30:44 | NIFTY `PE BUY_PE 58 PASS` (×3, duplicates); SENSEX WAIT | audit log |
| **09:31:49** | **Signal 942 saved — NIFTY PE `TREND` `MAIN` HIGH/78, VIX 15.0 grade A** | celery.log `Signal saved` + DB |
| 09:31:57 | 2 paper trades for NIFTY 23200 PE | celery.log + AutoTrade 299/300/301 |
| 09:34:09 | NIFTY PE same-direction PENDING dedup (0 pts < 200 threshold) → block | celery.log |
| **09:34:17** | **Signal 943 saved — SENSEX PE `TREND` `MAIN` MEDIUM/64, VIX 13.4 grade B** | celery.log + DB |
| 09:34:17 | 2 paper trades SENSEX 74200 PE | celery.log + AutoTrade 302/303 |
| 09:35:14 | SENSEX PE same-direction PENDING dedup (100 pts < 400) → block | celery.log |
| 09:42:54 / 09:45:00 | `No signal for NIFTY/BANKNIFTY/SENSEX (NEUTRAL or no cache data)` — celery worker data_cache absent/empty | celery.log |
| ~09:50–09:52 | **Full-stack restart begins: Redis restarts (09:52:42)** — wipes django cache + celery broker/beat state | redis uptime |
| 09:55:36 / 09:56:32 | Daphne (8297) + Celery (8313) restart | `ps lstart` |
| 09:56:49 / 09:57 | Post-restart evaluations: NIFTY/SENSEX `conf 18% < 62% floor` (degraded engine inputs) → skip | celery.log |
| **09:57:36–10:10:08** | **FEED STALL:** master engine + orderflow + OI snapshot all refuse — `cache is 999s old (>2min)` (10:00:00, 10:05:00 celery; 09:57:36–10:08:40 views), orderflow `feed 999s old (>180s)` every minute 09:58→10:10 | celery.log / django.log |
| 09:59:34–09:59:38, 10:03:44–46 | `/option-chain/` **500 UnboundLocalError** `dte_val` | django.log tracebacks |
| 10:07:24–34 | `No genuine LTP for NIFTY 23200 PE — trades marked stale (feed down/stale …)` | django.log |
| 10:08:12 | `night_engine Historical validation query failed: database disk image is malformed` (first visible corruption) | django.log |
| 10:09–10:11 | Cache recovers; WS reconnect | live `data_cache` ages |
| **10:11:10** | Daphne restarted AGAIN (pid 14774); WS-FEED thread 10:11:12, `Connected (v3) — 3 instruments subscribed` | `ps` + `/tmp/daphne.log` |
| 10:14:12 | `ATM drift — resubscribing (3 → 105 keys)` — WS expands to option strikes | `/tmp/daphne.log` |
| 10:15–10:20 | Feed fresh (ages 0–19s, source=upstox); signals 949 SENSEX CE SCALP **WIN_T2** (+22%), 950/951 SMARTMONEY persisted | live check + DB |

## 5. Canonical (TREND) signal generation — what the system actually did

Canonical population per the semantics doc: `strategy_source="TREND"`, `signal_type="MAIN"`. This session produced **exactly 2 canonical signals**, both generated by the authorised 5-min beat path (`accounts.generate_trade_signals` → `generate_signals_now` → `generate_trade_signal_for_index`), both on fresh live data, plus paper executions:

| PK | Time | Direction | Conf | Grade | VIX | Spot | Levels (entry / SL / T1) | Outcome | Verdict |
|---|---|---|---|---|---|---|---|---|---|
| 942 | 09:31:49 | NIFTY 23200 **PE** | 78 HIGH | A | 15.0 | 23194.85 | 147.9–160.2 / 126.3 / 184.9 | PENDING (open) | VERIFIED live, fresh source |
| 943 | 09:34:17 | SENSEX 74200 **PE** | 64 MEDIUM | B | 13.4 | 74229.48 | 292.2–316.5 / 267.8 / 340.0 | **LOSS** (−12.0%, exit 267.80 = SL hit) | VERIFIED live; SL-consistent |

Both were generated on `FRESH` optionchain cache (`source=upstox`, observed 09:31:37 in celery MarketState dumps). No canonical signal is attributable to synthetic/estimated/premium-anchored data.

**Supporting/research population (11 rows total today, for completeness):**
941 HARMONICS CE (research, 09:31:45), 944 SMARTMONEY CE/SCALP (EXPIRED +8.1%), 945 SCALP CE (LOSS −5.0% SL), 946 SCALP CE (LOSS −6.0% SL), 947 NIGHTPLAN CE (PENDING), 948 SCALP PE (LOSS −5.0% SL), 949 SCALP CE (WIN_T2 +22.0%), 950 SMARTMONEY CE, 951 SMARTMONEY CE. Per doctrine these are **not** canonical and do not feed the performance denominator as canonical TREND.

## 6. Suppressions — every block required by design (VERIFIED)

- 09:19:55, 09:28:47–49, 09:29:00, 09:30:44 → 9:30–15:20 IST window gate (`_signal_time_window_open`) — pre-9:30 PENDING deductions from view evaluations correctly not persisted.
- 09:31:52 / 09:34:12 / 09:35:09 → BANKNIFTY PE conf 36/36/31 below the **62 floor**.
- 09:31:55 / 09:35:04 → SENSEX/NIFTY PE conf 54/53 below floor.
- 09:34:09 → NIFTY PE same-direction PENDING dedup (23200 vs ATM 23200, 0 pts < 200 threshold).
- 09:35:14 → SENSEX PE same-direction PENDING dedup (74200 vs ATM 74300, 100 pts < 400 threshold).
- 09:56:49/57 → post-restart NIFTY/SENSEX conf **18** below floor (degraded inputs after restart).
- 09:57:36–10:10:08 → master engine **refused** all indices (`cache is 999s old (>2min)`); guards worked exactly as specified.
- One `no_trade_reason` path exercised (Claude consensus `NEUTRAL conf=35` at 09:56:52).

→ **No canonical signal was suppressed that the design would have emitted; every suppression is attributable to a documented gate.** The 09:35→09:56 and 09:56→10:10 gaps are **not** signal-generation bug losses; they are upstream availability losses (feed stale, workers’ data_cache empty, stack restart).

## 7. AutoTrade execution audit — REAL_BROKER_CALLS = 0 (VERIFIED)

All 9 AutoTrade rows today are `paper=True`. No live order path exercised. SL/target behaviour:

| Trade | Time | Security | Stage | Close | P&L (paper ₹) | Matches signal |
|---|---|---|---|---|---|---|
| 297 | 09:19:48 | NIFTY 23250 PE | CLOSED/MANUAL | — | +1768.00 | legacy manual |
| 298 | 09:31:34 | NIFTY 23200 CE | OPEN | — | — | companion (pre-942) |
| 299/300/301 | 09:31:57–32:06 | NIFTY 23200 PE | OPEN ×3 | — | — | 942 |
| 302/303 | 09:34:17 | SENSEX 74200 PE | CLOSED reason=SL | exit 257.95 (SL 267.80) | −776.00 each | 943 (LOSS) |
| 304 | 09:34:30 | NIFTY 23200 PE | OPEN | — | — | companion |
| 305 | 09:57:09 | NIFTY 23200 PE | OPEN | — | — | companion |

SL exits are quote-driven with full telemetry (`autotrade/tasks.py:_check_trade` + `_ltp_and_quote`, see `tests/test_sl_trigger_quote_observability.py`). **No phantom exits, no fabricated LTP, no broker write.**

## 8. Data-quality & infrastructure findings (primary defects)

1. **FEED STALL (09:57:36 → 10:10:08, ≈13 min)** — after the 09:55/09:56 restart the fresh daphne process’s in-memory `optionchain.data_cache._last_refresh` was empty → `get_age()` returned the `999s` sentinel → master engine refused to generate for all indices; orderflow and OI capture also skipped (`>180s` ceiling). The engine was **blinded**, not misbehaving. Cache recovered only ~10:09–10:11 (WS reconnect 10:11:12).
2. **Upstox WS option-key subscription never live for the pre-10:11 window** — old daphne (8297) connected with only the 3 index instruments (observation at 09:55:36 earlier, and again at 10:11:12 `3 instruments subscribed`). This matches the un-repaired WS tick-leg gap flagged in the 2026-09-15 validation. Note the runtime *does* contain an auto-expansion: `ATM drift — resubscribing (3 → 105 keys)` fired at 10:14:12 once fresh — so a self-heal exists post-recovery, but was not covering the earlier window.
3. **`/option-chain/` 500s (09:59:34, 09:59:38, 10:03:44, 10:03:46)** — `optionchain/views.py:482` raises `UnboundLocalError: dte_val` whenever a PENDING master TREND signal exists and the buyer-setup path runs **before** the `dte_val` assignment (defined only at lines 711/713 in a later branch). Real code defect; page unusable during those minutes.
4. **IMPORTANT — SQLite corruption** — `PRAGMA quick_check` (both via Django and raw `sqlite3` on a read-only URI) raises `database disk image is malformed`; first surfaced in logs 10:08:12 (`night_engine`). Specific pages/tables impacted are uncertain locally (reads of `TradeSignal`/`AutoTrade` still succeed). WAL/SHM present. **Needs a decision/repair — out of audit scope.**
5. **Mid-session full-stack restart (~09:50–09:56)** — Redis restart (09:52:42) wiped django cache + celery broker/beat; then Daphne+Celery restarted, then Daphne again at 10:11. Whether operator-initiated (`start_trading.sh` in bash history) or auto-recovery is **not determinable**; regardless it is the proximate cause of items 1–2.

## 9. Verification level of each conclusion

| Conclusion | Check |
|---|---|
| Signals 942/943 generated on fresh live cache | VERIFIED (celery MarketState provenance `FRESH`, source=upstox) |
| Canonical TREND population = 2; supporting/research = 9 | VERIFIED (DB rows, doctrine) |
| Every suppression explained by a documented gate | VERIFIED (code + celery INFO) |
| ALL AutoTrade = paper, 0 real broker calls | VERIFIED (DB `paper=True`; no live-order log lines) |
| 09:57–10:10 engine blindness from stale feed | VERIFIED (celery/django warnings) |
| DB corruption | VERIFIED (sqlite `quick_check` fails) |
| `/option-chain/` 500 root cause | VERIFIED (traceback → UnboundLocalError) |
| WS option-key repair performed | NOT VERIFIED (repair doc absent; runtime still 3-key at 10:11, self-heal at 10:14) |
| Screenshot pixel-level numbers | NOT VERIFIED (this model cannot decode image pixels; no OCR/tes/dep available on host) |

## 10. Runtime reads (evidence snapshots)

- Live (10:15): `upstox is_authenticated: True`; `data_cache.get_age`: NIFTY 3.6s / SENSEX 0.2s / BANKNIFTY 19.1s; spot 23185 / 74217.8 / 55945.6, source `upstox`. Redis `ta:1:wd_alert:…` for SENSEX 16-min stale existed (TTL-managed flag, ~72h lifetime → set during today’s stall). `ds_oc_{NIFTY,SENSEX}_default:stale` and `ds_mse_stale:NIFTY` flags present.
- Redis restarted 09:52:42 (uptime 1396s at 10:15:14) — this is the same restart that reset cache/broker before the 09:55 daphne.

## 11. UI reconciliation (conditional mismatch)

- **Open Trades NIFTY 23200 PE marked STALE:** VERIFIED correct — emitted by `autotrade/tasks.py:2032` when no genuine LTP exists; observed 10:07:24–34 during the feed stall. The 10:04 screenshots are inside this window.
- **War Room NIFTY 23200 CE entry ~195.2 / SL ~185.4 / T1 ~211.0 / T2 ~220.9, AI confidence 18%:** backend corroboration for **confidence 18** exists (09:56:49/57 `conf=18% <62%` post-restart evaluations — the degraded engine state). The specific CE entry/SL/T1/T2 numbers are **NOT pixel-verifiable** with current tooling; the closest persisted CE row (945 SCALP) is 204.6–208.8/196.4/217.0/223.2 at a different time. **CONDITIONAL mismatch** — flagged for human screenshot inspection.
- • Another UI–data contract issue is the `/option-chain/` 500 ($8.3) which kills the page with a pending TREND signal present.

## 12. Upstox WS tick-path status (as requested)

Repair doc absent → path **not declared repaired**. Runtime facts: WS-FEED connects with 3 index keys at every thread start (09:55:36, 10:11:12); an `ATM drift — resubscribing (3 → 105 keys)` mechanism exists and fired at 10:14:12 once premium/spot moved, expanding the feed to option strikes. During the consecutive stall the option-strike LTPs were therefore absent → `No genuine LTP` for position shows. **The WS path is partially self-healing today but was not covering the live session’s critical window; the 2026-09-16 repair claim is unverified.**

## 13. Guard/return-path verification (as designed)

- `generate_trade_signal_for_index` (marketdata/master_signal_engine.py:3194) — returns None on empty cache and on `get_age()>120`; **verified** acting at 10:00:00/10:05:00 (celery) and 09:57:36→10:08:40 (views).
- Signal guard `apply_signal_guard` (marketdata/signal_guard.py) wrote 42 audit rows pre-10:20; `BUY_PE PASS` entries with conf ≥62 at 09:31 and 09:34 map 1:1 to signals 942/943; conf 54/45/58 PASSes at SENSEX/NIFTY times correctly never persisted (floor 62).
- Alignment: the 09:31:25 audit `PE BUY_PE 80 PASS` → signal 942 (09:31:49, conf 78). The 09:34:01 audit `PE BUY_PE 80 PASS` → SENSEX 943 same minute (09:34:17). **Consistent.**

## 14. Tests executed (mission §18)

- `tests/test_realtime_startup_context.py` + `tests/test_sl_trigger_quote_observability.py` → **48 passed** (27.76s).
- `tests/test_warroom_signal_ai_fixes.py` → **4 passed, 1 FAILED**:
  - `TestSignalStateApiTradeAction::test_conf55_signal_is_actionable_in_poll` — pinned conf-55 CE scenario now returns `has_signal=False`. Root cause verified in `signal_state_api` (marketdata/views.py:7585–7592): actionable requires the 6-gate `setup_gate` (≥4/6); the test’s inputs (VIX 15.2 → no-man zone = fail, PCR 0.85 not >0.85 for CE = fail, grade D = fail) yield only 3/6 → gate False. **Deviation from the pinned 2026-09-10 behaviour — needs a decision (test update vs. gate regression).**
- `manage.py check` → **System check identified no issues.**

## 15. Findings summary (labelled)

| # | Finding | Class | Severity |
|---|---|---|---|
| F1 | Feed stall 09:57:36–10:10:08 blinds master engine (999s) | DATA QUALITY / INFRA | HIGH |
| F2 | Upstox WS still 3-key at each connect; option strikes absent until 10:14 self-heal | DATA QUALITY | HIGH |
| F3 | SQLite `database disk image is malformed` (confirmed via quick_check) | INFRA | HIGH |
| F4 | `/option-chain/` 500 `UnboundLocalError dte_val` | CODE DEFECT (UI) | MEDIUM |
| F5 | Mid-session full-stack + redis restart (09:50–09:56), extra daphne restart 10:11 | INFRA | MEDIUM |
| F6 | Pinned War Room regression test fails (`has_signal=False`, gate 3/6) | CODE/SPEC DEVIATION | MEDIUM |
| F7 | Screenshot CE numbers not pixel-verifiable (tooling) | UI DISPLAY | LOW |
| — | No fabrication anywhere; all paper executions; provenance contract upheld | POSITIVE | — |

## 16. Decision points for the owner (no changes made)

1. SQLite repair/restore plan (F3) — stop-loss on data integrity.
2. WS option-key subscription + reconnect scope (F2) — align with pending repair doc.
3. `/option-chain/` `dte_val` fix (F4) and whether gating change is intended (F6).
4. Whether to pin uptime for Redis/Celery/Daphne across market hours to avoid 09:50-class outages (F1/F5).

## 17. Files & logs inspected

- `accounts/tasks.py` (`generate_trade_signals@12`), `accounts/signal_engine.py` (`generate_signals_now@1321`, gates 1345–1533, persist 1665–1808)
- `marketdata/master_signal_engine.py` (`generate_trade_signal_for_index@3194`, staleness guard)
- `marketdata/signal_guard.py` (audit@318/591), `marketdata/views.py` (`signal_state_api@7155`, `has_signal`@7585)
- `optionchain/views.py` (`dte_val`@482/711/713), `autotrade/tasks.py` (`_ltp_and_quote`@~1980–2040, `No genuine LTP`@2032)
- `trading_assistant/settings.py` beat schedule (3 generation crons + track_live + watchdog)
- Logs: `logs/celery.log` (src of all INFO signal lines), `logs/django.log` (post-09:56), `logs/signal_audit.log` (42 rows), `/tmp/daphne.log` (current proc only), `logs/2026-09-16/app.log`
- DB: `db.sqlite3` (+WAL) — read-only queries; `PRAGMA quick_check` FAILED (F3)

## 18. Appendix — canonical signal decision trace (compressed)

- 09:31:25 audit `PE BUY_PE 80 PASS` (spot 23189.3) → 09:31:49 TradeSignal 942 saved (conf 78) ✓
- 09:34:01 audit `PE BUY_PE 80 PASS` (spot 23194.75) → SENSEX 09:34:17 TradeSignal 943 saved (conf 64) ✓ (NIFTY same-dir PENDING dedup blocked its own re-emit at 09:34:09, also correct)
- 09:42:44/09:44:03 `PE BUY_PE 80 PASS` (views) → celery generated `No signal (NEUTRAL or no cache data)` at 09:42:54/09:45:00 → workers had no live cache for NIFTY; gap is availability, not logic
- 10:00:00 / 10:05:00 master engine `999s old → refusing` → nothing persisted (correct)
- 10:09+ recovery → 10:15 SENSEX CE SCALP WIN_T2 (+22%) shows the pipeline functioning again once fresh data returned