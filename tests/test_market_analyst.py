"""
Market Analyst AI — pure unit tests.

All tests are offline: no DB, no Redis, no LLM calls, no network.
Tests cover market_analyst_prompts.py (prompt building, parsing, fallback).

Run:
  DJANGO_SETTINGS_MODULE=trading_assistant.settings PYTEST_CURRENT_TEST=1 \
    .venv/bin/pytest tests/test_market_analyst.py -v
"""

from __future__ import annotations

import json
import pytest

# ─────────────────────────────────────────────────────────────────────────────
# Shared fixtures
# ─────────────────────────────────────────────────────────────────────────────


@pytest.fixture
def full_bullish_data():
    return {
        "index": "NIFTY",
        "current_price": 24150.0,
        "pdc": 24000.0,
        "momentum_pct": 0.63,
        "vix": 14.2,
        "pcr": 1.35,
        "oi_buildup": "LONG_BUILDUP",
        "oi_buildup_label": "Long Build-up",
        "mse_structure": "BULLISH",
        "mse_confidence": 72,
        "mse_mss": 78,
        "mse_trs": 82,
        "mse_ibs": 75,
        "has_bos": True,
        "bos_direction": "BULLISH",
        "has_choch": False,
        "has_sweep": False,
        "sweep_direction": "",
        "has_displacement": True,
        "displacement_direction": "BULLISH",
        "bull_trap": False,
        "bear_trap": False,
        "orb": True,
        "orbd": False,
        "pdh": 24200.0,
        "pdl": 23850.0,
        "orh": 24100.0,
        "orl": 24020.0,
        "swing_high": 24185.0,
        "swing_low": 23960.0,
        "vpie_vah": 24200.0,
        "vpie_poc": 24050.0,
        "vpie_val": 23900.0,
        "ide_sentiment": "Bullish",
        "ide_score": 68,
        "fii_long_short_ratio": 1.45,
        "fii_net": 12500,
        "ide_drivers": [
            "Long build-up confirmed",
            "FII net long 1.45 ratio",
            "PCR 1.35 — put-heavy",
        ],
        "tre_score": 78,
        "tre_category": "Strong",
        "direction": "BULLISH",
        "risk_level": "Moderate",
        "entry_zone": {"low": 24020.0, "high": 24080.0},
        "invalidation_price": 23960.0,
    }


@pytest.fixture
def full_bearish_data():
    return {
        "index": "NIFTY",
        "current_price": 23850.0,
        "pdc": 24050.0,
        "momentum_pct": -0.83,
        "vix": 18.5,
        "pcr": 0.72,
        "oi_buildup": "SHORT_BUILDUP",
        "oi_buildup_label": "Short Build-up",
        "mse_structure": "BEARISH",
        "mse_confidence": 68,
        "mse_mss": 70,
        "mse_trs": 65,
        "mse_ibs": 32,
        "has_bos": True,
        "bos_direction": "BEARISH",
        "has_choch": False,
        "has_sweep": True,
        "sweep_direction": "BUY_SIDE",
        "has_displacement": False,
        "displacement_direction": "",
        "bull_trap": True,
        "bear_trap": False,
        "orb": False,
        "orbd": True,
        "pdh": 24100.0,
        "pdl": 23800.0,
        "orh": 24050.0,
        "orl": 23970.0,
        "swing_high": 24080.0,
        "swing_low": 23820.0,
        "vpie_vah": 24050.0,
        "vpie_poc": 23950.0,
        "vpie_val": 23820.0,
        "ide_sentiment": "Bearish",
        "ide_score": 35,
        "fii_long_short_ratio": 0.72,
        "fii_net": -8400,
        "ide_drivers": [
            "Short build-up in futures",
            "FII net short ratio 0.72",
            "PCR 0.72 — call-heavy",
        ],
        "tre_score": 32,
        "tre_category": "Watch",
        "direction": "BEARISH",
        "risk_level": "High",
        "entry_zone": {"low": 23880.0, "high": 23950.0},
        "invalidation_price": 24080.0,
    }


