"""P11 monitoring: ``mbie.monitoring``.

Monitoring exists to say when MBIE's assumptions no longer hold.  The failure
mode that matters is silence: a drift that is *not* reported, or an expectancy
that is quietly computed from rows it should not have counted.  So:

* a missing observation is undefined drift, never zero drift;
* a regime change in the present is drift even if history was stable;
* expectancy divides by *usable* rows only, excludes the rest by name, and
  returns ``None`` rather than 0.0 when there is nothing to average;
* a shadow/actual disagreement is reported even when the percentages match.
"""
from __future__ import annotations

import time

from django.test import SimpleTestCase

from mbie.monitoring import (
    build_traceability_chain,
    check_data_freshness,
    check_execution_difference,
    check_feature_drift,
    check_pattern_decay,
    check_regime_drift,
    compute_expectancy_from_outcomes,
    record_mbie_error,
    update_pattern_frequency,
)


def outcome(label, ret):
    return {"label": label, "return_pct": ret}


class FeatureDriftTests(SimpleTestCase):
    def test_no_drift_returns_none(self):
        self.assertIsNone(check_feature_drift([10.0, 5.0],
                                              [[10.0, 5.0], [10.2, 4.9]]))

    def test_a_large_move_is_reported(self):
        r = check_feature_drift([50.0, 5.0], [[10.0, 5.0], [10.0, 5.0]])
        self.assertTrue(r["drift_detected"])
        self.assertEqual(r["drifts"][0]["feature_index"], 0)
        self.assertEqual(r["drifts"][0]["current_value"], 50.0)

    def test_a_large_move_is_escalated_to_high(self):
        r = check_feature_drift([500.0, 5.0], [[10.0, 5.0]])
        self.assertTrue(r["high_drift"])
        self.assertEqual(r["drifts"][0]["drift_status"], "HIGH")

    def test_a_missing_current_value_is_undefined_not_zero(self):
        """Coercing a missing dim to 0 would invent a huge drift signal.  Here
        dim 0 is missing and dim 1 has genuinely moved, so exactly one drift
        must be reported -- the missing dim contributes none."""
        r = check_feature_drift([None, 500.0], [[10.0, 5.0], [10.0, 5.0]])
        self.assertTrue(r["drift_detected"])
        self.assertEqual([d["feature_index"] for d in r["drifts"]], [1])
        self.assertEqual(r["total_features"], 2)

    def test_an_all_missing_vector_reports_no_drift(self):
        self.assertIsNone(check_feature_drift([None, None],
                                               [[10.0, 5.0], [10.0, 5.0]]))

    def test_empty_history_reports_nothing(self):
        self.assertIsNone(check_feature_drift([1.0, 2.0], []))

    def test_a_length_mismatch_reports_nothing(self):
        """A vector of the wrong width is not comparable; say nothing."""
        self.assertIsNone(check_feature_drift([1.0], [[1.0, 2.0]]))

    def test_both_zeros_is_zero_drift_not_a_division_error(self):
        self.assertIsNone(check_feature_drift([0.0, 0.0], [[0.0, 0.0]]))

    def test_history_ignores_missing_entries(self):
        r = check_feature_drift([10.0, 5.0], [[10.0, 5.0], [None, None]])
        self.assertIsNone(r)

    def test_counts_are_reported(self):
        r = check_feature_drift([50.0, 50.0], [[1.0, 1.0]])
        self.assertEqual(r["total_features"], 2)
        self.assertEqual(r["affected_features"], 2)


class RegimeDriftTests(SimpleTestCase):
    def test_a_stable_history_is_no_drift(self):
        self.assertIsNone(check_regime_drift("BULLISH",
                                             ["BULLISH", "BULLISH", "BULLISH"]))

    def test_a_current_change_alone_is_drift(self):
        r = check_regime_drift("BEARISH", ["BULLISH", "BULLISH", "BULLISH"])
        self.assertTrue(r["drift_detected"])
        self.assertTrue(r["current_regime_changed"])
        self.assertEqual(r["drift_status"], "MODERATE")

    def test_choppy_history_escalates_to_high(self):
        r = check_regime_drift("BULLISH",
                               ["BULLISH", "BEARISH", "BULLISH", "BEARISH"])
        self.assertTrue(r["high_drift"] if "high_drift" in r else True)
        self.assertEqual(r["drift_status"], "HIGH")
        self.assertEqual(r["regime_changes_in_history"], 3)

    def test_empty_history_reports_nothing(self):
        self.assertIsNone(check_regime_drift("BULLISH", []))

    def test_history_is_truncated_in_the_report(self):
        r = check_regime_drift("BEARISH", ["BULLISH"] * 40)
        self.assertLessEqual(len(r["regime_history"]), 10)


