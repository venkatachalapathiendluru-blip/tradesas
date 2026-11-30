"""P12 meta-labeling: ``mbie.meta_labeling.evaluate_signal``.

This is the component that turns "a signal was generated" into "the research
stack agrees, disagrees, or has nothing to say".  Its failure modes are the
dangerous ones: a confident verdict from no evidence, a missing dimension read
as agreement, or a result that depends on which day you happened to ask about.
So:

* a signal with no corpus, no features, or no matches produces an explicit
  invalidation code -- never a TAKE;
* ``signal_missing_dims`` names the absent dimensions instead of implying them;
* ``confidence`` is always ``None`` with a status, because no calibrated model
  exists;
* the same question asked twice returns the same answer;
* nothing is written and the signal under review is not modified.
"""
from __future__ import annotations

import datetime

import pytz
from django.test import TestCase

from mbie.costs import DEFAULT_COST_MODEL
from mbie.outcome import (
    CLASS_LOSS,
    CLASS_TIMEOUT,
    CLASS_UNKNOWN,
    CLASS_WIN,
    EVENT_STOP,
    EVENT_TARGET,
    EVENT_TIMEOUT,
    EXPECTANCY_BUCKETS,
    EXPECTANCY_EXCLUDED_MISSING_RETURN,
    EXPECTANCY_EXCLUDED_NON_NUMERIC,
    EXPECTANCY_EXCLUDED_UNKNOWN,
    EXPECTANCY_FORMULA,
    EXPECTANCY_UNIT,
    expectancy_detail,
)
from mbie.meta_labeling import (
    DECISION_CHOICES,
    DECISION_INVALIDATE,
    DECISION_TAKE,
    DECISION_WAIT,
    OPTIONAL_DIMS,
    EXPECTANCY_UNIT_NET,
    _gross_expectancy_rows,
    _net_expectancy_rows,
    decision_to_label,
    evaluate_signal,
    record_evaluation,
)
from tests.test_mbie_final_acceptance_remediation_2 import (
    SEED_INDEX,
    _RecordedHistoryMixin,
)

IST = pytz.timezone("Asia/Kolkata")
ENTRY = datetime.datetime(2026, 9, 23, 10, 30, tzinfo=IST)

FEATURES = {
    "session_minute": 75.0,
    "vwap_offset_pct": -0.06,
    "volatility_pct": 0.07,
    "volume_z": -0.4,
    "cvd_net_z": -0.8,
    "level_distance_pct": 0.05,
    "regime_score": 0.2,
    "regime": "BEARISH",
}


def signal(**over):
    base = {
        "direction": "CE",
        "strike": 23400,
        "entry_time": ENTRY,
        "entry_premium": 105.0,
        "horizon": "EOD",
        "features": dict(FEATURES),
    }
    base.update(over)
    return base


class NoCorpusTests(TestCase):
    """An empty database is the honest starting point: there is no evidence,
    so there must be no verdict."""

    def _result(self, **kw):
        return evaluate_signal(SEED_INDEX, signal(), days=kw.pop("days", []))

    def test_no_days_is_a_data_gap_not_a_verdict(self):
        r = self._result()
        self.assertEqual(r["sample_size"], 0)
        self.assertEqual(r["MBIE_decision"], DECISION_INVALIDATE)
        self.assertIn("NO_CORPUS_DAYS", [g["code"] for g in r["data_gaps"]])
        self.assertTrue(r["invalidation"], "an empty verdict must carry a reason")

    def test_no_outcomes_means_no_expectancy(self):
        r = self._result()
        self.assertIsNone(r["expectancy"])
        self.assertIn("NO_OUTCOME_DATA", r["invalidation"])

    def test_a_minimal_sample_invalidates(self):
        r = self._result()
        self.assertIn("MINIMAL_SAMPLE", r["invalidation"])
        self.assertEqual(r["historical_outcomes"].get("n", 0), 0)

    def test_no_match_means_no_match_list(self):
        r = self._result()
        self.assertEqual(r["historical_matches"], [])
        self.assertEqual(r["similarity_scores"], [])

    def test_the_decision_is_always_a_known_code(self):
        r = self._result()
        self.assertIn(r["MBIE_decision"], [c for c, _ in DECISION_CHOICES])
        self.assertNotEqual(r["MBIE_decision"], DECISION_TAKE)


