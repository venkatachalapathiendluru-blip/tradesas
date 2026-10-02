"""P13 shadow capability: ``mbie.shadow``.

Audit #2's Blocker 3: ``similar_states_from_features`` identifies the target
bar by ``state_sample_id`` and emits no timestamp, so the observation layer
read ``state_timestamp`` only -- every persisted row carried
``state_timestamp=None`` and the constant event id ``"MBIE-SHADOW-"``, which
made distinct observations indistinguishable.  The per-match key was also
read as ``matched_dimensions`` while the scorer emits
``matching_dimensions``.

Every test here pins a fixed ``now``.  The scorer admits only bars whose
``hour <= now`` on ``now``'s own date, so a wall-clock default makes these
tests pass or fail depending on the hour they run (that was finding F-1).
"""
from __future__ import annotations

import datetime

from django.test import TestCase

from marketdata.models import MarketRecord
from mbie.shadow import (
    _shadow_event_id,
    build_shadow_evidence,
    run_shadow_cycle,
)
from tests.test_mbie_final_acceptance_remediation_2 import (
    SEED_INDEX,
    _RecordedHistoryMixin,
)

# 10:30 IST on a day that is not a recorded corpus day, so "current" bars and
# the corpus cannot collide and every seeded bar is admitted.
NOW = datetime.datetime(
    2026, 9, 28, 10, 30, tzinfo=datetime.timezone(datetime.timedelta(hours=5, minutes=30))
)
NOW_DATE = NOW.date()
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


class ShadowEvidenceTests(_RecordedHistoryMixin, TestCase):
    @classmethod
    def _seed_current_day(cls, n=14, first=555, step=5):
        for k in range(n):
            hh, mm = divmod(first + step * k, 60)
            MarketRecord.objects.create(
                index=SEED_INDEX, date=NOW_DATE, hour=f"{hh:02d}:{mm:02d}:00",
                interval="5m", open=23400.0 + k, high=23420.0 + k,
                low=23380.0 + k, close=23410.0 + k, volume=0, vix=None, pcr=0.0,
            )

    def test_scorer_keys_the_state_by_sample_id_and_resolves_its_timestamp(self):
        """The Blocker 3 defect, pinned on the scoring path."""
        self._seed_current_day()
        ev = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=5)
        self.assertIsNotNone(ev.get("state_sample_id"))
        stamp = ev.get("state_timestamp")
        self.assertIsNotNone(stamp)
        row = MarketRecord.objects.get(pk=ev["state_sample_id"])
        self.assertEqual(stamp, f"{row.date}T{row.hour}")
        self.assertNotIn("T+05:30", str(stamp), "the timestamp is the bar's, not now's")

    def test_two_different_states_get_two_different_identities(self):
        """The state is the last bar at or before ``now``, so two distinct
        ``now`` values over distinct bars must not collapse onto one id."""
        def at(hour, minute):
            return NOW.replace(hour=hour, minute=minute)

        self._seed_current_day(first=555, n=6)      # 09:15 .. 09:40
        first = build_shadow_evidence(
            SEED_INDEX, at(9, 45), corpus_days=self.days, top_k=3
        )
        self._seed_current_day(first=645, n=6)      # 10:45 .. 11:10
        second = build_shadow_evidence(
            SEED_INDEX, at(11, 15), corpus_days=self.days, top_k=3
        )
        self.assertNotEqual(first["state_sample_id"], second["state_sample_id"])
        self.assertNotEqual(first["state_timestamp"], second["state_timestamp"])
        self.assertNotEqual(
            _shadow_event_id(SEED_INDEX, first["state_timestamp"],
                             first.get("state_sample_id")),
            _shadow_event_id(SEED_INDEX, second["state_timestamp"],
                             second.get("state_sample_id")),
        )

    def test_repeating_the_same_state_is_byte_identical(self):
        self._seed_current_day()
        a = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=5)
        b = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=5)
        self.assertEqual(a, b)

    def test_matches_carry_the_key_the_scorer_actually_writes(self):
        self._seed_current_day()
        ev = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=5)
        for m in ev.get("top_matches") or []:
            self.assertIn("matching_dimensions", m)
            self.assertIsNotNone(m["matching_dimensions"])

    def test_insufficient_history_is_labelled_and_claims_no_evidence(self):
        ev = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=3)
        self.assertEqual(ev["event_type"], "INSUFFICIENT_EVIDENCE")
        self.assertEqual(ev["review_action"], "NO_RESEARCH_EVIDENCE")
        self.assertEqual(ev["top_matches"], [])
        self.assertIsNone(ev.get("state_sample_id"))
        self.assertIsNotNone(ev.get("state_timestamp"), "the degraded path still dates itself")
        self.assertTrue(ev.get("evidence_only"))

    def test_evidence_only_never_becomes_a_directive(self):
        self._seed_current_day()
        ev = build_shadow_evidence(SEED_INDEX, NOW, corpus_days=self.days, top_k=5)
        self.assertTrue(ev.get("evidence_only"))
        blob = repr(ev).upper()
        for forbidden in ("\"BUY\"", "\"SELL\"", "\"ORDER\"", "PLACE_ORDER"):
            self.assertNotIn(forbidden, blob, f"{forbidden} is not evidence")


