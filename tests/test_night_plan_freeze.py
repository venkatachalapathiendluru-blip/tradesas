"""Swing Brief plan stays frozen from the close until the next session (2026-10-11).

The old 20h TTL expired on Saturday, so weekend views recomputed from whichever
option-chain source answered (PCR 1.13 → 1.27 with no market open).
"""
import datetime

import pytest
import pytz

from marketdata import night_engine as ne

IST = pytz.timezone("Asia/Kolkata")
pytestmark = [pytest.mark.real_calendar, pytest.mark.django_db]


def _at(d, h, m):
    return IST.localize(datetime.datetime(2026, 10, d, h, m))


def test_session_tag_points_at_last_close_until_next_session():
    assert ne._freeze_state(_at(9, 15, 20)) == (True, "2026-10-09")      # Fri in session
    assert ne._freeze_state(_at(9, 20, 0)) == (False, "2026-10-09")      # Fri night
    assert ne._freeze_state(_at(11, 4, 37)) == (False, "2026-10-09")     # Sunday
    assert ne._freeze_state(_at(12, 8, 0)) == (False, "2026-10-09")      # Mon pre-open
    assert ne._freeze_state(_at(12, 10, 0)) == (True, "2026-10-12")      # Mon session


def test_holiday_weekday_is_not_a_session():
    # 2026-10-02 Gandhi Jayanti (Friday): the plan of Thu 01 Oct stays current
    assert ne._freeze_state(_at(2, 11, 0)) == (False, "2026-10-01")


def test_only_the_current_sessions_copy_is_served():
    fri = {"pcr": 1.13, "frozen_session": "2026-10-09"}
    assert ne._valid_frozen(fri, "2026-10-09") is fri
    assert ne._valid_frozen(fri, "2026-10-12") is None
    assert ne._valid_frozen({"pcr": 1.0}, "2026-10-09") is not None     # legacy untagged copy
    assert ne._valid_frozen(None, "2026-10-09") is None


def test_ttl_outlasts_a_long_weekend():
    assert ne.FROZEN_PLAN_TTL >= 4 * 24 * 3600