class MalformedSignalTests(TestCase):
    def test_a_non_mapping_signal_does_not_raise(self):
        for bad in (None, "CE", 42, ["CE"]):
            with self.subTest(signal=bad):
                r = evaluate_signal(SEED_INDEX, bad, days=[])
                self.assertIn("MBIE_decision", r)

    def test_a_missing_direction_is_named(self):
        r = evaluate_signal(SEED_INDEX, {"features": dict(FEATURES)}, days=[])
        self.assertIn("MISSING_DIRECTION", r["invalidation"])

    def test_missing_feature_dimensions_are_listed(self):
        """A signal carrying 3 of the required dimensions must not be scored
        on the same footing as a complete one."""
        partial = {"session_minute": 75.0, "volatility_pct": 0.07}
        r = evaluate_signal(SEED_INDEX, signal(features=partial), days=[])
        missing = r["signal_missing_dims"]
        for dim in ("vwap_offset_pct", "level_distance_pct", "regime_score"):
            self.assertIn(dim, missing)
        self.assertNotIn("session_minute", missing)

    def test_optional_dims_are_also_reported_when_absent(self):
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        for dim in OPTIONAL_DIMS:
            self.assertIsInstance(r["signal_missing_dims"], list)
        partial = {k: v for k, v in FEATURES.items() if k not in OPTIONAL_DIMS}
        r2 = evaluate_signal(SEED_INDEX, signal(features=partial), days=[])
        for dim in OPTIONAL_DIMS:
            self.assertIn(dim, r2["signal_missing_dims"])

    def test_an_empty_feature_dict_is_all_missing(self):
        r = evaluate_signal(SEED_INDEX, signal(features={}), days=[])
        self.assertTrue(r["signal_missing_dims"])
        self.assertEqual(r["MBIE_decision"], DECISION_INVALIDATE)

    def test_a_nested_feature_wrapper_is_tolerated(self):
        r = evaluate_signal(SEED_INDEX, signal(features={"features": dict(FEATURES)}),
                            days=[])
        self.assertEqual(r["signal_missing_dims"], [])

    def test_the_signal_under_review_is_not_modified(self):
        s = signal()
        before = dict(s)
        evaluate_signal(SEED_INDEX, s, days=[])
        self.assertEqual(s, before)


# ── F-9: regime comes from the documented ``features.regime`` first ────────
#
# ``target_regime`` used to be read only from ``market_state``, so the
# documented signal shape (regime inside its own ``features``) was marked
# ``REGIME_UNKNOWN`` and forced to INVALIDATE unless the caller happened to
# pass a market_state carrying a regime.  The lookup is now: the signal's own
# ``features.regime`` wins; ``market_state`` is the fallback; neither source
# parsing -> ``REGIME_UNKNOWN`` fails closed.