@pytest.fixture
def empty_data():
    return {
        "index": "NIFTY",
        "current_price": 24000.0,
        "pdc": 0.0,
        "momentum_pct": 0.0,
        "vix": 0.0,
        "pcr": 0.0,
        "oi_buildup": "UNCHANGED",
        "oi_buildup_label": "Unchanged",
        "mse_structure": "RANGE",
        "mse_confidence": 50,
        "mse_mss": 50,
        "mse_trs": 50,
        "mse_ibs": 50,
        "has_bos": False,
        "bos_direction": "",
        "has_choch": False,
        "has_sweep": False,
        "sweep_direction": "",
        "has_displacement": False,
        "displacement_direction": "",
        "bull_trap": False,
        "bear_trap": False,
        "orb": False,
        "orbd": False,
        "pdh": None,
        "pdl": None,
        "orh": None,
        "orl": None,
        "swing_high": None,
        "swing_low": None,
        "vpie_vah": None,
        "vpie_poc": None,
        "vpie_val": None,
        "ide_sentiment": "Neutral",
        "ide_score": 50,
        "fii_long_short_ratio": None,
        "fii_net": 0,
        "ide_drivers": [],
        "tre_score": 50,
        "tre_category": "Watch",
        "direction": "RANGE",
        "risk_level": "High",
        "entry_zone": None,
        "invalidation_price": None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# 1. System Prompt
# ─────────────────────────────────────────────────────────────────────────────


class TestBuildSystemPrompt:
    def test_returns_non_empty_string(self):
        from marketdata.services.market_analyst_prompts import build_system_prompt

        p = build_system_prompt()
        assert isinstance(p, str) and len(p) > 100

    def test_includes_json_schema(self):
        from marketdata.services.market_analyst_prompts import build_system_prompt

        p = build_system_prompt()
        assert "bull_case" in p
        assert "bear_case" in p
        assert "risk_factors" in p
        assert "most_likely_scenario" in p
        assert "analyst_verdict" in p
        assert "confidence" in p

    def test_instructs_json_only_output(self):
        from marketdata.services.market_analyst_prompts import build_system_prompt

        p = build_system_prompt()
        assert "JSON" in p
        assert "only" in p.lower() or "ONLY" in p

    def test_mentions_indian_market(self):
        from marketdata.services.market_analyst_prompts import build_system_prompt

        p = build_system_prompt()
        assert "NIFTY" in p or "Indian" in p or "India" in p


# ─────────────────────────────────────────────────────────────────────────────
# 2. Market Context Builder
# ─────────────────────────────────────────────────────────────────────────────


class TestBuildMarketContext:
    def test_returns_string(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert isinstance(ctx, str) and len(ctx) > 200

    def test_includes_price(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "24,150" in ctx or "24150" in ctx

    def test_includes_vix(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "14.2" in ctx

    def test_includes_pcr(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "1.35" in ctx

    def test_includes_mse_structure(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "BULLISH" in ctx

    def test_includes_vpie_levels(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "VAH" in ctx and "POC" in ctx and "VAL" in ctx

    def test_events_list_shows_bos_orb(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "BOS" in ctx
        assert "ORB" in ctx

    def test_events_list_shows_sweep_trap(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bearish_data)
        assert "SWEEP" in ctx
        assert "TRAP" in ctx

    def test_no_data_shows_na_not_crash(self, empty_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(empty_data)
        assert "N/A" in ctx
        assert "RANGE" in ctx

    def test_fii_ratio_included(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "1.45" in ctx

    def test_includes_trade_readiness(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bullish_data)
        assert "78" in ctx  # tre_score
        assert "Strong" in ctx  # tre_category

    def test_momentum_sign_shown(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_market_context

        ctx = build_market_context(full_bearish_data)
        assert "-0.83" in ctx


class TestBuildUserPrompt:
    def test_wraps_context(self):
        from marketdata.services.market_analyst_prompts import build_user_prompt

        ctx = "PRICE: 24150"
        prompt = build_user_prompt(ctx, "NIFTY")
        assert "NIFTY" in prompt
        assert "24150" in prompt

    def test_requests_json_output(self):
        from marketdata.services.market_analyst_prompts import build_user_prompt

        prompt = build_user_prompt("ctx", "BANKNIFTY")
        assert "JSON" in prompt or "json" in prompt


# ─────────────────────────────────────────────────────────────────────────────
# 3. LLM Response Parser
# ─────────────────────────────────────────────────────────────────────────────


class TestParseLLMResponse:
    _valid_json = json.dumps(
        {
            "bull_case": "PCR 1.4 shows extreme put writing.",
            "bear_case": "Sweep above 24300 suggests distribution.",
            "most_likely_scenario": "Consolidation between 24000-24200.",
            "risk_factors": ["VIX 17 elevated", "Bull trap active"],
            "analyst_verdict": "Bearish bias — buy PE on bounces.",
            "confidence": "Moderate",
        }
    )

    def test_parses_clean_json(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        result = parse_llm_response(self._valid_json)
        assert result["bull_case"] == "PCR 1.4 shows extreme put writing."
        assert result["confidence"] == "Moderate"

    def test_parses_json_in_markdown_fence(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        fenced = f"```json\n{self._valid_json}\n```"
        result = parse_llm_response(fenced)
        assert "bull_case" in result

    def test_parses_json_with_surrounding_text(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        wrapped = f"Here is my analysis:\n{self._valid_json}\nHope that helps!"
        result = parse_llm_response(wrapped)
        assert "bear_case" in result

    def test_raises_on_empty_string(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        with pytest.raises(ValueError):
            parse_llm_response("")

    def test_raises_on_no_json_object(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        with pytest.raises((ValueError, Exception)):
            parse_llm_response("This is just plain text with no JSON.")

    def test_raises_on_missing_required_keys(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        incomplete = json.dumps({"bull_case": "x", "bear_case": "y"})
        with pytest.raises(ValueError):
            parse_llm_response(incomplete)

    def test_normalises_invalid_confidence(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        data = json.loads(self._valid_json)
        data["confidence"] = "VERY HIGH"
        result = parse_llm_response(json.dumps(data))
        assert result["confidence"] == "Moderate"

    def test_converts_string_risk_factors_to_list(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        data = json.loads(self._valid_json)
        data["risk_factors"] = "VIX is high"
        result = parse_llm_response(json.dumps(data))
        assert isinstance(result["risk_factors"], list)

    def test_all_required_keys_present_in_output(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        result = parse_llm_response(self._valid_json)
        for key in (
            "bull_case",
            "bear_case",
            "most_likely_scenario",
            "risk_factors",
            "analyst_verdict",
            "confidence",
        ):
            assert key in result

    def test_valid_confidence_values_accepted(self):
        from marketdata.services.market_analyst_prompts import parse_llm_response

        for conf in ("High", "Moderate", "Low"):
            data = json.loads(self._valid_json)
            data["confidence"] = conf
            result = parse_llm_response(json.dumps(data))
            assert result["confidence"] == conf


# ─────────────────────────────────────────────────────────────────────────────
# 4. Fallback Analysis — Structure
# ─────────────────────────────────────────────────────────────────────────────


class TestBuildFallbackAnalysisStructure:
    def test_returns_all_required_keys(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        for key in (
            "bull_case",
            "bear_case",
            "most_likely_scenario",
            "risk_factors",
            "analyst_verdict",
            "confidence",
        ):
            assert key in result, f"Missing key: {key}"

    def test_risk_factors_is_list(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        assert isinstance(result["risk_factors"], list)

    def test_risk_factors_at_least_one(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        assert len(result["risk_factors"]) >= 1

    def test_all_string_values_non_empty(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        for key in (
            "bull_case",
            "bear_case",
            "most_likely_scenario",
            "analyst_verdict",
        ):
            assert (
                isinstance(result[key], str) and len(result[key]) > 20
            ), f"Key {key!r} too short: {result[key]!r}"

    def test_confidence_one_of_three_values(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        assert result["confidence"] in ("High", "Moderate", "Low")

    def test_works_with_empty_data(self, empty_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(empty_data)
        assert result["bull_case"]
        assert result["bear_case"]


# ─────────────────────────────────────────────────────────────────────────────
# 5. Fallback Analysis — Bull Case Logic
# ─────────────────────────────────────────────────────────────────────────────


class TestBullCaseLogic:
    def test_high_pcr_mentioned_in_bull_case(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["pcr"] = 1.6
        result = build_fallback_analysis(full_bullish_data)
        assert (
            "1.60" in result["bull_case"]
            or "pcr" in result["bull_case"].lower()
            or "put" in result["bull_case"].lower()
        )

    def test_long_buildup_mentioned_in_bull_case(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        bc = result["bull_case"].lower()
        assert "long" in bc or "buildup" in bc or "build" in bc

    def test_bos_mentioned_when_present(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        # Remove higher-priority PCR/OI entries so BOS surfaces in the [:2] slice
        full_bullish_data["pcr"] = 0.9
        full_bullish_data["oi_buildup"] = "UNCHANGED"
        full_bullish_data["vpie_poc"] = None
        full_bullish_data["has_bos"] = True
        full_bullish_data["mse_structure"] = "BULLISH"
        result = build_fallback_analysis(full_bullish_data)
        combined = result["bull_case"] + result["most_likely_scenario"]
        assert (
            "structure" in combined.lower()
            or "break" in combined.lower()
            or "bos" in combined.lower()
            or "continuation" in combined.lower()
        )

    def test_above_poc_mentioned_when_above_poc(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        # Remove higher-priority PCR/OI/BOS entries so POC sentence surfaces
        full_bullish_data["pcr"] = 0.9
        full_bullish_data["oi_buildup"] = "UNCHANGED"
        full_bullish_data["has_bos"] = False
        # price=24150, poc=24050 → price is above poc
        result = build_fallback_analysis(full_bullish_data)
        bc = result["bull_case"].lower()
        assert "poc" in bc or "24,050" in bc or "control" in bc or "buyer" in bc


# ─────────────────────────────────────────────────────────────────────────────
# 6. Fallback Analysis — Bear Case Logic
# ─────────────────────────────────────────────────────────────────────────────


class TestBearCaseLogic:
    def test_sweep_mentioned_in_bear_case(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bearish_data)
        bc = result["bear_case"].lower()
        assert "sweep" in bc or "smart money" in bc or "liquidity" in bc

    def test_bull_trap_mentioned_in_bear_case(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bearish_data)
        bc = result["bear_case"].lower()
        assert "trap" in bc or "false" in bc or "trapped" in bc

    def test_short_buildup_in_bear_case(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        # Remove sweep/trap so SHORT_BUILDUP surfaces in the [:2] slice
        full_bearish_data["has_sweep"] = False
        full_bearish_data["bull_trap"] = False
        result = build_fallback_analysis(full_bearish_data)
        bc = result["bear_case"].lower()
        assert "short" in bc or "shorts" in bc or "bearish" in bc

    def test_low_pcr_mentioned_for_bears(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        # Remove sweep/trap/OI so low PCR surfaces in the [:2] slice
        full_bearish_data["has_sweep"] = False
        full_bearish_data["bull_trap"] = False
        full_bearish_data["oi_buildup"] = "UNCHANGED"
        full_bearish_data["pcr"] = 0.55
        result = build_fallback_analysis(full_bearish_data)
        bc = result["bear_case"].lower()
        assert "0.55" in result["bear_case"] or "call" in bc or "pcr" in bc


# ─────────────────────────────────────────────────────────────────────────────
# 7. Fallback Analysis — Most Likely Scenario
# ─────────────────────────────────────────────────────────────────────────────


class TestMostLikelyScenario:
    def test_bullish_strong_mentions_ce(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["tre_category"] = "Strong"
        full_bullish_data["direction"] = "BULLISH"
        result = build_fallback_analysis(full_bullish_data)
        ml = result["most_likely_scenario"].lower()
        assert "ce" in ml or "call" in ml or "bull" in ml

    def test_bearish_strong_mentions_pe(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["tre_category"] = (
            "Strong"  # "Watch" falls to decision-zone path
        )
        full_bearish_data["direction"] = "BEARISH"
        result = build_fallback_analysis(full_bearish_data)
        ml = result["most_likely_scenario"].lower()
        assert "pe" in ml or "put" in ml or "bear" in ml

    def test_choch_mentions_reversal(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["has_choch"] = True
        full_bullish_data["tre_category"] = "Moderate"
        result = build_fallback_analysis(full_bullish_data)
        ml = result["most_likely_scenario"].lower()
        assert (
            "character" in ml or "reversal" in ml or "choch" in ml or "transition" in ml
        )

    def test_avoid_mentions_sidelines(self, empty_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        empty_data["tre_category"] = "Avoid"
        empty_data["tre_score"] = 15
        empty_data["direction"] = "RANGE"
        result = build_fallback_analysis(empty_data)
        ml = result["most_likely_scenario"].lower()
        assert (
            "avoid" in ml
            or "sideline" in ml
            or "unfavourable" in ml
            or "conditions" in ml
        )

    def test_includes_tre_score(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["tre_score"] = 78
        result = build_fallback_analysis(full_bullish_data)
        assert "78" in result["most_likely_scenario"]


# ─────────────────────────────────────────────────────────────────────────────
# 8. Fallback Analysis — Risk Factors
# ─────────────────────────────────────────────────────────────────────────────


class TestRiskFactors:
    def test_always_includes_time_based_risk(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bullish_data)
        combined = " ".join(result["risk_factors"]).lower()
        assert (
            "2:30" in combined
            or "1:30" in combined
            or "decay" in combined
            or "time" in combined
        )

    def test_high_vix_appears_in_risks(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["vix"] = 22.0
        result = build_fallback_analysis(full_bearish_data)
        combined = " ".join(result["risk_factors"]).lower()
        assert "vix" in combined or "volatility" in combined

    def test_choch_risk_when_active(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["has_choch"] = True
        result = build_fallback_analysis(full_bullish_data)
        combined = " ".join(result["risk_factors"]).lower()
        assert (
            "character" in combined or "choch" in combined or "transition" in combined
        )

    def test_bull_trap_in_risks_when_active(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["bull_trap"] = True
        result = build_fallback_analysis(full_bearish_data)
        combined = " ".join(result["risk_factors"]).lower()
        assert "trap" in combined or "breakout" in combined

    def test_sweep_in_risks_when_active(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["has_sweep"] = True
        result = build_fallback_analysis(full_bearish_data)
        combined = " ".join(result["risk_factors"]).lower()
        assert "sweep" in combined or "stop-hunt" in combined or "stop" in combined

    def test_no_more_than_five_risks(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        result = build_fallback_analysis(full_bearish_data)
        assert len(result["risk_factors"]) <= 5


# ─────────────────────────────────────────────────────────────────────────────
# 9. Fallback Analysis — Analyst Verdict
# ─────────────────────────────────────────────────────────────────────────────


class TestAnalystVerdict:
    def test_bullish_strong_verdict_mentions_ce(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["direction"] = "BULLISH"
        full_bullish_data["tre_category"] = "Strong"
        result = build_fallback_analysis(full_bullish_data)
        v = result["analyst_verdict"].lower()
        assert "ce" in v or "call" in v or "bull" in v

    def test_bearish_strong_verdict_mentions_pe(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["direction"] = "BEARISH"
        full_bearish_data["tre_category"] = "Strong"
        result = build_fallback_analysis(full_bearish_data)
        v = result["analyst_verdict"].lower()
        assert "pe" in v or "put" in v or "bear" in v

    def test_avoid_verdict_warns(self, empty_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        empty_data["tre_category"] = "Avoid"
        empty_data["tre_score"] = 12
        result = build_fallback_analysis(empty_data)
        v = result["analyst_verdict"].lower()
        assert "avoid" in v or "capital" in v or "wait" in v

    def test_includes_tre_score_in_verdict(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["tre_score"] = 78
        result = build_fallback_analysis(full_bullish_data)
        assert "78" in result["analyst_verdict"]

    def test_high_conviction_gives_high_confidence(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["tre_category"] = "High Conviction"
        result = build_fallback_analysis(full_bullish_data)
        assert result["confidence"] == "High"

    def test_strong_gives_moderate_confidence(self, full_bullish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bullish_data["tre_category"] = "Strong"
        result = build_fallback_analysis(full_bullish_data)
        assert result["confidence"] == "Moderate"

    def test_watch_gives_low_confidence(self, full_bearish_data):
        from marketdata.services.market_analyst_prompts import build_fallback_analysis

        full_bearish_data["tre_category"] = "Watch"
        result = build_fallback_analysis(full_bearish_data)
        assert result["confidence"] == "Low"


# ─────────────────────────────────────────────────────────────────────────────
# 10. VPIE Position Description
# ─────────────────────────────────────────────────────────────────────────────


class TestVPIEPosition:
    def _pos(self, price, vah=24200, poc=24000, val=23800):
        from marketdata.services.market_analyst_prompts import _vpie_position

        return _vpie_position(price, vah, poc, val)

    def test_above_vah(self):
        assert "buyer" in self._pos(24300).lower() or "vah" in self._pos(24300).lower()

    def test_above_poc_below_vah(self):
        result = self._pos(24100)
        assert "poc" in result.lower() or "bullish" in result.lower()

    def test_below_val(self):
        assert "seller" in self._pos(23700).lower() or "val" in self._pos(23700).lower()

    def test_below_poc_above_val(self):
        result = self._pos(23900)
        assert "poc" in result.lower() or "bearish" in result.lower()

    def test_no_poc_returns_unknown(self):
        from marketdata.services.market_analyst_prompts import _vpie_position

        assert "unknown" in _vpie_position(24000, None, None, None).lower()


# ─────────────────────────────────────────────────────────────────────────────
# 11. Events List Builder
# ─────────────────────────────────────────────────────────────────────────────


class TestEventsList:
    def test_all_events_present(self):
        from marketdata.services.market_analyst_prompts import _events_list

        data = {
            "has_bos": True,
            "bos_direction": "BULLISH",
            "has_choch": True,
            "has_sweep": True,
            "sweep_direction": "BUY_SIDE",
            "has_displacement": True,
            "displacement_direction": "BULLISH",
            "bull_trap": True,
            "bear_trap": False,
            "orb": True,
            "orbd": False,
        }
        result = _events_list(data)
        assert "BOS" in result
        assert "CHOCH" in result
        assert "SWEEP" in result
        assert "DISP" in result
        assert "BULL-TRAP" in result
        assert "ORB" in result

    def test_no_events_returns_none_string(self):
        from marketdata.services.market_analyst_prompts import _events_list

        data = {
            k: False
            for k in [
                "has_bos",
                "has_choch",
                "has_sweep",
                "has_displacement",
                "bull_trap",
                "bear_trap",
                "orb",
                "orbd",
            ]
        }
        data.update(
            {"bos_direction": "", "sweep_direction": "", "displacement_direction": ""}
        )
        result = _events_list(data)
        assert result == "none"

    def test_bos_includes_direction(self):
        from marketdata.services.market_analyst_prompts import _events_list

        data = {
            "has_bos": True,
            "bos_direction": "BEARISH",
            "has_choch": False,
            "has_sweep": False,
            "has_displacement": False,
            "bull_trap": False,
            "bear_trap": False,
            "orb": False,
            "orbd": False,
            "sweep_direction": "",
            "displacement_direction": "",
        }
        result = _events_list(data)
        assert "BOS-BEARISH" in result
