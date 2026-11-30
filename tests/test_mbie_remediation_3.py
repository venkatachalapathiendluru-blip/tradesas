"""Runtime tests for MBIE Final Remediation 3.

Scope: the eight blockers confirmed by
``MBIE_FINAL_INDEPENDENT_ACCEPTANCE_AUDIT_2.md``.  Every test here exercises
public behaviour against recorded data; nothing is asserted about a mock.

Order independence is a hard requirement of this file, not a nicety: the audit
showed the previous suite's outcome depended on which file ran first.  These
tests therefore create only what they need, roll back everything they create
(``TestCase``), and never write through a second connection.  The recorded
history is seeded through ``setUpTestData``, the only hook whose writes are both
visible to every test in the class and discarded at class teardown.
"""
from __future__ import annotations

import datetime

from django.test import TestCase

from traps.models import TrapSignal

from mbie.traps.models import TrapEpisode

from tests.test_mbie_final_acceptance_remediation_2 import (
    RECORDED_DAYS,
    SEED_INDEX,
    _RecordedHistoryMixin,
)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 1 — evaluate_signal() must match on features, not on phase/regime
# ══════════════════════════════════════════════════════════════════════════


class Blocker1FeatureSimilarityTests(_RecordedHistoryMixin, TestCase):
    """B1. The audit's finding: the feature vector was computed and then only
    used for an all-None check; selection was session phase + regime, so a full
    vector and a three-dimension vector received the *same* match set, a
    non-dict signal raised, and nothing reported confidence."""

    def _signal(self, **overrides):
        base = {
            "direction": "CE",
            "strike": 23400,
            "entry_lo": 151.9,
            "entry_hi": 171.3,
            "stop_loss": 105.1,
            "target1": 218.2,
            "target2": 263.5,
        }
        base.update(overrides)
        return base

    def _real_features(self, day, hour="11:00:00"):
        """A genuine, fully-populated P5 feature dict from the recorded corpus."""
        from mbie.similarity import extract_features
        from mbie.reconstruction import (
            load_day_bars,
            load_reference_context,
            load_tape_minute_deltas,
        )

        bars = load_day_bars(SEED_INDEX, day, "5m")
        self.assertTrue(bars, "recorded 5m bars are required for this test")
        idx = max(0, len(bars) - 1)
        refs = load_reference_context(SEED_INDEX, day)
        tape = load_tape_minute_deltas(SEED_INDEX, day)
        feats = extract_features(
            bars, idx, refs, tape, [], [], day_bars_full=bars
        )
        return feats, bars, idx

    def test_full_vector_scores_members_by_similarity(self):
        from mbie.meta_labeling import evaluate_signal

        feats, _bars, _i = self._real_features(self.days[-1])
        result = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        self.assertEqual(result["match_method"], "feature_similarity")
        self.assertEqual(
            result["historical_matches"],
            result["historical_matches"][: result["similarity_top_k"]],
            "matches must be capped at top_k",
        )
        self.assertEqual(
            len(result["similarity_scores"]), result["sample_size"]
        )
        # descending order
        scores = result["similarity_scores"]
        self.assertEqual(scores, sorted(scores, reverse=True))
        # every reported match carries a per-member score
        for m in result["matches"]:
            self.assertIsNotNone(m["similarity_score"])
            self.assertIsNotNone(m["matching_dimensions"])

    def test_reduced_vector_does_not_reproduce_the_full_match_set(self):
        """The specific defect: omitting dimensions changed nothing."""
        from mbie.meta_labeling import (
            META_MIN_ACTIVE_WEIGHT,
            evaluate_signal,
        )

        feats, _bars, _i = self._real_features(self.days[-1])
        full = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        reduced_feats = {
            k: v for k, v in feats.items()
            if k in ("session_minute", "vwap_offset_pct", "volatility_pct", "regime")
        }
        reduced = evaluate_signal(
            SEED_INDEX, self._signal(features=reduced_feats), days=self.days
        )
        full_ids = {m.get("sample_id") for m in full["historical_matches"]}
        red_ids = {m.get("sample_id") for m in reduced["historical_matches"]}
        self.assertNotEqual(
            full_ids, red_ids,
            "a reduced vector produced an identical match set (B1 regression)",
        )
        # A partial vector must be reported as partial, not silently accepted.
        self.assertTrue(reduced["signal_missing_dims"])
        self.assertIn(
            "SIGNAL_MISSING_FEATURE_DIMENSIONS", reduced["invalidation"]
        )
        # ... and it cannot activate enough dimension weight to be comparable
        # when the omitted dims are the ones carrying the weight.
        self.assertEqual(
            reduced["candidates_below_active_weight"] > 0
            or reduced["sample_size"] < full["sample_size"],
            True,
            "reduced vector was not penalised by the active-weight gate",
        )
        self.assertGreater(META_MIN_ACTIVE_WEIGHT, 0.0)

    def test_materially_different_signal_selects_a_different_set(self):
        from mbie.meta_labeling import evaluate_signal

        feats, bars, i = self._real_features(self.days[-1])
        base = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        # A materially different but *fully populated* vector: volatility and
        # level distance pushed to their extremes, regime flipped.
        other = dict(feats)
        other["volatility_pct"] = (feats.get("volatility_pct") or 0.3) * 4.0 + 1.0
        other["level_distance_pct"] = 3.0
        other["regime"] = "PANIC" if feats.get("regime") != "PANIC" else "BULLISH"
        other["vwap_offset_pct"] = -2.5
        diff = evaluate_signal(
            SEED_INDEX, self._signal(features=other), days=self.days
        )
        self.assertNotEqual(
            base["matches"], diff["matches"],
            "materially different features produced an identical match set",
        )
        self.assertLess(
            diff["similarity_max_matched"] or 0.0,
            base["similarity_max_matched"] or 0.0,
            "a materially different signal must not score as similar",
        )

    def test_empty_and_missing_feature_dicts_are_reported(self):
        from mbie.meta_labeling import evaluate_signal

        for feats, expected in (
            ({}, "NO_SIGNAL_FEATURES"),
            (None, "NO_SIGNAL_FEATURES"),
            ({"session_minute": 10.0}, "SIGNAL_MISSING_FEATURE_DIMENSIONS"),
        ):
            with self.subTest(feats=feats):
                result = evaluate_signal(
                    SEED_INDEX, self._signal(features=feats), days=self.days
                )
                self.assertEqual(result["MBIE_decision"], "INVALIDATE")
                self.assertIn(expected, result["invalidation"])
                self.assertEqual(result["sample_size"], 0)

    def test_non_dict_signal_returns_a_verdict_instead_of_raising(self):
        from mbie.meta_labeling import evaluate_signal

        for bad in ("a string", 42, None, ["list"], True):
            with self.subTest(bad=bad):
                result = evaluate_signal(SEED_INDEX, bad, days=self.days)
                self.assertIsInstance(result, dict)
                self.assertEqual(result["MBIE_decision"], "INVALIDATE")
                self.assertIn("NON_DICT_SIGNAL", result["invalidation"])
                self.assertEqual(result["sample_size"], 0)

    def test_confidence_is_declared_absent_not_invented(self):
        from mbie.meta_labeling import evaluate_signal

        feats, _b, _i = self._real_features(self.days[-1])
        result = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        self.assertIn("confidence", result)
        self.assertIsNone(result["confidence"])
        self.assertEqual(result["confidence_status"], "NOT_COMPUTED")
        self.assertTrue(result["confidence_note"])

    def test_no_historical_members_is_reported(self):
        from mbie.meta_labeling import evaluate_signal

        result = evaluate_signal(
            SEED_INDEX, self._signal(features={"session_minute": 0.0}), days=[]
        )
        self.assertEqual(result["corpus_size"], 0)
        self.assertEqual(result["sample_size"], 0)
        self.assertEqual(result["historical_matches"], [])
        self.assertEqual(result["MBIE_decision"], "INVALIDATE")
        self.assertIn("MINIMAL_SAMPLE", result["invalidation"])
        self.assertIn("NO_OUTCOME_DATA", result["invalidation"])

    def test_populated_corpus_reports_real_similarities(self):
        from mbie.meta_labeling import evaluate_signal

        feats, _b, _i = self._real_features(self.days[-1])
        result = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        self.assertGreater(result["corpus_size"], 0)
        self.assertGreater(result["usable_members"], 0)
        self.assertGreater(result["sample_size"], 0)
        self.assertEqual(result["candidates_scored"], result["usable_members"])
        self.assertEqual(
            result["candidates_above_threshold"] + result["candidates_below_active_weight"],
            result["usable_members"],
        )
        self.assertEqual(
            result["matched_dimensions"],
            sorted({d for m in result["matches"] for d in m["matching_dimensions"]}),
        )
        # repeatability: same corpus, same members, same order
        again = evaluate_signal(
            SEED_INDEX, self._signal(features=feats), days=self.days
        )
        self.assertEqual(result["matches"], again["matches"])


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 2 — one trap episode per trap signal; truthful task counters
# ══════════════════════════════════════════════════════════════════════════


