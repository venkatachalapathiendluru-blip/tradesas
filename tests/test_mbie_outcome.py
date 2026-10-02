"""P6 outcome capability: ``mbie.outcome``.

Two audit findings are pinned here.

First, VIX lineage.  ``resolve_prior_day_vix`` returns the most recent 1d
row with a non-null VIX, which on the recorded dataset is 2026-09-11 while
the sessions run to 2026-09-25 -- so every decision was priced off a value
12-14 calendar days old.  A stale value is acceptable *if it is declared*;
these tests pin that it is.

Second, horizon capability.  Against a +35% / -25% barrier, the 5- and
15-minute horizons cannot reach either barrier in this corpus.  The engine
must say so rather than present an unreachable horizon as a measured one.
"""
from __future__ import annotations

import datetime

from django.test import TestCase

from marketdata.models import MarketRecord
from mbie.outcome import (
    EVENT_STOP,
    EVENT_TARGET,
    EVENT_TIMEOUT,
    classify_outcome,
    horizon_capability,
    prior_recorded_session,
    recorded_session_dates,
    resolve_day_vix,
    resolve_prior_day_vix,
    vix_provenance,
)
from tests.test_mbie_final_acceptance_remediation_2 import (
    RECORDED_DAYS,
    SEED_INDEX,
    _RecordedHistoryMixin,
)


class ClassifyOutcomeTests(TestCase):
    """One sanctioned rollup, and it must not invent a class."""

    def test_known_labels_map_to_the_canonical_vocabulary(self):
        for label, expected in (
            ("WIN", "WIN"),
            ("LOSS", "LOSS"),
            ("TIMEOUT", "TIMEOUT"),
            ("win", "WIN"),
            ("  Loss  ", "LOSS"),
        ):
            with self.subTest(label=label):
                self.assertEqual(classify_outcome(label), expected)

    def test_unknown_and_missing_labels_are_unknown(self):
        for label in (None, "", "SOMETHING_ELSE", 17):
            with self.subTest(label=label):
                self.assertEqual(classify_outcome(label), "UNKNOWN")


class VixProvenanceTests(_RecordedHistoryMixin, TestCase):
    """A stale VIX must be reported as stale, with its real source date.

    The source is the ``vix`` column on 1d ``MarketRecord`` rows -- *not* the
    ``VIXIndicator`` table, which is empty on this dataset.  The recorded
    5m sessions are seeded too, because the session calendar is what makes
    staleness detectable at all.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for day, value in (
            (datetime.date(2026, 9, 11), 12.29),
            (datetime.date(2026, 9, 10), 11.80),
        ):
            MarketRecord.objects.create(
                index=SEED_INDEX, date=day, hour=None, interval="1d",
                open=value, high=value, low=value, close=value,
                volume=0, vix=value,
            )

    def test_prior_close_resolves_to_a_strictly_earlier_session(self):
        day = datetime.date.fromisoformat(RECORDED_DAYS[1])
        self.assertEqual(resolve_prior_day_vix(SEED_INDEX, day), 12.29)
        prov = vix_provenance(SEED_INDEX, day)
        self.assertEqual(prov["vix_source_date"], "2026-09-11")
        self.assertLess(prov["vix_source_date"], str(day))

    def test_same_day_close_is_a_different_value_from_prior_close(self):
        """Audit #2 caught these two being confused; they must differ."""
        day = datetime.date(2026, 9, 11)
        self.assertEqual(resolve_day_vix(SEED_INDEX, day), 12.29)
        self.assertEqual(resolve_prior_day_vix(SEED_INDEX, day), 11.80)

    def test_staleness_is_declared_rather_than_implied(self):
        """The value is 13 days old and not the prior session.  Say so."""
        day = datetime.date.fromisoformat(RECORDED_DAYS[1])
        prov = vix_provenance(SEED_INDEX, day)
        self.assertEqual(prov["vix_used"], 12.29)
        self.assertEqual(prov["vix_source_date"], "2026-09-11")
        self.assertLess(prov["vix_source_date"], str(day))
        self.assertEqual(prov["vix_calendar_days_stale"], 13)
        self.assertEqual(prov["vix_immediate_prior_session"], RECORDED_DAYS[0])
        self.assertIs(prov["vix_is_prior_session"], False)
        self.assertEqual(prov["vix_gap_code"], "NO_PRIOR_SESSION_VIX")
        self.assertGreaterEqual(prov["vix_sessions_stale"], 1)

    def test_first_recorded_session_cannot_have_a_prior_session(self):
        """No calendar entry precedes the first day, so the engine must not
        claim the value is stale on a basis it cannot support."""
        day = datetime.date.fromisoformat(RECORDED_DAYS[0])
        prov = vix_provenance(SEED_INDEX, day)
        self.assertIsNone(prov["vix_is_prior_session"])
        self.assertEqual(prov["vix_gap_code"], "NO_PRIOR_SESSION_CALENDAR")

    def test_no_vix_at_all_is_reported_rather_than_substituted(self):
        # Pick a day before any 1d VIX row the database holds, so "missing" is
        # a fact about the data rather than about the date chosen.
        earliest = (
            MarketRecord.objects.filter(
                index=SEED_INDEX, interval="1d", vix__isnull=False
            )
            .order_by("date")
            .values_list("date", flat=True)
            .first()
        )
        empty = datetime.date.fromisoformat(str(earliest)) - datetime.timedelta(days=1)
        self.assertIsNone(resolve_prior_day_vix(SEED_INDEX, empty))
        self.assertIsNone(resolve_day_vix(SEED_INDEX, empty))
        prov = vix_provenance(SEED_INDEX, empty)
        self.assertIsNone(prov.get("vix_used"))
        self.assertIsNotNone(prov.get("vix_gap_code"))
        self.assertEqual(prov["vix_fetch_status"], "missing")