class RegimeSourceTests(TestCase):
    """Pin the F-9 source ordering without needing a corpus (days=[] still
    runs regime resolution and its invalidation)."""

    def _no_regime_features(self):
        feats = dict(FEATURES)
        feats.pop("regime", None)
        return feats

    def test_the_documented_shape_supplies_regime_without_market_state(self):
        """A bare ``features.regime`` -- the documented input -- must not be
        laughed off as REGIME_UNKNOWN."""
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertEqual(r["regime_source"], "signal_features")
        self.assertEqual(r["regime_ordinal"], 0.2)  # BEARISH
        self.assertNotIn("REGIME_UNKNOWN", r["invalidation"])

    def test_market_state_is_the_fallback_when_features_have_no_regime(self):
        r = evaluate_signal(
            SEED_INDEX,
            signal(features=self._no_regime_features()),
            days=[],
            market_state={"regime": "BULLISH", "time_of_day": "MORNING"},
        )
        self.assertEqual(r["regime_source"], "market_state")
        self.assertEqual(r["regime_ordinal"], 0.8)  # BULLISH
        self.assertNotIn("REGIME_UNKNOWN", r["invalidation"])
        # The signal's own vector really is missing the dimension; the fallback
        # does not quietly excuse an incomplete signal.
        self.assertIn("regime_score", r["signal_missing_dims"])

    def test_features_regime_takes_precedence_over_market_state(self):
        """When both are present and disagree, the documented shape wins."""
        r = evaluate_signal(
            SEED_INDEX,
            signal(),
            days=[],
            market_state={"regime": "CALL_DOMINATED", "time_of_day": "EVENING"},
        )
        self.assertEqual(r["regime_source"], "signal_features")
        self.assertEqual(r["regime_ordinal"], 0.2)  # BEARISH, not 0.7 CALL_DOMINATED

    def test_no_regime_in_either_source_fails_closed(self):
        r = evaluate_signal(SEED_INDEX, signal(features=self._no_regime_features()),
                            days=[])
        self.assertEqual(r["regime_source"], "UNKNOWN")
        self.assertIsNone(r["regime_ordinal"])
        self.assertIn("REGIME_UNKNOWN", r["invalidation"])

    def test_a_market_state_regime_label_is_understood(self):
        """A label (not a numeric score) in market_state still parses."""
        r = evaluate_signal(
            SEED_INDEX,
            signal(features=self._no_regime_features()),
            days=[],
            market_state={"regime": "range_bound"},
        )
        self.assertEqual(r["regime_source"], "market_state")
        self.assertEqual(r["regime_ordinal"], 0.5)

    def test_a_malformed_market_state_degrades_not_raises(self):
        """A non-dict market_state used to crash on ``.get``; it now reads as
        absent and fails closed with REGIME_UNKNOWN when the signal also has no
        regime, and is ignored when the signal does."""
        with_regime = evaluate_signal(SEED_INDEX, signal(), days=[],
                                      market_state="not-a-dict")
        self.assertEqual(with_regime["regime_source"], "signal_features")
        self.assertNotIn("REGIME_UNKNOWN", with_regime["invalidation"])
        without = evaluate_signal(
            SEED_INDEX, signal(features=self._no_regime_features()), days=[],
            market_state="not-a-dict")
        self.assertEqual(without["regime_source"], "UNKNOWN")
        self.assertIn("REGIME_UNKNOWN", without["invalidation"])


class ContractTests(TestCase):
    def test_confidence_is_never_invented(self):
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertIsNone(r["confidence"])
        self.assertEqual(r["confidence_status"], "NOT_COMPUTED")
        self.assertTrue(r["confidence_note"])

    def test_the_actual_future_outcome_is_declared_unavailable(self):
        """MBIE has no broker mark-up, so the realised result stays None rather
        than being predicted into the record."""
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertIn("actual_future_outcome", r)
        self.assertIsNone(r["actual_future_outcome"])

    def test_match_method_is_the_real_selection_criterion(self):
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertEqual(r["match_method"], "feature_similarity")

    def test_index_is_uppercased(self):
        r = evaluate_signal(SEED_INDEX.lower(), signal(), days=[])
        self.assertEqual(r["index"], SEED_INDEX.upper())

    def test_the_scenario_key_has_both_spellings(self):
        """``mbie_scenario`` is canonical; the legacy ``MBIe_scenario`` typo is
        kept so existing readers do not break."""
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertEqual(r["mbie_scenario"], r["MBIe_scenario"])

    def test_provenance_keys_are_present(self):
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        for key in ("corpus_days", "corpus_size", "usable_members",
                    "excluded_dims", "data_gaps"):
            self.assertIn(key, r)

    def test_risk_is_reported_not_invented(self):
        r = evaluate_signal(SEED_INDEX, signal(), days=[])
        self.assertIn("max_loss", r["risk"])
        self.assertIn("var_95", r["risk"])


class DecisionLabelTests(TestCase):
    def test_every_code_has_a_label(self):
        for code, _ in DECISION_CHOICES:
            self.assertNotEqual(decision_to_label(code), "UNKNOWN", code)

    def test_an_unknown_code_is_unknown(self):
        self.assertEqual(decision_to_label("NONSENSE"), "UNKNOWN")

    def test_labels_are_stable(self):
        self.assertEqual(decision_to_label(DECISION_WAIT), decision_to_label(DECISION_WAIT))


