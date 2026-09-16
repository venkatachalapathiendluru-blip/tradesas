"""Focused contracts for the screenshot-driven War Room audit fixes."""

from datetime import date
from pathlib import Path

from fastapi_app import schemas
from fastapi_app.routers import realtime
from marketdata import execution_engine


def test_dte_is_derived_from_selected_expiry(monkeypatch):
    monkeypatch.setattr(execution_engine.timezone, "localdate", lambda: date(2026, 9, 8))

    assert execution_engine._dte_from_expiry("08-SEP-2026", "NIFTY") == 0
    assert execution_engine._dte_from_expiry("15-SEP-2026", "NIFTY") == 7
    assert execution_engine._dte_from_expiry("10-SEP-2026", "SENSEX") == 2
    assert execution_engine._dte_from_expiry("10-SEP-2026", "BANKNIFTY") == 2


def test_signal_history_preserves_unknown_pnl():
    item = schemas.SignalHistoryItem(pnl_pct=None)

    assert item.pnl_pct is None
    assert item.model_dump()["pnl_pct"] is None


def test_phase2_unavailable_is_explicit(monkeypatch):
    monkeypatch.setattr(
        realtime,
        "_phase2_payload",
        lambda index, data, sig_raw: {
            "phase2_unavailable": True,
            "entry_state": "UNAVAILABLE",
        },
    )

    signal = realtime._signal_schema("NIFTY", {"direction": "WAIT"}, {})

    assert signal.phase2_unavailable is True
    assert signal.entry_state == "UNAVAILABLE"


def test_dte_template_does_not_replace_expiry_day_zero():
    template = Path("marketdata/templates/marketdata/unified_setup.html").read_text()

    assert 'data-val="{{ dte }}"' in template
    assert 'id="ai-dte">{{ dte }}</div>' in template


def test_signal_log_label_matches_its_two_dataset_scopes():
    template = Path("marketdata/templates/marketdata/unified_setup.html").read_text()
    views = Path("marketdata/views.py").read_text()

    assert "Closed trend" in template
    assert "Trend WR" in template
    assert 'strategy_source="TREND"' in views
    assert "generated_at__date=_today" in views
