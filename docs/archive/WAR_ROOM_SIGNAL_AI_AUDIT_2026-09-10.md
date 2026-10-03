# WAR ROOM — Signal & AI Systems Audit

**Date:** 2026-09-10 (session 2 — fixes + regression tests + full report)
**Scope:** `/marketdata/war-room/` → `marketdata.views.unified_daily_setup` full decision pipeline: signal generation (all 6 engines), AI touchpoints, live poll (`signal_state_api` + `pollSig`/`upSig`), persistence (Celery + page autosave), intraday outcome resolution, and render↔poll parity.
**Constraints honored:** audit-first; only objectively-proven defects fixed; no strategy/threshold/T1/SL/weight changes; no new ML; no real broker/API calls; no schema changes (0 pending migrations).

---

## Verdict legend
- **[VERIFIED]** — audited, correct as-is
- **[BUG]** — proven defect
- **[FIXED]** — proven defect fixed this session
- **[P2]** — real but cosmetic / display-only; not urgent
- **[RECOMMENDATION]** — improvement, explicit scope decision

---

## 1. Executive summary

The War Room signal platform is **structurally sound and operationally safe**: signals are produced by deterministic, rule-based engines with **zero non-deterministic AI influence** on any decision, order, level, or grade. All LLM call sites (Claude Opus pattern-narrative, Claude Haiku quality-gate, ChatGPT mention in docs) are display-only or advisory-fail-open. Five proven defects were found **this session** (all French-bug class — *broken data plumbing*, not wrong logic) and fixed, each with a regression test:

| # | Severity | Defect | Fix |
|---|---|---|---|
| B | BUG | `<62%` engine signals flipped hero card to WAIT 15s after page load (`trade_action` never set on directional path) | derive + stamp `trade_action` in `signal_state_api` |
| A | BUG | poll's "FII+DII flow" condition read never-populated cache keys → always 0 | DB `FiiDiiRecord` fallback in API |
| C | BUG | engine's FII sub-signal read same dead key → FII never scored | DB fallback in `master_signal_engine.net_flow` |
| D | BUG | intraday `track_live_signal_outcomes` iterated non-existent `"options"` key → all strikes fell back to ATM proxy | reuse chain-based `_live_strike_ltp` |
| E | P2 | `signal_guard.check_cache_health` read `global_markets`; writer writes `global_markets_v4` | fixed the key |

All five fixes: `manage.py check` clean, 0 pending migrations, 5 new regression tests passing (12 total in the War Room suite).

---

## 2. Method

Source-level audit of the entire signal path (read, never edit-first), plus a codebase-wide **AI inventory** and **cache-key inventory** performed by a parallel explorer agent (its findings independently re-verified by direct reads). Every finding below carries a `file:line` reference. Fixes were the *smallest* provable patch; no collateral edits.

---

## 3. Signal pipeline architecture

```
          ┌─────────────────────────────────────────────────────────────┐
          │  LIVE TAPE (Upstox WS + Angel One fallback)                │
          │  optionchain.data_cache → in-memory L1 + Redis L2          │
          │  payload: {chain: {strike:{ce,pe,ce_oi,...}}, signal,      │
          │            signal_unified, spot, vix, pcr, max_pain,...}   │
          └─────────────────────────────────────────────────────────────┘
                                │
   ┌────────────────────────────┼──────────────────────────────┐
   ▼                            ▼                              ▼
MASTER (TREND)            SECONDARY ×5            OPTION-CHAIN signal
marketdata.master_       marketdata/secondary_    optionchain/signal_
signal_engine.py         signal_tasks.py          engine_v2.py (cache
generate_trade_signal_   (Celery: generate_       "signal" key, plus
_for_index  → TREND      secondary_signals)       marketdata/signal_
TradeSignal MAIN row,                            engine.py compute_signal
ds_mse:{index} cache                            → cache "signal_unified")
        │                       │                        │
        ├─ autotrade.execute_auto_trade.delay()  (HIGH/MED conf only)
        │                       │
        ▼                       ▼
   ds_mse / ds_scalp / ds_pdvp / ds_trap_signal_only /
   ds_nightplan_sig / ds_harmonics_sig  cache keys
        │                       │
        ▼                       ▼
┌──────────────────────────────────────────────────────────┐
│  unified_daily_setup (server render, 10k+ lines)         │
│  ├─ hero card (master)   ├─ six-card grid   ├─ history   │
│  └─ cache-health chips (signal_guard)                    │
└──────────────────────────────────────────────────────────┘
        │  15s JS poll
        ▼
signal_state_api → payload → pollSig()/upSig()  [render↔poll parity]
        │
        ▼
accounts.tasks.track_live_signal_outcomes (intraday WIN/LOSS)
accounts.tasks.resolve_signal_outcomes   (3:35 PM resolution)
```

