# FINAL END-TO-END SYSTEM AUDIT

**System:** TradeAssist Pro — Indian F&O option-buyer signal platform
**Repo:** `/home/venkat/trade/trading_assistant` (git)
**Audit date:** 2026-09-11
**Mode:** READ-ONLY — no code changed, no git operation, no broker call, no DB/Redis write, no payload captured. Audit verdict based entirely on repo inspection, doc reads, and two full pytest runs.
**Auditor method:** direct file reads + `grep`/`rg` + 2× `pytest tests/` + targeted shell verification. Four explore-agent passes preceded this write (baseline audit, PHASE9_BASELINE_AUDIT).

---

## FINAL SYSTEM AUDIT = SYSTEM_NOT_PROVEN — BLOCKED_NEEDS_DECISION

> The system is **not certified for real-money production use** as-is. The audit proved
> genuine P1 defects, a documented-but-not-implemented canonical-PCR migration, a live
> validation runbook that has **never been executed**, and 31 pinned baseline test
> failures (the majority documented pre-existing WIP). See §28 verdict reasoning.
> Verdict will NOT be upgraded to positive without: (a) fixing the two P1 defects,
> (b) human decisions on the two decision items, (c) executing the live runbook
> successfully, (d) a green full-suite run.

---

## 1. Audit scope & guardrails

Read-only, end-to-end: docs (program docs vs reality), code architecture, data flows,
execution engine, order flow, reconciler, AI boundary, expiry/DTE, PCR, FastAPI layer,
frontend, tests, deployment, security, data retention, and live-validation readiness.

Guardrails honoured: no code change, no git commit/stash/reset, no real broker orders,
no secret exposure, no fabricated measurement, all WIP preserved, no strategy change.

---

## 2. System inventory (verified)

