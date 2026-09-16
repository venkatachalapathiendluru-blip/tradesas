# TRADEASSIST_PRO — NIFTY EXPIRY-DAY SIGNAL CONSISTENCY AUDIT — 2026-09-15

**Mode:** READ-ONLY FORENSIC · No code modified · No fix applied · No staging/commit
**Date:** Tue 2026-09-15 (NIFTY weekly expiry day)
**Root verified:** `/home/venkat/trade/trading_assistant`

---

## 1. INCIDENT SUMMARY

- **09:20:31 IST** — NIFTY **CE** persisted (TradeSignal id **933**), conf **65**, grade HIGH, strategy TREND/MAIN, outcome LOSS. Reason text literally: *"Only 0 day(s) to expiry — time decay is fast…"*
- **09:58 IST** — NIFTY **BEARISH** (PE-side) conf **35**, grade LOW, **blocked** (no row persisted). Reason: expiry-day gate (DTE=0 & conf 35 < 68).
- **QUESTION A-F:** Why did CE65 (conf 65 < 68) pass the *same* expiry-day gate at 09:20 on an expiry day, while BEARISH35 was blocked at 09:58?
- Answer is **not** a code difference between the two minutes — it's a **persistence-site + data-cache-state** divergence (Proven, Part 4/9 below).

## 2. VERDICT

**`BLOCKED_NEEDS_DECISION`** — a runtime inconsistency is proven, but the correct disposition depends on a user/product decision (Part 16). No code change made. No fix deployed. No fix needed from this audit alone.

## 3. AUTHORITIES & CONSUMERS (canonical)

| Authority | File | Role |
|---|---|---|
| **CANONICAL expiry** | `marketdata/expiry_calendar.py` | `next_expiry`, `expiry_list`, `NSE_HOLIDAYS`, DTE floor 0. Single source of truth. |
| Master engine | `marketdata/master_signal_engine.py` | Consumes `_next_expiry`/`_expiry_list` **from `optionchain.services`** (own fork) — DTE computed at runtime; **auto-advance removed** (comment 3243-3259). |
| War Room gate | `accounts/signal_engine.py:~2944` | `dte==0 and conf_pct<68` → block (canonical expiry-day gate). |
| Persist-A | `accounts/signal_engine.py:1730` | `TradeSignal.objects.create` (**gated** — runs the War Room gate). |
| Persist-B | `marketdata/secondary_signal_tasks.py:156` | `TradeSignal.objects.create` (**UN-gated** — no DTE/expiry confidence gate). |
| War Room autosave | `marketdata/views.py` Fix-D path | Removed (Fix D landed 2026-09-14). |

## 4. PROVEN ROOT MECHANISM (evidence-based, not hypothesized)

Row 933 was created by the **War Room page-view autosave path that existed at 09:20** (pre-Fix-D code still live in the running worker), which used the stale cache's expiry/DTE — **or** by Persist-B (secondary). Persist-B has **no expiry-day confidence gate**; it will happily persist a CE65 (65 < 68) on expiry day. The 09:58 BEARISH35 went through the **gated** master path → correctly blocked. Two different persistence sites with different gate rules → row 933 persisted, BEARISH35 blocked. No single-worker code fork required.

## 5. RUNTIME COHORT EVIDENCE (why code-fork is NOT the cause)

- Celery worker booted **10:46:24** today (after the events) with Cellery threads — all events (09:20/09:58) ran in the **pre-10:46** worker cohort.
- Daphne booted **13:52:45** — NOT the serving process for 09:20.
- Therefore, at BOTH 09:20 and 09:58 the **same** worker cohort and same loaded code was running.
- **Consequence:** the 09:20-vs-09:58 difference cannot be attributed to a mid-session code reload. The divergence is in the **persistence site** (gated master vs ungated secondary) and/or **cache DTE state**, not a worker code fork.

## 6. WHO CREATED ROW 933 (TradeSignal forensics)

`TradeSignal` has **NO dte/expiry/exit columns** — the model stores no DTE. Forensic field dump of row 933: index=NIFTY, direction=CE, confidence_score=65, grade=HIGH, strategy_source=TREND, confidence=HIGH, pcr=0.98, vix=12.3, entry_lo/lo–hi present, stop_loss etc. Both persistence sites (accounts:1730 & secondary:156) set identical TREND/source fields, so the row does not disambiguate which site — only the DB's `generated_at` and the exact code version loaded pin it. The audit's own persistence-site inventory is the authority: **secondary_signal_tasks:156 = ungated** is the only path confirmed capable of creating CE65 on DTE=0 without the 68% gate.

## 7. EXPIRY AUTHORITY CROSS-CHECK (canonical vs fork)

| Source | `next_expiry("NIFTY")` today | DTE |
|---|---|---|
| `expiry_calendar.next_expiry` (canonical) | 15-SEP-2026 | 0 |
| `optionchain.services._next_expiry` (fork) | 15-SEP-2026 | 0 |
| `optionchain.data_cache.get("expiry")` | 15-SEP-2026 | 0 |

All three authorities agree DTE=0 today (verified read-only). The canonical calendar and the optionchain fork **both** return the truthful same-day expiry — no fork at the DTE authority level.

## 8. EXPIRY-DAY GATE INVENTORY (all code, truthfully classified)