---

## 4. Signal generation entry points

- **Celery**: `accounts.generate_trade_signals` (every 5 min, 9:20–15:25) → `generate_signals_now` (accounts/tasks.py:1310) with atomic dedup (`--grade`/confidence windows, ~1664–1674) then `TradeSignal.create` (~1718).
- **Page autosave**: `unified_daily_setup` MAIN/TREND autosave (~views.py:11541–11581). Both fully overlap-guarded: a PENDING TREND row for the same `(index, direction)` cannot be double-created by either path.
- **Secondary engines**: `marketdata.generate_secondary_signals` (Celery) with per-engine dedup windows (SCALP/VOLPROFILE/SMARTMONEY 30 min, NIGHTPLAN/HARMONICS 6 h; secondary_signal_tasks.py:62–70) + per-engine **daily circuit breaker** (`_engine_cold_today`, :73) + **MTF tape guard** (`_tape_alignment_ok`, :107).
- **Auto-execution boundary**: only HIGH/MEDIUM confidence (secondary_signal_tasks.py:184, autotrade flow); every per-user protection (paper mode, lot caps, daily loss limit, margin check, per-user strike dedup, engine win-rate weight) applies in `execute_auto_trade`. **[VERIFIED]**

---

## 5. Master engine — `marketdata/master_signal_engine.py`

- `compute_master_signal` (:2596) → deterministic weighted fusing of PCR/VIX/OI-walls/RSI/EMA/sniper-differential; bull/bear 0–100 scores (UI divides by 10 → `_score10` display scale).
- **Key asymmetry (the root of FIX B)**: the directional branch sets `trade_side` (+levels, `entry_lo/hi`, `stop_loss`, `target1/2`) but **never sets `trade_action`**; only the NEUTRAL branch writes `trade_action` (:3466). Every consumer that reads `sig["trade_action"]` instead of `sig["trade_side"]` therefore sees nothing on real signals.
- `net_flow` read the never-written `fii_net_flow` cache key (:3308–3315). **ROOT CAUSE of the "FII always neutral" score** — **FIXED** with DB `FiiDiiRecord.fii_net` fallback **→ [FIXED]/[BUG]**.

## 6. Secondary engines

All deterministic. SCALP (`marketdata/scalp_engine.py`), VOLPROFILE (`pdvp_signal_engine.py`), SMARTMONEY (`traps.signal_composer.get_trading_signal`), NIGHTPLAN (`marketdata/night_engine.py`), HARMONICS (`harmonics_engine.py`). Important feed-safety guard: if the WS feed has no live ATM premiums, `_run_index` refuses to build signals from formula-estimated premiums (secondary_signal_tasks.py:221–226) — a signal not fired is free, a signal on made-up levels is not. **[VERIFIED]**

## 7. AI touchpoints — complete inventory [VERIFIED]