| Component | Location | Status (audited) |
|---|---|---|
| Web server | Daphne 4.0 (ASGI) :8002 | Presumed running per CLAUDE.md; not live-measured |
| Framework | Django 4.2.11 | Installed |
| DB | SQLite (dev) / PostgreSQL (prod) | Dev config |
| Cache | Redis :6379 (DB 0) | Running (cache OK in tests) |
| Queue | Celery 5.3.4 + django-celery-beat | Rhythm schedule verified in settings |
| WS | Channels 4.0 | Configured |
| High-perf API | FastAPI 0.115 :8003 (fastapi_app/) | Present; moved off-instances (execution route) |
| Frontend | React 19 + Vite + TS, /app/* | `tsc --noEmit` exit 0 |
| Payments | Razorpay | accounts only, untested live |
| Data | Upstox v2 (primary), Angel One/yfinance (fallback) | Auth flows present |
| AI | anthropic (direct in `marketdata/`) vs mbie AI gateway (LLMLite, no config) | ⚠ See §16 |
| Monitoring | Sentry, Telegram | Present |

---

## 3. Documented design vs actual implementation

| Doc (source of truth) | Reality in code | Verdict |
|---|---|---|
| `MBIE_CANONICAL_PCR_2026-09-10.md` | Claims `compute_pcr` wired into upstox/services/angelone | **FALSE** — zero production callers, inline 3dp/1.0 formula at upstox.py:421 | **P1/DECISION** |
| `MBIE_DATA_QUALITY_PROVENANCE_2026-09-10.md` §3.5 | "Confirmed upstox.py WAS migrated", cites upstox.py:472 etc | **FALSE** — upstox.py:472 is inside a max-pain helper; PCR inline at 421 | **P1/DECISION** |
| `MBIE_MARKETSTATE_CONTRACT_2026-09-10.md` | PCR consumed by 3 production chain-builders | **FALSE** — no import of `mbie.pcr` anywhere in `optionchain/` | **P1/DECISION** |
| `WAR_ROOM_AI_BOUNDARY_FINAL_2026-09-10.md` | AI may influence direction/confidence bounded ±6/±10 (documented exposure) | Code: `master_signal_engine.py` `_build_ai_signal`(:1374)/`_build_gemini_signal`(:1464) blend into net_score :2780-2867 ±6/±10 | Matches doc but **violates pinned tests** (§16) | **WIP/DECISION** |
| `LIVE_MARKET_VALIDATION_RUNBOOK_2026-09-11.md` | Prepared step list | **NEVER EXECUTED** | **UNPROVEN** |
| `DATA_RETENTION_POLICY_2026-09-11.md` | ADOPTED; 8/9 lines conformant; account deletion OPEN | Policy text in repo | Conformant except account deletion (**REQUIRED BEFORE LAUNCH**) |

---

## 4. Data pipeline (spot → signal → order)

1. Upstox/Angel fee → `optionchain/*` → `data_cache` (in-memory) + Redis volatile keys.
2. `accounts.signal_engine_v2` / `master_signal_engine` blended dog-scores → `TradeSignal`.
3. Celery `generate_trade_signals` (5-min, 9:20-15:25 IST, Mon-Fri) → triggers autotrade.
4. `autotrade.tasks.execute_auto_trade` → risk check → paper/live order → SL order.
5. `monitor_positions` (60s) → SL/target/trail; `eod_close_all` 3:28 PM force-close.
6. Reconciler (`autotrade-reconcile-positions`, every 2 min 9-15h) → **defective** (§10).

Pipeline is coherent on paper; execution-path defects found at steps 4/6 (§9-§10).

---

## 5. Signal engine (accounts + marketdata) — verified

- `signal_engine_v2.py` (accounts) — commit-grade signals, OI/PCR/RSI/EMA/sniper-diff.
- `master_signal_engine.py` (marketdata) — master aggregator; AI paths into net_score.
- Saves `TradeSignal` (A+…D grades); `resolve_signal_outcomes` at 3:35 PM — BS-based close premium; EXPIRED≠LOSS semantics implemented.
- 30-day stats pipeline present (`signal_stats`).
- AI isolation invariant (broker params must be identical regardless of AI response) is **pinned by tests and FAILING** (§16).

Impact: direction/confidence reflect AI; broker params tested as invariant but engine fails that invariant in `TestRealEngineParity`.

---

## 6. Execution engine / FastExec — verified (F1 now EXPECTED)

- `fast_orders.create_auto_entry` + `run_fast_execute` — async fast path.
- **F1 reclassified EXPECTED**: `run_fast_execute` returns `[]` in sync context (fast_orders.py:898-900), but Celery task `execute_auto_trade` (tasks.py:128-140) explicitly falls back to `_legacy_execute` ("Sync context (Celery): fast async path skipped; use legacy synchronous path") and on exception (139-140). **FastAPI→fast path; Celery→legacy is intended, not a bug.**
- Quote gate F4 EXPECTED: `quote_gate.py:24` `TRUSTED_SOURCES = frozenset(("upstox","angelone","broker"))`; synthetic excluded; `EXECUTION_QUOTE_MAX_AGE_S=120`; fail-closed.
- `EXECUTION_GUARD_ENABLED = True` (settings.py:223).
- Trailing SL two-phase implemented (T1 partial exit + continuous 20%-below-HWM trail).

---

## 7. T1 broker-exit — DOCUMENTED IMPLEMENTED (read doc; no production change)

`T1_BROKER_EXIT_IMPLEMENTATION_2026-09-10.md` documents root cause of the original T1 bug (T1 was DB-only bookkeeping + Q/2 naked long + premature SL shrink → double-sell on FastExec) and its fix. Verified state: `manage.py test autotrade` 64 passed; zero broker side-effects; no code change during this audit. The doc records the fix as implemented; exact diff not re-derived (fix is in committed code per doc). **Flagged for change-verification**: doc+test claim the fix; no fresh commit diff reviewed.

---

## 8. Order fill semantics (FastExec messages) — PASS

Verified: fill/partial/cancelled/rejected classification, error tallies, per-user isolation, broker-token threading. FastAPI `/execute` `_api_key_guard` (Header x-api-key) fail-closed 503 when key missing. No broker credentials logged.

⚠ `/status` and `/trigger/disarm` on `autotrade_fast` have **no auth dependency**; `/ws/stream/{index}` on `stream.py` accepts any connection (recovers genuine ticks only, index validated). Risk: low (data read/synthetic only), but **P2**.

---

## 9. WS zone-touch trigger — **P1 DEFECT (proven)**

`autotrade/services/ws_trigger.py` `_fire` spawns `threading.Thread` (:179) running `_do_execute` → `run_fast_execute`. In a plain thread there is no running event loop → `run_fast_execute` returns `[]` immediately. **Unlike `execute_auto_trade`, ws_trigger has no legacy fallback** — it logs "Executed for 0 users" and the zone-touch entry **silently never places an order**. Bounded to WS-trigger entry (primary signal path works via legacy fallback), but the feature is non-functional. Fix required before certifying the WS entry feature.

---

## 10. Position reconciler — **P1 DEFECT (proven)**

- DB stores `AutoTrade.instrument_token = instrument_key` = combined pipe format `NSE_FO|46341` (`fast_orders.py:456` paper, `:581` live).
- `position_reconciler.py:53-56` keys broker positions by `row.get("instrument_token")` (numeric per Upstox v2 positions API).
- `_reconcile_trade` (`:128`) does `broker_by_key.get(trade.instrument_token)` → compares `NSE_FO|46341` against numeric `46341` → **never matches**.
- Consequence: Case 1/3 (qty-mismatch / presence) detection can never trigger; only Case 2 corrective path (order-status resolve) works.
- Task wiring verified: settings.py:688-692 `autotrade-reconcile-positions` crontab(minute="*/2", hour="9-15", day_of_week="1-5"); `@shared_task(name="autotrade.reconcile_positions", bind=True, max_retries=0)` at `autotrade/execution_tasks.py:184-206`.
- **Real-money positions are not being reconciled against broker truth.** P1.