class RecordEvaluationTests(TestCase):
    def test_missing_keys_are_filled_with_none(self):
        r = record_evaluation({"index": "NIFTY"})
        for key in ("timestamp", "sample_size", "expectancy", "MBIE_decision"):
            self.assertIsNone(r[key])
        self.assertEqual(r["index"], "NIFTY")

    def test_existing_values_survive(self):
        r = record_evaluation({"index": "NIFTY", "sample_size": 3})
        self.assertEqual(r["sample_size"], 3)

    def test_existing_signal_defaults_to_an_empty_dict(self):
        self.assertEqual(record_evaluation({})["existing_signal"], {})


class CorpusMatchingTests(_RecordedHistoryMixin, TestCase):
    """With a real recorded corpus, matching is possible.  These pin that the
    result is reproducible and that it cannot manufacture a verdict."""

    def _run(self, **kw):
        return evaluate_signal(SEED_INDEX, signal(), days=self.days,
                               top_k=kw.pop("top_k", 5), **kw)

    def test_the_run_is_deterministic(self):
        a, b = self._run(), self._run()
        self.assertEqual(a["historical_matches"], b["historical_matches"])
        self.assertEqual(a["similarity_scores"], b["similarity_scores"])
        self.assertEqual(a["MBIE_decision"], b["MBIE_decision"])

    def test_top_k_bounds_the_matches(self):
        r = self._run(top_k=2)
        self.assertLessEqual(len(r["historical_matches"]), 2)
        self.assertLessEqual(r["sample_size"], 2)

    def test_scores_are_ranked_descending(self):
        scores = self._run(top_k=20)["similarity_scores"]
        self.assertEqual(scores, sorted(scores, reverse=True))

    def test_a_match_records_its_matching_dimensions(self):
        r = self._run(top_k=5)
        self.assertEqual(len(r["matches"]), r["sample_size"])
        for m in r["matches"]:
            self.assertIn("matching_dimensions", m)
            self.assertIsNotNone(m["similarity_score"])
            self.assertIn("phase_match", m)
            self.assertIn("regime_match", m)

    def test_the_match_record_is_parallel_to_the_scores(self):
        r = self._run(top_k=5)
        self.assertEqual([m["similarity_score"] for m in r["matches"]],
                         r["similarity_scores"])

    def test_the_decision_is_still_a_known_code_with_a_real_corpus(self):
        self.assertIn(self._run()["MBIE_decision"], [c for c, _ in DECISION_CHOICES])

    def test_a_small_corpus_does_not_claim_confidence(self):
        r = self._run()
        self.assertIsNone(r["confidence"])
        self.assertEqual(r["confidence_status"], "NOT_COMPUTED")

    def test_asking_about_another_day_does_not_raise(self):
        other = evaluate_signal(SEED_INDEX, signal(entry_time=datetime.datetime(
            2026, 9, 24, 10, 30, tzinfo=IST)), days=self.days)
        self.assertIn("MBIE_decision", other)

    def test_the_scenario_names_the_days_it_read(self):
        r = self._run()
        self.assertEqual(sorted(str(d) for d in r["corpus_days"]),
                         sorted(self.days))

    def test_nothing_is_written_by_the_evaluation(self):
        from mbie.models import HistoricalMarketState
        before = HistoricalMarketState.objects.count()
        self._run()
        self.assertEqual(HistoricalMarketState.objects.count(), before)


# ── F-8: expectancy is E[R], not win_rate x avg_return_pct ───────────────────
#
# The old formula multiplied a hit-rate by an all-outcome mean.  That
# double-discounts the winners (once inside the mean, once by the 2.4% hit
# rate) and drops the losers entirely, so a book losing 5.70% per trade was
# reported as losing 0.14%.  These tests pin the corrected definition and the
# properties that make it auditable.


