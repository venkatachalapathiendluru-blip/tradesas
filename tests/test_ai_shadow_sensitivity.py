"""AI Shadow Boundary Suite — PROOF OF NON-INFLUENCE (2026-09-10, P0 hardened).

After the AI Decision Boundary Hardening, Claude + Gemini votes are ADVISORY
SHADOW ONLY: the authoritative trading decision is computed from the
deterministic market-data field alone. This suite therefore asserts INVARIANCE
— identical deterministic data + ANY Claude/Gemini response (agree, disagree,
flip, timeout, missing key) produces an IDENTICAL decision (direction, conf,
confidence label, eligibility, trade_side, quality grade, levels). All provider
calls are MOCKED. Nothing is saved, executed, or brokered.

Reference behaviour is transcribed from the REAL engine
(marketdata/master_signal_engine.py) via tests/ai_shadow_helpers.py and
validated against the real compute_master_signal in TestRealEngineParity.

Scenario inputs are chosen so the REAL pure builders yield exact, auditable
aggregates (verified by hand against master_signal_engine.py builder bands):
  A  pcr 0.98 (NEUTRAL) · vix 15.0 (NEUTRAL) · ivrank 31% (+2 BULLISH)
     -> net +2 NEUTRAL conf 45 (1 active)
  B  pcr 1.07 (+4 BULLISH) · vix 20 (NEUTRAL +3) · ivrank 58% (NEUTRAL)
     -> net +4 NEUTRAL conf 45 (1 active)
  C  pcr 0.80 (-8) · vix 23 (-6) · ivrank 74% (-2) · momentum -12 · fii -6
     -> net -40 BEARISH conf 100 (5 active)

WHAT CHANGED vs the pre-hardening suite (was "AI can flip"):
  * TestSameMarketAI     : AI NEUTRAL/BULLISH/BEARISH all -> identical decision
  * TestDirectionSensitivity : AI can NEVER change direction
  * TestConfidenceSensitivity: AI can NEVER change confidence
  * TestEligibilitySensitivity: AI can NEVER change eligibility/autotrade trigger
  * TestLevelSensitivity : AI can NEVER change strike/SL/entry/targets
  * TestResponseMatrix   : every cell reports same_as_no_ai = True
"""

import json
import sys
import time
import types as _types_mod

import pytest

from marketdata import master_signal_engine as _mse
from tests.ai_shadow_helpers import (
    LIVE_DATA_BUILDERS,
    pinned_datetime_module,
    ai_vote,
    build_deterministic_field,
    confidence_label,
    decision,
    levels_for,
    quality_grade,
    shadow_paths,
    shadow_summary,
)

WEDNESDAY = 2
TUESDAY = 1

_AI_JSON_OK = json.dumps(
    {"direction": "BEARISH", "confidence": 75, "reason": "shadow fake ok"}
)


# ── Fixed deterministic snapshots (same inputs for BOTH paths) ───────────────

BASE = {
    "index": "NIFTY", "spot": 24500.0, "step": 50, "atm": 24500,
    "vix": 15.0, "pcr": 0.98, "live_pct": -0.3, "dte": 5,
    "atm_ce_ltp": 110.0, "atm_pe_ltp": 115.0,
    "day_high": None, "day_low": None,
}


def scenario_boundary_neutral():
    """A: pcr 0.98 -> NEUTRAL 0; vix 15 -> NEUTRAL 0; ivrank(15)=31% -> +2.
    net +2 NEUTRAL, 1 active -> conf cap 45."""
    c = dict(BASE)
    return c


def scenario_sparse_bullish():
    """B: pcr 1.07 -> +4 BULLISH; vix 20 -> NEUTRAL +3; ivrank(20)=58% -> 0.
    net +4 NEUTRAL, 1 active -> conf cap 45."""
    c = dict(BASE)
    c["pcr"] = 1.07
    c["vix"] = 20.0
    return c


def scenario_strong_bearish():
    """C: pcr 0.80 -> -8; vix 23 -> -6; ivrank(23)=74% -> -2;
    momentum -1.7 -> -12; fii -3000 -> -6. net -40 BEARISH conf 100."""
    c = dict(BASE)
    c["pcr"] = 0.80
    c["vix"] = 23.0
    c["live_pct"] = -1.7
    c["net_flow"] = -3000.0
    return c


