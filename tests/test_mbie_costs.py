"""P9 cost model: ``mbie.costs``.

The research stack reports gross option returns.  Real trading does not get
those, and the gap is the difference between a pattern that looks profitable on
paper and one that is not.  So the properties that matter:

* the four buckets are reported separately, and NET is exactly
  GROSS - COST - SLIPPAGE - brokerage -- no rounding drift, no other path;
* brokerage is a rupee-per-lot charge and is *never* expressed as a percentage
  without an entry premium and a lot size;
* a member with no numeric return is excluded and named, never re-paired with a
  neighbour and never counted as a zero;
* no usable outcomes returns a NOT-IMPLEMENTED shape, not a fabricated 0%.
"""
from __future__ import annotations

from django.test import SimpleTestCase

from mbie.costs import (
    DEFAULT_COST_MODEL,
    CostModel,
    apply_cost_model,
    entry_premium_from_outcome,
    evaluate_members,
    net_outcome_label,
)
from mbie.outcome import EVENT_STOP, EVENT_TARGET, EVENT_TIMEOUT


class CostModelTests(SimpleTestCase):
    def test_default_buckets_are_additive(self):
        m = DEFAULT_COST_MODEL
        self.assertAlmostEqual(m.total_cost_pct, m.transaction_cost_pct
                               + m.slippage_total_pct)

    def test_round_turn_doubles_the_drag(self):
        one = CostModel(round_turn=False)
        two = CostModel(round_turn=True)
        self.assertAlmostEqual(two.total_cost_pct, 2 * one.total_cost_pct)

    def test_model_is_frozen(self):
        with self.assertRaises(Exception):
            DEFAULT_COST_MODEL.spread_pct = 99.0

    def test_with_bps_returns_a_copy(self):
        base = CostModel(spread_pct=2.0)
        bigger = base.with_bps(50)
        self.assertAlmostEqual(bigger.spread_pct, 2.5)
        self.assertAlmostEqual(base.spread_pct, 2.0, "the original was mutated")

    def test_with_slippage_replaces_the_leg(self):
        m = CostModel(slippage_pct=0.5).with_slippage_pct(1.5)
        self.assertAlmostEqual(m.slippage_total_pct, 1.5)

    def test_to_dict_reports_every_component_and_its_provenance(self):
        d = CostModel().to_dict()
        for key in ("spread_pct", "slippage_pct", "charges_pct",
                    "brokerage_per_lot", "round_turn", "transaction_cost_pct",
                    "slippage_total_pct", "total_cost_pct", "provenance"):
            self.assertIn(key, d)
        self.assertTrue(d["provenance"])