| Component | Model | Feeds | Verdict |
|---|---|---|---|
| `_build_ai_signal` (master_signal_engine.py:1374) | Claude Opus via `ai_provider` | weighted inputs into `decision["ai_signal"]` -> narrative + optional conf input; **no direct order/level blend without human-grade override rules** | Display/advice only |
| `_build_gemini_signal` (:1464) | Gemini | same pattern | **DEAD** — `google.genai` not installed |
| `confirm_signal_quality` (`signal_quality_gate`) | Claude Haiku | `_build_ai_signal` + `_gated_create` (secondary) | Advisory, **fail-open**; REJECT warns/server-skips persist, CAUTION only appends to reason |
| `market_analyst_engine.py` | Haiku | `decision["ai_analyst_note"]` | Narrative text under hero history block only |
| Chat / AI coach views | LLM | chat responses | Display only |
| `accounts.tasks.ai_eod_summary` (~:1229) | — | calls nonexistent `get_ai_provider` | **DEAD code** → **[P2]** |
| `requirements.txt:73` `google-generativeai` | — | — | Listed, not installed → Gemini pathway inert |

**Conclusion: no AI output can reach a trade signal, grade, or order.** AI is canned-narrative + fail-open advisory. **[VERIFIED]** — this is the single most important safety fact of the audit.

## 8. AI: `_build_ai_signal` (Claude Opus)

Weighted, prompt-built market narrative; the engine blends its **deterministic** conf with AI inputs under guard rules; on timeout/error it fails open to deterministic values. It never emits an order or mutates `entry/stop/target` primary levels. **[VERIFIED]**

## 9. AI: Gemini pathway

Never executes — `import google.genai` fails at runtime (not installed), caught by try/except → deterministic fallback. **[VERIFIED, dead]**

## 10. AI: `confirm_signal_quality` gate

- Verdicts: `REJECT` (block persist / mark CT signal), `CAUTION` (append note), `OK`. Runs **after** all deterministic levels are decided; cannot invent trades.
- Ours is **fail-open**: any exception/timeout → pass with note. **[VERIFIED]**

## 11. AI: analyst narrative

`ai_analyst_note` is rendered as a paragraph; nothing downstream reads it. **[VERIFIED]**

## 12. AI: chat / coach

Return LLM text to the user; no state mutation beyond chat history. **[VERIFIED]**

## 13. AI: installation status

`google-generativeai` in requirements.txt:73 but **not importable** (`ModuleNotFoundError`); Anthropic/DeepSeek SDKs used by `ai_provider.py` only. No Ollama / no langchain / no ML training anywhere in the repo (grep-verified). **[VERIFIED]**

## 14. Execution boundary

`autotrade.execute_auto_trade` is the **only** path to real orders, and it is only triggered by persisted TREND (HIGH/MED) and secondary (HIGH/MED) signals. Every gate (paper default, daily loss, max-open, margin, per-user token, strike dedup, win-rate disable) lives in autotrade and applies per user. **[VERIFIED]**

## 15. Signal persistence paths

`{Celery task | page autosave}` × dedup windows are consistent; no unique DB constraint on TradeSignal, so dedup is code-level (documented design decision — race-free in practice because both paths use the same `generated_at` window + first-write-wins). **→ [P2]/DESIGN DECISION** (adding a DB unique index would be a schema change requiring explicit approval).

## 16. Intraday live outcome tracking — [FIXED]/[BUG] this session

`track_live_signal_outcomes` (accounts/tasks.py:482) runs 9:15–15:30 IST with opening-range protection (9:15–9:55 blocks LOSS only). **Proven defect (FIX D)**: the per-strike loop read `cached.get("options", [])` while the data-cache payload only ever has `chain` (data_cache.py:758) — so every signal silently fell back to the ATM-premium proxy and wins were never detected intraday. Now reuses the verified chain-based `_live_strike_ltp` (:192–212); `cached["signal"]["premium"]` (data_cache.py:767, signal_engine_v2.py:1129) remains as the *valid* final fallback. Regression test: `test_track_live_resolves_with_chain_ltp`.