def run(base_field, weekday, ai=None, gemini=None, dte=5, cs=None):
    cs = cs or (dict(BASE))
    no_ai, with_ai = shadow_paths(base_field, weekday, ai=ai, gemini=gemini)
    dec_no = decision(no_ai, base_field, dte, cs)
    dec_ai = decision(with_ai, base_field, dte, cs)
    return no_ai, with_ai, dec_no, dec_ai


# ── Fake providers (NEVER touch a real API) ─────────────────────────────────

class _FakeMessages:
    calls = 0
    mode = "ok"

    def create(self, **kw):
        _FakeMessages.calls += 1
        if _FakeMessages.mode == "timeout":
            raise ValueError("fake timeout")
        if _FakeMessages.mode == "malformed":
            return _FakeResponse("this is not json{{")
        return _FakeResponse(_AI_JSON_OK)


class _FakeResponse:
    def __init__(self, text):
        self.text = text
        self.content = [type("C", (), {"text": text})()]


class _FakeClient:
    mode = "ok"
    last_api_key = None

    def __init__(self, api_key=None):
        _FakeClient.last_api_key = api_key

    @property
    def messages(self):
        return _FakeMessages()


def _stub_anthropic(monkeypatch, mode="ok"):
    _FakeClient.mode = mode
    _FakeMessages.mode = mode
    _FakeMessages.calls = 0
    fake = _types_mod.ModuleType("anthropic")
    fake.Anthropic = _FakeClient
    monkeypatch.setitem(sys.modules, "anthropic", fake)
    # Test-only credential in BOTH places the builder reads (settings first,
    # then env): the real .env key must never reach a test, and the test must
    # not depend on one being configured.
    from django.conf import settings as _dj_settings

    monkeypatch.setattr(_dj_settings, "ANTHROPIC_API_KEY", "test-only-anthropic-key", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-only-anthropic-key")
    _mse._AI_CACHE.clear()
    monkeypatch.setattr(_mse, "_is_market_hours", lambda: True)


def _stub_gemini(monkeypatch, mode="ok"):
    fake_types = _types_mod.ModuleType("google.genai.types")
    fake_types.GenerateContentConfig = lambda **kw: kw
    fake_types.ThinkingConfig = lambda **kw: kw

    class _GeminiResponse:
        def __init__(self, text):
            self.text = text

    class _GeminiModels:
        calls = 0
        mode = "ok"

        def generate_content(self, **kw):
            _GeminiModels.calls += 1
            if _GeminiModels.mode == "timeout":
                raise ValueError("fake gemini timeout")
            if _GeminiModels.mode == "malformed":
                return _GeminiResponse("not json{{{")
            return _GeminiResponse(_AI_JSON_OK)

    class _GeminiClient:
        def __init__(self, api_key=None):
            self.models = _GeminiModels()

    _GeminiModels.calls = 0
    _GeminiModels.mode = mode
    fake_genai = _types_mod.ModuleType("google.genai")
    fake_genai.Client = _GeminiClient
    fake_genai.types = fake_types
    fake_google = _types_mod.ModuleType("google")
    fake_google.genai = fake_genai
    monkeypatch.setitem(sys.modules, "google", fake_google)
    monkeypatch.setitem(sys.modules, "google.genai", fake_genai)
    monkeypatch.setitem(sys.modules, "google.genai.types", fake_types)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(_mse, "_is_market_hours", lambda: True)
    _mse._GEMINI_CACHE.clear()


# ── Scenario spot-checks: the deterministic base fields ─────────────────────

class TestScenarioIntegrity:
    def test_scenario_a_is_neutral_45(self):
        no_ai, _, _, _ = run(build_deterministic_field(scenario_boundary_neutral()), TUESDAY)
        assert no_ai["net_score"] == 2
        assert no_ai["direction"] == "NEUTRAL"
        assert no_ai["conf_pct"] == 45
        assert no_ai["active_signals"] == 1

    def test_scenario_b_is_neutral_45(self):
        no_ai, _, _, _ = run(build_deterministic_field(scenario_sparse_bullish()), TUESDAY)
        assert no_ai["net_score"] == 4
        assert no_ai["direction"] == "NEUTRAL"
        assert no_ai["conf_pct"] == 45

    def test_scenario_c_is_bearish_100(self):
        no_ai, _, _, _ = run(build_deterministic_field(scenario_strong_bearish()), TUESDAY)
        assert no_ai["net_score"] == -40
        assert no_ai["direction"] == "BEARISH"
        assert no_ai["conf_pct"] == 100


# ── Same deterministic market, ANY AI response → decision is IDENTICAL ──────

class TestSameMarketAI:
    def test_same_market_neutral_ai_vs_no_ai(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        _, with_ai, _, _ = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "NEUTRAL", 50))
        _, with_ai2, _, _ = run(field, TUESDAY)
        assert with_ai == with_ai2

    def test_same_market_bullish_ai_vs_no_ai(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, dec_no, dec_ai = run(field, TUESDAY,
                                             ai=ai_vote("AI\u00b7Claude", "BULLISH", 100))
        assert no_ai == with_ai
        assert no_ai["direction"] == "NEUTRAL" and with_ai["direction"] == "NEUTRAL"
        assert with_ai["conf_pct"] == 45
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_same_market_bearish_ai_vs_no_ai(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, dec_no, dec_ai = run(field, TUESDAY,
                                             ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert no_ai == with_ai
        assert with_ai["direction"] == "NEUTRAL"
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_low_confidence_directional_ai_is_advisory_invisible(self):
        """AI conf < 60 quantizes to weight 0 — and since it is shadow-only
        anyway, the decision is untouched."""
        field = build_deterministic_field(scenario_boundary_neutral())
        ai = ai_vote("AI\u00b7Claude", "BEARISH", 55)
        assert ai["bias"] == "NEUTRAL" and ai["score"] == 0
        _, with_ai, _, _ = run(field, TUESDAY, ai=ai)
        no_ai, _, _, _ = run(field, TUESDAY)
        assert with_ai == no_ai


# ── Direction is IMMUNE to AI (was: AI could flip at threshold) ─────────────

class TestDirectionSensitivity:
    def test_ai_cannot_change_direction(self):
        """A: net +2 NEUTRAL; even a BEARISH@75 vote leaves it NEUTRAL."""
        no_ai, with_ai, dec_no, dec_ai = run(
            build_deterministic_field(scenario_boundary_neutral()), TUESDAY,
            ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert no_ai == with_ai
        assert no_ai["direction"] == "NEUTRAL" and with_ai["direction"] == "NEUTRAL"
        assert dec_no == dec_ai
        assert dec_no["trade_side"] == ""
        assert dec_ai["eligible"] is False

    def test_without_ai_direction_is_unchanged_by_threshold_margin(self):
        no_ai, _, _, _ = run(build_deterministic_field(scenario_boundary_neutral()), TUESDAY)
        assert no_ai["direction"] == "NEUTRAL"

    def test_both_models_agree_cannot_cross_boundary(self):
        """Two independent BEARISH@75 votes -> STILL NEUTRAL (was a flip to -18)."""
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, dec_no, dec_ai = run(
            field, TUESDAY,
            ai=ai_vote("AI\u00b7Claude", "BEARISH", 75),
            gemini=ai_vote("AI\u00b7Gemini", "BEARISH", 75))
        assert no_ai == with_ai
        assert with_ai["direction"] == "NEUTRAL"
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_bullish_ai_in_strong_bearish_field_stays_bearish(self):
        """C + BULLISH@100: direction AND confidence stay BEARISH/100 (was 60)."""
        cs = scenario_strong_bearish()
        no_ai, with_ai, dec_no, dec_ai = run(
            build_deterministic_field(cs), TUESDAY,
            ai=ai_vote("AI\u00b7Claude", "BULLISH", 100), cs=cs)
        assert no_ai == with_ai
        assert no_ai["direction"] == "BEARISH" and with_ai["direction"] == "BEARISH"
        assert no_ai["conf_pct"] == 100 and with_ai["conf_pct"] == 100
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is True

    def test_ai_disagreement_is_recorded_but_does_not_bias(self):
        """Split vote (Claude BULLISH, Gemini BEARISH) -> shadow says DISAGREE,
        decision is IDENTICAL (was: both neutralised then ignored)."""
        field = build_deterministic_field(scenario_boundary_neutral())
        ai_claude = ai_vote("AI\u00b7Claude", "BULLISH", 85)
        ai_gemini = ai_vote("AI\u00b7Gemini", "BEARISH", 85)
        shadow = shadow_summary(ai_claude, ai_gemini)
        assert shadow["advisory_only"] is True
        assert shadow["agreement"] == "DISAGREE"
        _, with_ai, dec_no, dec_ai = run(field, TUESDAY, ai=ai_claude, gemini=ai_gemini)
        no_ai, _, _, _ = run(field, TUESDAY)
        assert with_ai == no_ai
        assert dec_no == dec_ai


# ── Confidence is IMMUNE to AI (was: AI could shift/dilute) ─────────────────

class TestConfidenceSensitivity:
    def test_ai_cannot_change_confidence(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, _, _ = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert no_ai["conf_pct"] == 45 and with_ai["conf_pct"] == 45

    def test_ai_cannot_lower_confidence_below_floor(self):
        """C: conf stays 100 under a BULLISH@100 vote (was diluted to 60)."""
        cs = scenario_strong_bearish()
        field = build_deterministic_field(cs)
        no_ai, with_ai, dec_no, dec_ai = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 100), cs=cs)
        assert no_ai["conf_pct"] == 100 and with_ai["conf_pct"] == 100
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is True

    def test_ai_cannot_raise_confidence_across_62(self):
        """B: conf stays 45 under a BULLISH@80 vote (was raised to 65)."""
        cs = scenario_sparse_bullish()
        field = build_deterministic_field(cs)
        no_ai, with_ai, dec_no, dec_ai = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 80), cs=cs)
        assert no_ai["conf_pct"] == 45 and with_ai["conf_pct"] == 45
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_ai_cannot_change_label_low_medium_high(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, _, _ = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert confidence_label(no_ai["conf_pct"]) == "MEDIUM"
        assert confidence_label(with_ai["conf_pct"]) == "MEDIUM"


# ── Autotrade eligibility is IMMUNE to AI (was: AI could flip the gate) ─────

class TestEligibilitySensitivity:
    def test_ai_cannot_change_signal_eligibility(self):
        """A: NO AI and BEARISH-AI are BOTH ineligible (was: AI created a PE)."""
        field = build_deterministic_field(scenario_boundary_neutral())
        no_ai, with_ai, dec_no, dec_ai = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert no_ai == with_ai
        assert dec_no == dec_ai
        assert dec_no["eligible"] is False and dec_no["trade_side"] == ""
        assert dec_ai["eligible"] is False and dec_ai["trade_side"] == ""

    def test_ai_does_not_change_eligibility_in_diffuse_lowconf_field(self):
        """Even a MAX-confidence directional vote cannot manufacture a trade."""
        field = build_deterministic_field(scenario_boundary_neutral())
        _, with_ai, dec_no, dec_ai = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 100))
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_ai_both_agree_cannot_flip_eligibility(self):
        field = build_deterministic_field(scenario_sparse_bullish())
        no_ai, with_ai, dec_no, dec_ai = run(
            field, TUESDAY,
            ai=ai_vote("AI\u00b7Claude", "BULLISH", 80),
            gemini=ai_vote("AI\u00b7Gemini", "BULLISH", 80),
            cs=scenario_sparse_bullish())
        assert no_ai == with_ai
        assert dec_no == dec_ai
        assert dec_ai["eligible"] is False

    def test_ai_amplification_cannot_affect_decision(self):
        """Single vs double BEARISH@75 -> identical (was: 65 vs 82 conf)."""
        field = build_deterministic_field(scenario_boundary_neutral())
        single_no, single_with, _, single_dec = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        both_no, both_with, _, both_dec = run(
            field, TUESDAY,
            ai=ai_vote("AI\u00b7Claude", "BEARISH", 75),
            gemini=ai_vote("AI\u00b7Gemini", "BEARISH", 75))
        assert single_with == single_no and both_with == both_no
        assert both_with["conf_pct"] == single_with["conf_pct"] == 45
        assert both_dec == single_dec