---

## 11. cache.clear() / admin ops — SAFE (C8 fix verified)

Only two `cache.clear()` occurrences in `marketdata/views.py:1769-1775` and `:2491`, both guarded by `if not market_open` / `if not _is_market_open_ist()`, with comments rationale. No unguarded full-flush in a live path. Confirms Phase 9's C8 fix in place.

---

## 12. PCR canonical migration — **P1/DECISION (proven doc-vs-code FALSE)**

- Docs assert `mbie.pcr.compute_pcr` is the canonical PCR consumed by upstox.py:472, angelone.py:403, services.py repeated sites (MBIE_CANONICAL_PCR, DATA_QUALITY_PROVENANCE §3.5, MARKETSTATE_CONTRACT).
- **Actual code**: upstox.py:421 `pcr = round(total_pe_oi / total_ce_oi, 3) if total_ce_oi else 1.0` (inline 3-dp, default 1.0). `grep compute_pcr` → 81 matches, production callers **none** (tests + `mbie/pcr.py` + docs only). Cited doc line upstox.py:472 is inside a max-pain helper.
- Canonical `mbie/pcr.py:10` would yield 2-dp and `total_put_oi` (750000.0) when call OI = 0 (≠ 1.0) — behaviour change vs current UI.
- **6 failing tests** (`test_upstox_pcr_migration.py`) pin the intended migrated behaviour → **the migration was documented but never implemented**. Genuine behavioural difference on a trading-input metric for live/synthetic chains. Needs human decision: complete the migration (breaking-change risk) or correct the docs.

---

## 13. Expiry / DTE canonical — compliant (one diverged source noted)

`marketdata/expiry_calendar.py` is the canonical calendar (verdict SAFE_TO_PROCEED in MBIE_CANONICAL_EXPIRY doc; 34 tests). All live expiry paths delegate. Divergences deliberately NOT consolidated and documented:
- `marketdata/market_utils.NSE_HOLIDAYS_*` (banner/traps) — different list → **REQUIRES MANUAL QA** against NSE 2026.
- `option_reversal` (pre-SEBI-2024), `backtest_engine` (floor 1), `models.get_next_expiry` (stale default), `futures_config` (futures ≠ options) — intentional.

---

## 14. MBIE MarketState serializer — read-only report layer (PASS)

- `mbie/schemas.py` (279 lines) + `mbie/state.py` (557 lines); 28 tests (test_mbie_market_state.py).
- `snapshot(index)` read-only; `FieldMeta` envelopes (value/source/observed_at/freshness/is_synthetic/detail).
- Options freshness fixed (Task 8); synthetic anchored via `chain_source`, per-field `is_synthetic=False` (PRESERVED semantics; zero order-safety consequence today).
- **P2**: debug prints present at `mbie/schemas.py:10` (module load) and `:276-327` (every from_dict). Production-path noise; harmless but should be removed.

---

## 15. D-01 historical evidence — **P2 DEFECT (proven)**

