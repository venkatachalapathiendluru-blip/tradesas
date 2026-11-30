"""Focused tests for the canonical expiry calendar + DTE reconciliation.

Covers marketdata.expiry_calendar (single source of truth) plus the
delegation from the former live implementations (optionchain.services /
execution_engine) that now route through it. All date math is pinned via the
``today`` parameter so the suite is deterministic on any run date.
"""

import os
import unittest
from datetime import date, datetime
from unittest.mock import patch

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")

from marketdata import expiry_calendar as ec  # noqa: E402


def _django_setup():
    import django

    if not django.apps.apps.ready:
        django.setup()


class TestExpiryWeekdayFrequency(unittest.TestCase):
    """Rules per index (SEBI Oct 2024)."""

    def test_weekday_map(self):
        # NIFTY weekly Tue, SENSEX weekly Thu, BANKNIFTY monthly last Tue
        self.assertEqual(ec.expiry_weekday("NIFTY"), 1)
        self.assertEqual(ec.expiry_weekday("SENSEX"), 3)
        self.assertEqual(ec.expiry_weekday("BANKNIFTY"), 1)

    def test_frequency_map(self):
        self.assertEqual(ec.expiry_frequency("NIFTY"), "weekly")
        self.assertEqual(ec.expiry_frequency("SENSEX"), "weekly")
        self.assertEqual(ec.expiry_frequency("BANKNIFTY"), "monthly")

    def test_case_insensitive(self):
        self.assertEqual(ec.expiry_weekday("nifty"), 1)
        self.assertEqual(ec.expiry_frequency("sensex"), "weekly")

    def test_unknown_index_defaults(self):
        # Long-standing legacy behaviour: EXPIRY_WEEKDAY.get(idx, 1) — an
        # unknown index behaves like NIFTY (weekly Tuesday). Deterministic.
        self.assertEqual(ec.expiry_weekday("MIDCPNIFTY"), 1)
        self.assertEqual(ec.expiry_frequency("MIDCPNIFTY"), "weekly")


class TestCalendarHelpers(unittest.TestCase):
    def test_is_nse_holiday(self):
        self.assertFalse(ec.is_nse_holiday(date(2026, 9, 10)))  # Thu, not holiday
        self.assertTrue(ec.is_nse_holiday(date(2026, 9, 12)))  # Sat
        self.assertTrue(ec.is_nse_holiday(date(2026, 9, 13)))  # Sun
        self.assertTrue(ec.is_nse_holiday(date(2026, 10, 2)))  # Gandhi Jayanti
        self.assertFalse(ec.is_trading_day(date(2026, 10, 2)))
        self.assertTrue(ec.is_trading_day(date(2026, 9, 10)))

    def test_prev_trading_day(self):
        # Sat/Sun roll back to Friday
        self.assertEqual(ec.prev_trading_day(date(2026, 9, 12)), date(2026, 9, 11))
        self.assertEqual(ec.prev_trading_day(date(2026, 9, 13)), date(2026, 9, 11))
        # Already a trading day is unchanged
        self.assertEqual(ec.prev_trading_day(date(2026, 9, 10)), date(2026, 9, 10))

    def test_last_weekday_of_month_holiday_adjusted(self):
        # Last Tuesday of Sep 2026 = Sep 29 (Sep 30 is a Wednesday)
        self.assertEqual(ec.last_weekday_of_month(2026, 9, weekday=1), date(2026, 9, 29))
        # Last Thursday of Oct 2026 = Oct 29
        self.assertEqual(ec.last_weekday_of_month(2026, 10, weekday=3), date(2026, 10, 29))


