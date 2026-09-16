# Execution Guard Test Reconciliation — 2026-09-14

## Verdict

TEST_RECONCILIATION_COMPLETE

## Scope

Read-only reconciliation was requested for:

- `tests/test_execution_guard.py`
- `tests/test_execution_guard.py.backup`
- actual production symbols imported or patched by `tests/test_execution_guard.py`

No production code was modified. No files were staged or committed. Existing WIP was preserved.

## Current Git State Before Reconciliation

`git status --short` showed a large existing working tree with many unrelated modified and untracked files.

Relevant execution-guard test files:

- `M tests/test_execution_guard.py`
- `?? tests/test_execution_guard.py.backup`

## Current Test State

`tests/test_execution_guard.py` currently does not contain mocks for:

- `autotrade.services.execution_guard.check_upstox_data_api`
- `autotrade.services.execution_guard.check_upstox_order_api`

The current `TestPreTradeGate` tests patch only current production symbols:

- `autotrade.services.execution_guard._is_enabled`
- `autotrade.services.execution_guard.any_circuit_open`
- `autotrade.services.execution_guard.check_redis_freshness`
- `autotrade.services.execution_guard.check_ws_freshness`
- `autotrade.services.execution_guard.check_option_chain_freshness`

These symbols exist in `autotrade/services/execution_guard.py`.

## Backup Test State

`tests/test_execution_guard.py.backup` matches the current `TestPreTradeGate` contract. It also does not contain Upstox health-check mocks.

## Exact Diff: Current vs Backup

The only difference between `tests/test_execution_guard.py.backup` and `tests/test_execution_guard.py` is in `TestPositionReconciler`, not `TestPreTradeGate`.

```diff
@@ -677,8 +677,9 @@
 
         rows = self._broker_rows(qty=65)
         result = _parse_broker_positions(rows)
-        assert "NSE_FO|46341" in result
-        assert result["NSE_FO|46341"].quantity == 65
+        # Keys are normalized to the bare numeric token (P1): "NSE_FO|46341" → "46341"
+        assert "46341" in result
+        assert result["46341"].quantity == 65
 
@@ -715,5 +716,6 @@
 
         rows = self._broker_rows(qty=0)
         result = _parse_broker_positions(rows)
-        assert "NSE_FO|46341" in result
-        assert result["NSE_FO|46341"].quantity == 0
+        # Keys normalized to bare numeric token (P1): "NSE_FO|46341" → "46341"
+        assert "46341" in result
+        assert result["46341"].quantity == 0
```

## Actual Production Contract: `pre_trade_gate`

`autotrade/services/execution_guard.py` currently defines `pre_trade_gate(index, paper_trade=False)` with this production sequence:

1. Return `(True, "")` if execution guard is disabled through `_is_enabled()`.
2. Block if `any_circuit_open()` returns open.
3. Check Redis freshness via `check_redis_freshness(index)`.
4. Check WebSocket heartbeat freshness via `check_ws_freshness(index)`.
5. Check option-chain row count via `check_option_chain_freshness(index)`.
6. If option chain is thin:
   - live trade: block
   - paper trade: allow with debug log
7. Any unexpected exception fails closed.

Current production `pre_trade_gate()` does not call any Upstox health-check function.

## Actual Production Symbols

`autotrade/services/execution_guard.py` currently defines:

- `_redis`
- `_is_enabled`
- `_heartbeat_tick`
- `register_heartbeat_on_ws`
- `check_ws_freshness`
- `check_redis_freshness`
- `check_option_chain_freshness`
- `trip_circuit_breaker`
- `reset_circuit_breaker`
- `is_circuit_open`
- `any_circuit_open`
- `get_circuit_breaker_status`
- `_get_trip_count`
- `pre_trade_gate`

It does not define:

- `check_upstox_data_api`
- `check_upstox_order_api`

Repository search found no occurrences of either missing Upstox health-check symbol in production code.

## Invalid Mocks

At the time of this reconciliation, there are no invalid Upstox mocks in `tests/test_execution_guard.py`.

If those mocks are reintroduced without production definitions, the tests fail with:

```text
AttributeError: autotrade.services.execution_guard does not have the attribute 'check_upstox_data_api'
```

Such mocks would be obsolete against the current production contract.

## Modified Test Contract: Position Reconciler

The current modified assertions in `TestPositionReconciler` match current production behavior.

Production function:

- `autotrade.services.position_reconciler._parse_broker_positions`

Actual behavior:

- Calls `_normalize_instrument_id()`
- Converts `"NSE_FO|46341"` to bare token `"46341"`
- Returns a dict keyed by the normalized numeric token

Therefore the current test file, not the backup, matches the current production contract for `_parse_broker_positions()`.

## Focused Test Result

Command:

```bash
pytest tests/test_execution_guard.py -v
```

Result:

```text
45 passed
```

## Files Changed During This Reconciliation

Created:

- `EXECUTION_GUARD_TEST_RECONCILIATION_2026-09-14.md`

No production files were changed.

## Production Code Untouched

Confirmed: no production code was modified during this reconciliation.

## Existing WIP Preserved

Confirmed: no reset, restore, checkout, clean, revert, add, commit, deletion, or backup overwrite was performed.

