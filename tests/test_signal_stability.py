from optionchain import data_cache


def setup_function():
    data_cache._cache["NIFTY"] = None
    data_cache._signal_switch_state.clear()


def _signal(side="CE", confidence=60, premium=100):
    return {
        "direction": side,
        "trade_permission": f"BUY_{side}" if side in ("CE", "PE") else "WAIT",
        "confidence": confidence,
        "premium": premium,
        "sl": round(premium * 0.6, 2),
        "t1": round(premium * 1.5, 2),
        "t2": round(premium * 2.0, 2),
    }


def test_stabilize_accepts_first_signal():
    sig = data_cache._stabilize_signal("NIFTY", _signal("CE", 60), 25000, 101, 99)

    assert sig["direction"] == "CE"
    assert sig["signal_locked"] is False


def test_stabilize_holds_single_weak_flip_and_refreshes_premium():
    data_cache._cache["NIFTY"] = {"signal": _signal("CE", 60, 100)}

    sig = data_cache._stabilize_signal("NIFTY", _signal("PE", 62, 90), 25000, 110, 95)

    assert sig["direction"] == "CE"
    assert sig["raw_direction"] == "PE"
    assert sig["signal_locked"] is True
    assert sig["premium"] == 110
    assert sig["sl"] == round(110 * 0.80, 2)  # 20% SL as per _refresh_signal_prices


def test_stabilize_accepts_flip_after_repeated_confirmations():
    data_cache._cache["NIFTY"] = {"signal": _signal("CE", 60)}

    for _ in range(data_cache.SIGNAL_SWITCH_CONFIRMATIONS - 1):
        sig = data_cache._stabilize_signal("NIFTY", _signal("PE", 62), 25000, 110, 95)
        assert sig["direction"] == "CE"

    sig = data_cache._stabilize_signal("NIFTY", _signal("PE", 62), 25000, 110, 95)

    assert sig["direction"] == "PE"
    assert sig["signal_locked"] is False


def test_stabilize_accepts_materially_stronger_flip_immediately():
    data_cache._cache["NIFTY"] = {"signal": _signal("CE", 55)}

    sig = data_cache._stabilize_signal("NIFTY", _signal("PE", 72), 25000, 110, 95)

    assert sig["direction"] == "PE"
    assert sig["signal_locked"] is False


def test_signal_levels_helper_returns_sl_t1_t2():
    from optionchain.signal_engine_v2 import signal_levels

    lvl = signal_levels(100)
    assert lvl == {"sl": 80.0, "t1": 140.0, "t2": 180.0}

    lvl0 = signal_levels(0)
    assert lvl0 == {"sl": 0, "t1": 0, "t2": 0}


def test_compute_signal_v2_uses_shared_levels():
    """compute_signal_v2 output must match signal_levels (no drift)."""
    from optionchain.signal_engine_v2 import compute_signal_v2, signal_levels

    sig = compute_signal_v2(
        spot=25000,
        atm=25000,
        pcr=0.95,
        vix=14,
        step=50,
        chain_map={},
        max_pain=25000,
        expiry="",
        index="NIFTY",
        atm_ce=101,
        atm_pe=99,
        ce_wall=25200,
        pe_wall=24800,
    )
    assert sig["direction"] in ("CE", "PE", "WAIT")
    if sig["direction"] != "WAIT" and sig["premium"]:
        expected = signal_levels(sig["premium"])
        assert sig["sl"] == expected["sl"]
        assert sig["t1"] == expected["t1"]
        assert sig["t2"] == expected["t2"]