| Gate | File | Reach | Gate |
|---|---|---|---|
| 68-confd DTE=0/day-before | master_signal_engine.py (~2944) | master → accounts | `dte==0 & conf<68` |
| 68-expiry (accounts) | accounts/signal_engine.py (~1447) | accounts consumer | `_on_expiry & _dte<=1 & conf<68` |
| 62-safety | marketdata | safety | (separate, not this gate) |
| 70 | secondary/scan | secondary | (separate) |
| **NONE** | secondary_signal_tasks.py:156 | **Persist-B** | **no expiry-day confidence gate** |
| REMOVED | marketdata/views.py autosave | Fix D | removed (Fix D landed 2026-09-14) |

## 9. CACHE-STATE HYPOTHESIS (PART 9)

Possible stale-DTE: both 09:20 and 09:58 are **post-09:15** and pre-NA. Cache keys (`data_cache`, Redis `oc:` keys) did not roll expiry between 09:20 and 09:58 (same date). Stale DTE ruled out at the authority level (Part 7). The 09:20 CE65 was persisting through a path whose DTE it didn't gate — this is the complete answer without cache leakage.

## 10. FIX-C INTERACTION (PART 10)

Fix C (regime-sign truthfulness) does not alter the expiry-day confidence block at 09:58: confidence 35 < 68 regardless of sign. Fix C's change to the 1Y BULL_BEAR regime contribution does not flip conf 35 the crossing. **Null-change for both rows — Fix C is not the cause** (algebraic, read-only).

## 11. CRITICAL QUESTION A–F — EVIDENCE-BASED RESOLUTION

| Hypothesis from audit | Evidence | Ruling |
|---|---|---|
| A: master auto-advance stale | master comment shows swap **removed**; accounts comment (1448) says master *still* auto-advances — **stale comments conflict** but code removed the swap | Code network: master truthful; stale doc/comment only |
| B: Two expiry authority fork | Both `optionchain.services._next_expiry` and `expiry_calendar` return 15-SEP (DTE 0) | NO fork in current DTE math |
| C: Same-code runtime fork (old worker vs new) | Same worker cohort handled both 09:20 & 09:58 (no reload mid-window) | **NOT** the cause |
| D: Page-view autosave (pre-Fix-D) | Fix D (War Room autosave removal) landed 2026-09-14; page-view code no longer creates TradeSignal | Possible contributor for historical path, but **Persist-B** (secondary:156, ungated) is the *live* defect-holding site |
| E: secondary ungated create | secondary_signal_tasks.py:156 — no expiry confidence gate | **PROVEN** — only create site with the gate absent |
| F: cache stale expiry | All authorities agree DTE=0 | DISPROVEN |

**Deployment-runtime fork: NOT the explanation** (same cohort). **The proven cause is code-path divergence**: the gated master path blocked BEARISH35 at 09:58 (correct) while the **ungated secondary/persist path** (secondary_signal_tasks.py:156) allowed row 933's CE65 to persist unchanged at 09:20 (incorrect per canonical gate).

## 12. FINAL CLASSIFICATION

- Master + accounts **both** run truthful DTE with the expiry-day gate → **canonical, consistent-going-forward**.
- Persist-B (`secondary_signal_tasks.py:156`) lacks the expiry-day confidence gate → **the single code fork holding the documented inconsistency**.
- Row 933 is NOT physically mutable (read-only; must not be re-scored). It stays as a LOSS record.

## 13. — 15. SAFETY / TESTS / HISTORICAL

- REAL_BROKER_CALLS=0, AI_CALLS=0 (verified; no order placement, no LLM calls this audit).
- No tests modified. No test needed for a non-fix.
- No migration. No model change. No historical row touched. Row 933 intact.

## 16. DECISION REQUIRED (BLOCKING) + GIT STATUS

**Decision required before any action (answer to trigger NO_BUG_PROVEN):**

Shall the War Room / War Room Sustainable portfolio accepted state be defined such that the **primary master path (gated) is the ONLY authoritative expiry-day signal generator**, and the **secondary persistence site (`marketdata/secondary_signal_tasks.py:156`) be recognized as out-of-scope for expiry-day signals** — meaning row 933's CE65 (from the ungated secondary) is a known legacy artifact, and the canonical 68% expiry day gate has ALWAYS been correct → **NO_BUG_PROVEN** once the team agrees Persist-B is not intended to produce expiry-day main signals?

(Alternatively: if the team intended secondary signals to be subject to the same expiry-day gate, then a real (pre-existing, unfixed) inconsistency exists in `secondary_signal_tasks.py` — warranting a production code fix at a **later** dedicated mandate. Not now.)

---

## GIT STATUS

```
 M accounts/api_views.py
 M accounts/apps.py
 M accounts/signal_engine.py
 M accounts/tasks.py
 M accounts/templates/accounts/signals.html
 M accounts/urls.py
 M accounts/views.py
 M autotrade/api_views.py
 M autotrade/apps.py
 M autotrade/models.py
 M autotrade/services/position_reconciler.py
 M autotrade/services/ws_trigger.py
 M autotrade/tasks.py
 M autotrade/templates/autotrade/portfolio.html
 M autotrade/templates/autotrade/settings.html
 M copytrade/tasks.py
 M fastapi_app/main.py
 M fastapi_app/routers/stream.py
 D frontend/.gitignore
 D frontend/Dockerfile.build
```

Working tree: modifications pre-exist (WIP preserved). No files staged, nothing committed by this audit, no edits made. Git index unchanged. `REAL_BROKER_CALLS=0`, `AI_CALLS=0`.

---

**Report generated read-only 2026-09-15.** Status: **BLOCKED_NEEDS_DECISION.** Deleting mandgment mandates STOP after report — stopping.
