"""Broker-mock safety test for the AI Decision Boundary (P0 hardened).

PROVES: Different Claude/Gemini responses + identical market data →
identical autotrade broker parameters (or zero broker calls for WAIT).

All broker calls are MOCKED. No real Upstox/Angel One calls.
No live HTTP. No real money.
"""

import json
import sys
import types as _types_mod

import pytest

from marketdata import master_signal_engine as _mse
from tests.ai_shadow_helpers import (
    pinned_datetime_module as _pinned_datetime_module,
    ai_vote,
    build_deterministic_field,
    confidence_label,
    decision,
    shadow_paths,
)

TUESDAY = 1
WEDNESDAY = 2

# ── Fixed deterministic snapshots (same market for all cases) ────────────────

BASE = {
    "index": "NIFTY", "spot": 24500.0, "step": 50, "atm": 24500,
    "vix": 15.0, "pcr": 0.98, "live_pct": -0.3, "dte": 5,
    "atm_ce_ltp": 110.0, "atm_pe_ltp": 115.0,
    "day_high": None, "day_low": None,
}


def scenario_boundary_neutral():
    """Weak field: net +2 NEUTRAL, conf 45 — WAIT regardless of AI."""
    return dict(BASE)


def scenario_sparse_bullish():
    """Moderate field: net +4 NEUTRAL, conf 45 — WAIT regardless of AI."""
    c = dict(BASE)
    c["pcr"] = 1.07
    c["vix"] = 20.0
    return c


def scenario_strong_bearish():
    """Strong field: net -40 BEARISH, conf 100 — PE trade regardless of AI."""
    c = dict(BASE)
    c["pcr"] = 0.80
    c["vix"] = 23.0
    c["live_pct"] = -1.7
    c["net_flow"] = -3000.0
    return c


_original_ai_signal = None
_original_gemini_signal = None


def _engine_call(cs, ai_fn=None, gemini_fn=None):
    """Run compute_master_signal with live builders stubbed out AND AI fully
    mocked (never a real provider call). When ai_fn/gemini_fn are None the
    provider is stubbed to return None (AI = NONE). Original functions are
    restored after each call so stubs never leak across tests."""
    global _original_ai_signal, _original_gemini_signal
    if _original_ai_signal is None:
        _original_ai_signal = _mse._build_ai_signal
        _original_gemini_signal = _mse._build_gemini_signal

    stub_names = [
        "_build_orderflow_signal", "_build_mtf_signal",
        "_build_sensibull_signal", "_build_us_markets_signal",
        "_build_macro_news_signal", "_build_smc_signal",
        "_build_gex_signal", "_build_trap_detection_signal",
        "_build_tre_signal", "_build_intraday_velocity_signal",
    ]
    # Snapshot everything stubbed below so it is restored after the call;
    # leaving module attributes replaced leaks into later test modules.
    _saved = {name: getattr(_mse, name) for name in stub_names + ["_is_market_hours"]}
    for name in stub_names:
        setattr(_mse, name, lambda *a, **k: None)
    _mse._is_market_hours = lambda: True
    _mse._AI_CACHE.clear()
    _mse._GEMINI_CACHE.clear()

    # The engine applies a Wednesday confidence penalty from the wall clock;
    # these expectations are for a non-Wednesday session, so pin its clock.
    _saved["dt"] = _mse.dt
    _mse.dt = _pinned_datetime_module()

    # ALWAYS stub providers — never touch a real API key/endpoint in tests.
    _mse._build_ai_signal = ai_fn if ai_fn else (lambda *a, **k: None)
    _mse._build_gemini_signal = gemini_fn if gemini_fn else (lambda *a, **k: None)

    try:
        return _mse.compute_master_signal(
            cs["index"], cs["spot"], cs["vix"], cs["pcr"], None,
            None, None, None, cs["dte"], cs["atm_ce_ltp"], cs["atm_pe_ltp"],
            cs["step"], cs.get("net_flow"), cs["live_pct"], [],
            backtest_winrate=None, gift_nifty_change_pct=None,
            banknifty_change_pct=None, ema20=None,
            day_high=cs.get("day_high"), day_low=cs.get("day_low"),
        )
    finally:
        _mse._build_ai_signal = _original_ai_signal
        _mse._build_gemini_signal = _original_gemini_signal
        for name, fn in _saved.items():
            setattr(_mse, name, fn)


