"""LangGraph orchestration: the graph's shape and its validation contract.

The audit's concern with this layer was not the graph mechanics but what it is
allowed to conclude.  So these tests pin three things:

* input validation is a real gate -- a bad index or timestamp stops the run and
  is reported, not carried forward;
* grounding runs on the response and its report reaches ``to_dict()`` whether or
  not it is fatal, so a consumer can see an ungrounded number;
* the state carries facts and a response, and has no field that could be read
  as an order.  (No LLM is called: these exercise the deterministic nodes.)
"""
from __future__ import annotations

import json
from dataclasses import replace

from django.test import SimpleTestCase, TestCase

from mbie.langgraph_orchestration.graph import (
    create_langgraph_orchestration_graph,
    response_validation,
    run_langgraph_orchestration,
    validate_input,
)
from mbie.langgraph_orchestration.state import OrchestrationState
from mbie.state import snapshot

TS = "2026-09-28T10:30:00+05:30"


def state(**over):
    base = dict(
        request_id="req-1", index="NIFTY", timestamp=TS,
        market_state=None, is_valid=False, validation_errors=[],
    )
    base.update(over)
    return OrchestrationState(**base)


class GraphTopologyTests(SimpleTestCase):
    def test_graph_builds(self):
        self.assertIsNotNone(create_langgraph_orchestration_graph())

    def test_every_stage_is_a_node(self):
        graph = create_langgraph_orchestration_graph()
        for node in ("validate_input", "validate_market_state",
                     "validate_data_quality", "assemble_evidence", "reason",
                     "contradiction_check", "response_generation",
                     "response_validation"):
            self.assertIn(node, graph.nodes, node)

    def test_entry_point_is_validation(self):
        edges = {(e.source, e.target) for e in create_langgraph_orchestration_graph()
                 .get_graph().edges}
        self.assertIn(("__start__", "validate_input"), edges)

    def test_terminal_node_is_response_validation(self):
        graph = create_langgraph_orchestration_graph()
        self.assertIn("response_validation", graph.get_graph().nodes)


class ValidateInputTests(SimpleTestCase):
    def test_a_valid_request_passes(self):
        out = validate_input(state())
        self.assertTrue(out.is_valid)
        self.assertEqual(out.validation_errors, [])
        self.assertIn("validate_input", out.executed_nodes)

    def test_missing_request_id_is_reported(self):
        out = validate_input(state(request_id=""))
        self.assertFalse(out.is_valid)
        self.assertIn("Missing request_id", out.validation_errors)

    def test_missing_index_is_reported(self):
        out = validate_input(state(index=""))
        self.assertFalse(out.is_valid)
        self.assertIn("Missing index", out.validation_errors)

    def test_unknown_index_is_reported(self):
        out = validate_input(state(index="FINNIFTY"))
        self.assertFalse(out.is_valid)
        self.assertTrue(any("FINNIFTY" in e for e in out.validation_errors))

    def test_bad_timestamp_is_reported(self):
        out = validate_input(state(timestamp="not-a-time"))
        self.assertFalse(out.is_valid)
        self.assertTrue(any("timestamp" in e for e in out.validation_errors))

    def test_errors_accumulate_rather_than_stopping_at_the_first(self):
        out = validate_input(state(request_id="", index="FINNIFTY"))
        self.assertGreaterEqual(len(out.validation_errors), 2)

    def test_executed_nodes_is_append_only(self):
        one = validate_input(state())
        two = validate_input(one)
        self.assertEqual(two.executed_nodes.count("validate_input"), 2)