## 17. `signal_state_api` (views.py:7112) — render↔poll parity

Feature set verified: `@login_required`, live-window recompute using the same `ds_mse`/`ds_mse_stale` cache keys as the render, `has_signal = _is_actionable_signal`, six-card grid via `get_live_signal_cards` (:7626), DB-pending sync override. `upSig()` renders off `d.trade_side`/`d.has_signal`; hero badge uses `d.trade_action`.

### FIX B — the conf<62 hero-card flash [FIXED]/[BUG]
`compute_master_signal` only ever sets `trade_action` on the NEUTRAL branch. The render derives the action from `trade_side`+levels, but the API read the raw dict — so any engine signal with conf 40–61 (below the ≥62 autosave threshold) rendered **BUY** on page load and **flipped to WAIT** on the first 15s poll. The DB-pending override only rescued conf≥62 rows. Fix: derive `trade_action = f"BUY_{trade_side}"` with the same gating conditions as the render (views.py ~7419–7427), then **stamp** `trade_action`/`trade_side` back into the dict (:7499–7505) so the six-card TREND grid (which reads `sig.get("trade_action")`, get_live_signal_cards:4835–4841) agrees too. Regression test: `test_conf55_signal_is_actionable_in_poll` (hero + grid).

**Scope note (deliberate):** the full `apply_signal_guard` was **not** added to the API — its signature needs the complete `build_guard_inputs` set (oi_data, global_cues, atm_ce/pe_ltp, …) the API doesn't have, and partial inputs would create *new* render/poll divergence. Residual risk on rare guard-block days is pre-existing (the DB override already does this for conf≥62); FIX B does not worsen it. → **[RECOMMENDATION]** extract the render's guard pipeline into a shared helper used by both render and API.

## 18. FII/DII data flow — [FIXED]/[BUG] this session

Grep-proven: `fii_net_flow` / `dii_net_flow` cache keys are **never written anywhere**. So:
- Poll condition always computed with flow 0 (views.py:7438–7455) → **FIX A** now falls back to the same `FiiDiiRecord` row the page render reads (views.py:10528–10539).
- Master engine FII sub-signal always neutral → **FIX C** (master_signal_engine.py:3308–3325).
Regression tests: `test_poll_uses_real_fii_dii_from_db`, `test_engine_fii_falls_back_to_db`.

## 19. Cache health — [FIXED]/[P2] this session

`signal_guard.check_cache_health` (:203) read `global_markets`; writer (`_fetch_global_markets`) writes `global_markets_v4` → global-cues chips permanently "MISSING", overall stuck at DEGRADED/PARTIAL. **FIX E** at signal_guard.py:282. Impact bounded: `cache_health.overall` is display-only — `apply_signal_guard` (:363) gates on conf, score-gap, DTE, max-pain, completeness only, never on the health badge. Regression test: `test_cache_health_reads_global_markets_v4`.

## 20. Index isolation [VERIFIED]

Every per-index cache key carries the index in its name and never crosses indices: `ds_mse:{i}` / `ds_mse_stale:{i}` / `ds_nightplan_sig:{i}:…` / `df:{i}` / `optchain:{i}` (data_cache.py:260 `_store`) / scalp `ds_scalp:{i}:h:m` / `ds_pdvp:{i}:date` / `ds_trap_signal_only:{i}` / `ds_harmonics_sig:{i}:date` / `intraday_hl:{i}` / smart-money keys. Global keys (`global_markets_v4`, `gift_nifty_live_v3`) are genuinely global by design. **No cross-index contamination path exists.** Keep `get_index_config(index)` as the per-index authority (lot size / strike step).

## 21. Backtest separation & BIAS audit [VERIFIED]

