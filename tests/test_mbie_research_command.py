"""``manage.py mbie_research`` -- the research artifact command.

This is the only way a person runs the research stack by hand, so its contract
is about restraint:

* it runs on recorded data and refuses to run on none, rather than inventing a
  window;
* ``--stdout-only`` prints and writes nothing;
* it recommends nothing -- the artifact is evidence, and an expectancy (of
  whichever sign the corpus supports) has to survive into the output as
  exactly the mean it measured;
* the default write path puts the artifact in one place, named for its index
  and time.
"""
from __future__ import annotations

import json
import os
import tempfile
from io import StringIO

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from tests.test_mbie_final_acceptance_remediation_2 import (
    RECORDED_DAYS,
    SEED_INDEX,
    _RecordedHistoryMixin,
)


class RunCommandTests(_RecordedHistoryMixin, TestCase):
    def _run(self, *args, **kwargs):
        out = StringIO()
        err = StringIO()
        call_command("mbie_research", *args, stdout=out, stderr=err, **kwargs)
        return out.getvalue()

    def _artifact(self, *args, **kwargs):
        raw = self._run(*args, "--stdout-only", **kwargs)
        start = raw.index("{")
        return json.loads(raw[start:])

    def test_stdout_only_prints_valid_json(self):
        art = self._artifact("--index", SEED_INDEX, "--days", "3")
        json.dumps(art)
        self.assertTrue(art["research_only"])
        self.assertIn("stages", art)

    def test_artifact_states_it_is_research_only(self):
        art = self._artifact("--index", SEED_INDEX, "--days", "3")
        self.assertIs(art["research_only"], True)
        self.assertIn("No order", art["note"])

    def test_stdout_only_writes_no_file(self):
        before = set(os.listdir("."))
        self._run("--index", SEED_INDEX, "--days", "3", "--stdout-only")
        self.assertEqual(set(os.listdir(".")), before)

    def test_written_file_lands_in_the_requested_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = self._run("--index", SEED_INDEX, "--days", "3", "--out-dir", tmp)
            files = os.listdir(tmp)
            self.assertEqual(len(files), 1, raw)
            self.assertTrue(files[0].startswith(f"mbie_research_{SEED_INDEX}_"))
            self.assertTrue(files[0].endswith(".json"))
            with open(os.path.join(tmp, files[0])) as fh:
                self.assertTrue(json.load(fh)["research_only"])

    def test_artifact_names_the_index_and_window(self):
        art = self._artifact("--index", SEED_INDEX, "--days", "3")
        self.assertEqual(art["index"], SEED_INDEX)
        self.assertEqual(art["days"], list(RECORDED_DAYS))

    def test_index_is_upper_cased(self):
        art = self._artifact("--index", SEED_INDEX.lower(), "--days", "3")
        self.assertEqual(art["index"], SEED_INDEX)

    def test_end_flag_limits_the_window(self):
        art = self._artifact(
            "--index", SEED_INDEX, "--end", RECORDED_DAYS[0], "--days", "1"
        )
        self.assertEqual(art["days"], [RECORDED_DAYS[0]])

    def test_ask_fewer_days_returns_fewer_days(self):
        art = self._artifact("--index", SEED_INDEX, "--days", "2")
        self.assertEqual(art["days"], list(RECORDED_DAYS)[-2:])

    def test_unknown_index_fails_loudly(self):
        with self.assertRaises(CommandError):
            self._artifact("--index", "FINNIFTY", "--days", "3")

    def test_empty_database_refuses_rather_than_inventing(self):
        MarketRecord = self._get_market_record()
        MarketRecord.objects.all().delete()
        with self.assertRaises(CommandError) as ctx:
            self._artifact("--index", SEED_INDEX, "--days", "3")
        self.assertIn("Nothing to research", str(ctx.exception))

    @staticmethod
    def _get_market_record():
        from marketdata.models import MarketRecord
        return MarketRecord

    def test_elapsed_time_is_reported(self):
        art = self._artifact("--index", SEED_INDEX, "--days", "3")
        self.assertIsInstance(art["elapsed_seconds"], (int, float))