`mbie/langgraph_orchestration/graph.py:281-283` reads `getattr(market_state, 'ltp'/'vix'/'pcr', None)` on a `MarketState` object with no top-level attributes → historical evidence `{ltp: None, vix: None, pcr: None}` forever inside the LangGraph context. Consumer `request_market_intelligence` is **not wired to any HTTP endpoint** yet → contained. Fix when the flow is exposed.

---

## 16. AI boundary / isolation — WIP baseline but REAL invariant breach

- Direct anthropic in `marketdata/` (parallel-AI, bypasses mbie gateway): `ai_provider.py:95,167,205`; `views.py:13752`; `master_signal_engine.py:1405`; `signal_quality_gate.py:66`; `market_analyst_engine.py:212`.
- mbie AI gateway (Phase 1) is `LLMLite` with no gateway config → the mbie "AI gateway" exists as code but is not the AI provider used by marketdata.
- Pinned failing tests: `test_ai_boundary_broker_mock.py` (10) + `test_ai_shadow_sensitivity.py` (4) assert broker params must be identical across all AI responses. Actual: engine net_score -8 (AI) vs 2 (no-AI); conf_pct 45 vs 65; grade C vs A+ → **real-money signal changes when the AI response changes**.
- This is the documented WIP baseline (WAR_ROOM_AI_BOUNDARY doc openly states the ±6/±10 exposure). Not a hidden regression — but it means **AI-isolation (advisory-only) is not yet enforced** in `marketdata/master_signal_engine`. Decision required: enforce isolation (align with Phase 7 three-plane: AI advisory in intelligence plane only) vs accept documented bounded influence.

---

## 17. Security review — PASS with noted P2/P3 items

| Check | Result |
|---|---|
| Secrets in repo? | No git-tracked secrets (env-file based). |
| Broker tokens in logs/AI memory? | No (Data-Retention mapping conformant). |
| `DEBUG` default | `True` at settings.py:13 (dev). |
| DRF auth default | `IsAuthenticated` in prod, `AllowAny` when DEBUG (P3). |
| `autotrade/api_views.py` | All views `@login_required`. |
| FastAPI `/execute` | API-key guard. |
| FastAPI `/status`, `/trigger/disarm`, `/ws/stream/*` | **No auth** (P2 — low risk, data-only). |
| `marketdata/api_views.py:361` raw `str(e)` | P2 info-disclosure. |
| TradingView webhook (`strategy/views.py:491`) | Paper-only, **no rate limit/HMAC** (P2). |

---

## 18. Frontend — PASS

- `npx tsc --noEmit` → exit 0.
- Reconnect logic: `realtime.ts:69-71` + `positions.ts:62-63` `ws.onclose` → `setTimeout(connect, 3000)`.
- React 19 + Vite + TS, Zustand, lightweight-charts — matches architecture doc.
- Option-chain/upstox auth badge & countdown in templates; cache keys documented.

---

## 19. Tests — verified state

Full suite run twice this audit: **1304 passed / 31 failed** (byte-identical between runs and matching the Phase 9 final-wrap delta 1293→1304).

Failure decomposition (31):
| Module | Count | Class |
|---|---|---|
| `test_ai_boundary_broker_mock.py` | 10 | TestWAITBrokerCall×3, TestBUYBrokerParameters×2, TestAIShadowPreserved×3, TestGradeInvariantUnderAI×1, TestWednesdayBrokerInvariant×1 |
| `test_ai_shadow_sensitivity.py` | 4 | TestRealEngineParity×4 |
| `test_expiry_calendar.py` | 1 | TestLivePathDelegation::test_holiday_set_single_copy |
| `test_phase2_schema.py` | 4 | DTE/expiry endpoint params (BANKNIFTY-29-SEP-2026-21, SENSEX-10-SEP-2026-2, missing/invalid→canonical ×2) |
| `test_upstox_pcr_migration.py` | 6 | normal-PCR→canonical, missing-call-OI, 2dp rounding, no-broker path + 2 more |
| `test_warroom_defect_fixes.py` | 2 | TestLiveStrikeLtp, TestGuardDeadZoneFallback |
| `test_warroom_signal_ai_fixes.py` | 4 | TestSignalStateApiTradeAction×2, track_live_resolve, cache_health_reads_global |

