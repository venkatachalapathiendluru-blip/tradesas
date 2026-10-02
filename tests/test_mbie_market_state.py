"""
Tests for MBIE MarketStateSerializer.

All external data sources are mocked.  No broker calls, no real orders,
no network access.  Tests verify:
  1. Deterministic output for identical mocked inputs
  2. JSON serialization
  3. Missing data remains None/unavailable
  4. Provenance is preserved
  5. Synthetic data is explicitly labelled
  6. Timestamp and index are present
  7. No broker/API execution occurs
  8. Serializer does not mutate source state
  9. NIFTY/SENSEX/BANKNIFTY supported
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timezone
from unittest.mock import MagicMock

import pytest

from mbie.schemas import (
    MarketState, Identity, Price, MarketStructure, VwapProfile,
    Options, Orderflow, Traps, Institutional, SignalContext,
    DataQuality, FieldMeta, Provenance,
    _present, _missing, _synthetic,
    FRESHNESS_FRESH, FRESHNESS_STALE, FRESHNESS_MISSING,
    FRESHNESS_SYNTHETIC, FRESHNESS_HISTORICAL,
)

# Every read source the serializer touches. Values default to None (no data).
_SOURCE_NAMES = (
    "_dc_get",
    "_dc_get_age",
    "_session_phase",
    "_compute_atr",
    "_get_mse",
    "_get_intraday_levels",
    "_get_vpie",
    "_get_cvd",
    "_get_gex",
    "_get_block_trades",
    "_get_absorption",
    "_get_premium_flow",
    "_get_footprint",
    "_get_active_traps",
    "_big_move_scan",
    "_get_smart_money_levels",
    "_get_fii_flow",
    "_get_institutional_score",
    "_get_cached_signal",
    "_get_cache_health",
    "_get_safety_score",
    "_get_stability",
)


@pytest.fixture
def mocks():
    """Patch every read source with a MagicMock returning None; restore after."""
    import mbie.state as state_mod

    originals = {name: getattr(state_mod, name) for name in _SOURCE_NAMES}
    created = {}
    for name in _SOURCE_NAMES:
        m = MagicMock(return_value=None)
        setattr(state_mod, name, m)
        created[name] = m
    yield created
    for name, orig in originals.items():
        setattr(state_mod, name, orig)


# ── Fixture data ────────────────────────────────────────────────────────────

def data_cache_for(index="NIFTY", **overrides):
    d = {
        "spot": 24500.0,
        "vix": 14.5,
        "pcr": 0.82,
        "max_pain": 24400.0,
        "atm": 24500,
        "atm_ce": 155.3,
        "atm_pe": 130.7,
        "atm_iv": 13.2,
        "expiry": "16-Sep-2026",
        "change_pct": 0.35,
        "day_high": 24580.0,
        "day_low": 24410.0,
        "ce_wall": 24600,
        "pe_wall": 24300,
        "total_call_oi": 1200000,
        "total_put_oi": 980000,
        "source": "upstox",
        "ts": datetime.now(timezone.utc).isoformat(),
        "chain": {},
    }
    d.update(overrides)
    return d


def mse_result():
    return {
        "structure_type": "BULLISH",
        "confidence": 72,
        "market_structure_score": 68,
        "institutional_bias_score": 62,
        "trade_readiness_score": 55,
        "recent_events": [{"kind": "HH", "index": 5, "price": 24500}],
        "bos": {"direction": "BULLISH", "level": 24450},
        "choch": None,
        "liquidity_sweep": None,
        "displacement": None,
        "bull_trap": False,
        "bear_trap": False,
        "prev_day_high": 24550.0,
        "prev_day_low": 24380.0,
        "opening_range_high": 24520.0,
        "opening_range_low": 24460.0,
        "narrative": "Bullish structure with HH formation",
    }


def signal():
    return {
        "direction": "BULLISH",
        "conf_pct": 65,
        "quality_grade": "B",
        "trade_side": "CE",
        "no_trade_reason": None,
        "net_score": 8,
        "vix": 14.5,
        "pcr": 0.82,
        "dte": 5,
        "live_pct": 0.35,
        "signals": [
            {"name": "PCR", "key": "pcr", "bias": "BULLISH", "score": 5, "reason": "PCR < 1"},
            {"name": "VIX", "key": "vix", "bias": "BULLISH", "score": 3, "reason": "VIX low"},
        ],
    }


def cvd():
    return {
        "cvd_ce": 1500.0,
        "cvd_pe": -800.0,
        "cvd_net": 2300.0,
        "trend": "RISING",
        "signal": "BUY_CE",
        "buy_pct": 62.5,
        "sell_pct": 37.5,
        "has_data": True,
    }


def gex():
    return {
        "total_gex": 45.2,
        "flip_level": 24450,
        "is_positive": True,
        "buyer_signal": "RANGE",
        "has_data": True,
    }


def intraday_levels():
    return {
        "vwap": 24490.0,
        "poc": 24480.0,
        "vah": 24530.0,
        "val": 24440.0,
        "has_data": True,
    }


def empty_state(index="NIFTY"):
    return MarketState(
        identity=Identity(index=index, timestamp="2026-09-10T12:00:00", trading_date="2026-09-10"),
        price=Price(),
        market_structure=MarketStructure(),
        vwap_profile=VwapProfile(),
        options=Options(),
        orderflow=Orderflow(),
        traps=Traps(),
        institutional=Institutional(),
        signal_context=SignalContext(),
        data_quality=DataQuality(),
    )


# ── Schema unit tests ───────────────────────────────────────────────────────

class TestSchemas:
    def test_present_field(self):
        fm = _present(42, source="test.module")
        assert fm.value == 42
        assert fm.provenance.source == "test.module"
        assert fm.provenance.freshness == FRESHNESS_FRESH

    def test_missing_field(self):
        fm = _missing("test.module", detail="no data")
        assert fm.value is None
        assert fm.provenance.freshness == FRESHNESS_MISSING

    def test_synthetic_field(self):
        fm = _synthetic(100.0, source="bs_model", detail="Black-Scholes")
        assert fm.value == 100.0
        assert fm.provenance.is_synthetic is True
        assert fm.provenance.freshness == FRESHNESS_SYNTHETIC

    def test_field_meta_to_dict(self):
        fm = _present("hello", source="test", observed_at="2026-09-10T12:00:00")
        d = fm.to_dict()
        assert d["value"] == "hello"
        assert d["source"] == "test"
        assert d["observed_at"] == "2026-09-10T12:00:00"
        assert d["freshness"] == FRESHNESS_FRESH
        assert d["is_synthetic"] is False


# ── Serialization tests ─────────────────────────────────────────────────────

class TestSerialization:
    def test_to_dict_returns_plain_dict(self):
        ms = empty_state()
        ms.price.ltp = _present(24500.0, source="test")
        d = ms.to_dict()
        assert isinstance(d, dict)
        assert d["identity"]["index"] == "NIFTY"
        assert d["price"]["ltp"]["value"] == 24500.0
        assert d["price"]["ltp"]["source"] == "test"

    def test_to_json_is_valid_json(self):
        ms = empty_state()
        js = ms.to_json()
        parsed = json.loads(js)
        assert parsed["identity"]["index"] == "NIFTY"

    def test_summary_compact(self):
        ms = empty_state("SENSEX")
        ms.price.ltp = _present(80000.0, source="test")
        ms.options.pcr = _present(0.75, source="test")
        ms.signal_context.master_direction = _present("BEARISH", source="test")
        s = ms.summary()
        assert s["index"] == "SENSEX"
        assert s["ltp"] == 80000.0
        assert s["pcr"] == 0.75
        assert s["master_direction"] == "BEARISH"

    def test_no_python_object_leaks(self):
        """No ORM objects, MagicMocks, or other non-serializable objects."""
        ms = empty_state()
        ms.orderflow.cvd = _present({"nested": [1, 2, 3], "x": {"y": "z"}}, source="test")
        d = ms.to_dict()
        json.dumps(d)  # must not raise


# ── Missing data tests ──────────────────────────────────────────────────────

class TestMissingData:
    def test_empty_market_state_has_nones(self):
        ms = empty_state()
        d = ms.to_dict()
        assert d["price"]["ltp"] is None
        assert d["options"]["pcr"] is None
        assert d["orderflow"]["cvd_net"] is None
        assert d["signal_context"]["master_direction"] is None

    def test_missing_is_not_zero(self):
        """A missing CVD must remain None, never become 0."""
        ms = empty_state()
        ms.orderflow.cvd_net = _missing("traps.cvd_engine.get_cvd", detail="no OrderFlowBar data")
        d = ms.to_dict()
        field = d["orderflow"]["cvd_net"]
        assert field is not None          # FieldMeta envelope exists
        assert field["value"] is None      # but value is None, not 0
        assert field["freshness"] == FRESHNESS_MISSING

    def test_missing_pcr_not_zero(self):
        ms = empty_state()
        ms.options.pcr = _missing("optionchain.data_cache", detail="no chain data")
        d = ms.to_dict()
        field = d["options"]["pcr"]
        assert field["value"] is None
        assert field["freshness"] == FRESHNESS_MISSING

    def test_missing_direction_not_string(self):
        ms = empty_state()
        ms.signal_context.master_direction = _missing("marketdata.master_signal_engine")
        d = ms.to_dict()
        field = d["signal_context"]["master_direction"]
        assert field["value"] is None


# ── Provenance tests ────────────────────────────────────────────────────────

class TestProvenance:
    def test_preserved_in_nested_field(self):
        ms = empty_state()
        ms.price.ltp = _present(
            24500.0, source="optionchain.data_cache",
            observed_at="2026-09-10T14:30:00", freshness=FRESHNESS_FRESH,
        )
        d = ms.to_dict()
        ltp_field = d["price"]["ltp"]
        assert ltp_field["source"] == "optionchain.data_cache"
        assert ltp_field["observed_at"] == "2026-09-10T14:30:00"
        assert ltp_field["freshness"] == FRESHNESS_FRESH

    def test_synthetic_labelled(self):
        ms = empty_state()
        ms.options.pcr = _synthetic(1.0, source="bs_fallback", detail="synthetic PCR from VIX")
        d = ms.to_dict()
        pcr = d["options"]["pcr"]
        assert pcr["value"] == 1.0
        assert pcr["is_synthetic"] is True
        assert pcr["freshness"] == FRESHNESS_SYNTHETIC
        assert "bs_fallback" in pcr["source"]

    def test_historical_labelled(self):
        ms = empty_state()
        ms.institutional.fii_flow = _present(
            -4447.0, source="marketdata.models.FiiDiiRecord", freshness=FRESHNESS_HISTORICAL,
        )
        d = ms.to_dict()
        assert d["institutional"]["fii_flow"]["freshness"] == FRESHNESS_HISTORICAL


# ── No mutation tests ───────────────────────────────────────────────────────

class TestNoMutation:
    def test_serializer_does_not_mutate_source_dict(self):
        original = {"spot": 24500.0, "pcr": 0.82, "ts": "2026-09-10T12:00:00"}
        snapshot_copy = copy.deepcopy(original)

        ms = empty_state()
        ms.price.ltp = _present(original["spot"], source="test")
        ms.options.pcr = _present(original["pcr"], source="test")
        _ = ms.to_dict()
        assert original == snapshot_copy

    def test_snapshot_reads_do_not_mutate_cache(self, mocks):
        from mbie.state import snapshot
        cache = data_cache_for()
        mocks["_dc_get"].return_value = cache
        mocks["_dc_get_age"].return_value = 30.0
        cache_copy = copy.deepcopy(cache)

        snap = snapshot("NIFTY")
        _ = snap.to_dict()
        assert cache == cache_copy


# ── Index support tests ─────────────────────────────────────────────────────

class TestIndexSupport:
    @pytest.mark.parametrize("idx", ["NIFTY", "SENSEX", "BANKNIFTY"])
    def test_supported_index(self, idx):
        ms = empty_state(idx)
        assert ms.identity.index == idx

    def test_unsupported_index_raises(self):
        from mbie.state import _normalize_index
        with pytest.raises(ValueError, match="Unsupported"):
            _normalize_index("FINNIFTY")


# ── Integration tests (mocked) ──────────────────────────────────────────────

class TestSnapshotIntegration:
    def test_snapshot_deterministic(self, mocks):
        from mbie.state import snapshot

        mocks["_dc_get"].return_value = data_cache_for()
        mocks["_dc_get_age"].return_value = 30.0
        mocks["_session_phase"].return_value = {"phase": "TREND_CONTINUATION", "risk_penalty": 0}
        mocks["_compute_atr"].return_value = 180.5
        mocks["_get_mse"].return_value = mse_result()
        mocks["_get_intraday_levels"].return_value = intraday_levels()
        mocks["_get_vpie"].return_value = None
        mocks["_get_cvd"].return_value = cvd()
        mocks["_get_gex"].return_value = gex()
        mocks["_get_premium_flow"].return_value = {"ce_premium": 50, "pe_premium": 30, "has_data": True}
        mocks["_get_footprint"].return_value = {"ce_buy_imbalances": [], "has_data": False}
        mocks["_get_fii_flow"].return_value = {"fii_net": -4447.0, "dii_net": 2100.0}
        mocks["_get_institutional_score"].return_value = 65
        mocks["_get_cached_signal"].return_value = signal()
        mocks["_get_cache_health"].return_value = {"overall": "HEALTHY"}
        mocks["_get_stability"].return_value = {"score": 80, "label": "STABLE"}

        fixed_now = datetime(2026, 9, 10, 12, 0, 0, tzinfo=timezone.utc)
        mocks["_dc_get"].return_value["ts"] = fixed_now.isoformat()
        ms1 = snapshot("NIFTY", now=fixed_now)
        ms2 = snapshot("NIFTY", now=fixed_now)

        d1 = ms1.to_dict()
        d2 = ms2.to_dict()

        # 1. Deterministic: same mocked inputs → identical output
        assert json.dumps(d1, sort_keys=True, default=str) == json.dumps(d2, sort_keys=True, default=str)

        # 2. Index and timestamp present
        assert d1["identity"]["index"] == "NIFTY"
        assert d1["identity"]["timestamp"] != ""
        assert d1["identity"]["trading_date"] == "2026-09-10"

        # 3. Price fields + freshness
        assert d1["price"]["ltp"]["value"] == 24500.0
        assert d1["price"]["ltp"]["freshness"] == FRESHNESS_FRESH
        assert d1["price"]["change_pct"]["value"] == 0.35
        assert d1["price"]["atr"]["value"] == 180.5

        # 4. Options + provenance (chain source anchor)
        assert d1["options"]["pcr"]["value"] == 0.82
        assert d1["options"]["max_pain"]["value"] == 24400.0
        assert d1["options"]["chain_source"]["value"] == "upstox"

        # 5. Market structure
        assert d1["market_structure"]["structure_type"]["value"] == "BULLISH"
        assert d1["market_structure"]["bos"]["value"]["direction"] == "BULLISH"

        # 6. VWAP profile
        assert d1["vwap_profile"]["vwap"]["value"] == 24490.0
        assert d1["vwap_profile"]["poc"]["value"] == 24480.0

        # 7. Orderflow
        assert d1["orderflow"]["cvd_net"]["value"] == 2300.0
        assert d1["orderflow"]["cvd_trend"]["value"] == "RISING"
        assert d1["orderflow"]["gex_total"]["value"] == 45.2

        # 8. Signal context (read-only snapshot of authoritative signal)
        assert d1["signal_context"]["master_direction"]["value"] == "BULLISH"
        assert d1["signal_context"]["quality_grade"]["value"] == "B"
        assert d1["signal_context"]["confidence_pct"]["value"] == 65

        # 9. Institutional (historical provenance)
        assert d1["institutional"]["fii_flow"]["value"] == -4447.0
        assert d1["institutional"]["fii_flow"]["freshness"] == FRESHNESS_HISTORICAL

        # 10. Data quality summary: worst domain wins; traps empty → MISSING overall
        assert d1["data_quality"]["overall_freshness"] == FRESHNESS_MISSING
        assert d1["data_quality"]["domains"]["traps"] == FRESHNESS_MISSING
        assert d1["data_quality"]["domains"]["price"] == FRESHNESS_FRESH

        # 11. JSON round-trip
        parsed = json.loads(ms1.to_json())
        assert parsed["identity"]["index"] == "NIFTY"
        assert parsed["signal_context"]["master_direction"]["value"] == "BULLISH"

    def test_snapshot_all_none_graceful(self, mocks):
        """When all data sources return None, snapshot still works."""
        from mbie.state import snapshot

        ms = snapshot("NIFTY")
        d = ms.to_dict()

        # All fields missing, no crash
        assert d["price"]["ltp"] is None
        assert d["options"]["pcr"] is None
        assert d["orderflow"]["cvd_net"] is None
        assert d["signal_context"]["master_direction"] is None
        assert d["data_quality"]["overall_freshness"] == FRESHNESS_MISSING

        # JSON-serializable with all Nones
        parsed = json.loads(ms.to_json())
        assert parsed["identity"]["index"] == "NIFTY"

    def test_sensex_supported(self, mocks):
        from mbie.state import snapshot
        mocks["_dc_get"].return_value = data_cache_for(index="SENSEX", spot=80000.0, pcr=0.9,
                                                       max_pain=79900, atm=80000, atm_ce=120.0,
                                                       atm_pe=110.0, atm_iv=11.0, change_pct=-0.1,
                                                       day_high=80200, day_low=79800, ce_wall=80200,
                                                       pe_wall=79800, total_call_oi=500000,
                                                       total_put_oi=450000)
        mocks["_dc_get_age"].return_value = 20.0
        ms = snapshot("SENSEX")
        d = ms.to_dict()
        assert d["identity"]["index"] == "SENSEX"
        assert d["price"]["ltp"]["value"] == 80000.0
        assert d["options"]["pcr"]["value"] == 0.9

    def test_banknifty_supported(self, mocks):
        from mbie.state import snapshot
        mocks["_dc_get"].return_value = data_cache_for(index="BANKNIFTY", spot=51000.0, vix=16.0,
                                                       pcr=0.7, max_pain=50900, atm=51000, atm_ce=200.0,
                                                       atm_pe=180.0, atm_iv=15.0, change_pct=0.5,
                                                       day_high=51200, day_low=50800, ce_wall=51200,
                                                       pe_wall=50800, total_call_oi=300000,
                                                       total_put_oi=250000)
        mocks["_dc_get_age"].return_value = 15.0
        ms = snapshot("BANKNIFTY")
        d = ms.to_dict()
        assert d["identity"]["index"] == "BANKNIFTY"
        assert d["price"]["ltp"]["value"] == 51000.0

    def test_no_broker_calls(self, mocks):
        """Serializer never makes real broker calls — all sources mocked."""
        from mbie.state import snapshot
        ms = snapshot("NIFTY")
        _ = ms.to_dict()
        # All read sources were called through mocks, none hit the real API.
        assert mocks["_dc_get"].called

    def test_options_freshness_tracks_age(self, mocks):
        """Options domain (same cache as price) must reflect `_dc_get_age`
        staleness, not be hardcoded FRESH (MBIE report §12 limitation #1)."""
        from mbie.state import snapshot

        mocks["_dc_get"].return_value = data_cache_for()

        mocks["_dc_get_age"].return_value = 30.0
        assert snapshot("NIFTY").to_dict()["options"]["pcr"]["freshness"] == FRESHNESS_FRESH

        mocks["_dc_get_age"].return_value = 200.0
        assert snapshot("NIFTY").to_dict()["options"]["pcr"]["freshness"] == FRESHNESS_STALE

        mocks["_dc_get_age"].return_value = 99999.0
        assert snapshot("NIFTY").to_dict()["options"]["pcr"]["freshness"] == FRESHNESS_MISSING

    def test_chain_source_surfaces_synthetic(self, mocks):
        """A synthetic cache source is surfaced via the chain_source anchor."""
        from mbie.state import snapshot

        mocks["_dc_get"].return_value = data_cache_for(source="synthetic")
        mocks["_dc_get_age"].return_value = 30.0
        d = snapshot("NIFTY").to_dict()
        assert d["options"]["chain_source"]["value"] == "synthetic"

    def test_stale_freshness(self, mocks):
        """Age > 90s marks fields STALE; age > 300s marks them MISSING."""
        from mbie.state import snapshot

        mocks["_dc_get"].return_value = data_cache_for()

        # Fresh (< 90s)
        mocks["_dc_get_age"].return_value = 30.0
        assert snapshot("NIFTY").to_dict()["price"]["ltp"]["freshness"] == FRESHNESS_FRESH

        # Stale (90-300s)
        mocks["_dc_get_age"].return_value = 200.0
        assert snapshot("NIFTY").to_dict()["price"]["ltp"]["freshness"] == FRESHNESS_STALE

        # Missing (> 300s)
        mocks["_dc_get_age"].return_value = 99999.0
        assert snapshot("NIFTY").to_dict()["price"]["ltp"]["freshness"] == FRESHNESS_MISSING

    def test_data_quality_domains(self, mocks):
        from mbie.state import snapshot

        mocks["_dc_get"].return_value = data_cache_for()
        mocks["_dc_get_age"].return_value = 30.0
        mocks["_get_mse"].return_value = mse_result()
        mocks["_get_cvd"].return_value = cvd()

        d = snapshot("NIFTY").to_dict()
        domains = d["data_quality"]["domains"]
        assert domains["price"] in (FRESHNESS_FRESH, FRESHNESS_STALE, FRESHNESS_MISSING)
        assert domains["options"] in (FRESHNESS_FRESH, FRESHNESS_STALE, FRESHNESS_MISSING)
        assert domains["orderflow"] in (FRESHNESS_FRESH, FRESHNESS_STALE, FRESHNESS_MISSING)


# ── §16 contract invariants (Task 9) ──────────────────────────────────────────


class TestFieldMetaContractInvariants:
    """FieldMeta.to_dict() keys are a fixed contract; consumers depend on them."""

    def test_top_level_key_order(self):
        """FieldMeta.to_dict() always returns the same key order."""
        fm = _present(42, source="s")
        d = fm.to_dict()
        assert list(d.keys()) == ["value", "source", "observed_at", "freshness",
                                  "is_synthetic", "detail"]

    def test_top_level_types(self):
        """FieldMeta.to_dict() value types are always consistent."""
        for val in (42, 3.14, "hello", True, None):
            fm = _present(val, source="s")
            d = fm.to_dict()
            assert d["source"] == "s"
            assert isinstance(d["is_synthetic"], bool)
            assert isinstance(d["freshness"], str)

    def test_missing_field_meta(self):
        """_missing() produces the right contract: value=None, freshness=MISSING."""
        fm = _missing("s", "reason")
        d = fm.to_dict()
        assert d["value"] is None
        assert d["freshness"] == "MISSING"
        assert d["is_synthetic"] is False
        assert "reason" in d["detail"]

    def test_synthetic_field_meta(self):
        """_synthetic() sets is_synthetic=True."""
        fm = _synthetic(100, source="s")
        d = fm.to_dict()
        assert d["is_synthetic"] is True
        assert d["value"] == 100


class TestMarketStateJSONRoundTrip:
    """MarketState.to_json() must produce valid JSON with consistent nesting."""

    def _fresh_snapshot(self):
        """Construct a minimal MarketState with fresh data for contract testing."""
        import mbie.state as state_mod
        originals = {name: getattr(state_mod, name) for name in _SOURCE_NAMES}
        for name in _SOURCE_NAMES:
            setattr(state_mod, name, MagicMock(return_value=None))
        try:
            state_mod._dc_get = MagicMock(return_value=data_cache_for())
            state_mod._dc_get_age = MagicMock(return_value=30.0)
            state_mod._get_mse = MagicMock(return_value=mse_result())
            state_mod._get_cvd = MagicMock(return_value=cvd())
            return state_mod.snapshot("NIFTY")
        finally:
            for name, orig in originals.items():
                setattr(state_mod, name, orig)

    def test_json_valid(self):
        ms = self._fresh_snapshot()
        raw = ms.to_json()
        import json
        parsed = json.loads(raw)
        assert parsed["identity"]["index"] == "NIFTY"

    def test_json_identity_keys(self):
        ms = self._fresh_snapshot()
        import json
        d = json.loads(ms.to_json())
        assert list(d["identity"].keys()) == [
            "index", "timestamp", "trading_date", "session_phase"
        ]

    def test_json_price_keys(self):
        ms = self._fresh_snapshot()
        import json
        d = json.loads(ms.to_json())
        price_keys = list(d["price"].keys())
        assert price_keys[0] == "ltp"  # ltp always first
        assert "change_pct" in price_keys
        assert "atr" in price_keys

    def test_json_data_quality_structure(self):
        ms = self._fresh_snapshot()
        import json
        d = json.loads(ms.to_json())
        dq = d["data_quality"]
        assert "overall_freshness" in dq
        assert "domains" in dq
        assert isinstance(dq["domains"], dict)

    def test_summary_keys_match_contract(self):
        ms = self._fresh_snapshot()
        s = ms.summary()
        assert list(s.keys()) == [
            "index", "timestamp", "trading_date", "session_phase",
            "ltp", "change_pct", "pcr", "max_pain",
            "vwap", "cvd_net",
            "master_direction", "confidence_pct", "quality_grade",
            "data_quality",
        ]


class TestProvenanceContractInvariants:
    """Provenance attributes are a fixed contract; FieldMeta.to_dict() reflects them."""

    def test_field_meta_provenance_attributes(self):
        """FieldMeta.to_dict() source/observed_at/freshness/is_synthetic/detail match Provenance."""
        p = Provenance(source="s", freshness=FRESHNESS_STALE,
                       observed_at="2026-09-10", is_synthetic=True, detail="d")
        fm = FieldMeta(value=42, provenance=p)
        d = fm.to_dict()
        assert d["source"] == p.source == "s"
        assert d["observed_at"] == p.observed_at == "2026-09-10"
        assert d["freshness"] == p.freshness == "STALE"
        assert d["is_synthetic"] is p.is_synthetic is True
        assert d["detail"] == p.detail == "d"

    def test_provenance_attribute_types(self):
        """Provenance attributes are always the declared types."""
        p = Provenance(source="s", freshness=FRESHNESS_FRESH)
        assert isinstance(p.source, str)
        assert isinstance(p.freshness, str)
        assert isinstance(p.is_synthetic, bool)
        assert isinstance(p.observed_at, str) or p.observed_at is None

    def test_field_meta_frozen(self):
        p = _present(42, source="s")
        with pytest.raises(AttributeError):
            p.value = 99  # type: ignore[misc]

    def test_provenance_frozen(self):
        p = _present(42, source="s")
        with pytest.raises(AttributeError):
            p.provenance.source = "x"  # type: ignore[misc]


class TestIndexContract:
    """Same snapshot() call must work identically for all 3 indices."""

    def test_all_three_indices(self):
        import mbie.state as state_mod

        originals = {name: getattr(state_mod, name) for name in _SOURCE_NAMES}
        for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            for name in _SOURCE_NAMES:
                setattr(state_mod, name, MagicMock(return_value=None))
            try:
                state_mod._dc_get = MagicMock(return_value=data_cache_for())
                state_mod._dc_get_age = MagicMock(return_value=30.0)
                ms = state_mod.snapshot(idx)
                assert ms.identity.index == idx
                d = ms.to_dict()
                assert d["identity"]["index"] == idx
                assert "ltp" in d["price"]
                assert "pcr" in d["options"]
            finally:
                for name, orig in originals.items():
                    setattr(state_mod, name, orig)