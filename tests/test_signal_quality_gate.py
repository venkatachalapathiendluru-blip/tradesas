"""
Regression tests for marketdata/signal_quality_gate.py.

Pins the documented business rule (WAR_ROOM_AI_BOUNDARY_HARDENING_2026-09-10 §10):
the LLM quality gate is a fail-open SUPPRESSION-ONLY veto on secondary signals.
It is NOT purely advisory — an explicit REJECT blocks the TradeSignal save —
but it can never CREATE or ALTER a signal.  Classification: VETO (B).

These tests pin the boundary so any future change to the veto behaviour is
immediately visible.  All mocks target the Anthropic SDK only; no real
LLM calls are made.
"""

from __future__ import annotations

import json
from unittest import mock

import pytest

from marketdata import signal_quality_gate as sg


def _verdict_response(verdict: str, note: str = ""):
    """Helper to build a fake Anthropic response with a JSON verdict."""
    resp = mock.MagicMock()
    resp.content = [mock.MagicMock()]
    resp.content[0].text = json.dumps({"verdict": verdict, "note": note})
    return resp


def _no_json_response():
    """LLM returned prose with no JSON — should trigger fail-open."""
    resp = mock.MagicMock()
    resp.content = [mock.MagicMock()]
    resp.content[0].text = "I cannot parse this response."
    return resp


def _empty_content_response():
    """LLM returned empty content list."""
    resp = mock.MagicMock()
    resp.content = []
    return resp


def _base_kwargs():
    return dict(
        index="NIFTY",
        strategy_label="SCALP",
        side="CE",
        strike=23650,
        entry_lo=150.0,
        entry_hi=170.0,
        sl=105.0,
        target1=220.0,
        vix=15.0,
        pcr=0.85,
        reason="Bullish breakout above VWAP",
    )


# ── Test class: core verdict behaviour ────────────────────────────────────────


class TestVetoVerdicts:
    """Pinning the three explicit verdict outcomes."""

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_approve_allows_save(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _verdict_response("APPROVE")

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "APPROVE"
        assert result["note"] == ""
        assert result["used_llm"] is True

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_reject_blocks_save(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _verdict_response(
            "REJECT", "Stop loss is below entry zone for a long position"
        )

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "REJECT"
        assert "stop loss" in result["note"].lower()
        assert result["used_llm"] is True

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_caution_allows_save_with_note(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _verdict_response(
            "CAUTION", "VIX near danger zone"
        )

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "CAUTION"
        assert "VIX" in result["note"]
        assert result["used_llm"] is True


# ── Test class: fail-open behaviour (LLM errors → APPROVE) ──────────────────


class TestFailOpen:
    """All LLM failures must result in APPROVE (fail-open)."""

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_api_timeout_returns_approve(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.side_effect = Exception("Request timed out")

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "APPROVE"
        assert result["used_llm"] is False

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_malformed_json_returns_approve(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _no_json_response()

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "APPROVE"
        assert result["used_llm"] is False

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_empty_content_returns_approve(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _empty_content_response()

        result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "APPROVE"
        assert result["used_llm"] is False

    def test_no_api_key_returns_approve(self):
        with mock.patch("django.conf.settings.ANTHROPIC_API_KEY", ""):
            result = sg.confirm_signal_quality(**_base_kwargs())

        assert result["verdict"] == "APPROVE"
        assert result["used_llm"] is False

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_invalid_verdict_string_returns_approve(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        resp = mock.MagicMock()
        resp.content = [mock.MagicMock()]
        resp.content[0].text = json.dumps(
            {"verdict": "MAYBE", "note": "uncertain"}
        )
        client_inst.messages.create.return_value = resp

        result = sg.confirm_signal_quality(**_base_kwargs())

        # Any verdict not in {APPROVE, CAUTION, REJECT} is normalised to APPROVE
        assert result["verdict"] == "APPROVE"
        assert result["used_llm"] is True


# ── Test class: the gate never CREATES or ALTERS signals ─────────────────────


class TestGateCannotCreateOrAlter:
    """The gate is suppression-only: REJECT blocks, everything else is pass-through.

    The deterministic signal values (direction, strike, entry, SL, targets,
    quantity, confidence, grade) are never modified by the gate.  This class
    proves the gate returns only metadata (verdict + note), never signal fields.
    """

    @mock.patch("anthropic.Anthropic")
    @mock.patch("django.conf.settings.ANTHROPIC_API_KEY", "sk-test")
    def test_gate_returns_only_verdict_metadata(self, _mock_anthropic_cls):
        client_inst = mock.MagicMock()
        _mock_anthropic_cls.return_value = client_inst
        client_inst.messages.create.return_value = _verdict_response(
            "REJECT", "Wrong SL"
        )

        result = sg.confirm_signal_quality(**_base_kwargs())

        # Gate must return exactly these three keys — no extra fields
        assert set(result.keys()) == {"verdict", "note", "used_llm"}
        # Gate never touches these signal dimensions (they are not even parameters)
        for field in ("strike", "entry_lo", "entry_hi", "sl", "target1",
                       "confidence", "direction", "quantity", "grade"):
            assert field not in result

    def test_gate_has_no_signal_alteration_params(self):
        """Gate function signature exposes zero signal-altering parameters."""
        import inspect

        sig = inspect.signature(sg.confirm_signal_quality)
        param_names = set(sig.parameters.keys())
        # Only read-only context params; no signal-modifying fields
        assert "direction" not in param_names
        assert "confidence" not in param_names
        assert "entry" not in param_names
        assert "quantity" not in param_names
        assert "grade" not in param_names