class Blocker2TrapEpisodeIdentityTests(TestCase):
    """B2. ``generate_episode_id`` keyed on (index, trap_type, second), so three
    distinct signals inside one second collided, two of them were silently
    dropped, and the task reported ``created=3`` against a single row."""

    def _signal(self, *, created_at=None, **overrides):
        base = {
            "index": "NIFTY", "trap_type": "BUYER_TRAP", "action": "BUY_CE",
            "confidence": 70, "status": "ACTIVE", "spot": 23400.0, "strike": 23400,
        }
        base.update(overrides)
        s = TrapSignal(**base)
        s.save()
        if created_at is not None:
            # ``created_at`` is auto_now_add, so the collision the audit found
            # cannot be reproduced through ``save()`` alone -- the microsecond
            # differs and every signal lands in its own second.  The recorded
            # production rows *do* share a second (a batch of traps detected in
            # one pass), so it is forced here.
            TrapSignal.objects.filter(pk=s.pk).update(created_at=created_at)
            s.refresh_from_db()
        return s

    def test_same_second_distinct_signals_get_distinct_episode_ids(self):
        same = datetime.datetime(
            2026, 9, 23, 10, 15, 0, tzinfo=datetime.timezone.utc
        )
        s1, s2, s3 = (self._signal(created_at=same) for _ in range(3))
        self.assertEqual(s1.created_at, s2.created_at)
        self.assertEqual(s2.created_at, s3.created_at)
        self.assertEqual(
            s1.index, s2.index, "same index, type and second -- the exact "
            "inputs the old (index, trap_type, second) key collided on"
        )
        self.assertEqual(s1.trap_type, s2.trap_type)
        ids = {
            TrapEpisode.generate_episode_id(s) for s in (s1, s2, s3)
        }
        self.assertEqual(
            len(ids), 3, "same-second signals collided onto one episode id"
        )

    def test_episode_id_is_deterministic_for_one_signal(self):
        s = self._signal()
        self.assertEqual(
            TrapEpisode.generate_episode_id(s),
            TrapEpisode.generate_episode_id(s),
        )

    def test_three_same_second_signals_each_get_an_episode(self):
        from mbie.traps.services import build_trap_episode_from_signal

        same = datetime.datetime(
            2026, 9, 23, 10, 15, 0, tzinfo=datetime.timezone.utc
        )
        signals = [self._signal(created_at=same) for _ in range(3)]
        for s in signals:
            build_trap_episode_from_signal(s)
        self.assertEqual(TrapEpisode.objects.count(), 3)
        for s in signals:
            self.assertTrue(
                TrapEpisode.objects.filter(trap_signal=s).exists(),
                "a signal was orphaned by the episode id collision",
            )

    def test_repeated_runs_do_not_duplicate_and_report_truthfully(self):
        from mbie.tasks import build_trap_episodes_task

        for _ in range(3):
            self._signal()

        first = build_trap_episodes_task(limit=50)
        self.assertEqual(first["created"], 3)
        self.assertEqual(first["already_present"], 0)
        self.assertEqual(first["id_collisions_collapsed"], 0)
        self.assertEqual(TrapEpisode.objects.count(), 3)

        second = build_trap_episodes_task(limit=50)
        self.assertEqual(second["created"], 0, "second run invented new episodes")
        self.assertEqual(second["scanned"], 0)
        self.assertEqual(TrapEpisode.objects.count(), 3)

    def test_counters_describe_a_pre_existing_episode_as_present_not_created(self):
        from mbie.tasks import build_trap_episodes_task

        s = self._signal()
        # Pre-create the episode so the OneToOne is already satisfied; the task
        # must not count it as a fresh creation.
        from mbie.traps.services import build_trap_episode_from_signal
        build_trap_episode_from_signal(s)
        TrapEpisode.objects.filter(trap_signal=s).delete()
        ep = TrapEpisode(
            episode_id="PREEXISTING", trap_signal=s, index="NIFTY",
            trap_type="BUYER_TRAP", action="BUY_CE", confidence=70,
            detection_timestamp=s.created_at, spot=s.spot, strike=s.strike,
            entry_lo=1.0, entry_hi=2.0, target1=3.0, target2=4.0, stop_loss=0.5,
            lifecycle_status="DETECTED", data_quality="SYNTHETIC",
        )
        ep.save()
        result = build_trap_episodes_task(limit=50)
        self.assertEqual(result["scanned"], 0)

    def test_one_bad_signal_does_not_stall_the_queue(self):
        from unittest import mock

        from mbie.tasks import build_trap_episodes_task
        from mbie.traps.services import build_trap_episode_from_signal

        good = self._signal()
        self._signal()
        calls = {"n": 0}

        def flaky(sig, *a, **kw):
            calls["n"] += 1
            if sig.pk == good.pk:
                raise RuntimeError("synthetic failure")
            return build_trap_episode_from_signal(sig, *a, **kw)

        with mock.patch(
            "mbie.traps.services.build_trap_episode_from_signal", flaky
        ):
            result = build_trap_episodes_task(limit=50)

        self.assertEqual(calls["n"], 2, "the task stopped after the bad signal")
        self.assertEqual(len(result["errors"]), 1)
        self.assertEqual(result["status"], "DONE_WITH_ERRORS")
        self.assertEqual(result["created"], 1)
        self.assertEqual(TrapEpisode.objects.count(), 1)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 3 — shadow observation provenance
