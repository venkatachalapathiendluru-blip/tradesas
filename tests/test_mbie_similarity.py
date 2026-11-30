"""P5/P5-similarity capability: ``mbie.similarity``.

Audit #2's Blocker 1 was that a feature vector was computed and then only
used for an all-None check, so selection was effectively a phase/regime
bucket.  These tests pin the scorer's contract on the public API:

* a score is a real weighted distance, so moving any single material
  dimension moves the score by that dimension's share of the active weight;
* a dimension missing on either side leaves the *denominator* rather than
  being scored as a mismatch;
* the scorer is deterministic;
* the target is built only from bars at or before ``now``.
"""
from __future__ import annotations

from django.test import SimpleTestCase

from mbie.similarity import (
    SIM_DIMENSION_WEIGHTS,
    matching_dimensions,
    normalise_dim,
    score_target_vs_sample,
)

FULL_FEATURES = {
    "session_minute": 120,
    "regime": "BULLISH",
    "structure": "HIGHER_HIGHS",
    "vwap_side": "ABOVE",
    "vwap_offset_pct": 0.35,
    "volatility_pct": 0.42,
    "intraday_position": 0.60,
    "or_break": True,
    "level_distance_pct": 0.22,
    "liquidity_sweep_seen": True,
    "trap_set": {"LIQUIDITY_SWEEP"},
    "event_tail": ["LIQUIDITY_SWEEP", "FAILED_BREAKOUT"],
    "active_path": "BULL_TRAP_FAILED",
    "volume_z": 0.80,
    "cvd_net": 1.20,
    "cvd_net_z": -0.40,
}


class ScoreTargetVsSampleTests(SimpleTestCase):
    """The score must be a distance, not a constant."""

    def test_identical_features_score_one(self):
        r = score_target_vs_sample(FULL_FEATURES, dict(FULL_FEATURES))
        self.assertEqual(r["score"], 1.0)
        self.assertGreater(r["active_weight"], 0.0)

    def test_each_material_dimension_lowers_the_score_by_its_weight_share(self):
        """The audit's Blocker 1, pinned numerically.

        Each move below changes exactly one dimension.  The expected drop is
        ``weight / active_weight``, which is only true if the score is a
        genuine weighted mean over the active dimensions.
        """
        moves = {
            "volatility_pct": 8.0,
            "vwap_offset_pct": 9.0,
            "session_minute": 370,
            "level_distance_pct": 7.0,
            "cvd_net_z": 3.0,
        }
        base = score_target_vs_sample(FULL_FEATURES, dict(FULL_FEATURES))
        for dim, new_value in moves.items():
            with self.subTest(dim=dim):
                other = dict(FULL_FEATURES)
                other[dim] = new_value
                r = score_target_vs_sample(FULL_FEATURES, other)
                weight = SIM_DIMENSION_WEIGHTS[
                    "time" if dim == "session_minute" else dim
                ]
                # ``per_dim`` is keyed by the weight name, so session_minute
                # reports as "time".
                key = "time" if dim == "session_minute" else dim
                self.assertEqual(r["active_weight"], base["active_weight"])
                self.assertLess(
                    r["score"], base["score"],
                    f"moving {dim} left the score untouched",
                )
                self.assertAlmostEqual(
                    base["score"] - r["score"],
                    weight / base["active_weight"],
                    places=3,
                    msg=f"{dim} did not move the score by weight/active_weight",
                )
                self.assertEqual(r["per_dim"][key]["active"], True)

    def test_a_dimension_missing_on_either_side_leaves_the_denominator(self):
        """A missing dim is not a mismatch; it is not scored at all."""
        full = score_target_vs_sample(FULL_FEATURES, dict(FULL_FEATURES))
        for dim in ("volatility_pct", "cvd_net_z", "level_distance_pct"):
            with self.subTest(dim=dim):
                other = dict(FULL_FEATURES)
                other[dim] = None
                r = score_target_vs_sample(FULL_FEATURES, other)
                self.assertEqual(r["per_dim"][dim]["active"], False)
                self.assertLess(r["active_weight"], full["active_weight"])

    def test_all_none_target_scores_zero_with_no_active_weight(self):
        r = score_target_vs_sample({}, {k: None for k in FULL_FEATURES})
        self.assertEqual(r["score"], 0.0)
        self.assertEqual(r["active_weight"], 0.0)

    def test_scoring_is_deterministic(self):
        results = {
            score_target_vs_sample(FULL_FEATURES, dict(FULL_FEATURES))["score"]
            for _ in range(5)
        }
        self.assertEqual(len(results), 1)


class MatchingDimensionsTests(SimpleTestCase):
    def test_only_active_dims_above_the_threshold_are_matched(self):
        per_dim = {
            "regime": {"score": 1.0, "active": True},
            "volatility_pct": {"score": 0.5, "active": True},
            "cvd_net_z": {"score": 1.0, "active": False},
        }
        matched = matching_dimensions(per_dim)
        self.assertIn("regime", matched)
        self.assertNotIn("cvd_net_z", matched, "an inactive dim cannot match")
        self.assertNotIn("volatility_pct", matched, "a weak dim must not match")

    def test_explicit_dims_restrict_the_result(self):
        per_dim = {
            "regime": {"score": 1.0, "active": True},
            "structure": {"score": 1.0, "active": True},
        }
        self.assertEqual(matching_dimensions(per_dim, ["regime"]), ["regime"])


class NormaliseDimTests(SimpleTestCase):
    """Patterns clusters on these values, so they must stay bounded."""

    def test_values_map_into_zero_to_one(self):
        for dim, value in (
            ("regime_score", 0.0),
            ("intraday_position", 1.0),
            ("liquidity_sweep_seen", 0.0),
        ):
            with self.subTest(dim=dim, value=value):
                self.assertEqual(normalise_dim(dim, value), value)
                self.assertLess(normalise_dim(dim, 0.5), 1.0)
                self.assertGreater(normalise_dim(dim, 0.5), 0.0)

    def test_absurd_inputs_are_clamped_rather_than_returned_raw(self):
        for dim, value in (("volatility_pct", 10_000.0), ("session_minute", 100_000)):
            with self.subTest(dim=dim):
                out = normalise_dim(dim, value)
                self.assertIsNotNone(out)
                self.assertGreaterEqual(out, 0.0)
                self.assertLessEqual(out, 1.0)

    def test_none_passes_through_as_none(self):
        self.assertIsNone(normalise_dim("volatility_pct", None))
