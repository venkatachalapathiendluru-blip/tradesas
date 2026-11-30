"""
Durable contract-identity fallback for AutoTrade-executable signals.

A signal's expiry + instrument_key normally come from the live option-chain
cache. When that cache is stale or absent (feed outage, DNS failure, Upstox
token not yet re-authenticated for the morning), signals were being saved with
``expiry``/``instrument_key`` empty. ``autotrade.tasks.execute_auto_trade``
fail-closes on unknown contracts, so those signals could never trade — and
``accounts.tasks.resolve_signal_outcomes`` could never score them either. On
2026-10-06 every secondary signal was saved that way.

``autotrade.services.instrument_lookup.resolve_contract_identity`` resolves the
identity from the daily-refreshed ``UpstoxInstrumentCache`` instead, which is
local DB state and so survives the network outages that cost the live cache
its identity.

The guard rail: a ``synthetic`` chain is a Black-Scholes estimate produced
because no genuine quote existed. Its premium does not belong to a real
tradable contract, so attaching a live instrument key would send a fabricated
price toward a live order. Those signals must stay fail-closed.
"""
import pytest
from datetime import date, timedelta

from autotrade.models import UpstoxInstrumentCache
from autotrade.services.instrument_lookup import resolve_contract_identity
from marketdata.secondary_signal_tasks import _identity_from_cache


def _seed(index, strike, option_type, expiry, key, lot, exchange="NSE"):
    return UpstoxInstrumentCache.objects.create(
        name=index,
        strike=strike,
        instrument_type=option_type,
        expiry=expiry,
        instrument_key=key,
        lot_size=lot,
        exchange=exchange,
    )


@pytest.fixture
def next_expiry():
    from optionchain.services import _next_expiry

    return _next_expiry("NIFTY")


