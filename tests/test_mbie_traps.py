"""P4 trap episodes: ``mbie.traps.services`` and the ``mbie.build_trap_episodes`` task.

The audited defects this pins:

* **Identity.**  ``TrapEpisode.trap_signal`` is a OneToOne, so an episode id
  coarse enough to merge two signals silently discards one of them.  The id
  must be deterministic per signal *and* distinct for every signal, including
  two of the same type in the same second.
* **Idempotency.**  Rebuilding must return the same row, not a second one.
* **Conservatism.**  The lifecycle/outcome helpers may only report what the
  data proves.  A signal with no evidence must stay unresolved, never guessed.
* **No execution authority.**  An episode is a record; it carries no order.
"""
from __future__ import annotations

import datetime

from django.test import TestCase
from django.utils import timezone

from mbie.tasks import build_trap_episodes_task
from mbie.traps.models import TrapEpisode
from mbie.traps.services import (
    build_trap_episode_from_signal,
    get_or_create_trap_episode,
    get_trap_episodes_for_index,
    get_trap_episode_by_id,
)
from traps.models import TrapSignal


def make_signal(**overrides):
    ts = overrides.pop("created_at", None) or timezone.now()
    fields = {
        "index": "NIFTY",
        "trap_type": "BULL_TRAP",
        "action": "SELL",
        "confidence": 62,
        "status": "ACTIVE",
        "spot": 23400.0,
        "strike": 23400,
        "entry_lo": 150.0,
        "entry_hi": 170.0,
        "target1": 210.0,
        "target2": 260.0,
        "stop_loss": 110.0,
        "trigger_reasons": ["PCR>1.2", "call OI build-up"],
        "missed_reasons": [],
        "created_at": ts,
        "expires_at": ts + datetime.timedelta(hours=2),
    }
    fields.update(overrides)
    return TrapSignal.objects.create(**fields)


class EpisodeIdentityTests(TestCase):
    def test_id_is_deterministic_for_the_same_signal(self):
        sig = make_signal()
        a = TrapEpisode.generate_episode_id(sig)
        b = TrapEpisode.generate_episode_id(sig)
        self.assertEqual(a, b)

    def test_two_signals_in_the_same_second_get_different_ids(self):
        """The second-resolution key used to collapse these into one episode,
        and the OneToOne then threw one away silently."""
        when = timezone.now()
        first = make_signal(created_at=when)
        second = make_signal(created_at=when)
        self.assertNotEqual(first.pk, second.pk)
        self.assertNotEqual(
            TrapEpisode.generate_episode_id(first),
            TrapEpisode.generate_episode_id(second),
        )

    def test_id_still_carries_its_human_readable_parts(self):
        sig = make_signal()
        eid = TrapEpisode.generate_episode_id(sig)
        self.assertIn("NIFTY", eid)
        self.assertIn("BULL_TRAP", eid)
        self.assertIn(f"S{sig.pk}", eid)

    def test_rebuilding_returns_the_same_row(self):
        sig = make_signal()
        first = build_trap_episode_from_signal(sig)
        second = build_trap_episode_from_signal(sig)
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(TrapEpisode.objects.count(), 1)

    def test_get_or_create_is_the_same_contract(self):
        sig = make_signal()
        a = get_or_create_trap_episode(sig)
        b = get_or_create_trap_episode(sig)
        self.assertEqual(a.pk, b.pk)
        self.assertEqual(TrapEpisode.objects.count(), 1)

    def test_both_same_second_signals_each_keep_their_own_episode(self):
        when = timezone.now()
        first = build_trap_episode_from_signal(make_signal(created_at=when))
        second = build_trap_episode_from_signal(make_signal(created_at=when))
        self.assertNotEqual(first.pk, second.pk)
        self.assertEqual(TrapEpisode.objects.count(), 2)
        for ep in (first, second):
            self.assertIsNotNone(ep.trap_signal_id)


