# Intraday Sniper — Implementation Report (2026-09-24)

Deterministic, signal-only intraday sniper engine built from the official strategy
workbook (`/home/venkat/Downloads/sni 8.xlsx`). Full end-to-end: Django card/API,
Celery capture, FastAPI v2 endpoint, React card, deterministic replay, and a 30-test
suite — **all green** (28 at Phase-1 close; the Phase-2 audit added 2 regression tests
for the fresh-quote `age_s=0` fix).

> **Phase-2 documentation correction note (2026-09-24):** the Phase-2 forensic audit
> (`INTRADAY_SNIPER_PHASE2_RULE_AUDIT_2026-09-24.md`) identified two inaccuracies in
> this Phase-1 report:
> 1. an incorrect description of the CE/PE base formula (shown as `premium ± intrinsic`;
>    the workbook authoritative formulas are `average + intrinsic`, cells `L18 = L15+L16`
>    and `L23 = L21+L15`);
> 2. an unsupported description of the entry rule ("first valid intraday level below the
>    CE/PE base"), which the workbook does not define.
>
> The Phase-2 audit supersedes those descriptions. Historical implementation results in
> this report are otherwise unchanged.

---

## 1. Source Rules (from `sni 8.xlsx`, sheet rows E2:T24)

| Item | Value |
|---|---|
| Report date | 2026-09-24 (Thursday), expiry 2026-10-01 (dte 7) |
| Underlying | NIFTY 50 (documented only; SENSEX/BANKNIFTY flagged `documented_underlying_only`) |
| Spot | 23130.00 |
| CE premium (ATM 23100) | 152.00 |
| PE premium (ATM 23200) | 98.00 |
| CE intrinsic | 30.00 |
| PE intrinsic | 70.00 |
| Combined intrinsic | 250.00 |
| Average premium (CE+PE)/2 | 125.00 |
| CE base | 155.00 → levels **[105, 155, 205]** |
| PE base | 195.00 → levels **[145, 195, 245]** |

### Locked formulas (from workbook cell rows)
```
intrinsic   = strike - spot                        (positive only)
average     = (CE_premium + PE_premium) / 2
CE base     = average + CE_intrinsic               → CE levels = [base-50, base, base+50]
PE base     = average + PE_intrinsic               → PE levels = [base-50, base, base+50]
IV gates    : CE requires intrinsic > 20 (passes on golden data)
             PE requires intrinsic > 100 (fails on golden data → PE IV NOT OK)
Entry/trigger timing/operator: UNRESOLVED — NO AUTHORITATIVE SOURCE
```
> **Correction (Phase-2 audit, 2026-09-24):** earlier drafts described the bases as
> `CE_premium + CE_intrinsic` / `PE_premium + PE_intrinsic`. The workbook
> authoritative formulas are `average + CE_intrinsic` (`L18 = L15+L16`) and
> `average + PE_intrinsic` (`L23 = L21+L15`), reproduced above. The workbook defines
> **no** entry/trigger/SL/target rule; the earlier "Entry: first valid intraday level
> below the CE/PE base (enter at that level)" line was unsupported and is removed.

### Focus rules
```
Focus CE : PE LTP   < average_premium (125)
Focus PE : CE LTP   < first-5m CE premium (152)
Tie-break: both true → PE wins (provisional ONLY — workbook shows a vertical
           list, a day focuses one side; PE wins is an arbitrary, OFF-by-default
           choice — trigger both/neither are UNRESOLVED — NO AUTHORITATIVE SOURCE)
```

1:1 mapping preserved — `FOCUS_CE_RULE_LABEL`, `FOCUS_PE_RULE_LABEL` mirror the workbook
rule text (the tie-break is an inline provisional string in `engine._provisional_focus`,
not a sourced label — workbook has no both-case cell).

---

## 2. Architecture

```
sniper/intraday/engine.py          → orchestrator: candle → strikes → levels → IV → state → output contract
sniper/intraday/calculator.py      → calculate_sniper_levels + iv_check (Excel formulas)
sniper/intraday/candle.py          → first_5m_candle aggregation (9:15–9:19, last-wins dedupe)
sniper/intraday/spec.py          → strategy constants, unresolved-rule registry, provisional trigger config
                                 (corrects an earlier claim of a "wheel window 23100±200": no such window exists in
                                  spec.py; the workbook's golden row merely shows a ±200 theme in its manual strikes)
sniper/intraday/state_machine.py   → WAITING → FIRST_CANDLE_READY → LEVELS_CALCULATED → WATCHING → TRIGGERED
sniper/intraday/replay.py          → deterministic replay of a full day on one shared backend

sniper/views.py                    → sniper_intraday_card (@preview_for_non_pro) + sniper_intraday_api
sniper/urls.py                     → /sniper/intraday/ and /sniper/intraday/api/
sniper/tasks.py                    → celery task sniper.intraday_refresh (09:21 & 09:22 IST, Mon–Fri)
sniper/templates/sniper/intraday_sniper_card.html → live polling card
fastapi_app/routers/sniper.py      → GET /api/v2/sniper/intraday/{index}
frontend/src/pages/SniperPage.tsx  → React Intraday Sniper card (5s polling via apiFetch)
tests/test_intraday_sniper.py      → 30 tests, all passing (28 + 2 audit regression tests)
```

**Persistence**: Redis via Django cache, no new DB models / no migrations.
Keys: `sniper:intraday:{INDEX}:{DATE}:ref` (reference snapshot) and `...:state`
(state machine). Reference capture is idempotent — the first finalised read wins
and later prices never overwrite it.

**Safety guarantees**:
- No synthetic data — the engine **refuses** non-upstox sources (`DATA_UNAVAILABLE`).
- Stale LTP (>60s) and missing LTP → `DATA_UNAVAILABLE`, not fabricated.
- With provisional trigger **off** (default) the engine **never emits a signal** — it
  honestly returns `signal=None`, `signal_status="RULE_UNRESOLVED"`.
- Signal-only: **no order placement, no broker changes**.

---

## 3. Unresolved Strategy Rules (12)

Registered in `unresolved_rules()` and shown in the card under "Unresolved strategy
rules" (registry, not invented logic). Includes `TRIGGER_OPERATOR` (exact trigger
operator — provisional config currently `<`, still UNRESOLVED), `EXIT_SL_TARGET`
(SL/T1/T2 exits), priority of focus vs intraday entry, minimum premium threshold,
expiry-day policy, spread sizing, etc.
These were **not** implemented because the workbook does not define them — flagged
explicitly rather than guessed.

