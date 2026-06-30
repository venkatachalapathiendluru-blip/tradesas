"""Tests for marketdata/narrative_engine.py -- decoupled from signal engine."""

from marketdata.narrative_engine import (
    headline,
    summary,
    component_breakdown,
    regime_description,
    trading_guidance,
    risk_warnings,
    psychological_note,
    full_report,
    _bias_label,
    _direction_label,
)
from marketdata.signal_engine import UnifiedSignal


def _sig(**kw) -> UnifiedSignal:
    """Build a UnifiedSignal with defaults that produce a tradable signal."""
    s = UnifiedSignal()
    defaults = dict(
        direction="BULLISH",
        trade_action="BUY_CE",
        confidence="HIGH",
        confidence_score=80,
        quality_grade="A",
        quality_label="Strong Setup",
        market_regime="bullish",
        stability="STABLE",
        entry_zone=(17450, 17550),
        stop_loss=17300,
        targets=[17650, 17800],
        rr_ratio=2.5,
        reason="BUY_CE | A | Confidence: 80% | Regime: bullish",
        ai_coach="Strong setup. Execute with discipline.",
        blocked=False,
        blockers=[],
    )
    defaults.update(kw)
    for k, v in defaults.items():
        setattr(s, k, v)

    # component_scores must be a dict
    if not hasattr(s, "component_scores") or not s.component_scores:
        from marketdata.signal_engine import ComponentResult

        s.component_scores = {
            "pcr": ComponentResult(0.5, 0.20, 0.10),
            "vix": ComponentResult(0.3, 0.15, 0.05),
            "oi_wall": ComponentResult(0.0, 0.20, 0.00),
            "day_trend": ComponentResult(0.8, 0.20, 0.16),
            "max_pain": ComponentResult(0.2, 0.25, 0.05),
        }
    return s


def _blocked(**kw) -> UnifiedSignal:
    return _sig(
        direction="NEUTRAL",
        trade_action="AVOID",
        confidence="LOW",
        confidence_score=15,
        quality_grade="D",
        quality_label="Avoid Today",
        market_regime="panic",
        stability="DANGEROUS",
        blocked=True,
        blockers=["VIX > 26 — panic regime, no trades"],
        entry_zone=None,
        stop_loss=None,
        targets=None,
        rr_ratio=0.0,
        ai_coach="No trades in panic regime. Capital protection first.",
        **kw
    )


def _wait(**kw) -> UnifiedSignal:
    return _sig(
        direction="NEUTRAL",
        trade_action="WAIT",
        confidence="LOW",
        confidence_score=30,
        quality_grade="D",
        quality_label="Avoid Today",
        market_regime="elevated_volatility",
        stability="MODERATE",
        entry_zone=None,
        stop_loss=None,
        targets=None,
        rr_ratio=0.0,
        ai_coach="Wait for better conditions.",
        **kw
    )


# ── _bias_label ──────────────────────────────────────────────────────


class TestBiasLabel:
    def test_strongly_bullish(self):
        assert _bias_label(0.71) == "Strongly Bullish"

    def test_bullish(self):
        assert _bias_label(0.31) == "Bullish"

    def test_mildly_bullish(self):
        assert _bias_label(0.01) == "Mildly Bullish"

    def test_neutral(self):
        assert _bias_label(0.0) == "Neutral"

    def test_mildly_bearish(self):
        assert _bias_label(-0.01) == "Mildly Bearish"

    def test_bearish(self):
        assert _bias_label(-0.31) == "Bearish"

    def test_strongly_bearish(self):
        assert _bias_label(-0.71) == "Strongly Bearish"


# ── _direction_label ─────────────────────────────────────────────────


class TestDirectionLabel:
    def test_bullish(self):
        assert _direction_label("BULLISH") == "Bullish"

    def test_bearish(self):
        assert _direction_label("BEARISH") == "Bearish"

    def test_neutral(self):
        assert _direction_label("NEUTRAL") == "Neutral"

    def test_default(self):
        assert _direction_label("FOO") == "FOO"


# ── headline ─────────────────────────────────────────────────────────


class TestHeadline:
    def test_blocked(self):
        assert "NO TRADE" in headline(_blocked())

    def test_wait(self):
        assert "WAIT" in headline(_wait())

    def test_bullish_call(self):
        assert "Buy Call" in headline(_sig(trade_action="BUY_CE"))

    def test_bearish_put(self):
        assert "Buy Put" in headline(_sig(trade_action="BUY_PE"))

    def test_confidence_in_headline(self):
        assert "%" in headline(_sig(confidence_score=75))

    def test_rr_in_headline(self):
        assert "R:R" in headline(_sig(rr_ratio=2.0))

    def test_no_rr_when_zero(self):
        assert "R:R" not in headline(_sig(rr_ratio=0.0))


# ── summary ──────────────────────────────────────────────────────────


class TestSummary:
    def test_blocked_summary(self):
        assert "No trade recommended" in summary(_blocked())

    def test_wait_summary(self):
        assert "Conditions not met" in summary(_wait())

    def test_action_has_entry_and_sl(self):
        s = summary(_sig())
        assert "Entry:" in s and "SL:" in s

    def test_action_has_grade(self):
        assert "grade" in summary(_sig())


# ── component_breakdown ──────────────────────────────────────────────