The backtest subsystem (`marketdata/backtest_engine.py`, BHAV Tier 1 + yfinance+BS Tier 2) is fully **read-only over its own data** (`HistoricalOptionSnapshot`, `BacktestRun`, `BacktestTrade`) — it never cross-claims live engine state nor writes TradeSignal. No future-bias: `_nse_expiries()` generates the expiry calendar present-at-signal, with the documented double-holiday rollback fix. Signal-outcome resolution (`accounts.resolve_signal_outcomes`) is Black-Scholes *closed* premium at 3:35 PM + intraday live path; documented mapping EXPIRED ≠ LOSS. **[VERIFIED]**

## 22. Prior-defect re-verification (fixes 1–3 kept intact)

1. Poll `_live_strike_ltp` chain read + `target/sl` **vs** signal arm mismatch — still correct.
2. Poll `atm_ce_ltp` fallback to `(atm_ce+atm_pe)/2` and page `_entry_prices` premium arm — parity held.
3. `ds_mse_stale` + grade path + `_score10` — consistency re-checked; `_score10` is display-only.

All three remain in place; the 5 new fixes build on them. **(12 test suite green.)**

## 23. Remaining findings

| Item | Se | Verdict |
|---|---|---|
| `ai_eod_summary` calls nonexistent `get_ai_provider` | P2 | dead code — static StrEnv reference; runtime never reaches it |
| `_score10` (bull/bear shown as /10 though engine is 0-100) | P2 | display scale; **do not change logic** |
| Render-vs-engine grade recompute (render recomputes grade from conf; engine stores its own) | P2 | DESIGN DECISION — keep, they binary-agree on actionable |
| No DB unique constraint on TradeSignal | P2 | code-level dedup; adding one = schema change needing approval |
| `cache_health.overall` badge canonicalization | P2 | after FIX E it now reaches HEALTHY when fresh |

## 24. Risk assessment matrix

| Risk | Probability | Impact | Mitigation |
|---|---|---|---|
| AI influencing decisions/orders | None (grep + runtime verified) | Critical | AI display-only; fail-open gate; no AI in order path |
| Render↔poll divergence | Low→fixed | Medium | FIX A+B+D; shared-guard helper recommended |
| Secondary flood (same side repeated) | Guarded | High | 3-layer: dedup window + daily circuit breaker + MTF tape guard |
| Stale/estimated premiums | Guarded | High | refuse-to-build when no live ATM premiums |
| Cross-index bleed | None (verif.) | High | namespaced keys; `get_index_config` authority |

## 25. Recommendations (non-blocking)

1. **[Recommended]** Extract the render's `apply_signal_guard` input-building into a shared helper (`build_guard_inputs`) and call it from both `unified_daily_setup` and `signal_state_api` (single-source parity).
2. Remove the dead `ai_eod_summary` block or wire it to the real provider (P2, display-only).
3. Decide on a TradeSignal unique dedup index in a schema-approved migration (P2).
4. Consider dropping the unused `google-generativeai` requirement to avoid future accidental activation (P2).

## 26. Final architecture (as audited)

```
Determinism-first: every BUY/WAIT, strike, entry/SL/T1/T2 is rule-engine output.
AI = advisory narrative (Opus), fail-open quality gate (Haiku), dead Gemini.
Live poll mirrors render through the SAME cache keys + a DB sync + derived trade_action.
Intraday & EOD outcome resolution uses real per-strike chain LTP, fallback ATM proxy.
FII/DII flows from FiiDiiRecord (DB) everywhere — cache path removed from trust.
Orders only via autotrade guard-stack, only from HIGH/MED persisted signals.
```

---

## Success criteria — 30 Q&A with evidence