---

## 4. Files Changed

**New**
- `sniper/intraday/` — engine, calculator, candle, spec, state_machine, replay, `__init__.py`
- `sniper/templates/sniper/intraday_sniper_card.html`
- `fastapi_app/routers/sniper.py`
- `tests/test_intraday_sniper.py`
- `INTRADAY_SNIPER_STRATEGY_SPEC_2026-09-24.md` (formal spec, cell map, formulas)

**Modified**
- `sniper/views.py` — `sniper_intraday_card` + `sniper_intraday_api`
- `sniper/urls.py` — `intraday/` + `intraday/api/` routes
- `sniper/tasks.py` — `intraday_refresh` Celery task
- `trading_assistant/settings.py` — beat schedule `intraday-sniper-refresh` (09:21/09:22, Mon–Fri)
- `fastapi_app/main.py` — registered sniper router
- `frontend/src/pages/SniperPage.tsx` — Intraday Sniper card

---

## 5. Verification

| Check | Result |
|---|---|
| `venv/bin/python -m pytest tests/test_intraday_sniper.py -q` | **30 passed** (28 Phase-1 + 2 Phase-2 regression) |
| `venv/bin/python manage.py check` | no issues |
| `venv/bin/python -m pytest tests/test_strike_calculator.py tests/test_expiry_calendar.py -q` | 41 passed (no regressions) |
| Django `/sniper/intraday/api/?index=NIFTY` | 200, honest `DATA_UNAVAILABLE` off-hours |
| Django `/sniper/intraday/` (authed) | 200, card renders; JS index literal fixed (quoted) |
| FastAPI `/api/v2/sniper/intraday/NIFTY` | 200, `formula_version 0.1.0`, 12 unresolved rules |
| Celery `sniper.intraday_refresh` + beat crontab 21,22 9 * * 1-5 | register correctly |
| `npx tsc --noEmit` (frontend) | exit 0 |
| Replay determinism (r1 == r2, levels reproduced, final PE_TRIGGERED) | passing test |

**Known pre-existing failure** (unrelated): `tests/test_upstox_ws_v3_tick_path.py`
fails collection with `ModuleNotFoundError: No module named 'upstox_client'` — present
before this work and untouched by it.

---

## 6. Test Coverage (30)

- `TestCalculator` — golden values; IV boundaries (20 fails / 21 passes; 100 fails / 101 passes); error paths.
- `TestCandle` — golden 5-min candle; not-finalised before 09:20; no bars; incomplete window; duplicate-minutes last-wins; weekend `is_trading_day=False`.
- `TestEngineBaseline` — reaches `LEVELS_CALCULATED` without fabricating a signal; golden numbers + dte 7; idempotent reference capture; synthetic/stale/missing-LTP/weekend/no-bars/incomplete-window all → `DATA_UNAVAILABLE` with message substrings; early poll stays WAITING; 12 unresolved rules. *(Phase 2 added `test_zero_age_is_fresh_not_stale` and `test_missing_age_treated_stale` — regression for the `age_s=0` fresh-quote defect + the missing-`_age_s` guard.)*
- `TestEngineProvisional` — PE focus → `PE_TRIGGERED`/`PE`; CE focus → `CE_TRIGGERED`/`CE`; both → tie-break PE; disabled never signals; terminal state guard.
- `TestReplay` — 4-point day walk reaches `PE_TRIGGERED`; deterministic; levels reproduced; `ValueError` on empty inputs.

---

## 7. Execution Not Connected

This system is **signal-only**. It computes, persists reference snapshots, renders cards,
provides REST/JSON — and stops there. Broker integration, order placement, and autotrade
hooks were deliberately **not** touched. Connecting it to execution is a separate,
explicitly-approved phase.

Running app: `http://127.0.0.1:8002/sniper/intraday/`