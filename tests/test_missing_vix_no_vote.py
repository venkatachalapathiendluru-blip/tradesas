"""Missing India VIX casts no vote (2026-10-15, owner-approved "fix all safely").

When there is no current VIX reading the callers default VIX to 15.0, which
sat inside existing bands and turned "no data" into evidence:
  chain signal (signal_engine_v2._assess_vix)   15 → BULLISH 0.5 vote
  unified signal (marketdata.signal_engine)     15 → +0.3 bullish component
  master engine IV-rank sub-signal              15 → IV rank 31 % → BULLISH vote
  Quick Scalp score                             15 → "calm, OK" +1 point
Now each is neutral / not scored when VIX is unavailable. With a current
reading nothing changes (thresholds untouched). Also: logged dispatch skips,
Events page month parameter, 0DTE live VIX.
"""
import logging
from types import SimpleNamespace
from unittest import mock

import pytest


# ── chain signal (optionchain.signal_engine_v2) ─────────────────────────────

def _v2(**kw):
    from optionchain.signal_engine_v2 import compute_signal_v2

    return compute_signal_v2(spot=24000, atm=24000, pcr=1.0, vix=15.0, step=50, chain_map={},
                             index="NIFTY", hour=11, **kw)


def _vix_detail(res):
    return next(d for d in res["signal_details"] if d["name"] == "vix")


def test_chain_signal_vix_factor_is_neutral_when_unavailable():
    off = _v2(vix_available=False)
    assert _vix_detail(off)["bias"] == "NEUTRAL" and _vix_detail(off)["conf"] == 0.0


def test_chain_signal_unchanged_with_a_current_reading():
    assert _vix_detail(_v2())["bias"] == "BULLISH"          # existing "< 16 stable" band
    assert _v2() == _v2(vix_available=True)


# ── unified signal (marketdata.signal_engine) ───────────────────────────────

def test_unified_vix_component_neutral_when_unavailable():
    from marketdata.signal_engine import compute_signal

    on = compute_signal(spot=24000, vix=15.0, pcr=1.0, max_pain=0)
    off = compute_signal(spot=24000, vix=15.0, pcr=1.0, max_pain=0, vix_available=False)
    assert on.component_scores["vix"].score > 0
    assert off.component_scores["vix"].score == 0 and off.component_scores["vix"].bias == 0


# ── master engine ───────────────────────────────────────────────────────────

def _master(monkeypatch, **kw):
    from marketdata import master_signal_engine as mse
    from tests.ai_shadow_helpers import LIVE_DATA_BUILDERS, pinned_datetime_module
    from tests.test_ai_shadow_sensitivity import scenario_boundary_neutral

    for name in LIVE_DATA_BUILDERS:
        monkeypatch.setattr(mse, name, lambda *a, **k: None)
    monkeypatch.setattr(mse, "_is_market_hours", lambda: True)
    monkeypatch.setattr(mse, "dt", pinned_datetime_module())
    cs = scenario_boundary_neutral()
    return mse.compute_master_signal(
        cs["index"], cs["spot"], 15.0, cs["pcr"], None, None, None, None, cs["dte"],
        cs["atm_ce_ltp"], cs["atm_pe_ltp"], cs["step"], cs.get("net_flow"), cs["live_pct"], [],
        backtest_winrate=None, gift_nifty_change_pct=None, banknifty_change_pct=None, ema20=None,
        day_high=cs.get("day_high"), day_low=cs.get("day_low"), **kw)


def test_master_engine_drops_vix_votes_when_unavailable(monkeypatch):
    on = _master(monkeypatch)
    off = _master(monkeypatch, vix_available=False)
    on_names = {s["name"]: s for s in on["signals"]}
    off_names = {s["name"]: s for s in off["signals"]}
    assert "IV Rank" in on_names and on_names["IV Rank"]["bias"] == "BULLISH"
    assert "IV Rank" not in off_names
    assert off_names["India VIX"]["bias"] == "NEUTRAL" and off_names["India VIX"]["value"] == "N/A"
    assert off["net_score"] < on["net_score"]                 # the fabricated bullish vote is gone


# ── Quick Scalp ─────────────────────────────────────────────────────────────

def _scalp(**kw):
    from marketdata import scalp_engine

    # deterministic, offline: a clear +0.3 % 5-minute impulse reaches the scoring section
    with mock.patch.object(scalp_engine, "_short_term_pct", return_value=0.3):
        return scalp_engine.compute_scalp_signal(
            index="NIFTY", spot=24000, vix=15.0, pcr=1.0, live_pct=0.4, atm_ce_ltp=120,
            atm_pe_ltp=110, dte=3, ist_hour=10, ist_min=30, **kw)


def _vix_reason(sig):
    return next(r for r in sig["reasons"] if r["label"] == "VIX")