class EpisodeContentTests(TestCase):
    def test_signal_fields_are_carried_onto_the_episode(self):
        sig = make_signal()
        ep = build_trap_episode_from_signal(sig)
        self.assertEqual(ep.index, sig.index)
        self.assertEqual(ep.trap_type, sig.trap_type)
        self.assertEqual(ep.action, sig.action)
        self.assertEqual(ep.confidence, sig.confidence)
        self.assertEqual(ep.spot, sig.spot)
        self.assertEqual(ep.strike, sig.strike)
        self.assertEqual(ep.entry_lo, sig.entry_lo)
        self.assertEqual(ep.entry_hi, sig.entry_hi)
        self.assertEqual(ep.target1, sig.target1)
        self.assertEqual(ep.target2, sig.target2)
        self.assertEqual(ep.stop_loss, sig.stop_loss)
        self.assertEqual(ep.trigger_reasons, list(sig.trigger_reasons))
        self.assertEqual(ep.provenance, "mbie.traps.phase4")

    def test_no_associated_state_means_missing_not_invented(self):
        ep = build_trap_episode_from_signal(make_signal())
        self.assertEqual(ep.data_quality, "MISSING")
        self.assertTrue(ep.is_synthetic, "no state data was marked synthetic data")

    def test_unresolved_outcome_stays_unresolved(self):
        """Nothing proves a target or a stop, so the outcome must be blank."""
        ep = build_trap_episode_from_signal(make_signal())
        self.assertIsNone(ep.outcome)
        self.assertIsNone(ep.outcome_timestamp)

    def test_triggered_signal_advances_the_lifecycle_from_its_own_status(self):
        ep = build_trap_episode_from_signal(make_signal(status="TRIGGERED"))
        self.assertEqual(ep.lifecycle_status, "TRIGGERED")

    def test_invalid_signal_is_not_called_triggered(self):
        ep = build_trap_episode_from_signal(make_signal(status="INVALID"))
        self.assertEqual(ep.lifecycle_status, "INVALIDATED")

    def test_expired_signal_is_expiry_not_invalidation(self):
        old = timezone.now() - datetime.timedelta(hours=5)
        ep = build_trap_episode_from_signal(
            make_signal(status="ACTIVE", created_at=old,
                        expires_at=old + datetime.timedelta(minutes=30))
        )
        self.assertEqual(ep.lifecycle_status, "EXPIRED")


class EpisodeLookupTests(TestCase):
    def setUp(self):
        self.nifty = build_trap_episode_from_signal(make_signal(index="NIFTY"))
        self.bank = build_trap_episode_from_signal(
            make_signal(index="BANKNIFTY", trap_type="BEAR_TRAP", action="BUY")
        )

    def test_lookup_by_index_returns_only_that_index(self):
        rows = get_trap_episodes_for_index("NIFTY")
        self.assertEqual([r.pk for r in rows], [self.nifty.pk])

    def test_lookup_by_id_finds_it(self):
        found = get_trap_episode_by_id(self.nifty.episode_id)
        self.assertIsNotNone(found)
        self.assertEqual(found.pk, self.nifty.pk)

    def test_lookup_by_unknown_id_returns_none(self):
        self.assertIsNone(get_trap_episode_by_id("TRAP_NOPE"))

    def test_index_filter_is_case_insensitive(self):
        self.assertEqual(len(get_trap_episodes_for_index("nifty")), 1)


class BuildEpisodesTaskTests(TestCase):
    def test_first_run_creates_and_counts(self):
        make_signal()
        result = build_trap_episodes_task()
        self.assertEqual(result["status"], "DONE")
        self.assertEqual(result["created"], 1)
        self.assertEqual(result["already_present"], 0)
        self.assertEqual(result["errors"], [])
        self.assertEqual(TrapEpisode.objects.count(), 1)

    def test_second_run_creates_nothing(self):
        make_signal()
        build_trap_episodes_task()
        result = build_trap_episodes_task()
        self.assertEqual(result["created"], 0)
        self.assertEqual(TrapEpisode.objects.count(), 1)

    def test_a_signal_with_no_episode_is_still_picked_up(self):
        make_signal()
        build_trap_episodes_task()
        make_signal()          # a later signal
        result = build_trap_episodes_task()
        self.assertEqual(result["created"], 1)
        self.assertEqual(TrapEpisode.objects.count(), 2)

    def test_task_is_order_independent(self):
        make_signal()
        make_signal(trap_type="BEAR_TRAP", action="BUY")
        make_signal(trap_type="SQUEEZE", action="BUY")
        build_trap_episodes_task()
        ids = sorted(TrapEpisode.objects.values_list("episode_id", flat=True))
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3, "episode ids collided")

    def test_task_result_is_a_summary_not_a_partial_state(self):
        make_signal()
        result = build_trap_episodes_task()
        for key in ("status", "scanned", "created", "already_present",
                    "id_collisions_collapsed", "errors", "episodes_total"):
            self.assertIn(key, result)
        self.assertEqual(result["scanned"], 1)
        self.assertEqual(result["episodes_total"], 1)