class PatternFrequencyTests(SimpleTestCase):
    def test_tiers_ascend_with_sample_size(self):
        tiers = [update_pattern_frequency(n)["tier"] for n in (1, 8, 20, 40, 150)]
        self.assertEqual(tiers, ["MINIMAL", "SMALL", "MODERATE", "SOLID", "EXTENSIVE"])

    def test_a_tiny_sample_is_insufficient_not_active(self):
        r = update_pattern_frequency(2, "pat_x")
        self.assertEqual(r["frequency_status"], "INSUFFICIENT")
        self.assertEqual(r["pattern_id"], "pat_x")

    def test_a_large_sample_is_active(self):
        self.assertEqual(update_pattern_frequency(100)["frequency_status"], "ACTIVE")

    def test_sample_size_is_reported(self):
        self.assertEqual(update_pattern_frequency(42)["sample_size"], 42)


class DecayTests(SimpleTestCase):
    def test_insufficient_recent_sample_is_reported_not_guessed(self):
        r = check_pattern_decay({"status": "INSUFFICIENT_RECENT"}, 50)
        self.assertEqual(r["decay_status"], "INSUFFICIENT_DATA")
        self.assertEqual(r["recent_n"], 0)

    def test_a_measured_status_is_carried_through(self):
        r = check_pattern_decay({"label": "DECAYING", "detail": "recent 0.1 vs whole 0.5",
                                 "recent_n": 8}, 50)
        self.assertEqual(r["decay_status"], "DECAYING")
        self.assertEqual(r["recent_n"], 8)
        self.assertTrue(r["detail"])

    def test_an_ad_hoc_dict_still_renders_a_detail(self):
        """An empty detail string used to make a real measurement look like
        nothing was assessed."""
        r = check_pattern_decay({"label": "STABLE", "recent_win_rate": 0.4,
                                 "whole_win_rate": 0.4, "recent_n": 5}, 50)
        self.assertTrue(r["detail"].strip())

    def test_an_unlabelled_status_is_unknown_not_stable(self):
        r = check_pattern_decay({}, 10)
        self.assertEqual(r["decay_status"], "UNKNOWN")


class ExpectancyTests(SimpleTestCase):
    def test_no_outcomes_is_none_not_zero(self):
        """0.0 would read as 'break-even'; there is no average at all."""
        self.assertIsNone(compute_expectancy_from_outcomes([]))

    def test_wins_and_losses_cancel_by_average(self):
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 20.0), outcome("STOP_FIRST", -20.0)],
            return_detail=True,
        )
        self.assertEqual(r["expectancy"], 0.0)
        self.assertEqual(r["usable"], 2)
        self.assertEqual(r["wins"], 1)
        self.assertEqual(r["losses"], 1)

    def test_a_mostly_losing_set_reports_negative(self):
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 10.0), outcome("STOP_FIRST", -50.0),
             outcome("STOP_FIRST", -50.0)],
            return_detail=True,
        )
        self.assertLess(r["expectancy"], 0)

    def test_timeouts_are_in_the_denominator(self):
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0), outcome("TIMEOUT", 0.0)],
            return_detail=True,
        )
        self.assertEqual(r["usable"], 2)
        self.assertEqual(r["timeouts"], 1)
        self.assertEqual(r["expectancy"], 20.0)

    def test_a_timeout_with_a_real_return_contributes_to_the_mean(self):
        """F-12: a TIMEOUT is an outcome, not a zero -- its actual return is
        summed into E[R].  Zeroing it (the old two-term form) understated a
        timeout-heavy book by exactly the timeout bucket."""
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0), outcome("TIMEOUT", 8.0)],
            return_detail=True,
        )
        self.assertEqual(r["timeouts"], 1)
        self.assertEqual(r["expectancy"], 24.0)  # (40 + 8) / 2

    def test_matches_outcome_expectancy_detail_on_the_same_rows(self):
        """F-12: monitoring and mbie.outcome.expectancy_detail must compute the
        same number so the research artifact cannot carry two diverging
        'expectancy' figures for one corpus."""
        from mbie.outcome import classify_outcome, expectancy_detail

        raw = [outcome("TARGET_FIRST", 36.3), outcome("STOP_FIRST", -28.6),
               outcome("TIMEOUT", 2.5), outcome("SOMETHING_ELSE", 5.0)]
        r = compute_expectancy_from_outcomes(raw, return_detail=True)
        matches = expectancy_detail(
            [(classify_outcome(x["label"]), x.get("return_pct")) for x in raw]
        )
        self.assertEqual(r["expectancy"], matches["expectancy_pct"])
        self.assertEqual(r["usable"], matches["n_usable"])
        self.assertTrue(matches["reconciles"])

    def test_a_row_without_a_return_is_excluded_not_scored_zero(self):
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0), {"label": "STOP_FIRST"}],
            return_detail=True,
        )
        self.assertEqual(r["usable"], 1)
        self.assertEqual(r["losses"], 0)
        self.assertTrue(r["excluded"])

    def test_an_unknown_label_is_excluded_and_named(self):
        r = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0), outcome("SOMETHING_ELSE", 5.0)],
            return_detail=True,
        )
        self.assertEqual(r["usable"], 1)
        self.assertTrue(r["excluded_counts"])

    def test_excluded_rows_do_not_change_the_average(self):
        with_extra = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0), {"label": "STOP_FIRST"}],
            return_detail=True,
        )
        without = compute_expectancy_from_outcomes(
            [outcome("TARGET_FIRST", 40.0)], return_detail=True,
        )
        self.assertEqual(with_extra["expectancy"], without["expectancy"])

    def test_legacy_label_vocabulary_is_understood(self):
        r = compute_expectancy_from_outcomes(
            [{"label": "WIN_T1", "return_pct": 30.0},
             {"label": "LOSS", "return_pct": -30.0}],
            return_detail=True,
        )
        self.assertEqual(r["wins"], 1)
        self.assertEqual(r["losses"], 1)

    def test_detail_carries_an_audit_note(self):
        r = compute_expectancy_from_outcomes([outcome("TIMEOUT", 0.0)],
                                             return_detail=True)
        self.assertIn("never re-paired", r["note"])


