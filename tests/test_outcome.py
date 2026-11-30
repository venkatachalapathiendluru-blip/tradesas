"""
MBIE P6 — historical outcome engine tests.

Covers:
  * target first, stop first, timeout
  * overlapping horizons (monotone consistency by construction)
  * timestamp boundaries (window end inclusive; EOD end; empty tail)
  * no future feature contamination (features frozen at T; outcome independent
    of bars before T)
  * probabilities + summary aggregation
  * reuse: premium path == optionchain.services._bs_price; DTE == _next_expiry
  * honest NO_VIX gap; DB-backed day table over a self-seeded corpus
"""
import json
from datetime import date, datetime, time, timedelta, timezone

import pytest

from mbie.outcome import (
    HORIZONS, HORIZON_EOD, EVENT_TARGET, EVENT_STOP, EVENT_TIMEOUT,
    decision_outcomes, decision_features, outcome_summary,
    outcome_table_for_day, _event_schedule, outcome_for_horizon,
    _minutes_between,
)
from mbie.reconstruction import ist_datetime

IST = timezone(timedelta(hours=5, minutes=30))


def _chronology(day="2026-07-01", n=25, start="09:15", step_min=5):
    base = ist_datetime(day, start + ":00")
    bars = []
    for k in range(n):
        ts = base + timedelta(minutes=k * step_min)
        bars.append({
            "sample_id": 1000 + k, "date": str(ts.date()),
            "hour": ts.strftime("%H:%M:%S"),
            "open": 100.0, "high": 100.0, "low": 100.0, "close": 100.0,
        })
    return bars


E, TARGET, STOP = 10.0, 13.5, 7.5   # entry, target=+35%, stop=-25%


def _decision(day="2026-07-01"):
    bars = _chronology(day)
    ts = ist_datetime(bars[4]["date"], bars[4]["hour"])
    tail = bars[5:]
    return bars, ts, tail


def _result(tail, prems, h, decision_time, ft, fs):
    """Slice (tail, premiums) to the horizon window (mirrors decision_outcomes)
    and evaluate. 5m/15m/30m/60m use minute boundaries; EOD uses the session
    tail unchanged."""
    hmin = {"5m": 5, "15m": 15, "30m": 30, "60m": 60, "EOD": None}[h]
    if hmin is not None:
        cut = 0
        for k in range(len(tail)):
            if _minutes_between(decision_time,
                                ist_datetime(tail[k]["date"], tail[k]["hour"])) <= hmin:
                cut = k + 1
            else:
                break
        tail, prems = tail[:cut], prems[:cut]
    return outcome_for_horizon(
        E, TARGET, STOP, tail, prems, decision_time, ft, fs, hmin, h,
    )


class TestEvents:
    def test_target_first(self):
        bars, ts, tail = _decision()
        prems = [E * 1.2, E * 1.4, E * 1.0]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r = _result(tail[:3], prems, "15m", ts, ft, fs)
        assert r["label"] == EVENT_TARGET
        assert r["time_to_target"] == 10
        assert r["time_to_stop"] is None
        assert r["return_pct"] == pytest.approx(40.0)
        assert r["mfe_pct"] == pytest.approx(40.0)
        assert r["mae_pct"] == pytest.approx(0.0)
        assert r["exit_premium"] == pytest.approx(14.0)
        assert r["window_bars"] == 3

    def test_stop_first(self):
        bars, ts, tail = _decision()
        prems = [E * 0.9, E * 0.7, E * 0.6]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r = _result(tail[:3], prems, "15m", ts, ft, fs)
        assert r["label"] == EVENT_STOP
        assert r["time_to_stop"] == 10
        assert r["time_to_target"] is None
        assert r["return_pct"] == pytest.approx(-30.0)
        assert r["mae_pct"] == pytest.approx(-40.0)  # window keeps falling to 0.6e

    def test_timeout_flat_window(self):
        bars, ts, tail = _decision()
        prems = [E * 1.1, E * 0.98, E * 1.02]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r = _result(tail[:3], prems, "60m", ts, ft, fs)
        assert r["label"] == EVENT_TIMEOUT
        assert r["time_to_target"] is None and r["time_to_stop"] is None
        assert r["return_pct"] == pytest.approx(2.0)      # exit at last premium
        assert r["mfe_pct"] == pytest.approx(10.0)
        assert r["mae_pct"] == pytest.approx(-2.0)

    def test_timeout_eod_matches_60m(self):
        bars, ts, tail = _decision()
        prems = [E * 1.1, E * 0.98, E * 1.02]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r60 = _result(tail[:3], prems, "60m", ts, ft, fs)
        rEOD = _result(tail[:3], prems, "EOD", ts, ft, fs)
        assert r60["label"] == EVENT_TIMEOUT and rEOD["label"] == EVENT_TIMEOUT
        assert r60["return_pct"] == rEOD["return_pct"]


