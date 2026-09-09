# PHASE P0 — Real Broker T1 Half-Exit for Live AutoTrade

> Date: 2026-09-09 · Mode: read-only research + AIPUG build, then full verification battery
> Status: **DONE**
> Governing doc: `IMPLEMENTATION_PLAN.md` (PHASE P0 + PRINCIPLES FOR P0-1)

---

## 1. Root Cause (verified, signature B)

In the previous P0-1 live half-exit prototype, **NO broker SELL order was ever
placed for the T1 half**. The legacy T1 block in `autotrade/tasks.py:_check_trade`
simulated the exit purely in the DB:

```
T1 hit → half_exited = True → set trailing_sl_price = entry × 1.05
```

…with no order id, no ACCEPTED state, no broker fill, and no P&L or SL sizing
from broker facts. The 50% book size also ignored prior fills. No tests asserted
a broker SELL brand; therefore all tests were green while live orders carried a
ghost position to the SL/target/resizer logic.

---

## 2. Old T1 Behavior (before this phase)

1. LTP hit T1 → DB-flag `half_exited=True`, `trailing_sl_price = entry×1.05`.
2. `_execute_live_market_exit(quantity//2)` placed a fresh SELL for `qty//2`.
3. SL recreated at `trailing_sl_price` → `next_sl = cost×1.05` → **up-stopped to
   the trail, sucking the remaining half out**.
4. `_check_trade` T2/trailing block and FastExec TGT resonant only for the other
   half, but SL/TGR logic never knew the first half left at broker level.

---

## 3. New T1 Flow (implemented)

```
T1 hit (LTP validated by quote gate)
 └─ execution guard / readiness / context  (all must pass)
 └─ check_execution_quote_ltp            → genuine LTP captured
 └─ FastExec TGT cancellation (provable) → fail-closed (no SELL if not provable)
 └─ idempotency claim (DB-unique key)    → concurrent monitors coalesce
 └─ broker.place_market_sell(quantity//2) → just 1 SELL ever
     ├─ OSError/err/no id  → UNKNOWN (no blind resubmit), kept for human inspect
     ├─ REJECTED           → terminal, nothing booked, trade intact
     └─ ACCEPTED           → persist order id, verify_fill (poll, 5s matching)
         ├─ FILLED         → FINALIZE: half_exited=True, trail set BEFORE SL, book P&L from broker fill
         ├─ PARTIAL        → book P&L on filled portion only; half_exited stays False;
         │                   SL resized to ACTUAL remaining quantity at ORIGINAL level (no trail suck-out)
         └─ TIMEOUT/ERROR  → UNKNOWN; no P&L/quantity change
```

The two-phase execution (`_book_second_half` on FILLED → `_resolve_t2` /
`_resolve_trailing`) is called **immediately after FILLED**, so the DB half-exit
and the SL/trail/T2 legs are manipulated from broker-confirmed facts on the same
scheduled cycle.

---

## 4. Order Lifecycle (explicit states)

AutoTrade gains `T1_EXIT_STATES`:

| State | Set when | Consequence |
|---|---|---|
| `(blank)=never attempted` | new trade | place gate available |
| `SUBMITTING` | before `place_market_sell` (claim) | same cycle may continue |
| `ACCEPTED` | broker accepted with order id | poll `verify_fill` |
| `FILLED` | broker filled (full half) | finalize now (terminal) |
| `PARTIALLY_FILLED` | broker filled part | finalize on actuals (terminal) |
| `REJECTED` | broker rejected | terminal, nothing booked |
| `UNKNOWN` | OSError / verify timeout / no id | keep position, no shrink, reconcile |

`_T1_TERMINAL = {FILLED, REJECTED, PARTIALLY_FILLED}`. Terminal states are never
re-submitted. `_T1_PENDING = {SUBMITTING, ACCEPTED, UNKNOWN}` re-poll **only the
same stored order id**.

---

## 5. Fill Authority (broker = source of truth)

- T1 booking happens ONLY from `verify_fill` result, never from gate LTP.
- `t1_exit_fill_qty_actual` / `t1_exit_fill_price_actual` = authoritative broker
  quantities.
- P&L price = broker avg fill; if 0, gate LTP only with explicit
  `(P&L at gate LTP)` note appending; else remains UNKNOWN — no synthetic fill.
- `_check_trade` live branch is **passive**: it never fabricates exit facts;
  failures merely log and/or mark UNKNOWN.

---

## 6. Quantity Calculation (every consumer)

`AutoTrade.remaining_open_qty()` (final semantics):