def test_scalp_does_not_score_missing_vix():
    on, off = _scalp(), _scalp(vix_available=False)
    assert _vix_reason(on)["met"] is True and _vix_reason(on)["pts"] == 1
    assert _vix_reason(off)["met"] is False and "unavailable" in _vix_reason(off)["detail"]
    assert off["score"] == on["score"] - 1


# ── dispatch skips are logged ───────────────────────────────────────────────

def _sig(**kw):
    base = dict(pk=9, strategy_source="SMARTMONEY", direction="CE", outcome="PENDING", expiry="2026-10-20",
                instrument_key="NSE_FO|1", reason="Smart Money 4/5", index="NIFTY", confidence="MEDIUM")
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.mark.engine_stage
def test_shadow_skip_is_logged(caplog):
    from autotrade.services import signal_sources as ss

    with caplog.at_level(logging.INFO, logger=ss.logger.name), \
         mock.patch("autotrade.services.engine_stage.allows", return_value=(False, "shadow — 1/30 graded")):
        assert ss.dispatch_opted_in_signal(_sig()) is False
    assert "SMARTMONEY TradeSignal:9 not dispatched — engine stage: shadow — 1/30 graded" in caplog.text


def test_duplicate_contract_skip_is_logged(caplog):
    from autotrade.services import signal_sources as ss

    with caplog.at_level(logging.INFO, logger=ss.logger.name):
        assert ss.dispatch_opted_in_signal(_sig(reason="[DUP-CONTRACT #439 SCALP] Smart Money")) is False
    assert "not dispatched — duplicate contract: DUP-CONTRACT #439 SCALP" in caplog.text


def test_missing_identity_skip_is_logged(caplog):
    from autotrade.services import signal_sources as ss

    with caplog.at_level(logging.INFO, logger=ss.logger.name):
        assert ss.dispatch_opted_in_signal(_sig(instrument_key="")) is False
    assert "no exact contract identity" in caplog.text


# ── Events page month parameter ─────────────────────────────────────────────

@pytest.mark.django_db
@pytest.mark.parametrize("month", ["2026-10", "abc", "99999999"])
def test_events_page_survives_bad_month(client, django_user_model, month):
    u = django_user_model.objects.create_user("evt_month", password="x")
    client.force_login(u)
    assert client.get(f"/events/?month={month}").status_code == 200


# ── 0DTE page prefers the current VIX over the daily DB row ─────────────────

@pytest.mark.django_db
def test_zero_dte_uses_live_vix_when_current(client, django_user_model):
    import datetime as dt

    from marketdata.models_indicators import VIXIndicator

    kw = {}
    for f in VIXIndicator._meta.fields:
        if f.primary_key or f.null or f.has_default() or getattr(f, "auto_now", False) \
                or getattr(f, "auto_now_add", False):
            continue
        it = f.get_internal_type()
        kw[f.name] = 0 if it in ("DecimalField", "FloatField", "IntegerField", "PositiveIntegerField") else (
            False if it == "BooleanField" else "x")
    kw.update(date=dt.date(2026, 9, 1), vix_value=19.9)
    VIXIndicator.objects.create(**kw)

    u = django_user_model.objects.create_user("zdte_vix", password="x")
    client.force_login(u)
    with mock.patch("optionchain.data_cache.get", return_value={"spot": 24000, "pcr": 1.0, "vix": 13.2}):
        resp = client.get("/marketdata/0dte/")
    assert resp.status_code == 200
    assert resp.context["vix"] == 13.2           # not the 19.9 daily row


def test_backtest_win_rate_is_context_never_a_direction_vote():
    """21 Oct 2026: the cache stores a fraction (0.472) but the builder read a
    percent, so every score carried a −5 BEARISH 'Only 0% win rate' vote."""
    from marketdata.master_signal_engine import _build_backtest_signal

    for wr in (0.0, 0.472, 0.70, 47.2, 70):
        s = _build_backtest_signal(wr)
        assert s["bias"] == "NEUTRAL" and s["score"] == 0 and s["weight"] == 0
    assert _build_backtest_signal(0.472)["value"] == "47%"
    assert _build_backtest_signal(None) is None


def test_weekly_backtest_does_not_cache_an_empty_run(monkeypatch):
    from unittest import mock

    from django.core.cache import cache

    from accounts import tasks

    cache.delete("backtest_wr_SENSEX")
    with mock.patch("marketdata.backtest_engine.run_backtest",
                    return_value={"total_trades": 0, "accuracy_pct": 0.0, "trades": []}), \
         mock.patch("marketdata.backtest_engine.save_backtest_result", return_value=None):
        tasks.run_all_backtests.run()
    assert cache.get("backtest_wr_SENSEX") is None