class ShadowPersistenceTests(_RecordedHistoryMixin, TestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        for k in range(14):
            hh, mm = divmod(555 + 5 * k, 60)
            MarketRecord.objects.create(
                index=SEED_INDEX, date=NOW_DATE, hour=f"{hh:02d}:{mm:02d}:00",
                interval="5m", open=23400.0 + k, high=23420.0 + k,
                low=23380.0 + k, close=23410.0 + k, volume=0, vix=None, pcr=0.0,
            )

    def test_persisted_observation_is_a_real_shadow_row(self):
        result = run_shadow_cycle(
            SEED_INDEX, NOW, corpus_days=self.days, top_k=5, persist=True
        )
        from marketdata.models import LiveAIObservation

        obs = LiveAIObservation.objects.get(observation_id=result["observation_id"])
        self.assertEqual(obs.context_status, "SHADOW")
        self.assertTrue(obs.event_id)
        self.assertNotEqual(obs.event_id, "MBIE-SHADOW-")
        self.assertIn(SEED_INDEX, obs.event_id)
        self.assertLessEqual(len(obs.event_id), 64)
        self.assertIsNotNone((obs.evidence or {}).get("state_timestamp"))
        self.assertIsNotNone((obs.evidence or {}).get("state_sample_id"))
        prov = obs.evidence_provenance or {}
        self.assertIn("similarity", prov)
        self.assertEqual(prov.get("outcome"), "unresolved_by_design")
        for m in (obs.evidence or {}).get("top_matches") or []:
            self.assertIsNotNone(m.get("matching_dimensions"))

    def test_dry_run_writes_nothing(self):
        from marketdata.models import LiveAIObservation

        before = LiveAIObservation.objects.count()
        result = run_shadow_cycle(
            SEED_INDEX, NOW, corpus_days=self.days, top_k=5, persist=False
        )
        self.assertNotIn("observation_id", result, "a dry run must not mint an id")
        self.assertIs(result["persisted"], False)
        self.assertEqual(LiveAIObservation.objects.count(), before)

    def test_two_cycles_are_two_rows_not_one_overwrite(self):
        from marketdata.models import LiveAIObservation

        a = run_shadow_cycle(SEED_INDEX, NOW, corpus_days=self.days, top_k=3, persist=True)
        b = run_shadow_cycle(SEED_INDEX, NOW, corpus_days=self.days, top_k=3, persist=True)
        self.assertNotEqual(a["observation_id"], b["observation_id"])
        rows = list(
            LiveAIObservation.objects.filter(
                observation_id__in=[a["observation_id"], b["observation_id"]]
            )
        )
        self.assertEqual(len(rows), 2, "a repeat cycle overwrote the earlier row")
        for obs in rows:
            self.assertTrue(obs.event_id)
            self.assertEqual(obs.context_status, "SHADOW")
            self.assertEqual(obs.status, "PENDING")

    def test_shadow_rows_carry_no_execution_link(self):
        """``LiveAIObservation.position`` points at AutoTrade.  The shadow path
        must never populate it -- that is the boundary between evidence and
        execution."""
        result = run_shadow_cycle(
            SEED_INDEX, NOW, corpus_days=self.days, top_k=3, persist=True
        )
        from marketdata.models import LiveAIObservation

        obs = LiveAIObservation.objects.get(observation_id=result["observation_id"])
        self.assertIsNone(obs.position)
        self.assertIsNone(obs.signal)