class HorizonCapabilityTests(TestCase):
    """A barrier no horizon can reach must be declared unreachable."""

    def _decisions(self, n=40):
        return [
            {
                "decision_bar_idx": i,
                "horizons": [
                    {"horizon": 5, "label": EVENT_TIMEOUT, "return_pct": 0.0},
                    {"horizon": "EOD", "label": EVENT_TIMEOUT, "return_pct": -1.0},
                ],
            }
            for i in range(n)
        ]

    def test_capability_reports_a_count_for_every_horizon(self):
        cap = horizon_capability(self._decisions())
        self.assertEqual(set(cap), {"5", "EOD"})
        for entry in cap.values():
            self.assertEqual(entry["decisions"], 40)
            self.assertIn("first_touch", entry)
            self.assertIn("unreachable_fraction", entry)

    def test_a_horizon_where_nothing_is_touched_is_flagged(self):
        cap = horizon_capability(self._decisions())
        for key in ("5", "EOD"):
            with self.subTest(horizon=key):
                self.assertIs(cap[key]["no_first_touch"], True)
                self.assertEqual(cap[key]["first_touch"], 0)

    def test_a_touched_horizon_is_not_flagged_unreachable(self):
        decisions = [{
            "decision_bar_idx": 0,
            "horizons": [
                {"horizon": 5, "label": EVENT_TARGET, "return_pct": 40.0},
                {"horizon": "EOD", "label": EVENT_STOP, "return_pct": -30.0},
            ],
        }]
        cap = horizon_capability(decisions)
        self.assertEqual(cap["5"]["first_touch"], 1)
        self.assertIs(cap["5"]["no_first_touch"], False)
        self.assertEqual(cap["EOD"]["first_touch"], 1)
        self.assertIs(cap["EOD"]["no_first_touch"], False)

    def test_empty_input_does_not_raise(self):
        self.assertIsInstance(horizon_capability([]), dict)
        self.assertIsInstance(horizon_capability(None), dict)


class RecordedSessionTests(_RecordedHistoryMixin, TestCase):
    def test_prior_session_walks_backwards(self):
        day = datetime.date.fromisoformat(RECORDED_DAYS[1])
        prev = prior_recorded_session(SEED_INDEX, day)
        self.assertEqual(str(prev), RECORDED_DAYS[0])

    def test_no_session_before_the_first_recorded_day(self):
        first = datetime.date.fromisoformat(RECORDED_DAYS[0])
        self.assertIsNone(prior_recorded_session(SEED_INDEX, first))

    def test_recorded_sessions_are_ordered_and_unique(self):
        days = [d for d in recorded_session_dates(SEED_INDEX) if d]
        self.assertTrue(days)
        as_text = [str(d) for d in days]
        self.assertEqual(len(as_text), len(set(as_text)))
        self.assertEqual(as_text, sorted(as_text))