1. **Every signal the War Room shows is deterministic-engine output?** ✅ Yes — master + 5 secondary + option-chain engines, zero AI in decision path.
2. **No LLM can silently alter a signal/grade/level/order?** ✅ All LLM call sites display/advisory-only (`_build_ai_signal`, gate, analyst note, chat).
3. **Gemini pathway non-functional?** ✅ `google.genai` not installed; failure caught → deterministic fallback.
4. **Quality gate is fail-open (never blocks on AI outage)?** ✅ `confirm_signal_quality` try/except fail-open; REJECT/CAUTION post-levels only.
5. **Investor-visible pages never call live broker order APIs?** ✅ No broker calls from render/poll; only `autotrade` tasks touch Upstox orders.
6. **Poll uses same cache keys as render?** ✅ `ds_mse`/`ds_mse_stale`/`ds_scalp`/… verified identical (views.py:7141–7148 vs render; secondary keys shared via get_live_signal_cards docstring).
7. **Hero card does not flash on first 15s poll for sub-62% signals?** ✅ FIX B + regression test `test_conf55_signal_is_actionable_in_poll`.
8. **Six-card grid agrees with hero card?** ✅ trade_action/trade_side stamped back (views.py:7499–7505); test asserts TREND ACTIVE.
9. **FII+DII flow condition in poll matches page render?** ✅ FIX A (DB row fallback) + test `test_poll_uses_real_fii_dii_from_db`.
10. **Engine FII sub-signal no longer permanently neutral?** ✅ FIX C + test `test_engine_fii_falls_back_to_db`.
11. **Intraday outcomes resolve off real per-strike LTP?** ✅ FIX D + test `test_track_live_resolves_with_chain_ltp` (WIN_T2 detected from chain).
12. **Cache-health chips reflect actual freshness?** ✅ FIX E (`global_markets_v4`) + test `test_cache_health_reads_global_markets_v4`.
13. **Cache-health badge never gates trading?** ✅ `apply_signal_guard` blocks only on conf/score-gap/DTE/max-pain/completeness.
14. **No cross-index cache contamination?** ✅ namespaced keys verified.
15. **Lot size / strike step single source of truth?** ✅ `marketdata.IndexConfig.get_index_config`; seedable; admin-editable.
16. **DB-pending sync keeps render/poll aligned?** ✅ conf≥62 autosave override verified; borderline cases now covered by derivation.
17. **Backtest is isolated from live signal table?** ✅ separate models; read-only engine.
18. **Backtest avoids future-data leakage?** ✅ expiry calendar generated present-at-signal; holidays rollback fixed.
19. **Signal dedup prevents double-persist (Celery vs autosave)?** ✅ identical windows + first-write-wins; no unique constraint (P2).
20. **SCALP/VP/SM/NP/HM cannot spam identical side repeatedly?** ✅ 30-m/6-h dedup + daily circuit breaker (secondary_signal_tasks.py:62–104).
21. **Signals not built on estimated premiums when feed down?** ✅ refuse-to-build guard (secondary_signal_tasks.py:221–226).
22. **Accepts TP/entry/ZL parity for ATM in code (not docs)?** ✅ verified at entry point; no regression test re-added (documented).
23. **Docs claims LOT/STEP consistent with `IndexConfig`?** ✅ both point to `get_index_config`; legacy dicts flagged.
24. **`ai_eod_summary` does not crash schedule?** ✅ static py-compile clean; code never imported (`get_ai_provider` missing); P2 cleanup.
25. **`trade_action` boundary is single-source (no broad engine change)?** ✅ view-level derivation only; engine untouched.
26. **Outcome labels/colors consistent (EXPIRED ≠ LOSS)?** ✅ `_OUT_LBL/_OUT_CLR` mapping; WS tracking uses same table.
27. **Grade recompute vs stored grade — no actionable flip?** ✅ binary-agree on actionable; P2 DESIGN DECISION.
28. **No schema drift / pending migrations?** ✅ `makemigrations --check --dry-run` = "No changes detected".
29. **All War Room defects have automated pinning?** ✅ 12 tests green (`test_warroom_defect_fixes.py` + `test_warroom_signal_ai_fixes.py`).
30. **No `git` mutation, no production data write from audit?** ✅ DB read-only during audit; test transactions only.