"""check_outcomes grades only predictions whose 15-min horizon just elapsed.

Outcomes are scored against the spot at evaluation time, so a stale backlog
or an off-session snapshot must stay ungraded instead of being scored
against an unrelated price.
"""

import datetime
from unittest import mock

import pytest

from optionchain import prediction_service as ps
from optionchain.models import PredictionSnapshot, SignalOutcome

UTC = datetime.timezone.utc
# Thu 2026-10-08 10:30 IST (a trading day)
NOW_SESSION = datetime.datetime(2026, 10, 8, 5, 0, tzinfo=UTC)
# Thu 2026-10-08 22:30 IST (after close)
NOW_NIGHT = datetime.datetime(2026, 10, 8, 17, 0, tzinfo=UTC)
# Sat 2026-10-10 10:30 IST
NOW_WEEKEND = datetime.datetime(2026, 10, 10, 5, 0, tzinfo=UTC)


def _snap(ts):
    s = PredictionSnapshot.objects.create(
        index_name="NIFTY", signal="BUY_CE", signal_bias="BULLISH",
        confidence=70, spot_price=25000, atm_strike=25000,
    )
    PredictionSnapshot.objects.filter(pk=s.pk).update(timestamp=ts)
    return s


def _run(now):
    ps._outcome_last_run = 0.0
    with mock.patch("django.utils.timezone.now", return_value=now):
        ps.check_outcomes(spot_getter=lambda idx: 25100.0)


def _graded(snap):
    return SignalOutcome.objects.filter(prediction=snap).exists()


@pytest.mark.django_db
def test_fresh_session_prediction_is_graded():
    snap = _snap(NOW_SESSION - datetime.timedelta(minutes=20))
    _run(NOW_SESSION)
    assert _graded(snap)
    assert SignalOutcome.objects.get(prediction=snap).result == "FAVORABLE"


@pytest.mark.django_db
def test_stale_backlog_is_not_graded():
    old = _snap(NOW_SESSION - datetime.timedelta(days=3))
    just_old = _snap(NOW_SESSION - datetime.timedelta(minutes=31))
    _run(NOW_SESSION)
    assert not _graded(old)
    assert not _graded(just_old)


@pytest.mark.django_db
def test_too_recent_prediction_waits():
    snap = _snap(NOW_SESSION - datetime.timedelta(minutes=5))
    _run(NOW_SESSION)
    assert not _graded(snap)


@pytest.mark.django_db
def test_off_session_snapshot_is_not_graded():
    snap = _snap(NOW_NIGHT - datetime.timedelta(minutes=20))
    _run(NOW_NIGHT)
    assert not _graded(snap)


@pytest.mark.django_db
def test_weekend_skips_grading():
    snap = _snap(NOW_WEEKEND - datetime.timedelta(minutes=20))
    _run(NOW_WEEKEND)
    assert not _graded(snap)
