"""P10 robustness: ``mbie.robustness``.

The point of this module is to make a result harder to believe.  So the tests
are mostly about honesty rather than about the numbers:

* the pure helpers are deterministic under a fixed seed, never mutate their
  input, and never perturb an outcome field;
* a placeholder that cannot be computed returns ``None`` with a reason rather
  than a plausible-looking constant -- several of these exist and the audit
  called them out;
* the corpus sweeps re-cost the same rows and re-derive labels from NET, so
  more cost can only make a result worse, never better.
"""
from __future__ import annotations

import random

from django.test import SimpleTestCase, TestCase

from mbie.robustness import (
    compute_txn_cost,
    divergence_statistic_ratio,
    probability_of_breakover,
    perturb_feature_vector,
    randomized_trade_order,
    regime_variation,
    slippage_sensitivity,
    time_period_variation,
    transaction_cost_sensitivity,
    txn_cost_bps_to_pct,
)
from tests.test_mbie_final_acceptance_remediation_2 import (
    SEED_INDEX,
    _RecordedHistoryMixin,
)

FEATS = {
    "session_minute": 60.0,          # leak-safe context
    "vwap_offset_pct": -0.12,
    "volatility_pct": 0.08,
    "volume_z": 1.2,
    "cvd_net_z": -0.4,
    "level_distance_pct": 0.05,
    "outcome": "TARGET_FIRST",       # must never be touched
    "return_pct": 35.0,
    "label": "TARGET_FIRST",
}


class PerturbationTests(SimpleTestCase):
    def test_a_copy_is_returned(self):
        out = perturb_feature_vector(FEATS)
        self.assertIsNot(out, FEATS)
        self.assertEqual(FEATS["vwap_offset_pct"], -0.12)

    def test_perturbable_dims_change(self):
        out = perturb_feature_vector(FEATS, perturbation_pct=0.5)
        self.assertNotEqual(out["volatility_pct"], FEATS["volatility_pct"])

    def test_outcome_fields_are_never_perturbed(self):
        out = perturb_feature_vector(FEATS, perturbation_pct=0.9)
        for key in ("outcome", "return_pct", "label"):
            self.assertEqual(out[key], FEATS[key], key)

    def test_session_minute_is_not_perturbed(self):
        out = perturb_feature_vector(FEATS, perturbation_pct=0.5)
        self.assertEqual(out["session_minute"], FEATS["session_minute"])

    def test_values_are_clipped_at_zero(self):
        out = perturb_feature_vector(
            dict(FEATS, level_distance_pct=0.0001), perturbation_pct=0.9,
        )
        self.assertGreaterEqual(out["level_distance_pct"], 0.0)

    def test_a_fixed_seed_is_reproducible(self):
        a = perturb_feature_vector(FEATS, rng=random.Random(7))
        b = perturb_feature_vector(FEATS, rng=random.Random(7))
        self.assertEqual(a, b)

    def test_different_seeds_differ(self):
        a = perturb_feature_vector(FEATS, rng=random.Random(7))
        b = perturb_feature_vector(FEATS, rng=random.Random(8))
        self.assertNotEqual(a["volatility_pct"], b["volatility_pct"])

    def test_zero_perturbation_is_the_identity_on_perturbable_dims(self):
        out = perturb_feature_vector(FEATS, perturbation_pct=0.0)
        for key in ("vwap_offset_pct", "volatility_pct", "volume_z",
                    "cvd_net_z", "level_distance_pct"):
            self.assertEqual(out[key], FEATS[key], key)

    def test_a_negative_value_keeps_its_sign(self):
        """Clipping to zero would erase 'below VWAP' and turn a signed reading
        into a fabricated flat one."""
        out = perturb_feature_vector(FEATS, perturbation_pct=0.0)
        for key in ("vwap_offset_pct", "cvd_net_z"):
            self.assertEqual(out[key], FEATS[key], key)
        self.assertLess(out["vwap_offset_pct"], 0.0)
        self.assertLess(out["cvd_net_z"], 0.0)

    def test_values_stay_inside_their_dimension_bounds(self):
        out = perturb_feature_vector(
            dict(FEATS, vwap_offset_pct=0.99, volume_z=4.9), perturbation_pct=5.0,
        )
        self.assertLessEqual(out["vwap_offset_pct"], 1.0)
        self.assertLessEqual(out["volume_z"], 5.0)

    def test_a_none_value_is_left_alone(self):
        out = perturb_feature_vector(dict(FEATS, volume_z=None))
        self.assertIsNone(out["volume_z"])

    def test_missing_keys_do_not_raise(self):
        self.assertEqual(perturb_feature_vector({}), {})


class TransactionCostMathTests(SimpleTestCase):
    def test_bps_to_percent(self):
        self.assertAlmostEqual(txn_cost_bps_to_pct(1), 0.01)
        self.assertAlmostEqual(txn_cost_bps_to_pct(100), 1.0)

    def test_cost_scales_with_notional(self):
        self.assertAlmostEqual(compute_txn_cost(20, 10000.0), 20.0)
        self.assertAlmostEqual(compute_txn_cost(20, 5000.0), 10.0)

    def test_zero_bps_is_free(self):
        self.assertEqual(compute_txn_cost(0, 10000.0), 0.0)