# ══════════════════════════════════════════════════════════════════════════


class Blocker3ShadowProvenanceTests(_RecordedHistoryMixin, TestCase):
    """B3. The scoring path returns ``state_sample_id`` and never a
    ``state_timestamp``; the observation read only the latter, so every persisted
    row carried ``state_timestamp=None`` and a constant event_id
    ``"MBIE-SHADOW-"``.  The per-match key was also read as
    ``matched_dimensions`` while the scorer emits ``matching_dimensions``."""

    def test_persisted_observation_has_a_real_identity(self):
        from marketdata.models import LiveAIObservation
        from mbie.shadow import run_shadow_cycle

        result = run_shadow_cycle(
            SEED_INDEX, corpus_days=self.days, top_k=5, persist=True
        )
        obs = LiveAIObservation.objects.get(
            observation_id=result["observation_id"]
        )
        ev = obs.evidence

        # the event id must be a real identity, not the empty literal every
        # observation used to share
        self.assertNotEqual(obs.event_id, "MBIE-SHADOW-")
        self.assertNotEqual(obs.event_id, "MBIE-SHADOW_")
        self.assertNotEqual(obs.event_id.strip(), "")
        self.assertIn(SEED_INDEX, obs.event_id)
        self.assertLessEqual(len(obs.event_id), 64)

        # every persisted match carries the key the scorer actually writes
        for m in ev.get("top_matches") or []:
            self.assertIn("matching_dimensions", m)
            self.assertIsNotNone(
                m["matching_dimensions"],
                "a persisted match still reports None matching_dimensions",
            )

    def test_state_timestamp_is_resolved_from_the_state_sample_id(self):
        """The scoring path, which is where the audit found ``None``.

        ``similar_states_from_features`` identifies the target bar by
        ``state_sample_id`` and emits no timestamp, so the value has to be looked
        up from that sample -- substituting the sweep's wall clock would be a
        different (and wrong) claim about when the state was observed.
        """
        import datetime as _dt

        from marketdata.models import MarketRecord
        from mbie.shadow import build_shadow_evidence

        # A fixed observation time, not the wall clock. The scorer admits only
        # bars whose ``hour <= now`` on ``now``'s own date, so reading the real
        # clock made this test pass or fail on the hour it happened to run: the
        # seeded bars end at 10:20 IST, and any earlier run admitted none of
        # them, so the scorer short-circuited to INSUFFICIENT_EVIDENCE.
        now = _dt.datetime(
            2026, 9, 28, 10, 30,
            tzinfo=_dt.timezone(_dt.timedelta(hours=5, minutes=30)),
        )
        today = now.date()
        # Bars on that day ending at 10:20, ahead of `now`, so the scorer runs.
        for k in range(14):
            hh, mm = divmod(555 + 5 * k, 60)
            MarketRecord.objects.create(
                index=SEED_INDEX, date=today,
                hour=f"{hh:02d}:{mm:02d}:00", interval="5m",
                open=23400.0 + k, high=23420.0 + k, low=23380.0 + k,
                close=23410.0 + k, volume=0, vix=None, pcr=0.0,
            )
        ev = build_shadow_evidence(
            SEED_INDEX, now, corpus_days=self.days, top_k=5
        )
        self.assertIsNotNone(
            ev.get("state_sample_id"),
            "no current-day bars were scored; the test did not reach the "
            "scoring path",
        )
        stamp = ev.get("state_timestamp")
        self.assertIsNotNone(stamp, "state_timestamp is still None on the scoring path")
        # it is the bar's own timestamp, resolved via its MarketRecord row
        row = MarketRecord.objects.get(pk=ev["state_sample_id"])
        self.assertEqual(stamp, f"{row.date}T{row.hour}")

    def test_no_current_history_reports_a_timestamp_rather_than_none(self):
        from mbie.shadow import build_shadow_evidence

        ev = build_shadow_evidence(SEED_INDEX, corpus_days=self.days, top_k=3)
        self.assertIsNotNone(ev.get("state_timestamp"))
        self.assertTrue(ev["state_timestamp"])
        self.assertIsNone(ev.get("state_sample_id"))
        self.assertEqual(ev["event_type"], "INSUFFICIENT_EVIDENCE")
        for m in ev.get("top_matches") or []:
            self.assertIn("matching_dimensions", m)
            self.assertIsNotNone(
                m["matching_dimensions"],
                "a persisted match still reports None matching_dimensions",
            )

    def test_event_id_is_distinct_per_observation(self):
        from mbie.shadow import run_shadow_cycle

        a = run_shadow_cycle(
            SEED_INDEX, corpus_days=self.days, top_k=3, persist=False
        )
        b = run_shadow_cycle(
            SEED_INDEX, corpus_days=self.days, top_k=3, persist=False
        )
        from mbie.shadow import _shadow_event_id
        self.assertNotEqual(
            _shadow_event_id(SEED_INDEX, a["state_timestamp"], "S1"),
            _shadow_event_id(SEED_INDEX, b["state_timestamp"], "S1"),
        )

    def test_dry_run_persists_nothing(self):
        from marketdata.models import LiveAIObservation
        from mbie.shadow import run_shadow_cycle

        before = LiveAIObservation.objects.count()
        result = run_shadow_cycle(
            SEED_INDEX, corpus_days=self.days, top_k=3, persist=False
        )
        self.assertFalse(result["persisted"])
        self.assertEqual(LiveAIObservation.objects.count(), before)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 5 — prior-session VIX, with staleness stated