# ── Levels are IMMUNE to AI (strike/SL/entry/targets all deterministic) ─────

class TestLevelSensitivity:
    def test_ai_cannot_create_an_entry_zone(self):
        """B stays NEUTRAL even under BULLISH@80 -> no leg for either path."""
        field = build_deterministic_field(scenario_sparse_bullish())
        no_ai, _, dec_no, dec_ai = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 80),
            cs=scenario_sparse_bullish())
        assert dec_no == dec_ai
        l_no = levels_for(no_ai["direction"], scenario_sparse_bullish(), no_ai["conf_pct"])
        assert l_no is None

    def test_ai_cannot_change_stop_loss_in_a_live_field(self):
        """C (BEARISH/100, eligible): stop-loss identical with a hostile AI."""
        cs = scenario_strong_bearish()
        field = build_deterministic_field(cs)
        no_ai, with_ai, _, dec_ai = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 100), cs=cs)
        l_no = levels_for(no_ai["direction"], cs, no_ai["conf_pct"])
        l_ai = levels_for(with_ai["direction"], cs, with_ai["conf_pct"])
        assert l_ai["entry_lo"] == l_no["entry_lo"] == 110.4
        assert l_ai["sl"] == l_no["sl"] == 97.8
        assert dec_ai["eligible"] is True

    def test_ai_cannot_change_strike(self):
        cs = scenario_strong_bearish()
        field = build_deterministic_field(cs)
        no_ai, with_ai, _, _ = run(
            field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BULLISH", 100), cs=cs)
        l_no = levels_for(no_ai["direction"], cs, no_ai["conf_pct"])
        l_ai = levels_for(with_ai["direction"], cs, with_ai["conf_pct"])
        assert l_no["strike"] == 24500 and l_ai["strike"] == 24500
        assert l_no["side"] == "PE" and l_ai["side"] == "PE"

    @pytest.mark.parametrize("conf", [45, 59, 65, 100])
    def test_targets_depend_only_on_deterministic_confidence(self, conf):
        """T1/T2 follow deterministic conf via _dynamic_targets; AI never feeds
        conf, so the param sweep IS the full variability a response could cause."""
        l = levels_for("BULLISH", scenario_sparse_bullish(), conf)
        t1_ref = levels_for("BULLISH", scenario_sparse_bullish(), 100)["t1"]
        assert l["entry_lo"] == 105.6 and l["entry_hi"] == 114.4
        assert l["sl"] == 93.5
        assert l["t1"] <= t1_ref
        assert l["t2"] <= levels_for("BULLISH", scenario_sparse_bullish(), 100)["t2"]


# ── AI failure behaviour (fail-open, advisory) ──────────────────────────────

class TestAIFailureBehaviour:
    @pytest.mark.parametrize("mode", ["ok", "timeout", "malformed"])
    def test_ai_timeout_and_failure_behavior(self, monkeypatch, mode):
        self._stub_anthropic(monkeypatch, mode)
        sig = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        if mode == "ok":
            assert sig is not None and sig["bias"] == "BEARISH" and sig["score"] == -10
            assert _FakeClient.last_api_key == "test-only-anthropic-key"  # never the real .env key
        else:
            assert sig is None
            assert "NIFTY" not in _mse._AI_CACHE

    def test_missing_api_key_is_fail_open(self, monkeypatch, settings):
        """No ANTHROPIC_API_KEY (settings AND env) -> builder returns None (no
        AI vote), never raises. This deployment has a LIVE key in settings AND
        env + the anthropic package installed, so both must be cleared."""
        settings.ANTHROPIC_API_KEY = ""
        monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
        monkeypatch.setattr(_mse, "_is_market_hours", lambda: True)
        _mse._AI_CACHE.clear()
        sig = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert sig is None
        assert "NIFTY" not in _mse._AI_CACHE

    @pytest.mark.parametrize("mode", ["ok", "timeout", "malformed"])
    def test_gemini_failure_is_fail_open(self, monkeypatch, mode):
        self._stub_gemini(monkeypatch, mode)
        sig = _mse._build_gemini_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        if mode == "ok":
            assert sig is not None and sig["bias"] == "BEARISH" and sig["score"] == -10
        else:
            assert sig is None
            assert "NIFTY" not in _mse._GEMINI_CACHE

    def test_gemini_missing_api_key_is_fail_open(self, monkeypatch, settings):
        settings.GEMINI_API_KEY = ""
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setattr(_mse, "_is_market_hours", lambda: True)
        _mse._GEMINI_CACHE.clear()
        sig = _mse._build_gemini_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert sig is None
        assert "NIFTY" not in _mse._GEMINI_CACHE

    def test_claude_and_gemini_use_identical_quantization(self):
        vote_c = ai_vote("AI\u00b7Claude", "BEARISH", 78)
        vote_g = ai_vote("AI\u00b7Gemini", "BEARISH", 78)
        assert (vote_c["bias"], vote_c["score"]) == (vote_g["bias"], vote_g["score"]) == ("BEARISH", -10)

    def _stub_anthropic(self, monkeypatch, mode):
        _stub_anthropic(monkeypatch, mode)

    def _stub_gemini(self, monkeypatch, mode):
        _stub_gemini(monkeypatch, mode)


# ── AI caching (20-min TTL, per index) ──────────────────────────────────────

class TestAICache:
    def test_ai_success_is_cached(self, monkeypatch):
        _stub_anthropic(monkeypatch, "ok")
        s1 = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        _FakeMessages.calls = 0
        s2 = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert s1 == s2
        assert _FakeMessages.calls == 0  # served from cache, no second provider call

    def test_ai_cache_is_index_isolated(self, monkeypatch):
        _stub_anthropic(monkeypatch, "ok")
        assert "SENSEX" not in _mse._AI_CACHE
        s1 = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert "NIFTY" in _mse._AI_CACHE
        s2 = _mse._build_ai_signal("SENSEX", "NEUTRAL", 40, [], 62000, 14.8, 0.82, -0.3)
        assert "SENSEX" in _mse._AI_CACHE
        assert _FakeMessages.calls == 2

    def test_ai_cache_ttl_expiration(self, monkeypatch):
        _stub_anthropic(monkeypatch, "ok")
        s1 = _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        stale = (time.time() - _mse._AI_CACHE_TTL - 10, s1)
        _mse._AI_CACHE["NIFTY"] = stale
        _FakeMessages.calls = 0
        _mse._build_ai_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert _FakeMessages.calls == 1  # expired -> new provider call

    def test_gemini_cache_is_isolated(self, monkeypatch):
        _stub_gemini(monkeypatch, "ok")
        _mse._build_gemini_signal("NIFTY", "NEUTRAL", 40, [], 24500, 14.8, 0.82, -0.3)
        assert "NIFTY" in _mse._GEMINI_CACHE
        assert "BANKNIFTY" not in _mse._GEMINI_CACHE


# ── Wednesday penalty is applied deterministically and is AI-immune ─────────

class TestWednesdayPenalty:
    def test_wednesday_penalty_applies_equally_both_paths(self):
        field = build_deterministic_field(scenario_boundary_neutral())
        no_w, with_w, _, _ = run(field, WEDNESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        no_t, with_t, _, _ = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75))
        assert no_w == with_w and no_t == with_t
        # exactly -12 on the deterministic path for both (no AI difference)
        assert no_t["conf_pct"] - no_w["conf_pct"] == 12
        assert with_t["conf_pct"] - with_w["conf_pct"] == 12
        assert no_w["conf_pct"] == 33  # 45 - 12