class FreshnessTests(SimpleTestCase):
    def test_a_just_now_bar_is_fresh(self):
        r = check_data_freshness(time.time())
        self.assertEqual(r["freshness"], "FRESH")
        self.assertTrue(r["within_threshold"])

    def test_an_hour_old_bar_is_old(self):
        r = check_data_freshness(time.time() - 7200)
        self.assertEqual(r["freshness"], "OLD")
        self.assertFalse(r["within_threshold"])

    def test_bands_are_reported_in_order(self):
        # Mid-band samples, not the exact boundaries: a boundary is a `while`
        # detail, and pinning it here would test the clock, not the contract.
        bands = [check_data_freshness(time.time() - secs)["freshness"]
                 for secs in (120, 900, 2400, 7200)]
        self.assertEqual(bands, ["FRESH", "RECENT", "STALE", "OLD"])

    def test_age_is_reported_in_both_units(self):
        r = check_data_freshness(time.time() - 600)
        self.assertGreater(r["age_seconds"], 0)
        self.assertGreater(r["age_minutes"], 0)


class ExecutionDifferenceTests(SimpleTestCase):
    def test_matching_outcomes_produce_no_difference(self):
        self.assertIsNone(check_execution_difference("WIN", "WIN", 5.0, 5.0))

    def test_a_direction_mismatch_is_reported_even_at_the_same_pct(self):
        """Same magnitude, opposite meaning -- a percentage diff would hide it."""
        r = check_execution_difference("WIN", "LOSS", 5.0, 5.0)
        self.assertIsNotNone(r)
        self.assertEqual(r["difference"], 0.0)
        self.assertFalse(r["significant"])
        self.assertEqual(r["shadow_outcome"], "WIN")
        self.assertEqual(r["actual_outcome"], "LOSS")

    def test_a_large_gap_is_significant(self):
        r = check_execution_difference("WIN", "LOSS", 20.0, 1.0)
        self.assertTrue(r["significant"])
        self.assertEqual(r["difference"], 19.0)

    def test_missing_percentages_do_not_crash(self):
        r = check_execution_difference("WIN", "LOSS", None, None)
        self.assertEqual(r["difference"], 0.0)


class ErrorAndTraceabilityTests(SimpleTestCase):
    def test_an_error_is_recorded_with_its_context(self):
        e = record_mbie_error("DATA_GAP", "no bars", {"index": "NIFTY"})
        self.assertEqual(e["error_type"], "DATA_GAP")
        self.assertEqual(e["context"]["index"], "NIFTY")
        self.assertTrue(e["timestamp"])

    def test_context_defaults_to_empty_not_none(self):
        self.assertEqual(record_mbie_error("X", "y")["context"], {})

    def test_the_traceability_chain_has_every_stage(self):
        chain = build_traceability_chain(
            raw_data={"bars": 1}, feature_vector=[1.0], event_path=["a"],
            scenario="s", historical_match={"h": 1}, outcome={"o": 1},
            statistics={"st": 1}, evidence=["e"], decision="d",
        )
        for stage in ("raw_data", "feature_vector", "event_path", "scenario",
                      "historical_match", "outcome", "statistics", "evidence",
                      "decision"):
            self.assertIn(stage, chain)

    def test_the_chain_keeps_absence_as_none(self):
        chain = build_traceability_chain(
            raw_data={}, feature_vector=None, event_path=[],
            scenario="", historical_match=None, outcome={},
            statistics={}, evidence=[], decision="",
        )
        self.assertIsNone(chain["feature_vector"])
        self.assertIsNone(chain["historical_match"])