class TestNextExpiryWeekly(unittest.TestCase):
    # Reference day: Thu 2026-09-10 (weekday 3)
    T = date(2026, 9, 10)

    def test_nifty_next_tuesday(self):
        self.assertEqual(ec.next_expiry("NIFTY", today=self.T), date(2026, 9, 15))

    def test_nifty_expiry_day_is_today(self):
        exp = date(2026, 9, 15)  # Tuesday
        self.assertEqual(ec.next_expiry("NIFTY", today=exp), exp)

    def test_nifty_n_after_expiry_day(self):
        # Next-next expiry from Tue Sep 15 is Tue Sep 22
        self.assertEqual(ec.next_expiry("NIFTY", n=1, today=date(2026, 9, 15)), date(2026, 9, 22))

    def test_day_after_expiry(self):
        # Wed Sep 16 -> next Tuesday Sep 22
        self.assertEqual(ec.next_expiry("NIFTY", today=date(2026, 9, 16)), date(2026, 9, 22))

    def test_weekend_rollover(self):
        # Sat/Sun -> next Tuesday
        self.assertEqual(ec.next_expiry("NIFTY", today=date(2026, 9, 12)), date(2026, 9, 15))
        self.assertEqual(ec.next_expiry("NIFTY", today=date(2026, 9, 13)), date(2026, 9, 15))

    def test_sensex_next_thursday(self):
        self.assertEqual(ec.next_expiry("SENSEX", today=self.T), self.T)  # today is Thu
        self.assertEqual(ec.next_expiry("SENSEX", today=date(2026, 9, 11)), date(2026, 9, 17))

    def test_holiday_rollback_nifty(self):
        # Tue 2026-11-10 is Diwali Balipratipada holiday -> previous trading day
        self.assertEqual(ec.next_expiry("NIFTY", today=date(2026, 11, 6)), date(2026, 11, 9))

    def test_on_the_holiday_expiry_day_itself_next_week_is_nearest(self):
        # Tue 2026-11-10 is a holiday: its contract expired Mon 9 Nov. Asked ON
        # the 10th, the nearest live expiry is the 17th, never the past 9th.
        self.assertEqual(ec.next_expiry("NIFTY", today=date(2026, 11, 10)), date(2026, 11, 17))
        # 24 Nov is a holiday too → its contract expires Mon 23 Nov.
        self.assertEqual(ec.next_expiry("NIFTY", 1, today=date(2026, 11, 10)), date(2026, 11, 23))

    def test_holiday_rollback_sensex(self):
        # Thu 2026-01-15 is Maharashtra Municipal Election holiday -> Wed Jan 14
        self.assertEqual(ec.next_expiry("SENSEX", today=date(2026, 1, 9)), date(2026, 1, 14))

    def test_expiry_list(self):
        lst = ec.expiry_list("NIFTY", today=self.T)
        self.assertEqual(len(lst), 4)
        self.assertEqual(lst[0], "15-SEP-2026")
        self.assertEqual(lst, [ec.expiry_str(d) for d in
                               [ec.next_expiry("NIFTY", n=n, today=self.T)
                                for n in range(4)]])


class TestNextExpiryMonthly(unittest.TestCase):
    """BANKNIFTY — monthly-only, last Tuesday (SEBI Oct 2024)."""

    def test_next_banknifty(self):
        # Last Tue of Sep 2026 is Sep 29 (not Sep 30)
        self.assertEqual(ec.next_expiry("BANKNIFTY", today=date(2026, 9, 10)), date(2026, 9, 29))

    def test_banknifty_expiry_day(self):
        self.assertEqual(ec.next_expiry("BANKNIFTY", today=date(2026, 9, 29)), date(2026, 9, 29))

    def test_banknifty_day_after_expiry_rolls_month(self):
        # Sep 30 -> next month's last Tuesday (Oct 27)
        self.assertEqual(ec.next_expiry("BANKNIFTY", today=date(2026, 9, 30)), date(2026, 10, 27))

    def test_banknifty_n_after_expiry(self):
        self.assertEqual(ec.next_expiry("BANKNIFTY", n=1, today=date(2026, 9, 29)), date(2026, 10, 27))

    def test_banknifty_holiday_rolls_to_prev_trading_day(self):
        # Tue 2026-12-29 is last Tuesday of Dec 2026 and... not a holiday.
        self.assertEqual(ec.next_expiry("BANKNIFTY", today=date(2026, 12, 1)), date(2026, 12, 29))

    def test_banknifty_list(self):
        lst = ec.expiry_list("BANKNIFTY", today=date(2026, 9, 10))
        self.assertEqual(lst, ["29-SEP-2026", "27-OCT-2026", "23-NOV-2026", "29-DEC-2026"])