class TestOverlappingHorizons:
    def test_5m_timeout_becomes_target_in_longer(self):
        # bar minutes: 5,10,15,20 ; target hits at minute 15
        bars, ts, tail = _decision()
        tail = tail[:4]
        prems = [E * 1.1, E * 0.95, E * 1.4, E * 0.6]
        ft, fs = _event_schedule(tail, prems, TARGET, STOP, ts)
        r5 = _result(tail, prems, "5m", ts, ft, fs)
        r15 = _result(tail, prems, "15m", ts, ft, fs)
        r30 = _result(tail, prems, "30m", ts, ft, fs)
        r60 = _result(tail, prems, "60m", ts, ft, fs)
        assert r5["label"] == EVENT_TIMEOUT and r5["return_pct"] == pytest.approx(10.0)
        for r in (r15, r30, r60):  # earliest event (target @15) consistent
            assert r["label"] == EVENT_TARGET
            assert r["time_to_target"] == 15
            assert r["return_pct"] == pytest.approx(40.0)
        # MAE deepens when the window widens to include the late stop bar
        assert r60["mae_pct"] == pytest.approx(-40.0)

    def test_stop_before_late_target_stays_stop(self):
        bars, ts, tail = _decision()
        tail = tail[:4]
        prems = [E * 0.9, E * 0.7, E * 1.5, E * 0.5]
        ft, fs = _event_schedule(tail, prems, TARGET, STOP, ts)
        r30 = _result(tail, prems, "30m", ts, ft, fs)
        assert r30["label"] == EVENT_STOP          # stop @10 precedes target @15
        assert r30["time_to_stop"] == 10
        assert r30["return_pct"] == pytest.approx(-30.0)

    def test_events_never_depend_on_horizon(self):
        bars, ts, tail = _decision()
        prems = [E * 1.2, E * 0.6, E * 1.6]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        assert ft == (15, E * 1.6)   # earliest events unchanged regardless of horizon
        assert fs == (10, E * 0.6)


class TestBoundaries:
    def test_horizon_end_boundary_is_inclusive(self):
        bars, ts, tail = _decision()
        prems = [E * 1.2, E * 1.3, E * 1.4]  # target exactly at minute 15 bar
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r15 = _result(tail[:3], prems, "15m", ts, ft, fs)
        r5 = _result(tail[:1], prems[:1], "5m", ts, ft, fs)
        assert r15["label"] == EVENT_TARGET and r15["time_to_target"] == 15
        assert r5["label"] == EVENT_TIMEOUT

    def test_eod_end_is_last_session_bar(self):
        bars, ts, tail = _decision()
        prems = [E * 1.2, E * 1.3, E * 1.5]
        ft, fs = _event_schedule(tail[:3], prems, TARGET, STOP, ts)
        r = _result(tail[:3], prems, "EOD", ts, ft, fs)
        assert r["label"] == EVENT_TARGET
        end = datetime.fromisoformat(r["window"]["end"])
        assert end == ist_datetime(tail[2]["date"], tail[2]["hour"])

    def test_decision_at_last_bar_empty_window(self):
        bars = _chronology(n=5)
        ts = ist_datetime(bars[4]["date"], bars[4]["hour"])
        tail = bars[5:]
        ft, fs = _event_schedule(tail, [], TARGET, STOP, ts)
        r = _result(tail, [], "EOD", ts, ft, fs)
        assert r["label"] == EVENT_TIMEOUT
        assert r["window_bars"] == 0
        assert r["return_pct"] == 0.0
        assert r["exit_premium"] == pytest.approx(E)