class ApplyCostModelTests(SimpleTestCase):
    def test_net_is_gross_minus_the_two_legs(self):
        r = apply_cost_model(10.0)
        self.assertAlmostEqual(
            r["NET_return_pct"],
            r["GROSS_return_pct"] - r["COST_pct"] - r["SLIPPAGE_pct"],
            places=3,
        )

    def test_drag_is_the_difference_it_claims(self):
        r = apply_cost_model(10.0)
        self.assertAlmostEqual(r["total_drag_pct"],
                               r["GROSS_return_pct"] - r["NET_return_pct"], places=3)

    def test_buckets_are_named_and_separate(self):
        r = apply_cost_model(10.0)
        self.assertIn("COST_pct", r)
        self.assertIn("SLIPPAGE_pct", r)
        self.assertNotEqual(r["COST_pct"], r["SLIPPAGE_pct"])

    def test_a_loser_stays_a_loser(self):
        r = apply_cost_model(-1.0)
        self.assertLess(r["NET_return_pct"], r["GROSS_return_pct"])

    def test_costs_can_turn_a_thin_win_into_a_loss(self):
        thin = apply_cost_model(1.0)
        self.assertLess(thin["NET_return_pct"], 0,
                        "a 1% gross win is inside the cost band")

    def test_brokerage_is_omitted_without_a_premium_and_lot_size(self):
        m = CostModel(brokerage_per_lot=20.0)
        r = apply_cost_model(10.0, m)
        self.assertIsNone(r["brokerage_inr_per_lot"])
        self.assertEqual(r["NET_return_pct"],
                         apply_cost_model(10.0, m)["NET_return_pct"])

    def test_brokerage_is_applied_when_the_inputs_exist(self):
        m = CostModel(brokerage_per_lot=20.0)
        r = apply_cost_model(10.0, m, entry_premium=100.0, lot_size=65, lots=2)
        self.assertEqual(r["brokerage_inr_per_lot"], 40.0)
        self.assertLess(r["NET_return_pct"], 10.0 - r["COST_pct"] - r["SLIPPAGE_pct"])

    def test_a_zero_premium_does_not_explode(self):
        m = CostModel(brokerage_per_lot=20.0)
        r = apply_cost_model(10.0, m, entry_premium=0.0, lot_size=65)
        self.assertIsNone(r["brokerage_inr_per_lot"])
        self.assertIsInstance(r["NET_return_pct"], float)

    def test_round_turn_costs_more(self):
        self.assertLess(
            apply_cost_model(10.0, CostModel(round_turn=True))["NET_return_pct"],
            apply_cost_model(10.0, CostModel(round_turn=False))["NET_return_pct"],
        )

    def test_the_model_used_is_reported_back(self):
        r = apply_cost_model(10.0, CostModel(spread_pct=3.0))
        self.assertEqual(r["cost_model"]["spread_pct"], 3.0)

    def test_is_deterministic(self):
        self.assertEqual(apply_cost_model(10.0), apply_cost_model(10.0))


class NetOutcomeLabelTests(SimpleTestCase):
    def test_a_target_reached_gross_stops_reaching_it_net(self):
        """The P6 label must be re-derived from NET, not carried over from
        GROSS -- otherwise costs leave every marginal trade mislabelled."""
        gross_label = net_outcome_label(35.0)
        net = apply_cost_model(35.0)["NET_return_pct"]
        self.assertEqual(gross_label, EVENT_TARGET)
        self.assertNotEqual(net_outcome_label(net), EVENT_TARGET)

    def test_label_vocabulary_matches_the_outcome_module(self):
        self.assertEqual(net_outcome_label(100.0), EVENT_TARGET)
        self.assertEqual(net_outcome_label(-100.0), EVENT_STOP)
        self.assertEqual(net_outcome_label(0.0), EVENT_TIMEOUT)

    def test_thresholds_are_configurable(self):
        self.assertEqual(net_outcome_label(6.0, target_pct=5.0, stop_pct=-5.0),
                         EVENT_TARGET)


class EntryPremiumTests(SimpleTestCase):
    def test_premium_is_recovered_exactly(self):
        self.assertAlmostEqual(
            entry_premium_from_outcome({"exit_premium": 121.0, "return_pct": 21.0}),
            100.0, places=6,
        )

    def test_a_loss_recovers_too(self):
        self.assertAlmostEqual(
            entry_premium_from_outcome({"exit_premium": 80.0, "return_pct": -20.0}),
            100.0, places=6,
        )

    def test_missing_pieces_return_none(self):
        self.assertIsNone(entry_premium_from_outcome({}))
        self.assertIsNone(entry_premium_from_outcome({"exit_premium": 100.0}))
        self.assertIsNone(entry_premium_from_outcome({"return_pct": 10.0}))
        self.assertIsNone(entry_premium_from_outcome(None))
        self.assertIsNone(entry_premium_from_outcome("nope"))

    def test_an_impossible_return_returns_none(self):
        """A -100% return would divide by zero; report it, don't crash."""
        self.assertIsNone(entry_premium_from_outcome(
            {"exit_premium": 100.0, "return_pct": -100.0}
        ))


