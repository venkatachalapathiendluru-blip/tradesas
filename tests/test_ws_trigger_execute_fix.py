"""
P1-2 Regression Tests — WS zone-trigger execution in plain threads.

Validates that _do_execute creates its own event loop via asyncio.run()
and actually invokes the engine, instead of returning [] from
run_fast_execute() (the old sync-context no-op).
"""
import asyncio
import dataclasses
import types as _types

import pytest


# ── Helpers ──────────────────────────────────────────────────────────────────

@dataclasses.dataclass
class _FakeExecResult:
    success: bool = True
    user_id: int = 0
    order_id: str = "ORD1"


class _FakeEngine:
    """Stub for FastExecEngine.execute_all_users."""

    def __init__(self, return_results=None, raise_exc=None):
        self._return = return_results or [_FakeExecResult()]
        self._raise = raise_exc
        self.calls = []

    async def execute_all_users(
        self,
        instrument_key,
        lot_size,
        index,
        strike,
        option_type,
        entry_lo,
        sl_price,
        target_price,
        confidence="HIGH",
        signal_ref="",
        idempotency_key="",
        target1_price=None,
    ):
        self.calls.append(
            dict(
                target1_price=target1_price,
                instrument_key=instrument_key,
                lot_size=lot_size,
                index=index,
                strike=strike,
                option_type=option_type,
                entry_lo=entry_lo,
                sl_price=sl_price,
                target_price=target_price,
                confidence=confidence,
                signal_ref=signal_ref,
            )
        )
        if self._raise:
            raise self._raise
        return self._return


def _make_spec(**overrides):
    from autotrade.services.ws_trigger import TriggerSpec
    defaults = dict(
        index="NIFTY",
        strike=24500,
        option_type="PE",
        instrument_key="NSE_FO|46341",
        entry_lo=95.0,
        entry_hi=115.0,
        sl_price=80.0,
        target_price=140.0,
        confidence="HIGH",
        signal_ref="TEST:1",
    )
    defaults.update(overrides)
    return TriggerSpec(**defaults)


# ── Tests ────────────────────────────────────────────────────────────────────

class TestDoExecuteCreatesEventLoop:
    """P1-2 core: _do_execute must call asyncio.run, not run_fast_execute."""

    def test_asyncio_run_called_with_engine_coroutine(self, monkeypatch):
        """Engine.execute_all_users is awaited via asyncio.run → results processed."""
        fake_engine = _FakeEngine(return_results=[
            _FakeExecResult(success=True, user_id=1, order_id="ORD_A"),
        ])
        monkeypatch.setattr(
            "autotrade.services.ws_trigger._engine", None, raising=False,
        )
        # Patch the import inside _do_execute
        import autotrade.services.ws_trigger as ws_mod
        import autotrade.services.fast_orders as fo_mod
        monkeypatch.setattr(fo_mod, "_engine", fake_engine)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: ("NSE_FO|46341", 65),
        )

        spec = _make_spec()
        # Directly invoke _do_execute — it runs in the current thread
        # which has no event loop, matching the production thread context.
        ws_mod.WSTrigger._do_execute(None, spec, ltp=105.0)

        assert len(fake_engine.calls) == 1
        assert fake_engine.calls[0]["instrument_key"] == "NSE_FO|46341"
        assert fake_engine.calls[0]["lot_size"] == 65
        assert fake_engine.calls[0]["entry_lo"] == 105.0  # LTP used as entry

    def test_empty_results_no_crash(self, monkeypatch):
        """Engine returns [] → no crash, logged normally."""
        import autotrade.services.fast_orders as fo_mod
        monkeypatch.setattr(fo_mod, "_engine", _FakeEngine(return_results=[]))
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: ("NSE_FO|46341", 65),
        )
        spec = _make_spec()
        import autotrade.services.ws_trigger as ws_mod
        ws_mod.WSTrigger._do_execute(None, spec, ltp=105.0)


