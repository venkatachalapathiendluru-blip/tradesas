# P0-2 — Final Report: Broker BUY → DB Atomicity / Idempotency

**Date:** 2026-09-08
**Scope:** Master-audit finding **P0-2** — "Broker BUY placed before `AutoTrade` DB row; no transaction/compensation; `@autoretry_for((ConnectionError, TimeoutError))` can duplicate broker order."
**Outcome:** Both execution paths (legacy Celery and fast `FastExecEngine`) now record the **durable intent row before any broker call** and dedup on a globally-unique `AutoTrade.idempotency_key`; every failure mode is reconcileable and **no retry / concurrent worker / DB failure can orphan a live broker BUY or double-submit it**. The WIP already implemented the fix in the working tree; this phase added 5 explicit atomicity proofs and verified the full suite.

---

## A. Execution path before (HEAD)

`git show HEAD:autotrade/services/fast_orders.py` — the shipped (committed) fast path placed the broker order **before** the DB row:

- Sync (non-Upstox) branch: `place_market_buy` (HEAD:427) → `place_sl_sell` → `AutoTrade.objects.create` (HEAD:434). DB failure after the buy ⇒ live position with **no row**: no SL association, no `monitor_positions` coverage, no EOD close, no reconciliation.
- Async Upstox branch: `place_limit_buy` (HEAD:489) → SL+target legs → `AutoTrade.objects.create` only for the **accepted** case (HEAD:~518), and the ambiguous-BUY-failure branch created a *fresh* row instead of reconciling (HEAD:491).
- `execute_auto_trade` (tasks.py:73-77) retries `(ConnectionError, TimeoutError)`: a retry after a timeout that actually reached the broker would place a **second** BUY. No idempotency key dedup existed.

## B. Execution path after (working tree WIP)

**Legacy path** — `autotrade/tasks.py` `_execute_for_user` (600-669+):
1. `request_key = _execution_request_key(user.id, index, strike, option_type, signal_ref)` (606).
2. Existing intent with this key → **NEVER re-submit**; a stale `PENDING/SUBMITTING/VALIDATING` row *without* `buy_order_id` is **promoted to UNKNOWN** for reconciliation (611-631).
3. Atomic Redis claim (`claim_idempotency`, user-scoped) → concurrent batch: only the first caller proceeds (635-642).
4. **Durable intent created BEFORE the broker call** — `status="PENDING"`, `execution_state="SUBMITTING"`, `idempotency_key=request_key` (648-667); IntegrityError (unique key won by a concurrent worker) or any DB failure here ⇒ **broker NOT called** (668+).

**Fast path** — `autotrade/services/fast_orders.py` `execute_for_user` (488-726):
1. `request_key = _user_scoped_request_key(...)` — caller key is namespaced `{user.id}:{key}`; otherwise derives the **same** key function as legacy so fast/legacy retries of one logical signal share one identity (489-491, 23-42).
2. Existing-intent check with UNKNOWN promotion (494-520).
3. Redis claim (522) → durable intent create `PENDING/SUBMITTING` before any broker call; create failure ⇒ broker NOT called (533-556).
4. Sync branch: empty BUY id → `REJECTED/FAILED` on the **same row**; post-accept DB-write failure → `UNKNOWN/BROKER_FAILED` "reconciliation required"; success → `ACCEPTED/OPEN` with buy+sl ids (559-622).
5. Async branch: no token → `FAILED`; margin short → `FAILED`; ambiguous BUY (timeout/EOF) → `UNKNOWN/BROKER_FAILED`, definite rejection → `REJECTED/FAILED` (624-669); post-accept DB-write failure → `UNKNOWN` "reconciliation required", never re-submit (684-710).

**Compensation/reconciliation**: `autotrade/execution_tasks.py` `reconcile_unknown_submissions()` (→ `order_reconciliation.reconcile_unknown_submissions`, searches broker order history and promotes found orders to `ACCEPTED/OPEN`) plus the `reconcile_positions` task every 2 min.

## C. Invariants proven

1. **No broker order without a DB row** — intent create precedes every BUY; intent-create failure reaches the broker 0 times.
2. **No double-submit** — unique `idempotency_key` (DB) + user-scoped Redis claim (TTL-limited) together block retries and concurrent workers even when Redis TTL has expired.
3. **No orphan** — a DB write failure *after* the broker ACK keeps the row as `UNKNOWN/BROKER_FAILED` so reconciliation can find the live order.
4. **Same delete-update discipline** — broker order ids are persisted on the original intent row, never on a new row.

## D. Order-state lifecycle (fast path)