class NoDirectiveOutputTests(_RecordedHistoryMixin, TestCase):
    """A research artifact that reads like an instruction is a bug, whatever
    the numbers say."""

    def _artifact(self, *args):
        out = StringIO()
        call_command("mbie_research", *args, "--stdout-only",
                     stdout=out, stderr=StringIO())
        raw = out.getvalue()
        return json.loads(raw[raw.index("{"):])

    def test_no_order_language_in_the_artifact(self):
        blob = json.dumps(self._artifact("--index", SEED_INDEX, "--days", "3")).lower()
        for word in ("place_order", "order_id", "\"lots\"", "quantity"):
            self.assertTrue(word not in blob, f"{word} leaked into the artifact")

    def test_expectancy_survives_unaltered_as_the_true_mean(self):
        """The command must not launder the number: the reported monitoring
        expectancy is exactly E[R] over the corpus it measured, and it agrees
        with ``mbie.outcome.expectancy_detail`` on the same rows.  No re-pairing
        of excluded rows, no sign being forced.

        The original version asserted ``expectancy < 0``.  That was true only
        while the recorded corpus was a losing one -- and the recorded history
        is still being written by the platform, while the F-12 fix (timeouts
        summed at their real return) made the same fixture profitable.  A sign
        assertion pins the corpus, not the command, so this test asserts the
        algebraic identity instead and reports whatever sign the corpus has.
        """
        from mbie.outcome import HORIZONS, classify_outcome, expectancy_detail
        from mbie.patterns import _load_corpus_decisions

        art = self._artifact("--index", SEED_INDEX, "--days", "3")
        mon = art["stages"]["monitoring"]

        loaded = _load_corpus_decisions(SEED_INDEX, list(RECORDED_DAYS), "CE",
                                        HORIZONS, "5m")
        rows = [
            (classify_outcome(outcome.get("label")),
             outcome.get("return_pct"))
            for member in (loaded.get("corpus") or [])
            for outcome in [member.get("outcome") or {}]
        ]
        detail = expectancy_detail(rows)
        self.assertIsNotNone(detail["expectancy_pct"])
        self.assertEqual(mon["expectancy"], detail["expectancy_pct"])
        self.assertEqual(mon["usable"], detail["n_usable"])
        self.assertTrue(detail["reconciles"])
        # no re-pairing / renaming of excluded rows
        self.assertEqual(mon["wins"] + mon["losses"] + mon["timeouts"],
                         mon["usable"])
        self.assertIn("expectancy_note", mon)

    def test_data_gaps_are_reported_rather_than_hidden(self):
        stages = self._artifact("--index", SEED_INDEX, "--days", "3")["stages"]
        gaps = stages["reconstruction"]["detail"][0]["data_gaps"]
        self.assertTrue(gaps)
        for gap in gaps:
            self.assertIn("code", gap)
            self.assertTrue(gap["detail"], "a gap code without a reason")

    def test_dropped_feature_dimensions_are_disclosed(self):
        """A dimension that is not clustered on must say why in the artifact."""
        fs = self._artifact("--index", SEED_INDEX, "--days", "3")["stages"]["patterns"]["feature_space"]
        self.assertNotIn("volume_z", fs["dims_used"])
        dropped = {d["dim"]: d for d in fs["dims_dropped"]}
        self.assertIn("volume_z", dropped)
        self.assertEqual(dropped["volume_z"]["code"], "SOURCE_SUBSTITUTED")
        self.assertIn("volume_z", fs["dims_coverage"],
                      "a dropped dim must still report its coverage")
        # 106/29 since the recorded tape is seeded as UTC; the old 20/0 came from
        # the tape being misread as IST, 5h30m out of line with the bars.
        self.assertEqual(fs["dims_coverage"]["volume_z"]["train_observed"], 106)
        self.assertEqual(fs["dims_coverage"]["volume_z"]["oos_observed"], 29)

    def test_every_dimension_reconciles_against_its_own_denominator(self):
        """A dim's numbers must add up under the rule that actually governs it.

        A *kept* dim has its absent members train-mean-imputed, so
        ``observed + imputed == total``.  A *dropped* dim must not be imputed
        at all -- filling it would be inventing index volume out of tape -- so
        ``observed < total`` stands, and the shortfall has to be visible as a
        drop entry rather than hidden.  Applying the kept-dim rule to a dropped
        dim is the error this test exists to catch.
        """
        fs = self._artifact("--index", SEED_INDEX, "--days", "3")["stages"]["patterns"]["feature_space"]
        kept = set(fs["dims_used"])
        dropped = {d["dim"] for d in fs["dims_dropped"]}
        imputed = fs["dims_imputed_train_members"]

        self.assertTrue(fs["dims_coverage"], "coverage must be reported")
        for dim, cov in fs["dims_coverage"].items():
            with self.subTest(dim=dim):
                self.assertEqual(cov["train_total"], 140)
                self.assertLessEqual(cov["train_observed"], cov["train_total"])
                self.assertLessEqual(cov["oos_observed"], cov["oos_total"])
                if dim in kept:
                    self.assertNotIn(dim, dropped)
                    self.assertEqual(
                        cov["train_observed"] + imputed.get(dim, 0),
                        cov["train_total"],
                        f"kept dim {dim}: observed + imputed must equal total",
                    )
                else:
                    self.assertIn(dim, dropped,
                                  f"non-kept dim {dim} must carry a drop reason")
                    self.assertEqual(imputed.get(dim, 0), 0,
                                     f"dropped dim {dim} must not be imputed")