class TestNoFutureContamination:
    def test_decision_features_frozen_at_T(self):
        bars = _chronology(n=15)
        for k, b in enumerate(bars):
            b.update({"open": 99.0, "high": 101.0, "low": 98.0, "close": 100.0})
        feats_before = decision_features(bars, 5)
        assert feats_before["feature_time"] == ist_datetime("2026-07-01", bars[5]["hour"]).isoformat()
        for b in bars[6:]:
            b.update({"open": 500.0, "high": 600.0, "low": 400.0, "close": 550.0})
        bars.append({  # an extra future bar must not leak either
            "sample_id": 9999, "date": "2026-07-01", "hour": "15:31:00",
            "open": 900.0, "high": 900.0, "low": 900.0, "close": 900.0,
        })
        feats_after = decision_features(bars, 5)
        assert feats_after == feats_before

    def test_outcome_does_not_depend_on_bars_before_T(self):
        bars = _chronology(n=14)
        levels = {"entry": E, "target": TARGET, "stop": STOP}
        r1 = decision_outcomes(bars, 5, "SENSEX", "CE", vix=15.0, dte=5, levels=levels)
        for k in range(5):
            bars[k]["close"] = 1.0
            bars[k]["high"] = 1.0
            bars[k]["low"] = 1.0
        r2 = decision_outcomes(bars, 5, "SENSEX", "CE", vix=15.0, dte=5, levels=levels)
        assert [h["label"] for h in r1["horizons"]] == [h["label"] for h in r2["horizons"]]
        assert [h["window_bars"] for h in r1["horizons"]] == [h["window_bars"] for h in r2["horizons"]]

    def test_contract_separates_three_timestamps(self):
        r = decision_outcomes(_chronology(n=14), 5, "SENSEX", "CE", vix=15.0, dte=5)
        assert r["decision_time"] == r["feature_time"]  # frozen at T by design
        for h in r["horizons"]:
            assert set(h["window"]) >= {"start", "end"}
            assert h["window"]["start"] == r["decision_time"]
            assert h["window"]["end"] >= r["decision_time"]
            assert "label" in h and "return_pct" in h


class TestProbabilitiesAndReuse:
    def test_summary_probabilities(self):
        def rec(label):
            return {"horizons": [{"horizon": "15m", "label": label,
                                  "return_pct": 1.0, "mfe_pct": 2.0, "mae_pct": -0.5,
                                  "time_to_target": 5 if label == EVENT_TARGET else None,
                                  "time_to_stop": 8 if label == EVENT_STOP else None}]}
        rows = [rec(EVENT_TARGET), rec(EVENT_TARGET), rec(EVENT_STOP), rec(EVENT_TIMEOUT)]
        s = outcome_summary(rows, horizons=("15m",))
        assert s["15m"]["n"] == 4
        assert s["15m"]["target_probability"] == pytest.approx(0.5)
        assert s["15m"]["stop_probability"] == pytest.approx(0.25)
        assert s["15m"]["timeout_probability"] == pytest.approx(0.25)
        assert s["15m"]["target_count"] == 2

    def test_premium_reuses_bs_and_dte(self):
        from optionchain.services import _bs_price, RISK_FREE_RATE, _next_expiry
        from marketdata.models import get_index_config
        from mbie.outcome import _sigma, _premium_meta, resolve_dte

        bars = _chronology(n=10)
        # DTE mirrors _next_expiry exactly
        day = date.fromisoformat("2026-07-01")
        exp = _next_expiry("SENSEX", 0, from_date=day)
        assert resolve_dte("SENSEX", day) == max((exp - day).days, 0)

        dte = resolve_dte("SENSEX", day)
        meta = _premium_meta("SENSEX", bars, 5, "CE", vix=15.0, dte=dte)
        step = get_index_config("SENSEX")["strike_step"]
        spot = float(bars[5]["close"])
        K = round(spot / step) * step
        sigma = _sigma("SENSEX", 15.0, dte)
        ce, pe, _ = _bs_price(spot, K, max(dte, 0.5) / 365, RISK_FREE_RATE, sigma)
        assert meta["strike"] == K
        assert meta["dte"] == dte
        assert meta["entry_premium"] == pytest.approx(ce)


# ── DB-backed day table (self-seeded test DB) ────────────────────────────────


