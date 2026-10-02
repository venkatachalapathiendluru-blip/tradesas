"""Grounding: every number the assistant states must trace to the evidence.

The audit found the reason step could state "PCR 1.45" or "4800 trades sold"
with nothing in the evidence package behind it -- an invented number presented
with the same confidence as a retrieved one.  ``check_response_grounding`` is
the guard, and it has to fail in the right direction:

* a claim with no matching evidence number is ``ungrounded``, never rounded in;
* an empty evidence package grounds nothing, rather than grounding everything;
* a year label is not a numeric claim, but "over 5000 trades" is;
* magnitude suffixes (``k``/``lakh``/``cr``) resolve to the same scale.
"""
from __future__ import annotations

from django.test import SimpleTestCase

from mbie.langgraph_orchestration.grounding import (
    NUMERIC_CLAIM_FIELDS,
    check_response_grounding,
    collect_evidence_numbers,
    extract_numeric_claims,
)

EVIDENCE = {
    "market_facts": {"pcr": 0.82, "spot": 23400.0},
    "historical_evidence": [{"volume": 5_000}, {"open_interest": 12.5}],
}


def resp(text, field="headline"):
    return {field: text}


class NumericClaimExtractionTests(SimpleTestCase):
    def test_plain_number_is_a_claim(self):
        claims = extract_numeric_claims("PCR sits at 0.82 today")
        self.assertEqual([c[1] for c in claims], [0.82])

    def test_percent_suffix_is_a_claim(self):
        self.assertEqual(len(extract_numeric_claims("up 3.5%")), 1)

    def test_year_label_is_not_a_claim(self):
        self.assertEqual(extract_numeric_claims("valid since 2024"), [])

    def test_year_is_still_a_claim_with_a_unit(self):
        """The year rule is a range test, not a shape test -- a real number in
        the year range must survive it."""
        claims = extract_numeric_claims("since 2024 we saw 5000 trades")
        values = [c[1] for c in claims]
        self.assertIn(5000, values)

    def test_magnitude_suffixes_resolve_to_one_scale(self):
        values = [c[1] for c in extract_numeric_claims("1.2k shares, 3 lakh, 2.5cr")]
        self.assertIn(1200.0, values)
        self.assertIn(300000.0, values)
        self.assertIn(25000000.0, values)

    def test_thousands_separator_is_handled(self):
        self.assertEqual([c[1] for c in extract_numeric_claims("12,500 traded")],
                         [12500.0])

    def test_empty_text_yields_nothing(self):
        self.assertEqual(extract_numeric_claims(""), [])
        self.assertEqual(extract_numeric_claims("no numbers here"), [])

    def test_date_and_clock_tokens_are_not_claims(self):
        """A timestamp like 2026-09-28T10:30 must not read as two numbers."""
        claims = extract_numeric_claims("as of 2026-09-28T10:30 the PCR was 0.82")
        self.assertEqual([c[1] for c in claims], [0.82])


class ResponseGroundingTests(SimpleTestCase):
    def test_claim_backed_by_evidence_is_grounded(self):
        r = check_response_grounding(resp("PCR is 0.82"), EVIDENCE)
        self.assertTrue(r["grounded_ok"])
        self.assertEqual(r["ungrounded"], [])
        self.assertEqual(r["grounded"], 1)
        self.assertEqual(r["checked"], 1)

    def test_invented_number_is_caught(self):
        r = check_response_grounding(resp("4800 trades were sold"), EVIDENCE)
        self.assertFalse(r["grounded_ok"])
        self.assertEqual(len(r["ungrounded"]), 1)
        self.assertEqual(r["ungrounded"][0]["claimed"], "4800")
        self.assertEqual(
            r["ungrounded"][0]["reason"], "NO_EVIDENCE_NUMBER_MATCHES",
        )

    def test_evidence_numbers_are_all_discoverable(self):
        self.assertIn(0.82, collect_evidence_numbers(EVIDENCE))
        self.assertIn(5000.0, collect_evidence_numbers(EVIDENCE))
        self.assertIn(12.5, collect_evidence_numbers(EVIDENCE))

    def test_empty_evidence_grounds_nothing(self):
        """No evidence must not mean 'everything is fine'."""
        r = check_response_grounding(resp("PCR is 0.82"), {})
        self.assertFalse(r["grounded_ok"])
        self.assertEqual(r["checked"], 0)
        self.assertIn("note", r)

    def test_absent_response_is_not_grounded(self):
        for value in (None, "a string", 42):
            with self.subTest(value=value):
                r = check_response_grounding(value, EVIDENCE)
                self.assertFalse(r["grounded_ok"])

    def test_fields_outside_the_declared_set_are_not_grounded(self):
        r = check_response_grounding(
            {"internal_note": "4800 trades"}, EVIDENCE,
        )
        self.assertEqual(r["checked"], 0)
        self.assertTrue(r["grounded_ok"], "an unexamined field is not a pass/fail")

    def test_only_the_requested_fields_are_read(self):
        r = check_response_grounding(
            {"headline": "4800 trades", "why_it_matters": "4800 trades"},
            EVIDENCE, fields=("why_it_matters",),
        )
        self.assertEqual(r["fields_examined"], ["why_it_matters"])

    def test_nested_lists_are_walked(self):
        r = check_response_grounding(
            {"historical_context": ["a good day", {"note": "4800 trades"}]}, EVIDENCE,
        )
        self.assertEqual(len(r["ungrounded"]), 1)
        self.assertIn("historical_context", r["ungrounded"][0]["field"])

    def test_default_field_set_covers_the_public_response_shape(self):
        for name in ("headline", "why_it_matters", "risk_context", "limitations"):
            self.assertIn(name, NUMERIC_CLAIM_FIELDS)

    def test_strict_only_changes_the_verdict_not_the_findings(self):
        loose = check_response_grounding(resp("4800 trades"), EVIDENCE, strict=False)
        tight = check_response_grounding(resp("4800 trades"), EVIDENCE, strict=True)
        self.assertEqual(loose["ungrounded"], tight["ungrounded"])
        self.assertFalse(loose["grounded_ok"])
        self.assertFalse(tight["grounded_ok"])
        self.assertIn("note", tight)

    def test_mixed_grounded_and_invented_claims_fail_as_a_whole(self):
        r = check_response_grounding(
            resp("PCR 0.82 with 4800 trades sold"), EVIDENCE,
        )
        self.assertEqual(r["grounded"], 1)
        self.assertEqual(len(r["ungrounded"]), 1)
        self.assertFalse(r["grounded_ok"])

    def test_allow_labels_false_treats_a_year_as_a_claim(self):
        text = "since 2024"
        self.assertEqual(extract_numeric_claims(text, allow_labels=True), [])
        self.assertEqual(len(extract_numeric_claims(text, allow_labels=False)), 1)