class TestDte(unittest.TestCase):
    T = date(2026, 9, 10)

    def test_calendar_day_dte(self):
        self.assertEqual(ec.dte_to_expiry(date(2026, 9, 15), today=self.T), 5)
        self.assertEqual(ec.dte_from_expiry("22-SEP-2026", today=self.T), 12)

    def test_expiry_day_is_zero(self):
        self.assertEqual(ec.dte_from_expiry("10-SEP-2026", today=self.T), 0)

    def test_past_expiry_floor_zero(self):
        self.assertEqual(ec.dte_from_expiry("03-SEP-2026", today=self.T), 0)

    def test_banknifty_dte(self):
        self.assertEqual(ec.dte_from_expiry("29-SEP-2026", today=self.T), 19)

    def test_invalid_expiry_returns_none(self):
        self.assertIsNone(ec.dte_from_expiry("", today=self.T))
        self.assertIsNone(ec.dte_from_expiry("BOGUS", today=self.T))
        self.assertIsNone(ec.dte_from_expiry(None, today=self.T))
        self.assertIsNone(ec.dte_from_expiry("10-SEP-26", today=self.T))

    def test_accepts_date_and_datetime(self):
        self.assertEqual(ec.dte_from_expiry(date(2026, 9, 22), today=self.T), 12)
        self.assertEqual(
            ec.dte_from_expiry(datetime(2026, 9, 22, 9, 15), today=self.T), 12
        )

    def test_fallback_dte(self):
        # Thu Sep 10: NIFTY Tue in 5 days; SENSEX (Thursdays) next week
        self.assertEqual(ec.fallback_dte("NIFTY", today=self.T), 5)
        self.assertEqual(ec.fallback_dte("SENSEX", today=self.T), 7)
        # Monday Sep 14: NIFTY Tue tomorrow
        self.assertEqual(ec.fallback_dte("NIFTY", today=date(2026, 9, 14)), 1)


class TestLivePathDelegation(unittest.TestCase):
    """The former live implementations must now route through the canonical
    module and keep their public signatures/behaviour."""

    @classmethod
    def setUpClass(cls):
        _django_setup()
        from optionchain import services as _svc
        from optionchain import data_cache as _dc

        cls.svc = _svc
        cls.dc = _dc

    def test_holiday_set_single_copy(self):
        self.assertIs(self.svc._NSE_HOLIDAYS, ec.NSE_HOLIDAYS)
        self.assertIs(self.dc._NSE_HOLIDAYS, ec.NSE_HOLIDAYS)
        self.assertEqual(self.svc.EXPIRY_WEEKDAY, ec.EXPIRY_WEEKDAY)

    def test_services_next_expiry_matches_canonical(self):
        t = date(2026, 9, 10)
        for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            self.assertEqual(
                self.svc._next_expiry(idx, from_date=t), ec.next_expiry(idx, today=t)
            )
        # from_date keyword compatibility (used by accounts.tasks backfill)
        self.assertEqual(
            self.svc._next_expiry("NIFTY", from_date=date(2026, 11, 6)),
            date(2026, 11, 9),
        )

    def test_services_expiry_list_matches_canonical(self):
        today = date.today()
        for idx in ("NIFTY", "SENSEX", "BANKNIFTY"):
            self.assertEqual(
                self.svc._expiry_list(idx), ec.expiry_list(idx, today=today)
            )

    def test_services_trading_holiday_helpers(self):
        self.assertTrue(self.svc._is_trading_holiday(date(2026, 10, 2)))
        self.assertEqual(self.svc._prev_trading_day(date(2026, 9, 12)), date(2026, 9, 11))
        self.assertEqual(
            self.svc._last_tuesday_of_month(2026, 9), ec.last_weekday_of_month(2026, 9, 1)
        )

    def test_execution_engine_dte_parity(self):
        _django_setup()
        from marketdata.execution_engine import _dte_from_expiry

        # Reproduces the war-room audit contract (pinned to localdate 2026-09-08)
        with patch(
                "marketdata.execution_engine.timezone.localdate",
                return_value=date(2026, 9, 8),
        ):
            self.assertEqual(_dte_from_expiry("08-SEP-2026", "NIFTY"), 0)
            self.assertEqual(_dte_from_expiry("15-SEP-2026", "NIFTY"), 7)
            self.assertEqual(_dte_from_expiry("10-SEP-2026", "SENSEX"), 2)
            self.assertEqual(_dte_from_expiry("10-SEP-2026", "BANKNIFTY"), 2)
        # Unparseable -> the documented fallback (next scheduled weekday DTE)
        with patch(
                "marketdata.execution_engine.timezone.localdate",
                return_value=date(2026, 9, 8),
        ):
            self.assertEqual(_dte_from_expiry("", "NIFTY"), ec.fallback_dte("NIFTY", today=date(2026, 9, 8)))


if __name__ == "__main__":
    unittest.main()