# ══════════════════════════════════════════════════════════════════════════


def _seed_vix_staleness_fixture(session_days):
    """Controlled B5 corpus: 5m NIFTY sessions for ``session_days`` and a 1d
    series whose last non-null VIX is 2026-09-11 (later 1d rows carry none)."""
    from datetime import date, time, timedelta
    from decimal import Decimal

    from marketdata.models import MarketRecord

    rows = []
    for d, vix in (("2026-09-09", "11.92"), ("2026-09-10", "11.80"), ("2026-09-11", "12.29")):
        rows.append(MarketRecord(index=SEED_INDEX, interval="1d", date=date.fromisoformat(d),
                                 open=Decimal("25000"), high=Decimal("25100"),
                                 low=Decimal("24900"), close=Decimal("25050"),
                                 vix=Decimal(vix)))
    for d in ("2026-09-14", "2026-09-15", "2026-09-16", "2026-09-17", "2026-09-18"):
        rows.append(MarketRecord(index=SEED_INDEX, interval="1d", date=date.fromisoformat(d),
                                 open=Decimal("25000"), high=Decimal("25100"),
                                 low=Decimal("24900"), close=Decimal("25050"), vix=None))
    for di, day in enumerate(session_days):
        base = 25000 + 20 * di
        for i in range(75):  # 09:15 .. 15:25, 5-minute bars
            minutes = 9 * 60 + 15 + 5 * i
            o = base + (i % 7) * 3
            c = o + (2 if i % 2 == 0 else -2)
            rows.append(MarketRecord(
                index=SEED_INDEX, interval="5m", date=date.fromisoformat(day),
                hour=time(minutes // 60, minutes % 60),
                open=Decimal(o), high=Decimal(max(o, c) + 4),
                low=Decimal(min(o, c) - 4), close=Decimal(c), volume=1000 + i,
            ))
    MarketRecord.objects.bulk_create(rows)


class _WithPriorSessionMixin:
    """Adds the immediately prior recorded session to the seeded day window.

    ``vix_provenance`` resolves "the immediately prior trading session" from the
    recorded bar data, so the prior session has to actually be present for the
    staleness question to be answerable at all.  Without it the resolver
    correctly reports ``NO_PRIOR_SESSION_CALENDAR`` instead -- true, but not the
    case under audit.
    """

    #: The session immediately preceding ``RECORDED_DAYS[0]`` in the recorded
    #: 5m data.
    PRIOR_SESSION = "2026-09-22"
    days: list = [PRIOR_SESSION] + list(RECORDED_DAYS)


class Blocker5VixProvenanceTests(_WithPriorSessionMixin, TestCase):
    """B5. The 1d VIX series ends at 2026-09-11 while recorded sessions run to
    2026-09-25, so decisions on the 23rd-25th were priced off a 12-14 day old
    value and nothing on the result said so.

    Seeded from a controlled fixture reproducing exactly that shape, so the
    result does not depend on what the developer's db.sqlite3 currently holds.
    """

    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        _seed_vix_staleness_fixture(cls.days)

    def test_session_calendar_comes_from_recorded_data_not_a_weekday_guess(self):
        from mbie.outcome import prior_recorded_session, recorded_session_dates

        days = [str(d) for d in recorded_session_dates(SEED_INDEX, "5m")]
        self.assertTrue(days)
        for d in self.days:
            self.assertIn(d, days)
        self.assertEqual(
            str(prior_recorded_session(SEED_INDEX, self.days[1])),
            self.PRIOR_SESSION,
            "the immediately prior recorded session for the 23rd is the 22nd",
        )
        # a date with no earlier recorded session is an honest None, not a
        # weekday guess
        self.assertIsNone(prior_recorded_session(SEED_INDEX, self.days[0]))

    def test_stale_vix_is_used_but_declared_with_its_staleness(self):
        from mbie.outcome import vix_provenance

        for day in RECORDED_DAYS:
            with self.subTest(day=day):
                p = vix_provenance(SEED_INDEX, day)
                self.assertEqual(p["vix_provider"], "marketdata_marketrecord.vix")
                self.assertEqual(p["vix_source_interval"], "1d")
                self.assertTrue(p["vix_source_date"])
                self.assertTrue(p["vix_immediate_prior_session"])
                self.assertEqual(
                    p["vix_gap_code"], "NO_PRIOR_SESSION_VIX",
                    "the immediately prior session has no VIX on this dataset",
                )
                self.assertFalse(p["vix_is_prior_session"])
                self.assertIsNotNone(p["vix_sessions_stale"])
                self.assertIsNotNone(p["vix_calendar_days_stale"])
                # matches the audit's measured 12-14 day staleness
                self.assertGreaterEqual(p["vix_calendar_days_stale"], 12)
                self.assertEqual(p["vix_fetch_status"], "ok")

    def test_no_vix_at_all_is_reported_not_substituted(self):
        from mbie.outcome import vix_provenance

        p = vix_provenance(SEED_INDEX, "1990-01-01")
        self.assertIsNone(p["vix_used"])
        self.assertEqual(p["vix_gap_code"], "NO_VIX_RECORDED")
        self.assertEqual(p["vix_fetch_status"], "missing")
        self.assertIsNone(p["vix_source_date"])

    def test_outcome_table_surfaces_the_gap_code(self):
        from mbie.reconstruction import (
            load_day_bars,
            load_reference_context,
            load_tape_minute_deltas,
        )
        from mbie.outcome import outcome_table_for_day

        day = RECORDED_DAYS[0]
        bars = load_day_bars(SEED_INDEX, day, "5m")
        table = outcome_table_for_day(
            SEED_INDEX, day, bars, "CE",
            refs=load_reference_context(SEED_INDEX, day),
            tape=load_tape_minute_deltas(SEED_INDEX, day),
        )
        codes = {g["code"] for g in table["data_gaps"]}
        self.assertIn("NO_PRIOR_SESSION_VIX", codes)
        prov = table["vix_provenance"]
        self.assertEqual(prov["vix_gap_code"], "NO_PRIOR_SESSION_VIX")
        self.assertTrue(prov["vix_source_date"])


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 6 — degenerate short horizons must be reported as such
# ══════════════════════════════════════════════════════════════════════════


class Blocker6HorizonCapabilityTests(_RecordedHistoryMixin, TestCase):
    """B6. At 5m and 15m the fixed +35% / -25% barriers produced 0 first-touch
    events across 332 decisions -- every one a TIMEOUT, which reads as "ran out
    of time" rather than "the barriers were unreachable"."""

    def _table(self, day, horizons=(5, 15, 30, 60, "EOD")):
        from mbie.outcome import outcome_table_for_day
        from mbie.reconstruction import (
            load_day_bars,
            load_reference_context,
            load_tape_minute_deltas,
        )

        bars = load_day_bars(SEED_INDEX, day, "5m")
        return outcome_table_for_day(
            SEED_INDEX, day, bars, "CE", horizons=horizons,
            refs=load_reference_context(SEED_INDEX, day),
            tape=load_tape_minute_deltas(SEED_INDEX, day),
        )

    def test_every_horizon_reports_barrier_capability(self):
        table = self._table(self.days[0])
        self.assertGreater(table["decision_count"], 0)
        for d in table["decisions"]:
            for h in d["horizons"]:
                self.assertIn("barrier_status", h)
                self.assertIn("barrier_target_pct", h)
                self.assertIn("barrier_stop_pct", h)
                self.assertIn("barriers_reachable_in_session", h)

    def test_first_touch_ordering_semantics_unchanged(self):
        from mbie.outcome import EVENT_STOP, EVENT_TARGET

        table = self._table(self.days[0])
        for d in table["decisions"]:
            for h in d["horizons"]:
                if h["label"] == EVENT_TARGET:
                    self.assertIsNotNone(h.get("time_to_target"))
                    self.assertEqual(h["barrier_status"], "FIRST_TOUCH")
                if h["label"] == EVENT_STOP:
                    self.assertIsNotNone(h.get("time_to_stop"))

    def test_short_horizons_are_flagged_degenerate_when_no_barrier_is_reachable(self):
        table = self._table(self.days[0])
        cap = table["horizon_capability"]
        for h in ("5", "15"):
            slot = cap[h]
            self.assertGreater(slot["decisions"], 0)
            self.assertTrue(
                slot["no_first_touch"],
                f"{h}m produced first touches; the audit finding no longer holds",
            )
            # the barriers are structurally out of reach for the large majority
            self.assertGreater(
                slot["unreachable_in_session"], 0,
                f"{h}m reported no unreachable decisions at all",
            )
            self.assertGreater(slot["unreachable_fraction"], 0.5)
            self.assertIsNotNone(slot["unreachable_fraction"])

    def test_eod_horizon_still_produces_first_touch_events(self):
        table = self._table(self.days[0])
        eod = table["horizon_capability"]["EOD"]
        self.assertGreater(
            eod["first_touch"], 0,
            "the EOD horizon produced no first touches",
        )
        self.assertFalse(eod["no_first_touch"])

    def test_reachable_but_too_late_is_distinguished_from_unreachable(self):
        """The distinction that makes a short-horizon timeout readable.

        A ``TIMEOUT`` is one of three different things, and the record now says
        which: the barrier was never reachable today at all
        (``UNREACHABLE_IN_SESSION``), it was reachable but only after this
        window closed (``OUTSIDE_HORIZON_WINDOW``), or it was reached
        (``FIRST_TOUCH``).
        """
        table = self._table(self.days[0])
        for h in (5, 15):
            statuses = {
                row["barrier_status"]
                for d in table["decisions"] for row in d["horizons"]
                if row["horizon"] == h
            }
            self.assertIn("UNREACHABLE_IN_SESSION", statuses)
            self.assertNotIn(
                "FIRST_TOUCH", statuses,
                f"{h}m reported a first touch; the audit finding changed",
            )
            for d in table["decisions"]:
                for row in d["horizons"]:
                    if row["horizon"] != h:
                        continue
                    if row["barrier_status"] == "UNREACHABLE_IN_SESSION":
                        self.assertFalse(row["barriers_reachable_in_session"])
                        self.assertEqual(row["label"], "TIMEOUT")
                    if row["barrier_status"] == "OUTSIDE_HORIZON_WINDOW":
                        self.assertTrue(
                            row["barriers_reachable_in_session"],
                            "claimed the window was too short while also "
                            "claiming the barrier is unreachable",
                        )
                        self.assertEqual(row["label"], "TIMEOUT")
        # the same decisions do get touched once the window is the whole day
        eod_touched = {
            (d["sample_id"], r["barrier_status"])
            for d in table["decisions"] for r in d["horizons"]
            if r["horizon"] == "EOD" and r["barrier_status"] == "FIRST_TOUCH"
        }
        self.assertTrue(eod_touched)

    def test_thresholds_are_not_silently_retuned(self):
        """The barriers are a deliberate input; B6 fixes the reporting only."""
        from mbie.outcome import (
            STOP_PCT_DEFAULT,
            TARGET_PCT_DEFAULT,
        )

        self.assertEqual(TARGET_PCT_DEFAULT, 35.0)
        self.assertEqual(STOP_PCT_DEFAULT, -25.0)
        table = self._table(self.days[0])
        for d in table["decisions"]:
            for h in d["horizons"]:
                if h["barrier_target_pct"] is not None:
                    self.assertAlmostEqual(h["barrier_target_pct"], 35.0, places=3)
                if h["barrier_stop_pct"] is not None:
                    self.assertAlmostEqual(h["barrier_stop_pct"], -25.0, places=3)

    def test_labels_keep_their_existing_vocabulary(self):
        from mbie.outcome import EVENT_STOP, EVENT_TARGET, EVENT_TIMEOUT

        allowed = {EVENT_TARGET, EVENT_STOP, EVENT_TIMEOUT}
        table = self._table(self.days[0])
        for d in table["decisions"]:
            for h in d["horizons"]:
                self.assertIn(h["label"], allowed)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 7 — no fabricated or scale-dominating clustering dimensions
# ══════════════════════════════════════════════════════════════════════════


class Blocker7ClusterFeatureSpaceTests(_RecordedHistoryMixin, TestCase):
    """B7. ``volume_z`` was reported as 0.0 when the source volume never varied
    (a fabricated "exactly average" reading that kept the dimension in the
    clustering space with no volume at all); ``vwap_offset_pct`` is derived from
    a documented proxy and nothing said so; and clustering on raw values made
    ``session_minute`` (0-375) dominate the squared distance over dims on 0-1."""

    def _bars(self, volumes):
        bars = []
        for k in range(14):
            bars.append({
                "sample_id": k + 1, "date": "2026-09-23",
                "hour": f"{(555 + 5 * k) // 60:02d}:{(555 + 5 * k) % 60:02d}:00",
                "open": 100.0 + k * 0.1, "high": 101.0 + k * 0.1,
                "low": 99.0 + k * 0.1, "close": 100.5 + k * 0.1,
                "volume": volumes[k] if volumes else 0,
                "vix": None, "pcr": 0.0,
            })
        return bars

    def _feats(self, volumes):
        from mbie.similarity import extract_features
        bars = self._bars(volumes)
        return extract_features(
            bars, 13, {"prev_close": 100.0}, {}, [], [],
            day_bars_full=bars,
        )

    def test_unavailable_volume_yields_none_not_a_fabricated_zero(self):
        f = self._feats([0] * 14)
        self.assertIsNone(
            f["volume_z"],
            "flat volume still reports a 0.0 z-score (fabricated average)",
        )

    def test_available_volume_is_used(self):
        f = self._feats([100 + k * 7 for k in range(14)])
        self.assertIsNotNone(f["volume_z"])
        self.assertNotEqual(f["volume_z"], 0.0)

    def test_volume_dimension_is_dropped_when_unavailable(self):
        from mbie.patterns import NUMERIC_DIMS, _feature_vector

        vec = _feature_vector(self._feats([0] * 14))
        j = NUMERIC_DIMS.index("volume_z")
        self.assertIsNone(vec[j], "volume_z entered the vector with no volume")

    def test_synthetic_proxy_dimension_is_reported(self):
        from mbie.patterns import discover_patterns

        result = discover_patterns(SEED_INDEX, self.days, option_type="CE")
        fs = result.get("feature_space") or {}
        self.assertIn("dims_synthetic_proxy", fs)
        self.assertIn("vwap_offset_pct", fs["dims_synthetic_proxy"])
        self.assertIn("scaling", fs)

    def test_dims_are_on_one_common_bounded_scale(self):
        from mbie.patterns import discover_patterns

        result = discover_patterns(SEED_INDEX, self.days, option_type="CE")
        fs = result.get("feature_space") or {}
        for dim, value in (fs.get("impute_values_train_only") or {}).items():
            with self.subTest(dim=dim):
                self.assertGreaterEqual(value, 0.0)
                self.assertLessEqual(value, 1.0)

    def test_normalisation_preserves_order_and_endpoints(self):
        """Every mapped value must stay in range and keep the engine's semantics.

        Two defects are pinned here: an ordinal 0..1 dimension used to send 0 to
        its *extreme* (``x if x > 0 else x + 1``), and the six phase codes 0..5
        used to be squashed into 0..1, which would have collapsed five of the
        six phases onto one value.
        """
        from mbie.similarity import normalise_dim

        for dim in ("regime_score", "intraday_position", "liquidity_sweep_seen"):
            self.assertEqual(normalise_dim(dim, 0.0), 0.0)
            self.assertEqual(normalise_dim(dim, 1.0), 1.0)
            mid = normalise_dim(dim, 0.5)
            self.assertGreater(mid, 0.0)
            self.assertLess(mid, 1.0)

        # the two ends of a bounded dimension must not be interchanged
        self.assertLess(
            normalise_dim("regime_score", 0.0),
            normalise_dim("regime_score", 0.8),
        )
        # a signed flag maps about zero, keeping the order
        self.assertLess(normalise_dim("or_break", -1.0),
                        normalise_dim("or_break", 0.0))
        self.assertLess(normalise_dim("or_break", 0.0),
                        normalise_dim("or_break", 1.0))
        # an unknown dimension is reported unavailable, not squashed
        self.assertIsNone(normalise_dim("not_a_real_dimension", 3.0))
        # unavailable in, unavailable out
        self.assertIsNone(normalise_dim("regime_score", None))

    def test_phase_codes_survive_as_distinct_cluster_coordinates(self):
        from mbie.patterns import (_PHASE_CODE_MAX, SESSION_PHASE_CODES,
                                   _normalise_phase_code)

        self.assertEqual(_PHASE_CODE_MAX, 5.0)
        mapped = [_normalise_phase_code(SESSION_PHASE_CODES[k])
                  for k in ("OPEN", "EARLY", "MORNING", "MIDDAY",
                            "AFTERNOON", "CLOSE")]
        self.assertEqual(mapped, [0.0, 0.2, 0.4, 0.6, 0.8, 1.0])
        self.assertEqual(
            len(set(mapped)), len(mapped),
            "phase codes collapsed onto one another, so the cluster distance "
            "would be dominated by the dim again",
        )

    def test_session_minute_no_longer_dominates_the_cluster_distance(self):
        from mbie.patterns import _feature_vector

        base = {
            "session_minute": 60.0, "volatility_pct": 0.30, "regime": "BULLISH",
            "vwap_offset_pct": 0.4, "volume_z": 0.2, "cvd_net_z": 0.1,
            "level_distance_pct": 0.3,
        }
        v_base = _feature_vector(base)
        v_time = _feature_vector(dict(base, session_minute=300.0))
        v_vol = _feature_vector(dict(base, volatility_pct=2.5))

        def d2(u, w):
            return sum(
                (a - b) ** 2 for a, b in zip(u, w)
                if a is not None and b is not None
            )

        # A 4-hour gap in session time must not outweigh every other dimension.
        self.assertLess(d2(v_base, v_time), 2.0)
        # ... and it must be comparable to a real change in a bounded dim.
        self.assertGreater(d2(v_base, v_vol), 0.0)
        self.assertLess(d2(v_base, v_time) / d2(v_base, v_vol), 20.0)

    def test_normalisation_uses_the_existing_engine_caps(self):
        from mbie.similarity import (
            SIM_LEVEL_CAP_PCT,
            SIM_TIME_CAP_MINUTES,
            SIM_VOL_CAP_PCT,
            normalise_dim,
        )

        self.assertEqual(normalise_dim("time", 0), 1.0)
        self.assertEqual(normalise_dim("time", SIM_TIME_CAP_MINUTES), 0.0)
        self.assertEqual(
            normalise_dim("volatility_pct", SIM_VOL_CAP_PCT), 0.0
        )
        self.assertEqual(
            normalise_dim("level_distance_pct", SIM_LEVEL_CAP_PCT), 0.0
        )
        self.assertIsNone(normalise_dim("time", None))

    def test_patterns_do_not_depend_on_corpus_member_order(self):
        """F-11. ``_farthest_seed`` anchors its first centroid on ``points[0]``,
        so the pattern geometry inherits the loader's row order.  That order was
        chronological only by construction -- a corpus returned in any other
        valid order would silently re-shape every pattern.  The member sort pins
        day -> decision_time, so a shuffled or reversed corpus must produce the
        exact same patterns as the canonical load."""
        import random
        from unittest import mock

        from mbie.outcome import HORIZONS
        from mbie.patterns import _load_corpus_decisions, discover_patterns

        canonical = _load_corpus_decisions(
            SEED_INDEX, [str(d) for d in self.days], "CE", HORIZONS, "5m")
        members = list(canonical["corpus"])
        self.assertTrue(members)

        rng = random.Random(20260928)
        shuffled = sorted(members, key=lambda _m: rng.random())
        reversed_ = list(reversed(members))

        def _shaped(result):
            return [
                {
                    "pattern_id": p["pattern_id"],
                    "sample_size": p["sample_size"],
                    "sample_tier": p["sample_tier"],
                    "definition": p["definition"],
                    "representative_features": p["representative_features"],
                }
                for p in result["patterns"]
            ]

        def _discover_with(corpus_order):
            with mock.patch(
                "mbie.patterns._load_corpus_decisions",
                return_value=dict(canonical, corpus=corpus_order),
            ):
                return _shaped(discover_patterns(SEED_INDEX, self.days, option_type="CE"))

        base = _discover_with(members)
        self.assertTrue(base, "clustering produced no patterns to compare")
        self.assertEqual(_discover_with(shuffled), base)
        self.assertEqual(_discover_with(reversed_), base)