def _trending_bars(day, up=True, n=24, start=0.0):
    p = 100.0
    seq = []
    for i in range(n):
        move = (1 if up else -1) * (1.0 + i * 0.2)
        c = min(p + move, 1000.0) if up else max(p + move, 1.0)
        if c <= 1.0 and not up:
            c = 1.0
        seq.append((p, c, max(p, c) + 0.5, min(p, c) - 0.5))
        p = c
    bars = []
    base = ist_datetime(day, "09:15:00")
    for k, (o, c, h, l) in enumerate(seq):
        ts = base + timedelta(minutes=k * 5)
        bars.append({"sample_id": 5000 + k, "date": str(ts.date()),
                     "hour": ts.strftime("%H:%M:%S"),
                     "open": o, "high": h, "low": l, "close": c,
                     "volume": 0, "vix": 15.0, "pcr": 0.9})
    return bars


@pytest.fixture()
def seed_db(django_db_setup, django_db_blocker):
    from marketdata.models import MarketRecord

    with django_db_blocker.unblock():
        # Prior session: the leak-free VIX source.  An intraday decision may only
        # price its outcome path with a VIX that was published before T, so
        # outcome_table_for_day resolves strictly BEFORE the trading day.
        MarketRecord.objects.create(
            index="SENSEX", date=date(2026, 6, 30), hour=None, interval="1d",
            open="99", high="100", low="98", close="100", vix=15.0,
        )
        MarketRecord.objects.create(
            index="SENSEX", date=date(2026, 7, 1), hour=None, interval="1d",
            open="100", high="100", low="100", close="100", vix=15.0,
        )
        MarketRecord.objects.create(
            index="NIFTY", date=date(2026, 7, 1), hour=None, interval="1d",
            open="100", high="100", low="100", close="100", vix=None,
        )
        for b in _trending_bars("2026-07-01", up=True, n=20):
            MarketRecord.objects.create(
                index="SENSEX", date=date.fromisoformat(b["date"]), hour=b["hour"],
                interval="5m", open=b["open"], high=b["high"], low=b["low"],
                close=b["close"], volume=0, vix=b["vix"], pcr=b["pcr"],
            )
        # A prior recorded 5m session so the prior-day VIX row (2026-06-30)
        # corresponds to an actual recorded market session.  Without it the
        # engine truthfully reports NO_PRIOR_SESSION_CALENDAR.
        for b in _trending_bars("2026-06-30", up=True, n=6):
            MarketRecord.objects.create(
                index="SENSEX", date=date.fromisoformat(b["date"]), hour=b["hour"],
                interval="5m", open=b["open"], high=b["high"], low=b["low"],
                close=b["close"], volume=0, vix=b["vix"], pcr=b["pcr"],
            )
    yield
    with django_db_blocker.block():
        pass


@pytest.mark.django_db
def test_day_table_over_seeded_trend(seed_db):
    bars = _trending_bars("2026-07-01", up=True, n=20)
    tab = outcome_table_for_day("SENSEX", "2026-07-01", bars)
    assert tab["day"] == "2026-07-01"
    assert tab["decision_count"] == len(bars) - 5
    assert tab["data_gaps"] == []
    for h in ("5m", "15m", "30m", "60m", "EOD"):
        assert tab["summary"][h]["n"] == len(bars) - 5
    # an up-trending day must produce some TARGET_FIRST outcomes at EOD
    assert tab["summary"]["EOD"]["target_probability"] > 0.0
    assert json.loads(json.dumps(tab)) == tab  # JSON-serializable


@pytest.mark.django_db
def test_missing_vix_is_honest_gap(seed_db):
    bars = _trending_bars("2026-07-01", up=True, n=20)
    tab = outcome_table_for_day("NIFTY", "2026-07-01", bars)
    assert any(g["code"] == "NO_VIX" for g in tab["data_gaps"])
    assert tab["decision_count"] == 0
    assert tab["summary"]["EOD"]["n"] == 0
    assert tab["summary"]["EOD"]["target_probability"] is None
    r = decision_outcomes(bars, 5, "NIFTY", "CE", vix=None, dte=5)
    assert any(g["code"] == "NO_VIX" for g in r["data_gaps"])
    assert r["horizons"] == []