- `SUBMITTING (status=PENDING)` durable intent created pre-broker.
- Broker ACK + DB persist → `ACCEPTED (status=OPEN)`; ACCEPTED ≠ FILLED (fill verified separately by `portfolio_feed` / order-event authority).
- Ambiguous submission (timeout/EOF) → `UNKNOWN (BROKER_FAILED)` → reconciliation loop.
- Definite rejection / empty order id / gate fail / token/margin fail → `REJECTED` or `FAILED`.
- Post-accept DB-write failure → `UNKNOWN (BROKER_FAILED)` + "reconciliation required".

## E. Provenance guarantee

- P&L/state is only ever booked on the row that owns the broker order id; `execution_state` is the sole authority for what happened at the broker, defaulting to `FILLED` (legacy) and driven to `ACCEPTED` on the fast path until verified.

## F. Files modified (this phase)

| File | Change |
|---|---|
| `tests/test_p0_phase2_safety.py` | **+5 tests** (P0-2 atomicity section) and a backwards-compatible extension of the `CapturedDB`/`_CapturedTrade` fakes with fault-injection knobs `fail_create`, `fail_accept_save`, `first_obj` (off by default — all 29 pre-existing tests unchanged and passing). |

No production code was changed this phase — the durable-intent fix was already present as WIP in the working tree.

## G. Tests added

| Requirement | Test |
|---|---|
| DB intent-create failure ⇒ broker **never** called (atomicity) | `test_intent_create_db_failure_blocks_broker_fully` |
| Broker ACK then DB-write failure ⇒ `UNKNOWN` "reconciliation required"; same-key retry adds **0** calls | `test_post_accept_db_write_failure_marks_unknown_no_resubmit` |
| Redis claim TTL expired + stale `PENDING/SUBMITTING` intent remains ⇒ promoted `UNKNOWN`, broker 0 (durable DB dedup) | `test_redis_claim_expired_existing_intent_blocks_resubmit` |
| Sync non-Upstox branch: intent exists before broker; empty BUY → `REJECTED/FAILED` on same row | `test_sync_branch_intent_exists_before_broker_and_rejects_empty_buy` |
| Sync branch success → `ACCEPTED/OPEN` with buy+sl ids on the same intent | `test_sync_branch_accept_persists_buy_ids_on_same_intent` |

Pre-existing coverage retained (already passing): blocked→broker 0, genuine→exactly 1, duplicate→+0, timeout→UNKNOWN no blind retry, rejection→REJECTED, reconciliation found/missing, order-event authority, provenance, tick diagnostics.

## H. Full test / validation result

```
.venv/bin/python -m pytest tests/test_p0_phase2_safety.py -q
  → 34 passed, 2 warnings (0.73s)      [29 pre-existing + 5 new]
.venv/bin/python -m pytest tests/
  → 840 passed, 10 warnings (60.99s)   [no failures]
.venv/bin/python manage.py check
  → System check identified no issues (0 silenced).
.venv/bin/python manage.py makemigrations --check --dry-run
  → No changes detected
```

Frontend: **not affected** — no `frontend/src/` changes; `npm run build` not required.

## I. Remaining issues discovered (NOT fixed — out of scope)

- **P0-4 (unchanged, deferred):** FastAPI route `fastapi_app/routers/autotrade_fast.py:112` passes `idempotency_key=` to `execute_all_users`. The WIP added the parameter to `execute_all_users` and threads it through user-scoped, so the TypeError is resolved in the tree — but the route itself needs a dedicated test before this is called closed. Do not start without separate approval.
- **P2:** `autotrade/services/sl_protector.py` `recreate_sl_order` (~152) and the CopiedTrade SL-recreation loop (~363) still place SL orders **without** the quote/readiness/idempotency stack. Carried forward from Phase 4A, untouched.

## J. git diff ownership

- **My changes (this phase):** `tests/test_p0_phase2_safety.py` (+5 tests + fake extensions), `PHASE_P0_2_BUY_ATOMICITY_2026-09-08.md` (this report).
- **Pre-existing WIP (untouched by this phase, shipped the fix):** the durable-intent + idempotency implementation across `autotrade/services/fast_orders.py` (+233/−55), `autotrade/tasks.py` (600-669+), `autotrade/models.py` (execution_state, unique idempotency_key, migrations 0031/0032), `autotrade/services/order_reconciliation.py` (untracked), `autotrade/execution_tasks.py`, plus the original `test_p0_phase2_safety.py` and the other untracked WIP test files (`test_security_phase0.py`, `test_live_ticks.py`, `test_p0_guard_and_latency.py`, `test_p0_phase2_futures_gate.py`, `test_phase2_schema.py`, `test_phase3_order_events.py`, `test_quote_gate.py`, `test_warroom_audit_contracts.py`).
- **CopyTrade exit code was not touched** (Phase 4A complete; no related regression).
- **Nothing staged, nothing committed, no destructive git operations used.**