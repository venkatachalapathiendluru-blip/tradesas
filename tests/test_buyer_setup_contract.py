"""Contracts for the canonical buyer-facing adaptor.

These tests assert mapping and provenance only. They do not exercise strategy
selection, execution, broker APIs, or any pricing fallback.
"""

from marketdata.buyer_setup import PROVENANCE_VALUES, build_buyer_setup, option_provenance


def _cache(source="upstox"):
    return {
        "source": source,
        "data_source": source,
        "observed_at": "2026-09-14T09:30:00+05:30",
        "chain": {
            "23650": {
                "ce": 101.5,
                "ce_bid": 101.0,
                "ce_ask": 102.0,
                "ce_oi": 1200,
                "ce_chg_oi": 100,
                "ce_iv": 18.2,
                "ce_volume": 5000,
            }
        },
    }


def test_fresh_broker_cache_maps_quote_and_keeps_plan_separate():
    result = build_buyer_setup(
        index="NIFTY",
        spot=23640.0,
        direction="BULLISH",
        expiry="15-SEP-2026",
        dte=1,
        decision={"action_code": "BUY_CE", "conf_pct": 72},
        trade_plan={
            "side": "CE", "strike": 23650, "entry_lo": 98,
            "entry_hi": 104, "sl": 80, "t1": 125, "t2": 150,
        },
        cache_payload=_cache(),
        cache_age_seconds=5,
    )

    assert result["provenance"]["provenance"] == "FRESH_CACHE"
    assert result["option_market_data"]["option_ltp"] == 101.5
    assert result["trade_plan"]["entry_min"] == 98
    assert result["trade_plan"]["stop_loss"] == 80


def test_synthetic_or_stale_never_becomes_live_quote():
    for source, age, expected in (("synthetic", 0, "SYNTHETIC"), ("upstox", 61, "STALE_CACHE")):
        result = build_buyer_setup(
            index="NIFTY", option_side="CE", strike=23650,
            option_data=[], cache_payload=_cache(source), cache_age_seconds=age,
        )
        assert result["provenance"]["provenance"] == expected
        assert result["option_market_data"]["option_ltp"] is None
        assert result["option_market_data"]["bid"] is None


def test_missing_source_and_missing_values_stay_unknown():
    meta = option_provenance({}, None)
    assert meta["provenance"] == "UNKNOWN"
    assert meta["observed_at"] is None
    result = build_buyer_setup(index="NIFTY", cache_payload={}, cache_age_seconds=None)
    assert result["option_market_data"]["option_ltp"] is None
    assert result["trade_plan"]["entry_min"] is None


def test_contract_has_all_required_sections_and_fields():
    result = build_buyer_setup(index="NIFTY")
    assert set(result) == {"identity", "option_market_data", "trade_plan", "quality", "provenance", "limitations"}
    assert set(result["identity"]) == {
        "index", "spot", "market_regime", "direction", "option_side",
        "strike", "expiry", "dte",
        "signal_id", "instrument_key", "exchange_segment", "lot_size",
        "identity_source",
    }
    assert set(result["option_market_data"]) == {
        "option_ltp", "bid", "ask", "spread", "volume", "oi", "oi_change", "iv", "greeks",
    }
    assert set(result["trade_plan"]) == {
        "entry_min", "entry_max", "stop_loss", "target_1", "target_2",
        "target_3", "risk_reward", "quantity", "risk",
    }
    assert set(result["quality"]) == {
        "confidence", "trap_state", "confirmation_state", "invalidation", "decision",
    }
    assert set(result["provenance"]) == {
        "source", "observed_at", "age_seconds", "freshness", "provenance", "is_synthetic",
    }
    assert PROVENANCE_VALUES >= {
        "REAL_LIVE", "FRESH_CACHE", "STALE_CACHE", "HISTORICAL", "THEORETICAL",
        "ESTIMATED", "SYNTHETIC", "PLACEHOLDER", "UNKNOWN",
    }


def test_direct_broker_snapshot_is_real_live_not_cache_label():
    meta = option_provenance(
        {"source": "upstox", "observed_at": "2026-09-14T09:30:00+05:30"},
        age_seconds=0,
        direct=True,
    )
    assert meta["provenance"] == "REAL_LIVE"
    assert meta["is_synthetic"] is False


def test_buyer_setup_contains_plans_but_no_broker_actuals_or_pnl():
    result = build_buyer_setup(
        index="NIFTY",
        trade_plan={"entry_lo": 100, "sl": 80, "t1": 125, "quantity": 65},
    )
    assert result["trade_plan"]["entry_min"] == 100
    assert result["trade_plan"]["quantity"] == 65
    assert all(
        field not in result
        for field in (
            "broker_order_id", "broker_order_state", "actual_fill_quantity",
            "actual_fill_price", "actual_exit_quantity", "actual_exit_price", "pnl",
        )
    )