@pytest.mark.django_db
class TestResolveContractIdentity:
    def test_resolves_from_instrument_master(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        expiry, key, segment, lot = resolve_contract_identity("NIFTY", 22600, "CE")

        assert expiry == next_expiry
        assert key == "NSE_FO|44616"
        assert segment == "NSE_FO"
        assert lot == 65

    def test_pinned_expiry_is_matched_exactly(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)
        stale_expiry = next_expiry + timedelta(days=7)
        _seed("NIFTY", 22600, "CE", stale_expiry, "NSE_FO|99999", 65)

        expiry, key, _seg, _lot = resolve_contract_identity(
            "NIFTY", 22600, "CE", expiry=next_expiry
        )

        assert expiry == next_expiry
        assert key == "NSE_FO|44616"

    def test_put_side_resolves_the_put_contract(self, next_expiry):
        _seed("NIFTY", 22600, "PE", next_expiry, "NSE_FO|44617", 65)

        expiry, key, _seg, lot = resolve_contract_identity("NIFTY", 22600, "PE")

        assert expiry == next_expiry
        assert key == "NSE_FO|44617"
        assert lot == 65

    def test_index_name_is_case_insensitive(self):
        from optionchain.services import _next_expiry

        sensex_expiry = _next_expiry("SENSEX")
        _seed("SENSEX", 72600, "CE", sensex_expiry, "BSE_FO|889159", 20, "BSE")

        expiry, key, segment, lot = resolve_contract_identity("sensex", 72600, "CE")

        assert expiry == sensex_expiry
        assert key == "BSE_FO|889159"
        assert segment == "BSE_FO"
        assert lot == 20

    def test_synthetic_chain_is_never_given_a_tradeable_identity(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        result = resolve_contract_identity(
            "NIFTY", 22600, "CE", source="synthetic"
        )

        assert result == (None, "", "", None)

    def test_synthetic_check_is_case_insensitive(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        assert resolve_contract_identity(
            "NIFTY", 22600, "CE", source=" Synthetic "
        ) == (None, "", "", None)

    def test_unseeded_strike_fails_closed(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        result = resolve_contract_identity("NIFTY", 22650, "CE")

        assert result == (None, "", "", None)

    def test_unseeded_index_fails_closed(self):
        assert resolve_contract_identity("MIDCPNIFTY", 12800, "CE") == (
            None,
            "",
            "",
            None,
        )

    def test_empty_index_fails_closed_and_does_not_default_to_nifty(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        result = resolve_contract_identity("", 22600, "CE")

        assert result == (None, "", "", None)

    def test_pinned_expiry_fails_closed_when_master_has_no_row(self, next_expiry):
        result = resolve_contract_identity(
            "NIFTY", 22600, "CE", expiry=next_expiry
        )

        assert result == (None, "", "", None)

    def test_lot_size_falls_back_to_index_config_when_row_has_none(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 0)

        _expiry, _key, _seg, lot = resolve_contract_identity("NIFTY", 22600, "CE")

        assert lot == 65


@pytest.mark.django_db
class TestIdentityFromCacheFallback:
    def test_real_chain_but_empty_cache_falls_back_to_master(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        expiry, key, segment, lot = _identity_from_cache(
            "NIFTY", {"source": "upstox"}, 22600, "CE"
        )

        assert expiry == next_expiry
        assert key == "NSE_FO|44616"
        assert segment == "NSE_FO"
        assert lot == 65

    def test_synthetic_chain_gets_no_identity(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)

        expiry, key, segment, lot = _identity_from_cache(
            "NIFTY", {"source": "synthetic"}, 22600, "CE"
        )

        assert expiry is None
        assert key == ""
        assert segment == ""
        assert lot == 65

    def test_genuine_cached_identity_is_preferred_over_fallback(self, next_expiry):
        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|00000", 65)

        expiry, key, _segment, _lot = _identity_from_cache(
            "NIFTY",
            {
                "source": "upstox",
                "expiry": next_expiry.strftime("%d-%b-%Y"),
                "chain": {22600: {"call_instrument_key": "NSE_FO|11111"}},
            },
            22600,
            "CE",
        )

        assert key == "NSE_FO|11111"
        assert expiry == next_expiry

    def test_unseeded_contract_stays_unknown(self):
        expiry, key, segment, _lot = _identity_from_cache(
            "NIFTY", {"source": "upstox"}, 22600, "CE"
        )

        assert expiry is None
        assert key == ""
        assert segment == ""


class TestSyntheticChainHasNoIdentity:
    def test_synthetic_payload_rows_carry_no_instrument_key(self):
        from optionchain.services import _build_synthetic_chain

        rows, *_rest = _build_synthetic_chain("NIFTY", "13-OCT-2026")

        assert rows, "synthetic builder should still produce a chain to display"
        row = next((r for r in rows if 22600 in (r.get("strike"), r.get(22600))), None)
        if row is None:
            row = rows[0]
        assert row.get("call_instrument_key") in (None, ""), (
            "a synthetic quote must never advertise a tradeable instrument key"
        )


@pytest.mark.django_db
class TestViewSavePathIdentity:
    """The daily-setup view saves SCALP/OCCHAIN/SMARTMONEY/VOLPROFILE/NIGHTPLAN/
    HARMONICS rows itself; those rows must carry the same identity as the
    Celery path (2026-10-05..09 they were saved blank and stuck PENDING)."""

    def test_view_identity_resolves_from_master(self, next_expiry, monkeypatch):
        from optionchain import data_cache
        from marketdata.views import _view_signal_identity

        _seed("NIFTY", 22600, "PE", next_expiry, "NSE_FO|44617", 65)
        monkeypatch.setattr(data_cache, "get", lambda idx: {"source": "upstox"})

        ident = _view_signal_identity("NIFTY", 22600, "PE")

        assert ident == {
            "expiry": next_expiry,
            "instrument_key": "NSE_FO|44617",
            "exchange_segment": "NSE_FO",
            "lot_size": 65,
        }

    def test_view_identity_stays_fail_closed_on_synthetic(self, next_expiry, monkeypatch):
        from optionchain import data_cache
        from marketdata.views import _view_signal_identity

        _seed("NIFTY", 22600, "CE", next_expiry, "NSE_FO|44616", 65)
        monkeypatch.setattr(data_cache, "get", lambda idx: {"source": "synthetic"})

        ident = _view_signal_identity("NIFTY", 22600, "CE")

        assert ident["expiry"] is None
        assert ident["instrument_key"] == ""

    def test_every_view_tradesignal_create_carries_identity(self):
        import re
        from pathlib import Path

        src = Path(__file__).resolve().parents[1].joinpath("marketdata", "views.py").read_text()
        for m in re.finditer(r'strategy_source="(SCALP|SMARTMONEY|VOLPROFILE|NIGHTPLAN|HARMONICS)",\n\s+reason=', src):
            tail = src[m.end(): m.end() + 200]
            assert "_view_signal_identity(" in tail, f"{m.group(1)} view save lacks identity"
        assert '_view_signal_identity(index, _oc_strike2, _oc_side2)' in src
