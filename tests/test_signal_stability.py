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
