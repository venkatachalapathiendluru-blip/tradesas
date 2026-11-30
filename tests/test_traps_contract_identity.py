"""Capture-time contract identity for the intraday tape (2026-09-18).

Verifies that future ``OrderFlowBar`` / ``OISnapshot`` captures persist the
exact expiry + instrument key supplied by the canonical option-chain cache,
and that absent provider identity is preserved as absent (never fabricated).
No provider calls; the cache is patched.
"""
from datetime import date
from unittest.mock import patch

import pytest

CE_KEY = "NSE_FO|42424"
PE_KEY = "NSE_FO|42425"


def _chain_row(**overrides):
    row = {
        "ce": 105.0,
        "pe": 95.0,
        "call_bid": 104.0,
        "call_ask": 106.0,
        "put_bid": 94.0,
        "put_ask": 96.0,
        "call_vol": 1000,
        "put_vol": 1200,
        "ce_oi": 5000,
        "pe_oi": 6000,
        "ce_iv": 14.5,
        "put_iv": 15.5,
        "expiry": "2026-09-22",
        "call_instrument_key": CE_KEY,
        "put_instrument_key": PE_KEY,
    }
    row.update(overrides)
    return row


def _payload(row, source="upstox"):
    return {"source": source, "spot": 23250.0, "chain": {23250: row}}


@pytest.mark.django_db
def test_orderflow_capture_persists_per_side_identity():
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    with patch("optionchain.data_cache.get", return_value=_payload(_chain_row())), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert capture_orderflow("NIFTY") == 2

    bars = {b.side: b for b in OrderFlowBar.objects.filter(index="NIFTY")}
    assert bars["CE"].expiry == date(2026, 9, 22)
    assert bars["CE"].instrument_key == CE_KEY
    assert bars["PE"].expiry == date(2026, 9, 22)
    assert bars["PE"].instrument_key == PE_KEY


@pytest.mark.django_db
def test_oisnapshot_capture_persists_both_side_keys():
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot

    with patch("optionchain.data_cache.get", return_value=_payload(_chain_row())), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert take_snapshot("NIFTY") == 1

    row = OISnapshot.objects.get(index="NIFTY")
    assert row.expiry == date(2026, 9, 22)
    assert row.call_instrument_key == CE_KEY
    assert row.put_instrument_key == PE_KEY
    # Legacy singular field stays unpopulated by capture (dual-sided row).
    assert row.instrument_key == ""


@pytest.mark.django_db
def test_capture_parses_canonical_ddmonyyyy_expiry():
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    with patch("optionchain.data_cache.get",
               return_value=_payload(_chain_row(expiry="22-SEP-2026"))), \
         patch("optionchain.data_cache.get_age", return_value=1):
        capture_orderflow("NIFTY")

    assert set(OrderFlowBar.objects.values_list("expiry", flat=True)) == {date(2026, 9, 22)}


@pytest.mark.django_db
def test_missing_identity_is_stored_absent_not_fabricated():
    from traps.cvd_engine import capture_orderflow
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot, OrderFlowBar

    row = _chain_row()
    for key in ("expiry", "call_instrument_key", "put_instrument_key"):
        row.pop(key)

    with patch("optionchain.data_cache.get", return_value=_payload(row)), \
         patch("optionchain.data_cache.get_age", return_value=1):
        capture_orderflow("NIFTY")
        take_snapshot("NIFTY")

    for bar in OrderFlowBar.objects.filter(index="NIFTY"):
        assert bar.expiry is None
        assert bar.instrument_key == ""
    oi = OISnapshot.objects.get(index="NIFTY")
    assert oi.expiry is None
    assert oi.call_instrument_key == ""
    assert oi.put_instrument_key == ""


@pytest.mark.django_db
def test_synthetic_source_is_rejected_without_identity_rows():
    from traps.cvd_engine import capture_orderflow
    from traps.oi_flow import take_snapshot
    from traps.models import OISnapshot, OrderFlowBar

    with patch("optionchain.data_cache.get",
               return_value=_payload(_chain_row(), source="synthetic")), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert capture_orderflow("NIFTY") == 0
        assert take_snapshot("NIFTY") == 0

    assert not OrderFlowBar.objects.exists()
    assert not OISnapshot.objects.exists()


@pytest.mark.django_db
def test_same_minute_dedup_survives_identity_capture():
    from traps.cvd_engine import capture_orderflow
    from traps.models import OrderFlowBar

    with patch("optionchain.data_cache.get", return_value=_payload(_chain_row())), \
         patch("optionchain.data_cache.get_age", return_value=1):
        assert capture_orderflow("NIFTY") == 2
        assert capture_orderflow("NIFTY") == 0

    assert OrderFlowBar.objects.filter(index="NIFTY").count() == 2