class TestInstrumentKeyLookup:
    """P1-2: instrument key lookup with refresh retry."""

    def test_refresh_on_first_failure(self, monkeypatch):
        """First get_instrument_key returns None → refresh_instruments called → retry succeeds."""
        call_count = [0]

        def _fake_lookup(idx, strike, ot):
            call_count[0] += 1
            if call_count[0] == 1:
                return None, 0
            return "NSE_FO|46341", 65

        refresh_called = [False]

        def _fake_refresh():
            refresh_called[0] = True

        import autotrade.services.fast_orders as fo_mod
        monkeypatch.setattr(fo_mod, "_engine", _FakeEngine())
        monkeypatch.setattr("autotrade.services.instrument_lookup.get_instrument_key", _fake_lookup)
        monkeypatch.setattr("autotrade.services.instrument_lookup.refresh_instruments", _fake_refresh)

        spec = _make_spec()
        import autotrade.services.ws_trigger as ws_mod
        ws_mod.WSTrigger._do_execute(None, spec, ltp=105.0)

        assert refresh_called[0] is True
        assert call_count[0] == 2

    def test_both_lookups_fail_aborts(self, monkeypatch):
        """Both lookups return None → warning logged, returns without calling engine."""
        import autotrade.services.fast_orders as fo_mod
        engine = _FakeEngine()
        monkeypatch.setattr(fo_mod, "_engine", engine)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: (None, 0),
        )

        spec = _make_spec()
        import autotrade.services.ws_trigger as ws_mod
        ws_mod.WSTrigger._do_execute(None, spec, ltp=105.0)

        assert len(engine.calls) == 0  # engine never reached


class TestEngineParams:
    """P1-2: verify exact params forwarded to engine."""

    def test_correct_params_passed(self, monkeypatch):
        import autotrade.services.fast_orders as fo_mod
        engine = _FakeEngine()
        monkeypatch.setattr(fo_mod, "_engine", engine)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: ("NSE_FO|46341", 65),
        )

        spec = _make_spec(
            index="BANKNIFTY",
            strike=51200,
            option_type="CE",
            sl_price=90.0,
            target_price=160.0,
            confidence="MEDIUM",
            signal_ref="SIG:42",
        )
        import autotrade.services.ws_trigger as ws_mod
        ws_mod.WSTrigger._do_execute(None, spec, ltp=108.0)

        c = engine.calls[0]
        assert c["index"] == "BANKNIFTY"
        assert c["strike"] == 51200
        assert c["option_type"] == "CE"
        assert c["sl_price"] == 90.0
        assert c["target_price"] == 160.0
        assert c["confidence"] == "MEDIUM"
        assert c["signal_ref"] == "SIG:42"
        assert c["entry_lo"] == 108.0  # actual LTP

    def test_ltp_used_as_entry_lo_not_spec_entry_lo(self, monkeypatch):
        """entry_lo to engine = actual LTP, NOT the spec.entry_lo."""
        import autotrade.services.fast_orders as fo_mod
        engine = _FakeEngine()
        monkeypatch.setattr(fo_mod, "_engine", engine)
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: ("NSE_FO|46341", 65),
        )

        spec = _make_spec(entry_lo=95.0, entry_hi=115.0)
        import autotrade.services.ws_trigger as ws_mod
        ws_mod.WSTrigger._do_execute(None, spec, ltp=102.3)

        assert engine.calls[0]["entry_lo"] == 102.3  # LTP, not 95.0


class TestExceptionHandling:
    """P1-2: exceptions from engine are logged, not raised."""

    def test_engine_exception_logged(self, monkeypatch):
        """RuntimeError from engine is caught, not propagated to thread."""
        import autotrade.services.fast_orders as fo_mod
        monkeypatch.setattr(
            fo_mod, "_engine",
            _FakeEngine(raise_exc=RuntimeError("broker down")),
        )
        monkeypatch.setattr(
            "autotrade.services.instrument_lookup.get_instrument_key",
            lambda idx, strike, ot: ("NSE_FO|46341", 65),
        )

        spec = _make_spec()
        import autotrade.services.ws_trigger as ws_mod
        # Should NOT raise
        ws_mod.WSTrigger._do_execute(None, spec, ltp=105.0)