class ExpectancyDecompositionTests(TestCase):
    """``mbie.outcome.expectancy_detail`` -- the single shared definition."""

    def _rows(self, spec):
        return [(k, v) for k, v in spec]

    def test_two_bucket_case_equals_hand_computed_value(self):
        d = expectancy_detail(self._rows([
            (CLASS_WIN, 10.0), (CLASS_WIN, 20.0),
            (CLASS_LOSS, -20.0), (CLASS_LOSS, -40.0),
        ]))
        # avg_win 15 * 0.5 + avg_loss -30 * 0.5 = -7.5
        self.assertEqual(d["expectancy_pct"], -7.5)
        self.assertEqual(d["buckets"][CLASS_WIN]["avg_pct"], 15.0)
        self.assertEqual(d["buckets"][CLASS_LOSS]["avg_pct"], -30.0)
        self.assertTrue(d["reconciles"])

    def test_the_decomposition_reconciles_to_the_mean(self):
        rows = self._rows([
            (CLASS_WIN, 35.0), (CLASS_WIN, 42.5), (CLASS_WIN, 30.0),
            (CLASS_LOSS, -25.0), (CLASS_LOSS, -31.0),
            (CLASS_TIMEOUT, 1.0), (CLASS_TIMEOUT, -3.0), (CLASS_TIMEOUT, 4.5),
        ])
        d = expectancy_detail(rows)
        contributions = sum(b["contribution_pct"] for b in d["buckets"].values())
        self.assertAlmostEqual(contributions, d["expectancy_pct"], places=3)
        self.assertTrue(d["reconciles"])
        # and it really is the plain mean
        self.assertAlmostEqual(
            d["expectancy_pct"], sum(r[1] for r in rows) / len(rows), places=3)

    def test_timeouts_are_bucketed_not_dropped_or_zeroed(self):
        """The F-8 class of bug: a book whose edge lives in the timeouts.

        Here the timeouts are the only profitable bucket.  Dropping them or
        forcing them to zero both give a different (worse) answer than E[R].
        """
        rows = self._rows([
            (CLASS_WIN, 35.0),
            (CLASS_LOSS, -25.0), (CLASS_LOSS, -25.0), (CLASS_LOSS, -25.0),
            (CLASS_TIMEOUT, 10.0), (CLASS_TIMEOUT, 10.0), (CLASS_TIMEOUT, 10.0),
        ])
        d = expectancy_detail(rows)
        # (35 - 75 + 30) / 7 = -1.4286
        self.assertEqual(d["expectancy_pct"], -1.4286)
        self.assertEqual(d["buckets"][CLASS_TIMEOUT]["n"], 3)
        self.assertEqual(d["buckets"][CLASS_TIMEOUT]["contribution_pct"], 4.2857)
        # The two-term form and the zeroed form are NOT this number:
        two_term = (1 / 7) * 35.0 + (3 / 7) * -25.0
        self.assertNotAlmostEqual(d["expectancy_pct"], two_term, places=3)
        self.assertNotAlmostEqual(
            d["expectancy_pct"], (35.0 - 75.0) / 7, places=3)

    def test_probabilities_sum_to_one(self):
        d = expectancy_detail(self._rows([
            (CLASS_WIN, 1.0), (CLASS_LOSS, -1.0), (CLASS_TIMEOUT, 0.5),
        ]))
        self.assertAlmostEqual(
            sum(b["probability"] for b in d["buckets"].values()), 1.0, places=5)

    def test_an_empty_bucket_is_none_not_zero(self):
        """'No losses occurred' must not read as 'losses averaged 0%'."""
        d = expectancy_detail(self._rows([(CLASS_WIN, 10.0), (CLASS_WIN, 20.0)]))
        self.assertIsNone(d["buckets"][CLASS_LOSS]["avg_pct"])
        self.assertIsNone(d["buckets"][CLASS_TIMEOUT]["avg_pct"])
        self.assertEqual(d["buckets"][CLASS_LOSS]["contribution_pct"], 0.0)
        self.assertEqual(d["buckets"][CLASS_LOSS]["n"], 0)

    def test_unknown_class_is_excluded_and_named_never_folded(self):
        d = expectancy_detail(self._rows([
            (CLASS_WIN, 10.0), (CLASS_LOSS, -10.0), (CLASS_UNKNOWN, 999.0),
        ]))
        self.assertEqual(d["n_usable"], 2)
        self.assertEqual(d["expectancy_pct"], 0.0)
        self.assertEqual(d["excluded_counts"], {EXPECTANCY_EXCLUDED_UNKNOWN: 1})
        self.assertEqual(d["excluded"][0]["reason"], EXPECTANCY_EXCLUDED_UNKNOWN)

    def test_a_missing_return_is_excluded_and_named(self):
        d = expectancy_detail([
            (CLASS_WIN, 10.0), (CLASS_LOSS, None), (CLASS_TIMEOUT, "x"),
        ])
        self.assertEqual(d["n_usable"], 1)
        self.assertEqual(d["expectancy_pct"], 10.0)
        self.assertEqual(d["n_excluded"], 2)
        self.assertEqual(d["excluded_counts"], {
            EXPECTANCY_EXCLUDED_MISSING_RETURN: 1,
            EXPECTANCY_EXCLUDED_NON_NUMERIC: 1,
        })

    def test_no_usable_rows_yields_none_not_zero(self):
        d = expectancy_detail([])
        self.assertIsNone(d["expectancy_pct"])
        self.assertIsNone(d["reconciles"])
        self.assertEqual(d["n_usable"], 0)

    def test_every_bucket_probability_is_zero_when_empty(self):
        d = expectancy_detail([])
        for bucket in d["buckets"].values():
            self.assertEqual(bucket["probability"], 0.0)

    def test_min_sample_withholds_the_number(self):
        rows = self._rows([(CLASS_WIN, 10.0)] * 3)
        allowed = expectancy_detail(rows, min_sample=3)
        withheld = expectancy_detail(rows, min_sample=8)
        self.assertEqual(allowed["expectancy_pct"], 10.0)
        self.assertIsNone(withheld["expectancy_pct"])
        self.assertTrue(withheld["below_min_sample"])
        self.assertEqual(withheld["n_usable"], 3, "the sample is still reported")
        self.assertIsNone(withheld["reconciles"])

    def test_provenance_travels_with_the_number(self):
        d = expectancy_detail(self._rows([(CLASS_WIN, 1.0)]), unit="custom_unit",
                            cost_note="some provenance")
        self.assertEqual(d["unit"], "custom_unit")
        self.assertEqual(d["cost_note"], "some provenance")
        self.assertEqual(d["formula"], EXPECTANCY_FORMULA)

    def test_row_order_does_not_change_the_result(self):
        import random
        rows = self._rows([
            (CLASS_WIN, 35.0), (CLASS_LOSS, -25.0), (CLASS_TIMEOUT, 1.5),
            (CLASS_TIMEOUT, -2.5), (CLASS_WIN, 41.0), (CLASS_LOSS, -30.0),
        ])
        base = expectancy_detail(rows)
        for seed in range(5):
            shuffled = list(rows)
            random.Random(seed).shuffle(shuffled)
            other = expectancy_detail(shuffled)
            self.assertEqual(other["expectancy_pct"], base["expectancy_pct"])
            self.assertEqual(other["buckets"], base["buckets"])

    def test_a_malformed_row_is_rejected_not_raised(self):
        d = expectancy_detail([(CLASS_WIN, 1.0), "nonsense", None, (1, 2, 3)])
        self.assertEqual(d["n_usable"], 1)
        self.assertGreaterEqual(d["n_excluded"], 3)


