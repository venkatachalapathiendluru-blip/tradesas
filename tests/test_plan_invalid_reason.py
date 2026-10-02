"""War Room hero + strategy-card grid share one 'is this plan still actionable' rule."""

from unittest import mock

from marketdata.views import _plan_invalid_reason


def _ctx(spot=72837.0, pct=0.3, ema20=74514.0, ltp=224.55):
    return [
        mock.patch("autotrade.services.engine_weights.apply_weight_to_lots", return_value=(1, {})),
        mock.patch("optionchain.data_cache.get", return_value={
            "spot": spot, "change_pct": pct,
            "chain": {72800: {"ce": ltp, "pe": 250.0}},
        }),
        mock.patch("marketdata.views.cache.get", return_value=[{"c": 1}]),
        mock.patch("marketdata.night_engine._compute_technicals", return_value={"ema20": ema20}),
    ]


def _run(plan, **kw):
    ps = _ctx(**kw)
    for p in ps:
        p.start()
    try:
        return _plan_invalid_reason("SENSEX", plan)
    finally:
        for p in ps:
            p.stop()


PLAN = {"side": "CE", "strike": 72800, "sl": 234.4, "strategy_source": "NIGHTPLAN"}


def test_ce_against_daily_trend_is_invalid():
    assert "against daily trend" in _run(PLAN)


def test_big_intraday_move_overrides_trend_rule_but_sl_still_checked():
    assert "Stopped out" in _run(PLAN, pct=1.5)


def test_with_trend_live_plan_is_valid():
    assert _run(dict(PLAN, side="PE", sl=200.0)) is None


def test_disabled_engine_is_invalid():
    with mock.patch("autotrade.services.engine_weights.apply_weight_to_lots",
                    return_value=(0, {"reason": "0% over 11"})):
        assert "Engine paused" in _plan_invalid_reason("SENSEX", PLAN)