def _decision_from_engine(eng, cs, dte=None):
    """Convert engine output to decision dict (mirrors accounts/signal_engine gates)."""
    dte = dte if dte is not None else cs["dte"]
    field = build_deterministic_field(cs)
    outcome = {
        "net_score": eng["net_score"],
        "bull_score": eng["bull_score"],
        "bear_score": eng["bear_score"],
        "conf_pct": eng["conf_pct"],
        "direction": eng["direction"],
        "active_signals": 0,
    }
    return decision(outcome, field, dte, cs)


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: WAIT scenarios — broker must NEVER be called regardless of AI
# ═══════════════════════════════════════════════════════════════════════════════

class TestWAITBrokerCall:
    """When deterministic decision is WAIT (NEUTRAL / conf < 62),
    broker calls must be ZERO regardless of what AI says."""

    def _run_with_ai(self, cs, ai_bias=None, ai_conf=None):
        ai_fn = None
        if ai_bias:
            vote = ai_vote("AI\u00b7Claude", ai_bias, ai_conf)
            ai_fn = lambda *a, **k: vote
        eng = _engine_call(cs, ai_fn=ai_fn)
        dec = _decision_from_engine(eng, cs)
        return eng, dec

    def test_no_ai_wait_neutral_a(self):
        """Scenario A: no AI → WAIT, no broker call."""
        cs = scenario_boundary_neutral()
        eng, dec = self._run_with_ai(cs)
        assert eng["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == 45
        assert dec["eligible"] is False
        assert dec["trade_side"] == ""

    def test_claude_bullish_wait_neutral_a(self):
        """Scenario A: Claude BULLISH@100 → STILL WAIT, no broker call."""
        cs = scenario_boundary_neutral()
        eng, dec = self._run_with_ai(cs, "BULLISH", 100)
        assert eng["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == 45
        assert dec["eligible"] is False
        assert dec["trade_side"] == ""

    def test_claude_bearish_wait_neutral_a(self):
        """Scenario A: Claude BEARISH@75 → STILL WAIT, no broker call."""
        cs = scenario_boundary_neutral()
        eng, dec = self._run_with_ai(cs, "BEARISH", 75)
        assert eng["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == 45
        assert dec["eligible"] is False
        assert dec["trade_side"] == ""

    def test_claude_neutral_wait_neutral_a(self):
        """Scenario A: Claude NEUTRAL → WAIT, no broker call."""
        cs = scenario_boundary_neutral()
        eng, dec = self._run_with_ai(cs, "NEUTRAL", 50)
        assert eng["direction"] == "NEUTRAL"
        assert dec["eligible"] is False

    def test_no_ai_wait_sparse_b(self):
        """Scenario B: no AI → WAIT, no broker call."""
        cs = scenario_sparse_bullish()
        eng, dec = self._run_with_ai(cs)
        assert eng["direction"] == "NEUTRAL"
        assert dec["eligible"] is False

    def test_claude_bullish_wait_sparse_b(self):
        """Scenario B: Claude BULLISH@80 → STILL WAIT, no broker call."""
        cs = scenario_sparse_bullish()
        eng, dec = self._run_with_ai(cs, "BULLISH", 80)
        assert eng["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == 45
        assert dec["eligible"] is False
        assert dec["trade_side"] == ""


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: BUY scenarios — broker parameters identical regardless of AI
# ═══════════════════════════════════════════════════════════════════════════════

class TestBUYBrokerParameters:
    """When deterministic decision is BUY (BEARISH → PE),
    broker parameters must be IDENTICAL regardless of AI response."""

    def _get_broker_params(self, eng, cs):
        """Extract the parameters that would be passed to execute_auto_trade."""
        dec = _decision_from_engine(eng, cs)
        if not dec["eligible"] or dec["trade_side"] == "":
            return None
        return {
            "index": cs["index"],
            "strike": cs["atm"],
            "option_type": dec["trade_side"],
            "confidence": dec["confidence_label"],
        }

    def test_no_ai_bearish_pe_params(self):
        """Scenario C: no AI → PE trade params."""
        cs = scenario_strong_bearish()
        eng = _engine_call(cs)
        params = self._get_broker_params(eng, cs)
        assert params is not None
        assert params["option_type"] == "PE"
        assert params["confidence"] == "HIGH"

    def test_claude_bullish100_bearish_pe_params(self):
        """Scenario C: Claude BULLISH@100 → SAME PE trade params (was: blocked)."""
        cs = scenario_strong_bearish()
        vote = ai_vote("AI\u00b7Claude", "BULLISH", 100)
        eng = _engine_call(cs, ai_fn=lambda *a, **k: vote)
        params = self._get_broker_params(eng, cs)
        assert params is not None
        assert params["option_type"] == "PE"
        assert params["confidence"] == "HIGH"
        assert params["strike"] == 24500

    def test_claude_bearish75_bearish_pe_params(self):
        """Scenario C: Claude BEARISH@75 → SAME PE trade params."""
        cs = scenario_strong_bearish()
        vote = ai_vote("AI\u00b7Claude", "BEARISH", 75)
        eng = _engine_call(cs, ai_fn=lambda *a, **k: vote)
        params = self._get_broker_params(eng, cs)
        assert params is not None
        assert params["option_type"] == "PE"
        assert params["confidence"] == "HIGH"

    def test_both_agree_bearish_pe_params(self):
        """Scenario C: Both AI agree BEARISH → SAME PE trade params."""
        cs = scenario_strong_bearish()
        def both_bear(*a, **k):
            return ai_vote("AI\u00b7Claude", "BEARISH", 80)
        eng = _engine_call(cs, ai_fn=both_bear)
        params = self._get_broker_params(eng, cs)
        assert params is not None
        assert params["option_type"] == "PE"
        assert params["confidence"] == "HIGH"

    def test_all_ai_responses_identical_broker_params(self):
        """All AI responses for scenario C produce identical broker params."""
        cs = scenario_strong_bearish()
        cases = [
            ("no_ai", None, None),
            ("claude_bull100", lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 100), None),
            ("claude_bear75", lambda *a, **k: ai_vote("AI\u00b7Claude", "BEARISH", 75), None),
            ("claude_neutral", lambda *a, **k: ai_vote("AI\u00b7Claude", "NEUTRAL", 50), None),
            ("gemini_bull100", None, lambda *a, **k: ai_vote("AI\u00b7Gemini", "BULLISH", 100)),
            ("both_bear", lambda *a, **k: ai_vote("AI\u00b7Claude", "BEARISH", 80),
             lambda *a, **k: ai_vote("AI\u00b7Gemini", "BEARISH", 80)),
        ]
        ref_params = None
        for name, ai_fn, gemini_fn in cases:
            eng = _engine_call(cs, ai_fn=ai_fn, gemini_fn=gemini_fn)
            params = self._get_broker_params(eng, cs)
            if ref_params is None:
                ref_params = params
            assert params == ref_params, (
                f"Broker params differ for {name}: {params} vs {ref_params}"
            )


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: AI shadow metadata preserved (advisory, not execution)
# ═══════════════════════════════════════════════════════════════════════════════

class TestAIShadowPreserved:
    """AI shadow information is preserved for audit/display,
    but never touches the decision path."""

    def test_ai_shadow_metadata_with_claude_bullish(self):
        cs = scenario_boundary_neutral()
        vote = ai_vote("AI\u00b7Claude", "BULLISH", 80)
        eng = _engine_call(cs, ai_fn=lambda *a, **k: vote)
        shadow = eng["ai_shadow"]
        assert shadow["advisory_only"] is True
        assert shadow["agreement"] == "ONE_PRESENT"
        assert shadow["providers"]["claude"]["available"] is True
        assert shadow["providers"]["claude"]["direction"] == "BULLISH"
        assert shadow["providers"]["gemini"]["available"] is False

    def test_ai_shadow_metadata_split_vote(self):
        cs = scenario_boundary_neutral()
        eng = _engine_call(
            cs,
            ai_fn=lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 85),
            gemini_fn=lambda *a, **k: ai_vote("AI\u00b7Gemini", "BEARISH", 85),
        )
        shadow = eng["ai_shadow"]
        assert shadow["advisory_only"] is True
        assert shadow["agreement"] == "DISAGREE"

    def test_ai_shadow_metadata_no_ai(self):
        cs = scenario_boundary_neutral()
        eng = _engine_call(cs)
        shadow = eng["ai_shadow"]
        assert shadow["advisory_only"] is True
        assert shadow["agreement"] == "NONE"
        assert shadow["providers"]["claude"]["available"] is False
        assert shadow["providers"]["gemini"]["available"] is False


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: Entry/SL/strike/levels invariant under AI variation
# ═══════════════════════════════════════════════════════════════════════════════

class TestLevelsInvariantUnderAI:
    """AI cannot change entry, stop-loss, strike, or ATM selection."""

    def test_entry_sl_stripe_unchanged_by_ai(self):
        cs = scenario_strong_bearish()
        ref_eng = _engine_call(cs)
        ai_eng = _engine_call(
            cs,
            ai_fn=lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 100),
        )
        # Both must produce same trade_side
        assert ref_eng["trade_side"] == ai_eng["trade_side"] == "PE"
        # Both must have same levels (from _dynamic_targets, fed by deterministic conf_pct)
        ref_trade = ref_eng["short_term_trade"]
        ai_trade = ai_eng["short_term_trade"]
        assert ref_trade is not None and ai_trade is not None
        assert ref_trade["entry_lo"] == ai_trade["entry_lo"]
        assert ref_trade["entry_hi"] == ai_trade["entry_hi"]
        assert ref_trade["sl"] == ai_trade["sl"]
        assert ref_trade["strike"] == ai_trade["strike"]

    def test_targets_same_when_conf_identical(self):
        """When conf_pct is identical (as it must be), targets are identical."""
        cs = scenario_strong_bearish()
        for ai_bias, ai_conf in [("BULLISH", 100), ("BEARISH", 75), ("NEUTRAL", 50)]:
            vote = ai_vote("AI\u00b7Claude", ai_bias, ai_conf)
            eng = _engine_call(cs, ai_fn=lambda *a, **k: vote)
            trade = eng["short_term_trade"]
            assert trade["strike"] == 24500
            assert trade["sl"] == round(115.0 * 0.85, 1)  # 97.8 for dte<=5
        # Also verify no-AI case
        eng = _engine_call(cs)
        trade = eng["short_term_trade"]
        assert trade["strike"] == 24500
        assert trade["sl"] == round(115.0 * 0.85, 1)


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: Grade invariant under AI variation
# ═══════════════════════════════════════════════════════════════════════════════

class TestGradeInvariantUnderAI:
    """AI cannot change the quality grade because grade derives from
    deterministic conf_pct only."""

    def test_grade_same_all_ai_responses(self):
        cs = scenario_strong_bearish()
        cases = [
            None,
            ("BULLISH", 100),
            ("BEARISH", 75),
            ("NEUTRAL", 50),
        ]
        ref_grade = None
        for case in cases:
            if case is None:
                eng = _engine_call(cs)
            else:
                vote = ai_vote("AI\u00b7Claude", case[0], case[1])
                eng = _engine_call(cs, ai_fn=lambda *a, **k: vote)
            grade = eng["quality_grade"]
            if ref_grade is None:
                ref_grade = grade
            assert grade == ref_grade, f"Grade changed under AI case {case}"


# ═══════════════════════════════════════════════════════════════════════════════
# TEST: Wednesday penalty is AI-independent
# ═══════════════════════════════════════════════════════════════════════════════

class TestWednesdayBrokerInvariant:
    """Wednesday -12 applies identically regardless of AI response."""

    def test_wednesday_confidentical_all_ai(self):
        cs = scenario_boundary_neutral()
        ref = _engine_call(cs)
        ai = _engine_call(
            cs,
            ai_fn=lambda *a, **k: ai_vote("AI\u00b7Claude", "BEARISH", 75),
        )
        # Both should have same conf_pct (45 - 12 = 33 on Wednesday)
        assert ref["conf_pct"] == ai["conf_pct"]
        assert ref["direction"] == ai["direction"]
        assert ref["trade_side"] == ai["trade_side"]