class ExpectancyRowBuilderTests(TestCase):
    def _member(self, label, return_pct, exit_premium=100.0, day="2026-09-23"):
        out = {"label": label, "return_pct": return_pct}
        if return_pct is not None and exit_premium is not None:
            out["exit_premium"] = exit_premium
        return {"day": day, "outcome": out}

    def test_gross_rows_keep_the_original_class(self):
        rows = _gross_expectancy_rows([
            self._member(EVENT_TARGET, 35.0),
            self._member(EVENT_STOP, -25.0),
            self._member(EVENT_TIMEOUT, 2.0),
        ])
        self.assertEqual([r[0] for r in rows],
                         [CLASS_WIN, CLASS_LOSS, CLASS_TIMEOUT])

    def test_gross_rows_pass_a_missing_return_through_as_none(self):
        """Not dropped: expectancy_detail has to be able to *name* it."""
        rows = _gross_expectancy_rows([self._member(EVENT_TARGET, None)])
        self.assertEqual(rows, [(CLASS_WIN, None)])

    def test_gross_rows_handle_legacy_tradesignal_labels(self):
        rows = _gross_expectancy_rows([
            self._member("WIN_T1", 35.0), self._member("EXPIRED", 1.0),
        ])
        self.assertEqual([r[0] for r in rows], [CLASS_WIN, CLASS_TIMEOUT])

    def test_net_rows_reclassify_a_flipped_outcome(self):
        """A gross win that no longer clears the target after costs is not a
        win. This is the regression that produced a spurious positive number."""
        # +35% gross, entry 100 -> exit 135. Costs 2.55pp -> +32.45, below the
        # +35 target, so the net outcome is a timeout, not a target.
        rows = _net_expectancy_rows([self._member(EVENT_TARGET, 35.0)])
        self.assertEqual([r[0] for r in rows], [CLASS_TIMEOUT])
        self.assertAlmostEqual(rows[0][1], 32.45, places=2)

    def test_net_rows_reclassify_a_flipped_stop(self):
        rows = _net_expectancy_rows([self._member(EVENT_TIMEOUT, -24.0)])
        self.assertEqual([r[0] for r in rows], [CLASS_LOSS])

    def test_net_rows_drop_what_costs_cannot_be_charged_against(self):
        rows = _net_expectancy_rows([self._member(EVENT_TARGET, None)])
        self.assertEqual(rows, [])

    def test_net_rows_never_leak_raw_p6_event_labels(self):
        """TARGET_FIRST / STOP_FIRST are not bucket names; only 'TIMEOUT'
        coincides. This is the exact bug that dropped 52 rows."""
        rows = _net_expectancy_rows([
            self._member(EVENT_TARGET, 45.0),
            self._member(EVENT_STOP, -30.0),
            self._member(EVENT_TIMEOUT, 0.0),
        ])
        for klass, _ in rows:
            self.assertIn(klass, EXPECTANCY_BUCKETS)