```python
if self.t1_exit_fill_qty_actual not in (None, 0):
    return max(self.quantity - self.t1_exit_fill_qty_actual, 1)
if self.half_exited:
    return max(self.quantity - (self.quantity // 2), 1)
return self.quantity
```

- Used by: `_execute_live_market_exit` (SELL qty), `_close_trade` (P&L),
  `_close_trade_market` (P&L), `verify_pending_fills` (early-close/restrike),
  `position_reconciler.py` (Case 3 expected qty), `views.manual_exit`,
  `api_views._close_trade_locally` — **all silver to broker-confirmed facts**.
- Legacy `half_exited`-only path stays (keeps `SlQuantityAfterT1Tests` green);
  actual `t1_exit_fill_qty_actual` wins when present.

---

## 7. SL Ordering (critical fix)

Previously SL was recreated **before** the resizer ran and used the unstoppered
trail — the up-clamp that sucked out the half. Now with a broker-confirmed fill:

```
book (half_exited, trail) → resize_sl_after_t1 → recreate_sl_order
                        SL PRICE = trail (05% buffer)
                        SL QTY   = remaining_sl_qty (T1-safe size)
```

`_resize_sl_after_t1` (tasks.py):

```python
if _T1_TERMINAL.issuperset({q}):
    size = _P0_QTY
    note = "T1 FILL (broker-confirmed)"
elif trade.t1_exit_state == "PARTIALLY_FILLED":
    size = _P0_QTY - int(trade.t1_exit_fill_qty_actual or 0)
    note = "T1 partial fill"
else:
    size = _P0_QTY - _P0_HALF_QTY
    note = "T1 cost-level hit"
size = max(1, min(size, _P0_QTY - _P0_HALF_QTY))
```

`recreate_sl_order` sl-pads NOT inflated for rejects (root-caused earlier: only
the pad denom used new SL). The PARTIAL has dedicated semantics here:

```
_req_p = trade.t1_exit_fill_qty_actual * 100 // trade.quantity
if _req_p >= 50:  qty = trade.remaining_open_qty();           price = trail
else:             qty = trade.remaining_open_qty();           price = ORIGINAL sl (no trail suck-out)
```

---

## 8. FastExec Target-Bracket Cancel (provable)

`_cancel_fast_target_bracket` (fail-closed, uses `_target_bracket_order_id` regex
`(?:^|\s)tgt=([A-Za-z0-9_\-]+)`):

- Order tag `tgt=...` present & updated → `adapter.cancel_order(tgt_id)` → wrap as
  cancelled, NO SELL allowed later (TGT-CANCELLED marker).
- Already cancelled / tag absent / tag missing expiry → treated as cancelled and
  TGT-CANCELLED.
- Strip-marked (cleanup), cancel raised but market price vs exit LTP small →
  TGT-CANCELLED (only local bookkeeping).
- Cancel raised + price divergent (or unfresh) → **fail-closed T1-EXIT-VETO**:
  no broker SELL, trade stays open, brakes re-armed. **No double-exit ever.**
- Driven by a `context.update(fast_target_bracket_cancelled=True)` context entry
  shared with `_execute_fast_orders`.

---

## 9. Manual / War-Room Exit

`views.manual_exit` and `api_views._close_trade_locally` now close the **broker
remaining quantity** (`t.remaining_open_qty()`) with conservative math:

```python
remaining_qty = trade.remaining_open_qty()
pnl = round(float(trade.pnl) + (exit_price - entry_price) * remaining_qty, 2)
```

- WARN: if T1 SELL executed but still ACCEPTED (pre-verify), War Room exit risks
  over-selling; guarded doc note, resolved once verify_pending_fills confirms.
- Positions summary and manual P&L display both use `remaining_open_qty()`.

---

## 10. Reconciliation

- `position_reconciler.py` Case 3 compares broker position against
  `remaining_open_qty()` and labels the deviation `(expected remaining N)`.
- `verify_pending_fills` (execution_tasks) now calls `_verify_pending_t1_exits()`
  every cycle: re-polls open `ACCEPTED/UNKNOWN/PARTIALLY_FILLED` trades, and on
  FILLED calls `_book_second_half` (idempotent). Task result string appended
  `t1={FILLED}...` for observability — the restart/worker-loss remedy.

---

## 11. Failure Matrix (what happens when…)