class TestComponentBreakdown:
    def test_returns_list(self):
        cb = component_breakdown(_sig())
        assert len(cb) > 0 and all(isinstance(c, dict) for c in cb)

    def test_keys_present(self):
        for c in component_breakdown(_sig()):
            assert all(k in c for k in ("name", "bias_label", "contribution", "score"))

    def test_sorted_desc(self):
        cb = component_breakdown(_sig())
        abs_scores = [abs(c["score"]) for c in cb]
        assert abs_scores == sorted(abs_scores, reverse=True)

    def test_readable_names(self):
        names = [c["name"] for c in component_breakdown(_sig())]
        assert "Put-Call Ratio" in names
        assert "Volatility Index" in names


# ── regime_description ───────────────────────────────────────────────


class TestRegimeDescription:
    def test_panic_label(self):
        assert "Panic" in regime_description(_sig(market_regime="panic"))

    def test_bullish_label(self):
        assert "Bullish" in regime_description(_sig(market_regime="bullish"))

    def test_range_bound_label(self):
        assert "Range-bound" in regime_description(_sig(market_regime="range_bound"))

    def test_unknown_fallback(self):
        assert regime_description(_sig(market_regime="custom")) != ""


# ── trading_guidance ─────────────────────────────────────────────────


class TestTradingGuidance:
    def test_blocked(self):
        assert "capital protection" in trading_guidance(_blocked()).lower()

    def test_wait(self):
        assert "sidelines" in trading_guidance(_wait()).lower()

    def test_a_grade(self):
        g = trading_guidance(_sig(quality_grade="A+"))
        assert "High-conviction" in g or "full position" in g

    def test_b_grade(self):
        g = trading_guidance(_sig(quality_grade="B"))
        assert "Tradable" in g or "50-75%" in g

    def test_c_grade(self):
        g = trading_guidance(_sig(quality_grade="C"))
        assert "Marginal" in g or "25-50%" in g


# ── risk_warnings ────────────────────────────────────────────────────


class TestRiskWarnings:
    def test_panic_volatility(self):
        ws = risk_warnings(_sig(market_regime="panic"))
        assert any("volatility" in w.lower() for w in ws)

    def test_low_confidence(self):
        ws = risk_warnings(_sig(confidence_score=30))
        assert any("conviction" in w.lower() for w in ws)

    def test_blockers(self):
        ws = risk_warnings(_blocked())
        assert len(ws) > 0

    def test_low_rr(self):
        ws = risk_warnings(_sig(rr_ratio=0.5))
        assert any("risk-reward" in w.lower() for w in ws)

    def test_no_rr_warning_when_high(self):
        ws = risk_warnings(_sig(rr_ratio=2.5, confidence_score=80))
        has_rr = any("risk-reward" in w.lower() for w in ws)
        assert not has_rr


# ── psychological_note ───────────────────────────────────────────────


class TestPsychologicalNote:
    def test_avoid(self):
        assert "expensive" in psychological_note(_blocked()).lower()

    def test_a_grade(self):
        assert (
            "trust the process" in psychological_note(_sig(quality_grade="A")).lower()
        )

    def test_b_grade(self):
        n = psychological_note(_sig(quality_grade="B")).lower()
        assert "discipline" in n or "entry zone" in n or "stick" in n

    def test_always_returns(self):
        assert len(psychological_note(_sig())) > 0


# ── full_report ──────────────────────────────────────────────────────


class TestFullReport:
    def test_contains_headline(self):
        assert "Buy" in full_report(_sig())

    def test_contains_guidance(self):
        assert "GUIDANCE" in full_report(_sig())

    def test_contains_components(self):
        assert "COMPONENT BREAKDOWN" in full_report(_sig())

    def test_contains_ai_coach(self):
        assert "AI Coach:" in full_report(_sig())

    def test_blocked_has_blockers(self):
        assert "BLOCKERS" in full_report(_blocked())

    def test_tradeable_has_plan(self):
        assert "TRADE PLAN" in full_report(_sig())

    def test_has_separators(self):
        r = full_report(_sig())
        assert r.startswith("=") and r.endswith("=")

    def test_has_regime(self):
        assert "Regime:" in full_report(_sig())

    def test_has_decision(self):
        assert "Decision:" in full_report(_sig())

    def test_wait_has_guidance(self):
        assert "GUIDANCE" in full_report(_wait())


# ── Integration ──────────────────────────────────────────────────────


class TestIntegration:
    def test_bullish(self):
        h = headline(_sig(trade_action="BUY_CE"))
        assert "Buy Call" in h and "Wait" not in h

    def test_bearish(self):
        h = headline(_sig(direction="BEARISH", trade_action="BUY_PE"))
        assert "Buy Put" in h

    def test_wait_not_blocked(self):
        s = _wait()
        assert s.trade_action == "WAIT" and not s.blocked

    def test_all_regimes(self):
        regimes = [
            "panic",
            "high_volatility",
            "bullish",
            "bearish",
            "range_bound",
            "neutral",
            "put_supported",
            "call_dominated",
        ]
        for r in regimes:
            report = full_report(_sig(market_regime=r))
            assert isinstance(report, str) and len(report) > 50

    def test_wait_vs_blocked_distinct(self):
        w = _wait()
        b = _blocked()
        assert w.trade_action != b.trade_action
        assert w.blocked != b.blocked