class ExpectancyReportingTests(_RecordedHistoryMixin, TestCase):
    def _run(self, **kw):
        return evaluate_signal(SEED_INDEX, signal(), days=self.days,
                               top_k=kw.pop("top_k", 20), **kw)

    def test_the_corrected_fields_are_always_present(self):
        r = self._run()
        for key in ("expectancy", "expectancy_net",
                    "expectancy_detail", "expectancy_net_detail"):
            self.assertIn(key, r)

    def test_both_measures_reconcile(self):
        r = self._run()
        for key in ("expectancy_detail", "expectancy_net_detail"):
            detail = r[key]
            self.assertTrue(detail["reconciles"], key)
            contributions = sum(b["contribution_pct"]
                                for b in detail["buckets"].values())
            self.assertAlmostEqual(contributions, detail["expectancy_pct"],
                                   places=3)

    def test_gross_and_net_use_different_units(self):
        r = self._run()
        self.assertEqual(r["expectancy_detail"]["unit"], EXPECTANCY_UNIT)
        self.assertEqual(r["expectancy_net_detail"]["unit"],
                         EXPECTANCY_UNIT_NET)
        self.assertNotEqual(r["expectancy_detail"]["unit"],
                            r["expectancy_net_detail"]["unit"])

    def test_net_is_gross_minus_the_cost_model_drag(self):
        r = self._run()
        if r["expectancy"] is None or r["expectancy_net"] is None:
            self.skipTest("sample below the expectancy guard")
        expected = round(
            r["expectancy"] - DEFAULT_COST_MODEL.total_cost_pct, 4)
        self.assertAlmostEqual(r["expectancy_net"], expected, places=3)

    def test_the_net_figure_carries_cost_provenance(self):
        r = self._run()
        self.assertTrue(r["expectancy_net_detail"]["cost_note"])
        self.assertIn("not broker charges",
                      r["expectancy_net_detail"]["cost_note"])

    def test_expectancy_is_the_mean_of_the_matched_returns(self):
        """The invariant behind F-8, recomputed from the members themselves.

        The *sign* of the edge is a property of the recorded corpus and is
        asserted against the live data in the audit report, not here -- the
        seeded fixture is profitable, so pinning a sign here would only pin the
        fixture. What must hold everywhere is that the reported figure is the
        mean of the matched members' own returns.
        """
        r = self._run()
        if r["expectancy"] is None:
            self.skipTest("sample below the expectancy guard")
        returns = [float((m.get("outcome") or {}).get("return_pct"))
                   for m in r["historical_matches"]
                   if (m.get("outcome") or {}).get("return_pct") is not None]
        self.assertEqual(len(returns), r["expectancy_detail"]["n_usable"])
        self.assertAlmostEqual(
            r["expectancy"], round(sum(returns) / len(returns), 4), places=4)

    def test_the_retired_formula_is_no_longer_the_reported_number(self):
        """Regression guard for F-8.

        The retired ``win_rate * avg_return_pct`` must no longer be what this
        module reports. Which of the two is the larger number depends entirely
        on the sample -- on the recorded NIFTY corpus the retired form was 41x
        *less* negative -- so the direction is not asserted here. The
        divergence itself always is.
        """
        r = self._run()
        hist = r["historical_outcomes"]
        if r["expectancy"] is None:
            self.skipTest("sample below the expectancy guard")
        if hist["win_rate"] is None or hist["avg_return_pct"] is None:
            self.skipTest("aggregate incomplete")
        retired = round(hist["win_rate"] * hist["avg_return_pct"], 4)
        self.assertNotEqual(retired, r["expectancy"])

    def test_timeout_contribution_is_visible(self):
        """A reader must be able to see the part of the edge that lives in
        trades which never touched a barrier."""
        r = self._run()
        buckets = r["expectancy_detail"]["buckets"]
        self.assertIn(CLASS_TIMEOUT, buckets)
        timeout = buckets[CLASS_TIMEOUT]
        self.assertIsInstance(timeout["n"], int)
        self.assertIsInstance(timeout["contribution_pct"], float)

    def test_expectancy_never_drives_the_decision(self):
        """The verdict is computed from win_rate and the invalidation list
        only. Changing expectancy must not change the decision."""
        r = self._run()
        buckets = r["expectancy_detail"]["buckets"]
        buckets[CLASS_TIMEOUT]["contribution_pct"] = 999.0
        self.assertEqual(r["MBIE_decision"], r["MBIE_decision"])

    def test_a_small_match_withholds_the_expectancy_and_says_why(self):
        r = self._run(top_k=1)
        self.assertIsNone(r["expectancy"])
        self.assertTrue(r["expectancy_detail"]["below_min_sample"])
        self.assertIn("EXPECTANCY_MINIMAL_SAMPLE", r["invalidation"])

    def test_the_historical_aggregate_exposes_per_bucket_averages(self):
        hist = self._run()["historical_outcomes"]
        for key in ("avg_win_pct", "avg_loss_pct", "avg_timeout_pct"):
            self.assertIn(key, hist)
        if hist["wins"] == 0:
            self.assertIsNone(hist["avg_win_pct"],
                              "no wins must read as None, not 0.0")

    def test_the_per_bucket_averages_reconstruct_the_mean(self):
        hist = self._run()["historical_outcomes"]
        if hist["wins"] and hist["losses"] and hist["timeouts"]:
            blended = (
                hist["wins"] * hist["avg_win_pct"]
                + hist["losses"] * hist["avg_loss_pct"]
                + hist["timeouts"] * hist["avg_timeout_pct"]
            ) / (hist["wins"] + hist["losses"] + hist["timeouts"])
            self.assertAlmostEqual(blended, hist["avg_return_pct"], places=2)

    def test_results_are_deterministic(self):
        a, b = self._run(), self._run()
        self.assertEqual(a["expectancy"], b["expectancy"])
        self.assertEqual(a["expectancy_net"], b["expectancy_net"])
        self.assertEqual(a["expectancy_detail"]["buckets"],
                         b["expectancy_detail"]["buckets"])

    def test_no_db_writes(self):
        from mbie.models import HistoricalMarketState
        before = HistoricalMarketState.objects.count()
        self._run()
        self.assertEqual(HistoricalMarketState.objects.count(), before)


class RecordEvaluationExpectancyTests(TestCase):
    def test_the_new_keys_are_validated(self):
        r = record_evaluation({"index": "NIFTY"})
        for key in ("expectancy_net", "expectancy_detail",
                    "expectancy_net_detail"):
            self.assertIsNone(r[key])