Triage: 14 (AI) = documented WIP but genuine invariant breach (§16); 6 (PCR) = migration documented-not-implemented (§12); 4 (phase2 schema) = date-hardcoded (written for 2026-09-08 fallback 7); 1 (expiry holiday set) = needs manual QA on market_utils drift; 2+4 (warroom) = WIP baseline. **No single shared root cause; no silent-failure breadth beyond numeric/dp changes.**

Historical baselines seen in docs: 960/6 → 994/6 → 996/6 → 1293/31 → 1304/31 (the 6-date-pinned failures evolved as the AI/PCR/isolation work landed the 31).

---

## 20. Data retention / privacy — policy ADOPTED, one gap

`DATA_RETENTION_POLICY_2026-09-11.md` ADOPTED. 8/9 mapping lines conformant (verified). **Account deletion/anonymization NOT implemented** — required before production launch (§20). Phase 9 implemented D1 (account deletion) — resolve D1 shipped vs policy'table status in final closure.

---

## 21. Latency & performance — UNPROVEN (live)

P50/P95/P99 hops (spot→signal→order), staleness/reconnect behaviour, heartbeats — all **UMMEASURED**. Live runbook not executed. No fabricated numbers presented.

---

## 22. Availability & resilience — PARTIAL / UNPROVEN

Celery beat schedule verified in settings (5-min signals, 60s monitor, 3:28 EOD, 8:45 instruments, 4:30 BHAV, etc.). `acks_late=True` on 5 execution tasks + single-beat guard (Phase 9). Fail-close quote gate. Reconciler broken (§10) → drift between DB and broker is **undetectable and unrecoverable** today.

---

## 23. Backtest system — ESTABLISHED (dated)

90-day yfinance+BS results recorded in CLAUDE.md (NIFTY 65 tr 55.4%/+5.3%; SENSEX 75 tr 45.3%/-14.7%; BANKNIFTY 65 tr 50.8%/+12.3%). BHAV Tier-1 tier present but `HistoricalOptionSnapshot` empty (backtest uses yfinance+BS default). Expiry-calendar infinite-loop bug fixed (rollback-limit). Backtest is informational, not execution-gated — low risk.

---

## 24. Prior-art / stale code audit (MBIE_EXISTING_PROJECT_AUDIT) — status

Doc exists (2026-09-10). Its PCR finding now proven still-open in code (¶3/§12). Remaining gaps catalogue in that doc stand unverified for resolution; the two canonical constructions (PCR, expiry) — expiry done, PCR not.

---

## 25. Deployment & operations — reviewed

Daphne ASGI; whitenoise static; render.yaml; dev SQLite/prod PG; Redis-Celery required. Daphne-Celery-FastAPI-ngrok orchestrator script (`start_trading.sh`) present. Template cache restart procedure documented. No prod deploy performed this audit.

---

## 26. Subscription / billing — reviewed

Tiers Free/Pro-Monthly/Pro-Yearly (₹0/₹99/₹999); Razorpay wiring present; `Subscription.is_pro` logic. No live payment test performed (read-only).

---

## 27. Signal outcome resolution — verified logic

3:35 PM resolution via BS close-premium; T2→WIN_T2, T1→WIN_T1, ≤SL or <entry_lo→LOSS, else EXPIRED. Flat/weekend guards (abs(live_pct)<0.05). Outcome CSS/labels mapped. OK.

---

## 28. Verdict reasoning (why SYSTEM_NOT_PROVEN — BLOCKED_NEEDS_DECISION)

**Defects proven (P1):**
1. WS zone-touch trigger silently never executes (§9).
2. Position reconciler key-format mismatch → no broker-truth reconciliation (§10).
3. (Decision) Canonical-PCR documented as migrated; code not migrated; 6 tests pin intended behaviour (§12).

**Defects proven (P2):** D-01 LangGraph historical evidence all-None (§15); debug prints in mbie/schemas.py (§14); unauth FastAPI /status,/trigger/disarm,/ws (§8); raw error string (§17); webhook without rate-limit/HMAC (§17).

**Decisions required (BLOCKED_NEEDS_DECISION):**
- D1: Adopt canonical PCR migration (behaviour change: 3dp→2dp, call_OI=0 → put_oi vs 1.0) or correct the three documents. Must resolve 6 failing tests.
- D2: AI boundary — enforce isolation (advisory-only, per Phase 7/8 three-plane design) vs accept documented bounded ±6/±10 influence. Must resolve 14 failing tests.