class PlaceholderHonestyTests(SimpleTestCase):
    """These three cannot be computed without scipy.  Returning a number would
    be a fabrication, so they must return None."""

    def test_probability_of_breakover_is_none_not_a_guess(self):
        self.assertIsNone(probability_of_breakover(100, 60))

    def test_breakover_rejects_impossible_inputs(self):
        self.assertIsNone(probability_of_breakover(0, 0))
        self.assertIsNone(probability_of_breakover(10, 11))
        self.assertIsNone(probability_of_breakover(10, -1))

    def test_dsr_is_a_real_ratio(self):
        self.assertAlmostEqual(divergence_statistic_ratio({"metric": 10.0},
                                                          {"metric": 2.0}), 5.0)

    def test_dsr_is_none_when_a_denominator_is_zero(self):
        self.assertIsNone(divergence_statistic_ratio({"metric": 0.0}, {"metric": 2.0}))
        self.assertIsNone(divergence_statistic_ratio({"metric": 2.0}, {"metric": 0.0}))

    def test_dsr_above_one_means_it_did_not_generalise(self):
        self.assertGreater(divergence_statistic_ratio({"metric": 8.0},
                                                      {"metric": 2.0}), 1.0)


class TradeOrderTests(SimpleTestCase):
    def test_ordering_does_not_change_the_set(self):
        trades = [{"i": i} for i in range(20)]
        shuffled = randomized_trade_order(trades)
        self.assertEqual(sorted(t["i"] for t in shuffled),
                         sorted(t["i"] for t in trades))

    def test_the_input_is_not_mutated(self):
        trades = [{"i": i} for i in range(20)]
        before = [t["i"] for t in trades]
        randomized_trade_order(trades)
        self.assertEqual([t["i"] for t in trades], before)

    def test_a_fixed_seed_gives_a_known_permutation(self):
        trades = [{"i": i} for i in range(20)]
        a = randomized_trade_order(trades, rng=random.Random(3))
        b = randomized_trade_order(trades, rng=random.Random(3))
        self.assertEqual([t["i"] for t in a], [t["i"] for t in b])

    def test_empty_input(self):
        self.assertEqual(randomized_trade_order([]), [])


class CorpusSweepTests(_RecordedHistoryMixin, TestCase):
    """The sweeps re-cost a real corpus, so they are slower; the recorded
    history is seeded by the mixin."""

    def _days(self):
        return self.days

    def test_transaction_cost_sweep_is_monotone(self):
        """More cost can only hurt.  A sweep where a later level wins is a bug,
        not a finding."""
        exps = transaction_cost_sensitivity(
            SEED_INDEX, self._days(), bps_range=(0, 40),
        )
        self.assertTrue(exps)
        avgs = [e.result["NET"]["avg_return_pct"] for e in exps]
        self.assertEqual(avgs, sorted(avgs, reverse=True))
        self.assertEqual([e.variation for e in exps], sorted(e.variation for e in exps))

    def test_transaction_cost_sweep_reports_both_buckets(self):
        e = transaction_cost_sensitivity(SEED_INDEX, self._days(),
                                        bps_range=(0, 10))[0]
        for bucket in ("GROSS", "COST", "SLIPPAGE", "NET"):
            self.assertIn(bucket, e.result)
        self.assertEqual(e.sample_size, sum(
            e.result[b]["target_count"] + e.result[b]["stop_count"]
            + e.result[b]["timeout_count"] for b in ("GROSS", "NET")
        ) // 2)

    def test_a_free_trade_costs_nothing(self):
        e = transaction_cost_sensitivity(SEED_INDEX, self._days(), bps_range=(0, 0))[0]
        self.assertEqual(e.result["COST"]["per_trade_pct"],
                         e.result["COST"]["avg_pct_points"])

    def test_slippage_sweep_is_monotone(self):
        exps = slippage_sensitivity(SEED_INDEX, self._days())
        avgs = [e.result["NET"]["avg_return_pct"] for e in exps]
        self.assertEqual(avgs, sorted(avgs, reverse=True))

    def test_slippage_sweep_holds_the_other_legs_constant(self):
        exps = slippage_sensitivity(SEED_INDEX, self._days())
        costs = {e.result["COST"]["per_trade_pct"] for e in exps}
        self.assertEqual(len(costs), 1, "the cost leg moved during a slippage sweep")

    def test_every_experiment_is_self_describing(self):
        for e in transaction_cost_sensitivity(SEED_INDEX, self._days(),
                                              bps_range=(0, 10)):
            d = e.to_dict()
            for key in ("name", "parameter", "variation", "dataset_period",
                        "parameters", "sample_size", "result", "interpretation"):
                self.assertIn(key, d)
            self.assertTrue(d["interpretation"], "a result with no reading")

    def test_regime_variation_groups_by_regime(self):
        exps = regime_variation(SEED_INDEX, self._days())
        self.assertTrue(exps)
        for e in exps:
            self.assertIn("regime", e.parameters)
            self.assertGreater(e.sample_size, 0)

    def test_time_period_variation_reports_a_period(self):
        exps = time_period_variation(SEED_INDEX,
                                     start_years=[2026], end_years=[2026])
        self.assertTrue(exps)
        for e in exps:
            self.assertEqual(e.dataset_period[0][:4], "2026")

    def test_a_sweep_never_reports_more_net_wins_than_gross(self):
        for e in transaction_cost_sensitivity(SEED_INDEX, self._days(),
                                             bps_range=(0, 40)):
            self.assertLessEqual(e.result["NET"]["target_count"],
                                 e.result["GROSS"]["target_count"])