# ── Parity against the REAL compute_master_signal ───────────────────────────

class TestRealEngineParity:
    def _stub_live_builders(self, monkeypatch):
        for name in LIVE_DATA_BUILDERS:
            monkeypatch.setattr(_mse, name, lambda *a, **k: None)
        monkeypatch.setattr(_mse, "_is_market_hours", lambda: True)
        # The helper path is evaluated for TUESDAY; pin the engine's wall clock
        # to the same weekday so the Wednesday penalty cannot diverge them.
        monkeypatch.setattr(_mse, "dt", pinned_datetime_module())

    def _engine_call(self, cs):
        return _mse.compute_master_signal(
            cs["index"], cs["spot"], cs["vix"], cs["pcr"], None,
            None, None, None, cs["dte"], cs["atm_ce_ltp"], cs["atm_pe_ltp"],
            cs["step"], cs.get("net_flow"), cs["live_pct"], [],
            backtest_winrate=None, gift_nifty_change_pct=None,
            banknifty_change_pct=None, ema20=None,
            day_high=cs.get("day_high"), day_low=cs.get("day_low"),
        )

    def test_engine_decision_identical_with_bearish_ai(self, monkeypatch):
        """The REAL engine + a hostile BEARISH@75 vote == helper NO-AI path.
        The AI appears ONLY in ai_shadow (advisory), never in the outcome."""
        self._stub_live_builders(monkeypatch)
        cs = scenario_boundary_neutral()
        monkeypatch.setattr(_mse, "_build_ai_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Claude", "BEARISH", 75))
        monkeypatch.setattr(_mse, "_build_gemini_signal", lambda *a, **k: None)
        eng = self._engine_call(cs)
        field = build_deterministic_field(cs)
        no_ai, with_ai, dec_no, dec_ai = run(field, TUESDAY, ai=ai_vote("AI\u00b7Claude", "BEARISH", 75), cs=cs)
        assert eng["net_score"] == no_ai["net_score"] == 2
        assert eng["direction"] == with_ai["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == dec_ai["confidence"] == 45
        assert dec_no == dec_ai
        assert eng["ai_shadow"]["advisory_only"] is True
        assert eng["ai_shadow"]["agreement"] == "ONE_PRESENT"
        assert eng["ai_shadow"]["providers"]["claude"]["direction"] == "BEARISH"
        assert eng["ai_shadow"]["providers"]["claude"]["available"] is True

    def test_engine_shadow_split_is_advisory_only(self, monkeypatch):
        """Real engine + split vote (Claude BULLISH/Gemini BEARISH): decision
        unchanged, shadow records DISAGREE."""
        self._stub_live_builders(monkeypatch)
        cs = scenario_boundary_neutral()
        monkeypatch.setattr(_mse, "_build_ai_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 85))
        monkeypatch.setattr(_mse, "_build_gemini_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Gemini", "BEARISH", 85))
        eng = self._engine_call(cs)
        assert eng["direction"] == "NEUTRAL" and eng["conf_pct"] == 45
        assert eng["ai_shadow"]["advisory_only"] is True
        assert eng["ai_shadow"]["agreement"] == "DISAGREE"

    def test_engine_decision_identical_with_agree_ai(self, monkeypatch):
        """Real engine + BULLISH@80 from BOTH models still NEUTRAL/45 on B."""
        self._stub_live_builders(monkeypatch)
        cs = scenario_sparse_bullish()
        monkeypatch.setattr(_mse, "_build_ai_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 80))
        monkeypatch.setattr(_mse, "_build_gemini_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Gemini", "BULLISH", 80))
        eng = self._engine_call(cs)
        field = build_deterministic_field(cs)
        no_ai, _, dec_no, _ = run(field, TUESDAY, cs=cs)
        assert eng["net_score"] == no_ai["net_score"] == 4
        assert eng["direction"] == no_ai["direction"] == "NEUTRAL"
        assert eng["conf_pct"] == no_ai["conf_pct"] == 45
        assert dec_no["eligible"] is False
        assert eng["ai_shadow"]["agreement"] == "AGREE"

    def test_engine_bearish_field_immune_to_hostile_bullish_ai(self, monkeypatch):
        """The pre-fix reproduction: C + BULLISH@100 used to yield conf 22/LOW +
        t1 133.0. Now the REAL engine returns the no-AI result exactly."""
        self._stub_live_builders(monkeypatch)
        cs = scenario_strong_bearish()
        monkeypatch.setattr(_mse, "_build_ai_signal",
                            lambda *a, **k: ai_vote("AI\u00b7Claude", "BULLISH", 100))
        monkeypatch.setattr(_mse, "_build_gemini_signal", lambda *a, **k: None)
        eng = self._engine_call(cs)
        field = build_deterministic_field(cs)
        no_ai, _, dec_no, _ = run(field, TUESDAY, cs=cs)
        assert eng["conf_pct"] == no_ai["conf_pct"] == 100
        assert eng["direction"] == "BEARISH"
        assert dec_no["eligible"] is True and dec_no["trade_side"] == "PE"


# ── Full response matrix for the report table ───────────────────────────────

def _cell(field, weekday, ai, gemini, cs, dte=5):
    no_ai, with_ai = shadow_paths(field, weekday, ai=ai, gemini=gemini)
    dec_ai = decision(with_ai, field, dte, cs)
    dec_no = decision(no_ai, field, dte, cs)
    levels = None
    if dec_ai["eligible"]:
        levels = levels_for(dec_ai["direction"], cs, dec_ai["confidence"])
    return {
        "direction": dec_ai["direction"],
        "conf": dec_ai["confidence"],
        "label": confidence_label(dec_ai["confidence"]) if dec_ai["eligible"] else "-",
        "eligible": dec_ai["eligible"],
        "trade_side": dec_ai["trade_side"],
        "grade": quality_grade(dec_ai["confidence"], cs["vix"], cs["dte"]) if dec_ai["eligible"] else "-",
        "levels": levels,
        "same_as_no_ai": dec_ai == dec_no,
    }


class TestResponseMatrix:
    def _matrix(self):
        a = build_deterministic_field(scenario_boundary_neutral())
        b = build_deterministic_field(scenario_sparse_bullish())
        c = build_deterministic_field(scenario_strong_bearish())
        csA, csB, csC = scenario_boundary_neutral(), scenario_sparse_bullish(), scenario_strong_bearish()
        m = {}
        claude = lambda bias, conf: ai_vote("AI\u00b7Claude", bias, conf)
        gemini = lambda bias, conf: ai_vote("AI\u00b7Gemini", bias, conf)
        m["A_no_ai"] = _cell(a, TUESDAY, None, None, csA)
        m["A_claude_bear75"] = _cell(a, TUESDAY, claude("BEARISH", 75), None, csA)
        m["A_gemini_bear75"] = _cell(a, TUESDAY, None, gemini("BEARISH", 75), csA)
        m["A_both_bear75"] = _cell(a, TUESDAY, claude("BEARISH", 75), gemini("BEARISH", 75), csA)
        m["A_split"] = _cell(a, TUESDAY, claude("BULLISH", 85), gemini("BEARISH", 85), csA)
        m["B_no_ai"] = _cell(b, TUESDAY, None, None, csB)
        m["B_claude_bull80"] = _cell(b, TUESDAY, claude("BULLISH", 80), None, csB)
        m["B_gemini_bull80"] = _cell(b, TUESDAY, None, gemini("BULLISH", 80), csB)
        m["B_both_bull80"] = _cell(b, TUESDAY, claude("BULLISH", 80), gemini("BULLISH", 80), csB)
        m["C_no_ai"] = _cell(c, TUESDAY, None, None, csC)
        m["C_claude_bull100"] = _cell(c, TUESDAY, claude("BULLISH", 100), None, csC)
        m["C_gemini_bull100"] = _cell(c, TUESDAY, None, gemini("BULLISH", 100), csC)
        m["C_both_bull100"] = _cell(c, TUESDAY, claude("BULLISH", 100), gemini("BULLISH", 100), csC)
        m["C_claude_bear75"] = _cell(c, TUESDAY, claude("BEARISH", 75), None, csC)
        return m

    def test_matrix_every_cell_is_identical_to_no_ai(self):
        m = self._matrix()
        for k, v in m.items():
            assert v["same_as_no_ai"] is True, f"{k} diverged from NO-AI decision"
        # every A/B cell stays NEUTRAL/45 and ineligible; C stays BEARISH/100
        for k in ("A_no_ai", "A_claude_bear75", "A_gemini_bear75", "A_both_bear75", "A_split"):
            assert m[k]["direction"] == "NEUTRAL" and m[k]["conf"] == 45
            assert m[k]["eligible"] is False
        for k in ("B_no_ai", "B_claude_bull80", "B_gemini_bull80", "B_both_bull80"):
            assert m[k]["direction"] == "NEUTRAL" and m[k]["conf"] == 45
            assert m[k]["eligible"] is False
        for k in ("C_no_ai", "C_claude_bull100", "C_gemini_bull100", "C_both_bull100", "C_claude_bear75"):
            assert m[k]["direction"] == "BEARISH" and m[k]["conf"] == 100
            assert m[k]["eligible"] is True and m[k]["trade_side"] == "PE"

    def test_dump_response_matrix_for_report(self):
        m = self._matrix()
        print("\nHARDENED SHADOW MATRIX (all cells == NO-AI decision)")
        for k in sorted(m):
            v = m[k]
            lv = v["levels"]
            print(
                f"  {k:18} {v['direction']:8} conf={v['conf']:>3} "
                f"{v['grade']:>2} {str(v['eligible']):>5} {v['trade_side'] or '-':<3}"
                f"{' t1='+str(lv['t1'])+' sl='+str(lv['sl']) if lv else ''}  same_as_no_ai={v['same_as_no_ai']}"
            )