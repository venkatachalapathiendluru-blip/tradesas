"""Swing brief log: only the 3 PM plan is recorded, never pre-market or on holidays."""
import datetime
from unittest.mock import patch

import pytest
import pytz

from marketdata.models import NightPlanLog
from marketdata.views import _save_night_plan_log

IST = pytz.timezone("Asia/Kolkata")
PLAN = {"direction_bias": "MILD_BEARISH", "trade_permission": "BUY_PE", "confidence": 55,
        "spot": 22600, "trade": {"strike": 22600, "side": "PE", "entry_lo": 100,
                                 "entry_hi": 105, "sl": 80, "t1": 130}}


class _RealDtMeta(type):
    # Keep real datetimes passing isinstance(x, datetime.datetime) while patched,
    # or Django's DateTimeField truncates them to naive midnight.
    def __instancecheck__(cls, obj):
        return isinstance(obj, _REAL_DATETIME)


_REAL_DATETIME = datetime.datetime


def _at(y, m, d, hh, mm):
    class _DT(datetime.datetime, metaclass=_RealDtMeta):
        @classmethod
        def now(cls, tz=None):
            return IST.localize(datetime.datetime(y, m, d, hh, mm))
    return patch("datetime.datetime", _DT)


@pytest.mark.django_db
@pytest.mark.parametrize("when,force,saved", [
    ((2026, 10, 7, 6, 30), False, False),    # pre-market view
    ((2026, 10, 7, 12, 0), False, False),    # intraday view
    ((2026, 10, 7, 15, 10), False, True),    # entry window
    ((2026, 10, 7, 20, 0), False, False),    # evening view
    ((2026, 10, 7, 6, 30), True, True),      # the 3 PM task always writes
    ((2026, 10, 2, 15, 10), True, False),    # Gandhi Jayanti holiday
])
def test_save_window(when, force, saved):
    # conftest forces every day open; restore a real holiday check here.
    def closed(day=None):
        return "market closed (Gandhi Jayanti)" if day == datetime.date(2026, 10, 2) else ""

    with _at(*when), patch("marketdata.holidays.closed_day_reason", closed):
        _save_night_plan_log(PLAN, "NIFTY", force=force)
    assert NightPlanLog.objects.filter(index="NIFTY").exists() is saved