def test_unknown_and_non_live_provenance_are_not_execution_eligible():
    for source in ("", "historical", "theoretical", "estimated", "placeholder"):
        meta = option_provenance({"source": source}, age_seconds=0)
        assert meta["provenance"] in PROVENANCE_VALUES
        assert meta["provenance"] not in {"REAL_LIVE", "FRESH_CACHE"}


def test_master_plan_mapping_does_not_recalculate_levels():
    plan = {"side": "PE", "strike": 23500, "entry_lo": 110, "entry_hi": 120,
            "sl": 90, "t1": 150, "t2": 190, "t3": None, "rr": None}
    result = build_buyer_setup(index="NIFTY", trade_plan=plan)
    assert result["identity"]["strike"] == 23500
    assert result["trade_plan"] == {
        "entry_min": 110, "entry_max": 120, "stop_loss": 90,
        "target_1": 150, "target_2": 190, "target_3": None,
        "risk_reward": None, "quantity": None, "risk": None,
    }


def test_surfaces_consume_buyer_setup_for_plan_fields():
    war_room = open("marketdata/templates/marketdata/unified_setup.html").read()
    option_chain = open("optionchain/views.py").read()
    assert "buyer_setup.trade_plan.entry_min" in war_room
    assert "buyer_setup.trade_plan.stop_loss" in war_room
    assert '"buyer_setup": buyer_setup' in option_chain
    assert "sl = round(ltp * 0.75" not in option_chain


class _FakeSignal:
    """Minimal source-signal placeholder with persisted identity fields."""

    def __init__(self, pk=11, expiry="18-SEP-2026", instrument_key="NSE_FO|99999",
                 exchange_segment="NSE_FO", lot_size=65):
        self.pk = pk
        self.expiry = expiry
        self.instrument_key = instrument_key
        self.exchange_segment = exchange_segment
        self.lot_size = lot_size


def test_source_signal_owns_identity_block():
    result = build_buyer_setup(
        index="NIFTY",
        trade_plan={"side": "CE", "strike": 23650},
        expiry="25-SEP-2026",  # browser selection — must NOT override
        cache_payload=_cache(),
        cache_age_seconds=5,
        source_signal=_FakeSignal(),
    )
    ident = result["identity"]
    assert ident["signal_id"] == 11
    assert ident["expiry"] == "18-SEP-2026"          # source expiry wins
    assert ident["instrument_key"] == "NSE_FO|99999"
    assert ident["exchange_segment"] == "NSE_FO"
    assert ident["lot_size"] == 65
    assert ident["identity_source"] == "SOURCE_SIGNAL"


def test_source_signal_unknown_identity_stays_absent():
    result = build_buyer_setup(
        index="NIFTY",
        trade_plan={"side": "CE", "strike": 23650},
        cache_payload={},
        cache_age_seconds=None,
        source_signal=_FakeSignal(instrument_key="", exchange_segment="", lot_size=None),
    )
    ident = result["identity"]
    assert ident["signal_id"] == 11
    assert ident["instrument_key"] is None           # not fabricated
    assert ident["exchange_segment"] is None
    assert ident["lot_size"] is None
    assert ident["identity_source"] == "SOURCE_SIGNAL"


def test_no_source_signal_reports_unavailable_without_nearest_expiry_lookup():
    result = build_buyer_setup(index="NIFTY", cache_payload={}, cache_age_seconds=None)
    ident = result["identity"]
    assert ident["signal_id"] is None
    assert ident["instrument_key"] is None
    assert ident["identity_source"] == "UNAVAILABLE"


def test_cache_quote_key_used_when_no_source_signal_but_accepted_quote_exists():
    cache = {
        "source": "upstox",
        "data_source": "upstox",
        "observed_at": "2026-09-14T09:30:00+05:30",
        "expiry": "15-SEP-2026",
        "chain": {"23650": {"ce": 101.5, "call_instrument_key": "NSE_FO|46341"}},
    }
    result = build_buyer_setup(
        index="NIFTY", trade_plan={"side": "CE", "strike": 23650},
        cache_payload=cache, cache_age_seconds=5,
    )
    ident = result["identity"]
    assert ident["instrument_key"] == "NSE_FO|46341"
    assert ident["exchange_segment"] == "NSE_FO"
    assert ident["identity_source"] == "ACCEPTED_QUOTE"