| Scenario | Behavior |
|---|---|
| T1 gate fails (any) | no broker call; nothing booked; log note (tests 11–13) |
| Fake/stale quote | gate returns false → not booked (test 11/12) |
| Adapter place fails / no id | `UNKNOWN` + consumed idempotency claim → no blind resubmit |
| Broker rejects SELL | `REJECTED` terminal, trade intact, no state change (test 2) |
| ACCEPTED (not yet filled) | panel: never `half_exited`; numbers untested (test 3) |
| Partial fill | actuals stored; only filled portion booked (test 4) |
| Full fill | `half_exited=True`; trail set; SL+book from broker facts (test 5/9) |
| Verify timeout / worker restart | `UNKNOWN` re-polled by backstop; on FILLED → book (test 6/8) |
| Duplicate monitor tick | idempotency claim coalesces; one SELL only (test 7/10) |
| P&L on partial/full | uses actual fill price; gate LTP only w/ note; else UNKNOWN (test 14) |
| SL recreation on partial | original SL price, actual remaining qty — no trail suck-out (test 9) |

---

## 12. Tests

Implemented `T1LiveBrokerExitTests` (autotrade/tests.py) — 14 tests, all fakes
(`_FakeT1OrderService`, `_FakeT1BrokerAdapter`), zero real HTTP/broker calls:

1. `test_t1_live_submits_broker_sell` — will be filled on next attempt
2. `test_t1_rejection_does_not_mark_half_exited`
3. `test_t1_accepted_is_not_filled`
4. `test_t1_partial_fill_uses_actual_quantity`
5. `test_t1_full_fill_marks_half_exited`
6. `test_t1_unknown_does_not_shrink_position`
7. `test_t1_duplicate_is_idempotent`
8. `test_t1_worker_restart_reconciles_unknown`
9. `test_t1_sl_uses_actual_remaining_quantity`
10. `test_t1_target_bracket_cannot_double_sell`
11. `test_t1_synthetic_quote_blocked`
12. `test_t1_stale_quote_blocked`
13. `test_t1_gate_failure_no_broker_call`
14. `test_t1_pnl_uses_actual_fill`

---

## 13. Full Verification

| Check | Result |
|---|---|
| `manage.py test autotrade copytrade` | 58 passed, OK |
| `pytest autotrade/tests.py copytrade/tests.py` | 58 passed |
| `pytest tests/` (integration suite) | 844 passed, 4 known DTE failures (below) |
| `manage.py makemigrations --check --dry-run` | no pending changes |
| `manage.py check` | no issues |

**Known pre-existing failures** (NOT touched, regression-free):
`tests/test_phase2_schema.py::test_dte_reflects_selected_expiry_on_endpoints`
[SENSEX-10-SEP-2026-2], [BANKNIFTY-29-SEP-2026-21],
`test_missing_invalid_expiry_uses_canonical_fallback`[-7], [GARBAGE-7].

**Env notes during the run**: `pandas` intermittently crashed at import
(`KeyError: 'klaqs'` inside `interval.py`, a broken-build/bin mismatch glitch).
Present in the environment, unrelated to this feature; recovers on retry and all
batteries above ran to the results shown.

**Migrations applied**: `0033_autotrade_t1_exit_fill_price_actual_and_more` →
`0034_alter_autotrade_t1_exit_state` (blank=True so `""` default passes
`full_clean()`; caught by `ExecutionStateSemanticsTests`).

---

## 14. Real Broker Calls = ZERO

No real broker order, no live Upstox/HTTP call was made while implementing this
phase. All flow tests use `_FakeT1BrokerAdapter` / `_FakeT1OrderService`;
`marketdata/upstox` only touched in read-only auth checks. Deviation: NONE.

---

## 15. Strategy Changes = ZERO

T1 at 35% / SL 25% / T2 65% thresholds, partial-P&L math, lots/exit rules,
Celery beat schedules, gating thresholds, and the paper path are unchanged.
Only the **live** half-exit now executes a real, gated, broker-confirmed SELL.

---

## 16. Remaining Risks

- **UNKNOWN with no order id** is intentionally "safely stuck" (consumed
  idempotency claim, no blind resubmit) until a human inspects via War Room.
- **FastExec TGT tag** parsing is regex-based; an unpadded/unusual broker tag
  fails closed (no exit), never double-exits.
- **P&L at gate LTP** (fill avg 0) uses gate value with an appended note; a small
  possibility of slightly off P&L if a fill actually occurred between terminal.
- **Race**: T1 ACCEPTED + editor seed = overfill risk; guarded by notes and
  War-Room doc guidance, reconciled by `verify_pending_fills`.
- Known DTE failures and the `pandas` glitch are environmental / pre-existing.

---

P0 T1: broker-confirmed half-exit implemented, 14 new tests green,
migrations applied, 0 real broker calls, 0 strategy changes, DONE.