class EvaluateMembersTests(SimpleTestCase):
    def _member(self, day, ret, label=EVENT_TIMEOUT):
        return {"day": day, "outcome": {"return_pct": ret, "label": label}}

    def test_no_usable_rows_is_not_implemented_not_zero(self):
        r = evaluate_members([])
        self.assertFalse(r["net_implemented"])
        self.assertEqual(r["reason"], "NO_USABLE_OUTCOMES")
        self.assertEqual(r["sample_size"], 0)

    def test_every_member_is_counted_once(self):
        r = evaluate_members([self._member("2026-09-23", 10.0),
                              self._member("2026-09-24", -5.0),
                              self._member("2026-09-25", 0.0)])
        self.assertTrue(r["net_implemented"])
        self.assertEqual(r["sample_size"], 3)

    def test_missing_returns_are_excluded_and_named(self):
        r = evaluate_members([self._member("2026-09-23", 10.0),
                              {"day": "2026-09-24", "outcome": {}},
                              {"day": "2026-09-25", "outcome": {"return_pct": "abc"}}])
        self.assertEqual(r["sample_size"], 1)
        self.assertEqual({e["reason"] for e in r["excluded"]},
                         {"MISSING_RETURN_PCT", "NON_NUMERIC_RETURN_PCT"})
        self.assertEqual({e["day"] for e in r["excluded"]},
                         {"2026-09-24", "2026-09-25"})

    def test_excluded_rows_are_never_re_paired(self):
        """A member with no return must not inherit a neighbour's return."""
        r = evaluate_members([self._member("2026-09-23", 10.0),
                              {"day": "2026-09-24", "outcome": {}},
                              self._member("2026-09-25", 10.0)])
        self.assertEqual(r["sample_size"], 2)
        self.assertEqual(len(r["excluded"]), 1)
        self.assertAlmostEqual(r["NET"]["avg_return_pct"],
                               r["GROSS"]["avg_return_pct"] - r["COST"]["per_trade_pct"]
                               - r["SLIPPAGE"]["per_trade_pct"], places=3)

    def test_gross_and_net_counts_cover_the_same_rows(self):
        r = evaluate_members([self._member("2026-09-23", 40.0, EVENT_TARGET),
                              self._member("2026-09-24", -50.0, EVENT_STOP),
                              {"day": "2026-09-25", "outcome": {}}])
        self.assertEqual(r["sample_size"], 2)
        for bucket in ("GROSS", "NET"):
            total = (r[bucket]["target_count"] + r[bucket]["stop_count"]
                     + r[bucket]["timeout_count"])
            self.assertEqual(total, r["sample_size"], bucket)

    def test_a_marginal_gross_target_becomes_a_net_timeout(self):
        r = evaluate_members(
            [self._member("2026-09-23", 36.0, EVENT_TARGET)],
            CostModel(spread_pct=2.0, slippage_pct=0.5, charges_pct=0.05),
        )
        self.assertEqual(r["GROSS"]["target_count"], 1)
        self.assertEqual(r["NET"]["target_count"], 0)
        self.assertEqual(r["NET"]["timeout_count"], 1)
        self.assertEqual(r["label_flips"], 1)
        flip = r["label_flip_detail"][0]
        self.assertEqual(flip["day"], "2026-09-23")
        self.assertEqual(flip["GROSS_label"], EVENT_TARGET)
        self.assertEqual(flip["NET_label"], EVENT_TIMEOUT)
        self.assertLess(flip["NET_return_pct"], flip["GROSS_return_pct"])

    def test_costs_never_improve_the_average(self):
        members = [self._member("2026-09-23", 10.0),
                   self._member("2026-09-24", 10.0)]
        r = evaluate_members(members)
        self.assertLess(r["NET"]["avg_return_pct"], r["GROSS"]["avg_return_pct"])

    def test_the_cost_model_is_reported_back(self):
        r = evaluate_members([self._member("2026-09-23", 10.0)],
                             CostModel(spread_pct=4.0))
        self.assertEqual(r["cost_model"]["spread_pct"], 4.0)
        self.assertEqual(r["COST"]["per_trade_pct"], 4.0 + 0.05)

    def test_thresholds_are_reported(self):
        r = evaluate_members([self._member("2026-09-23", 10.0)],
                             target_pct=30.0, stop_pct=-30.0)
        self.assertEqual(r["target_pct"], 30.0)
        self.assertEqual(r["stop_pct"], -30.0)

    def test_none_members_do_not_raise(self):
        self.assertFalse(evaluate_members([None, {}])["net_implemented"])