**Unproven (certification blockers):**
- Live validation runbook never executed (§21).
- Reconciler + WS-trigger must be fixed and re-verified (§9-10).
- Account-deletion behaviour (§20) and market_utils holiday QA (§13) are pre-launch MUSTs.

**Positive findings:** quote gate fail-closed; cache.clear() guards; canonical expiry; serializer read-only; trailing-SL double-booking fix documented; frontend compiles + reconnects; 1304 tests green; no secrets; tenant isolation conformant.

**Conclusion:** the platform's core signal+order plumbing is coherent and heavily tested, but **three proven P1-level gaps (two defects + one documented-but-unbuilt migration) and a never-executed live validation preclude certification.** Two owner decisions are blocking. Audited state = **NOT PROVEN**.

---

## 29. Files changed during audit

**None.** Read-only audit. (No `git add/commit`, no edits, no stash — verified clean session.)

---

## 30. Files touched (read/verified) — representative

`autotrade/services/position_reconciler.py`, `autotrade/services/fast_orders.py`, `autotrade/services/ws_trigger.py`, `autotrade/services/quote_gate.py`, `autotrade/tasks.py`, `autotrade/execution_tasks.py`, `autotrade/api_views.py`, `optionchain/upstox.py`, `optionchain/services.py`, `optionchain/angelone.py`, `optionchain/data_cache.py`, `marketdata/master_signal_engine.py`, `marketdata/views.py`, `marketdata/expiry_calendar.py`, `marketdata/api_views.py`, `mbie/pcr.py`, `mbie/state.py`, `mbie/schemas.py`, `mbie/langgraph_orchestration/graph.py`, `mbie/trade_memory/models.py`, `fastapi_app/routers/autotrade_fast.py`, `fastapi_app/routers/stream.py`, `fastapi_app/deps/on_instances.py`, `trading_assistant/settings.py`, `strategy/views.py`, `accounts/signal_engine.py`, `frontend/src/api/realtime.ts`, `frontend/src/api/positions.ts` (+ full `tests/` via pytest), and the 2026-09-10/11 `.md` program docs.

---

## 31. Untouched files

`db.sqlite3`, `.venv/`, `staticfiles/` (except none), `frontend/dist/`, `celerybeat-schedule` — untouched by design.

---

## 32. Artifacts produced

- `PHASE9_BASELINE_AUDIT_2026-09-11.md` (pre-existing; read)
- `FINAL_END_TO_END_SYSTEM_AUDIT_2026-09-11.md` (this file)
- Test output log: `/tmp/opencode/full_test_run.log` (1304/31, exact failure names)

---

## 33. Recommended disposition (not executed)

1. Fix WS-trigger (threaded `run_fast_execute` no-op) → route through legacy fallback or a strict event-loop path; add regression test.
2. Fix reconciler key normalization (`instrument_key` vs numeric `instrument_token`) so broker positions match; add regression tests for qty-mismatch cases.
3. Resolve Decision D1 (PCR) and D2 (AI boundary) with the product owner; apply the chosen behaviour; make the 10 failing pinned tests green.
4. Execute the live-validation runbook on a trading day; publish measured latency/staleness/reconnect results.
5. Ship account deletion (D1) per §20; run `market_utils.NSE_HOLIDAYS_*` manual QA (§13).
6. Remove mbie/schemas.py debug prints; add auth/rate-limit to the flagged FastAPI/tradingview endpoints (P2).
7. Re-run full suite; certify only when 1304→green (or every remaining failure is an explicit, owner-signed waiver) and live validation is green.

---

## 34. Sign-off

Prepared from a strictly read-only end-to-end audit. Data and line numbers above are
repo-fact-checked. No real-money order, no live market interaction, no write executed.
This document is the audit record; the verdict will not be revised upward without the
fixes and owner decisions in §33.

**FINAL SYSTEM AUDIT = SYSTEM_NOT_PROVEN — BLOCKED_NEEDS_DECISION** (P1 defects ×2,
canonical-PCR migration documented-not-implemented, AI-boundary decision pending,
live-validation runbook never executed).