class ResponseValidationTests(SimpleTestCase):
    # Every number the response states appears in EVIDENCE, so this fixture is
    # a faithful response.  Invented numbers get their own test below.
    GOOD = {
        "headline": "PCR at 0.82 with call OI up 4%",
        "state": "RANGE_BOUND",
        "what_changed": ["call OI up 4%"],
        "why_it_matters": ["option writers are in control"],
        "historical_context": ["3 comparable sessions"],
        "trap_context": ["no active trap"],
        "contradictions": [],
        "risk_context": ["VIX at 12.45"],
        "confidence": "MEDIUM",
        "setup_status": "NOT_READY",
        "evidence": ["PCR 0.82"],
        "limitations": ["orderflow incomplete"],
    }

    # An evidence package that actually carries the numbers the response
    # cites, so grounding can distinguish "traces to evidence" from
    # "no evidence was supplied at all".
    EVIDENCE = {"market_facts": {"pcr": 0.82, "call_oi_change_pct": 4.0,
                               "comparable_sessions": 3.0, "vix": 12.45}}

    def _ready(self, response=None, evidence=None, **over):
        return state(
            market_state=snapshot("NIFTY", now=None),
            is_valid=True, validation_errors=[],
            evidence_package=self.EVIDENCE if evidence is None else evidence,
            structured_response=dict(self.GOOD if response is None else response),
            **over,
        )

    def test_a_complete_response_passes(self):
        out = response_validation(self._ready())
        self.assertTrue(out.response_validation_passed)
        self.assertEqual(out.errors, [])

    def test_a_missing_field_fails_with_the_field_named(self):
        bad = dict(self.GOOD)
        del bad["risk_context"]
        out = response_validation(self._ready(bad))
        self.assertFalse(out.response_validation_passed)
        self.assertTrue(any("risk_context" in e for e in out.errors))

    def test_a_wrong_type_fails(self):
        out = response_validation(self._ready(dict(self.GOOD, what_changed="nope")))
        self.assertFalse(out.response_validation_passed)
        self.assertTrue(any("what_changed" in e for e in out.errors))

    def test_grounding_report_is_always_written(self):
        out = response_validation(self._ready())
        report = out.metadata.get("grounding")
        self.assertIsNotNone(report, "the grounding report must reach the consumer")
        self.assertIn("grounded_ok", report)

    def test_a_grounded_response_reports_grounded(self):
        out = response_validation(self._ready())
        report = out.metadata["grounding"]
        self.assertTrue(report["grounded_ok"])
        self.assertTrue(report["checked"] > 0, "nothing was actually examined")
        self.assertEqual(report["ungrounded"], [])

    def test_no_evidence_package_grounds_nothing(self):
        out = response_validation(self._ready(evidence={}))
        self.assertFalse(out.metadata["grounding"]["grounded_ok"])
        self.assertTrue(out.response_validation_passed,
                        "still surfaced, not fatal")

    def test_an_invented_number_is_reported_but_not_fatal_by_default(self):
        bad = dict(self.GOOD, headline="4800 trades were sold today")
        out = response_validation(self._ready(bad))
        report = out.metadata["grounding"]
        self.assertFalse(report["grounded_ok"])
        self.assertTrue(report["ungrounded"])
        self.assertTrue(out.response_validation_passed, "surfaced, not rejected")
        self.assertTrue(out.metadata.get("warnings"))

    def test_strict_grounding_rejects_an_invented_number(self):
        bad = dict(self.GOOD, headline="4800 trades were sold today")
        out = response_validation(self._ready(bad), strict_grounding=True)
        self.assertFalse(out.response_validation_passed)
        self.assertFalse(out.metadata["grounding"]["grounded_ok"])

    def test_validation_is_skipped_when_the_run_is_already_invalid(self):
        out = response_validation(state(is_valid=False))
        self.assertFalse(out.response_validation_passed)
        self.assertNotIn("grounding", out.metadata)

    def test_a_run_without_a_response_is_not_a_pass(self):
        out = response_validation(self._ready(response={}))
        self.assertFalse(out.response_validation_passed)


class StateContractTests(TestCase):
    def test_to_dict_is_json_serializable(self):
        s = state(market_state=snapshot("NIFTY", now=None), is_valid=True)
        json.dumps(s.to_dict())

    def test_executed_nodes_starts_empty_and_never_resets(self):
        s = state()
        self.assertEqual(s.executed_nodes, [])
        s2 = replace(s, executed_nodes=s.executed_nodes + ["a"])
        self.assertEqual(s2.executed_nodes, ["a"])

    def test_state_declares_no_execution_field(self):
        """The state docstring promises no order objects.  Enforce it."""
        banned = ("order", "position", "quantity", "qty", "lots",
                  "broker", "credential", "token", "account")
        for name in OrchestrationState.__dataclass_fields__:
            for b in banned:
                self.assertNotIn(b, name, f"{name} looks like execution authority")

    def test_replace_does_not_mutate_the_original(self):
        s = state()
        replace(s, current_node="x")
        self.assertEqual(s.current_node, "")


class RunEndToEndTests(TestCase):
    """Runs the deterministic graph with no market state, which must produce a
    reported error rather than a confident answer."""

    def test_run_without_market_state_reports_the_gap(self):
        result = run_langgraph_orchestration("req-2", "NIFTY", TS)
        self.assertIsInstance(result, dict)
        self.assertFalse(result["is_valid"])
        self.assertTrue(result["validation_errors"])
        self.assertTrue(any("market_state" in e for e in result["validation_errors"]))

    def test_result_is_json_serializable(self):
        result = run_langgraph_orchestration("req-3", "NIFTY", TS)
        json.dumps(result)

    def test_index_is_normalised(self):
        result = run_langgraph_orchestration("req-4", "nifty", TS)
        self.assertEqual(result["index"], "NIFTY")

    def test_run_never_reports_a_trade(self):
        result = run_langgraph_orchestration("req-5", "NIFTY", TS)
        self.assertIsNone(result["structured_response"])
        blob = json.dumps(result).lower()
        for word in ('"quantity"', '"lots"', '"order_id"', '"place_order"'):
            self.assertNotIn(word, blob)
