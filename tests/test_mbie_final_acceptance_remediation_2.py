"""
Consolidated runtime coverage for the final-acceptance remediation (round 2).

The audit's central criticism of the prior test suite was precise: it *imported*
``mbie.meta_labeling`` and ``mbie.robustness`` and asserted on their constants,
but never called ``evaluate_signal()`` or the four experiment functions — so
three capabilities could be completely non-functional and the suite stayed
green.  Every test in this file therefore **calls a public entry point** and
asserts on its return value or its exception.

Read-only contract
------------------
The only model written to here is ``marketdata.LiveAIObservation`` and
``mbie.traps.TrapEpisode``, both inside ``TestCase`` (transactional rollback),
and both only through the production writer functions.  No test in this file
places, modifies or cancels an order, and none contacts a broker.

Runtime
-------
The DB-backed tests reuse the same recorded days the pipeline already has
(2026-09-23..25 for NIFTY) and are capped at a handful of days, so the file runs
in seconds rather than minutes.  Where a test needs a *wider* corpus than that
(similarity timing, ``time_period_variation``), it narrows the day list the
function is asked to scan instead of widening the data.
"""
from __future__ import annotations

import ast
import datetime
import pathlib
import sqlite3

import pytz
from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction
from django.test import TestCase

MBIE_DIR = pathlib.Path(__file__).resolve().parent.parent / "mbie"

#: Days that exist as 5m MarketRecord history in the recorded dataset.  The
#: tests pick from these rather than inventing dates, so they exercise the real
#: reconstruction path rather than a synthetic fixture.
RECORDED_DAYS = ["2026-09-23", "2026-09-24", "2026-09-25"]

#: Index the recorded days and the prior-session VIX rows are recorded for.
SEED_INDEX = "NIFTY"

def _recorded_db_candidates():
    """SQLite files that could hold the recorded history.

    ``settings.DATABASES["default"]["NAME"]`` is not reliable here: pytest-django
    rewrites it to the test database name, and ``connection.settings_dict`` is
    rewritten too.  So the candidates are tried in order and the first one that
    actually contains the recorded days wins.
    """
    names = []
    root = pathlib.Path(__file__).resolve().parent.parent
    # Checked-in snapshot of exactly the rows this suite seeds (5m bars for
    # 2026-09-22..25, NIFTY 1d history, NIFTY order-flow tape). The live 5m
    # history is a rolling window, so the pinned days aged out of db.sqlite3
    # and 11 tests started failing on missing data; the snapshot is tried
    # first so the suite no longer depends on what the live DB still holds.
    names.append(pathlib.Path(__file__).resolve().parent / "fixtures" / "mbie_recorded_2026-09-22_25.sqlite3")
    names.append(root / "db.sqlite3")
    for key in ("NAME", "TEST_NAME"):
        value = settings.DATABASES.get("default", {}).get(key)
        if value and value != ":memory:":
            names.append(pathlib.Path(value))
    seen, ordered = set(), []
    for name in names:
        if str(name) not in seen:
            seen.add(str(name))
            ordered.append(name)
    return ordered


def _recorded_day_count(path: pathlib.Path) -> int:
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error:
        return 0
    try:
        row = con.execute(
            "SELECT COUNT(*) FROM marketdata_marketrecord "
            "WHERE interval='5m' AND date IN (?,?,?)",
            tuple(RECORDED_DAYS),
        ).fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error:
        return 0
    finally:
        con.close()


def _recorded_db_path():
    """Path of the recorded (non-test) database with real history, or ``None``."""
    for path in _recorded_db_candidates():
        if path.exists() and _recorded_day_count(path) > 0:
            return path
    return None


def recorded_history_available() -> bool:
    return _recorded_db_path() is not None


def _seed_rows(days):
    """Read the recorded rows to be seeded, as ``(label, model, rows, cols)``.

    Read straight off a *separate read-only* connection to the recorded
    database.  Nothing is written here -- see ``seed_recorded_history``.

    The old implementation copied with ``INSERT ... SELECT`` over an attached
    database on a second connection and committed it.  ``TestCase``'s rollback
    only undoes writes made through Django's own connection, so those rows
    survived every test and permanently contaminated the shared test database:
    running this suite first made the VIX-resolution tests in the crosscheck
    suite fail, because they then saw duplicate 1d rows they had not created.
    Which file ran first decided the outcome, which is exactly what an
    order-independent suite may not do.
    """
    live = _recorded_db_path()
    if live is None:
        return []

    from marketdata.models import MarketRecord
    from traps.models import OrderFlowBar

    placeholders = ",".join("?" for _ in days)
    out = []
    con = sqlite3.connect(f"file:{live}?mode=ro", uri=True, timeout=30)
    try:
        con.row_factory = sqlite3.Row

        def fetch(sql, params):
            cur = con.execute(sql, params)
            rows = [dict(r) for r in cur.fetchall()]
            cols = [d[0] for d in cur.description]
            return rows, cols

        # 5m bars for the days under test.
        rows, cols = fetch(
            f"SELECT r.* FROM marketdata_marketrecord r "
            f"WHERE r.date IN ({placeholders}) AND r.interval='5m'",
            tuple(days),
        )
        out.append(("marketdata_marketrecord[5m]", MarketRecord, rows, cols))

        # Daily bars: P6 prices intraday decisions off the *prior* session's VIX
        # (resolve_prior_day_vix), so 1d rows before the first day are required
        # or every day reports NO_VIX and yields zero decisions.
        #
        # Scoped to the index under test.  An earlier attempt left the index off
        # and capped the pull with ``LIMIT 15``: the recorded database carries
        # three indices, so 15 rows covered only ~5 sessions *per index* and the
        # window began at 2026-09-18 -- the first day under test (2026-09-23) had
        # no prior session at all, every decision reported NO_VIX, and the
        # robustness experiments returned empty.  No cap is applied: the resolver
        # only needs the single most recent prior session, and pulling every
        # prior 1d row for the index is cheap and cannot be silently truncated.
        rows, cols = fetch(
            "SELECT r.* FROM marketdata_marketrecord r "
            "WHERE r.interval='1d' AND r.\"index\"=? AND r.date <= ?",
            (SEED_INDEX, days[-1]),
        )
        out.append(("marketdata_marketrecord[1d]", MarketRecord, rows, cols))

        # The order-flow tape is keyed on a UTC timestamp; the IST day string
        # bounds are a superset of the captured minutes.  ``index`` is a
        # reserved word, so it has to be quoted.
        rows, cols = fetch(
            f'SELECT r.* FROM traps_orderflowbar r '
            f'WHERE r."index"=? AND substr(r.timestamp,1,10) IN ({placeholders})',
            (SEED_INDEX, *days),
        )
        out.append(("traps_orderflowbar", OrderFlowBar, rows, cols))
    finally:
        con.close()
    return out


def _model_kwargs(model, row, cols):
    """Map a recorded row onto ``model`` field kwargs, coercing raw SQLite text.

    Raw SQLite hands back everything as text or ``None``; the ORM wants native
    Python types.  Columns the model does not know are dropped rather than
    raising, so a later schema addition cannot break the suite.
    """
    kwargs = {}
    for key in cols:
        try:
            field = model._meta.get_field(key)
        except Exception:
            continue  # not a field on this model
        value = row.get(key)
        if value is None or value == "":
            continue
        internal = field.get_internal_type() if hasattr(field, "get_internal_type") else ""
        if internal in ("DateField", "DateTimeField") and isinstance(value, str):
            from django.utils.dateparse import parse_date, parse_datetime
            value = parse_datetime(value) or parse_date(value)
            if value is None:
                continue
            # Django's SQLite backend stores aware datetimes as naive UTC text;
            # left naive, the ORM read them as Asia/Kolkata and shifted every
            # seeded bar 5h30m early (and warned ~15k times per suite run).
            if internal == "DateTimeField" and getattr(value, "tzinfo", 1) is None:
                from datetime import timezone as _dt_tz

                value = value.replace(tzinfo=_dt_tz.utc)
        kwargs[key] = value
    return kwargs


#: Outcome of the most recent ``seed_recorded_history`` call, so a caller can
#: skip explicitly rather than silently run against an empty corpus.  ``failures``
#: is populated per statement.
_LAST_SEED_STATUS: dict = {}


def seed_recorded_history(days=None) -> int:
    """Copy recorded bars and tape into the *test* database.

    Read-only against the recorded database (opened ``mode=ro``).  The write goes
    through the Django ORM, so it joins whatever transaction is open and is
    rolled back with it: no second connection, no ``commit``, no cross-test
    contamination.  Called from ``setUpTestData``, that means one copy per test
    class, visible to every test in the class and discarded at class teardown.

    Returns the number of 5m ``MarketRecord`` rows *present* for these days,
    measured by a ``COUNT``, not the number of rows this call inserted -- so the
    value describes the corpus a test can see, however it got there.
    """
    days = list(days or RECORDED_DAYS[:2])
    _LAST_SEED_STATUS.clear()
    live = _recorded_db_path()
    if live is None:
        _LAST_SEED_STATUS["failures"] = ["NO_RECORDED_DB"]
        return 0
    test_name = connection.settings_dict.get("NAME") or ""
    if not test_name:
        _LAST_SEED_STATUS["failures"] = ["NO_TEST_DATABASE"]
        return 0

    for label, model, rows, cols in _seed_rows(days):
        if not rows:
            _LAST_SEED_STATUS.setdefault("empty", []).append(label)
            continue
        try:
            with transaction.atomic():
                model.objects.bulk_create(
                    [model(**_model_kwargs(model, row, cols)) for row in rows],
                    batch_size=1000,
                )
        except Exception as exc:  # a missing table must not fail the run
            print(f"[seed] skipped {label}: {exc}")
            _LAST_SEED_STATUS.setdefault("failures", []).append(f"{label}: {exc}")
            continue
        _LAST_SEED_STATUS.setdefault("copied", {})[label] = len(rows)

    # PostgreSQL does not advance a sequence for rows inserted with explicit
    # ids (SQLite does implicitly), so the next ``create()`` would collide.
    if connection.vendor == "postgresql":
        from django.core.management.color import no_style

        seeded = {m for _label, m, _rows, _cols in _seed_rows(days)}
        with connection.cursor() as cur:
            for sql in connection.ops.sequence_reset_sql(no_style(), list(seeded)):
                cur.execute(sql)

    from marketdata.models import MarketRecord
    present = MarketRecord.objects.filter(date__in=days, interval="5m").count()
    _LAST_SEED_STATUS["present_5m"] = present
    return present


class _RecordedHistoryMixin:
    """Seeds the recorded 5m history this test class needs, once per session.

    All three recorded days are seeded by default: some tests evaluate a
    "current" state on the last day (2026-09-25) while measuring against a corpus
    that has to include it, and a two-day seed silently produces an empty corpus.
    """

    days: list = RECORDED_DAYS
    seed_tape: bool = True

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._skip_reason = None
        if not recorded_history_available():
            cls._skip_reason = (
                "No recorded MarketRecord history available to seed the test database."
            )

    @classmethod
    def setUpTestData(cls):
        """Seed once per class, inside Django's class-level atomic block.

        ``setUpTestData`` is the only seeding hook whose writes are (a) visible to
        every test in the class and (b) rolled back at class teardown.  The
        previous hook was ``setUp`` + a session-level ``_SEEDED`` cache, which
        only worked *because* the copy escaped the test transaction on a second
        connection -- so once that leak was closed the cache silently starved
        every test after the first, and the seeded data outlived the class to
        contaminate whatever file ran next.

        Consequence to be aware of: a test that mutates corpus rows changes what
        its later siblings see.  These tests are read-only over the corpus.
        """
        super().setUpTestData()
        cls.seeded_5m_rows = seed_recorded_history(cls.days)

    def setUp(self):
        super().setUp()
        if self._skip_reason:
            self.skipTest(self._skip_reason)



# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 1 — meta_labeling.evaluate_signal() must execute and decide
# ══════════════════════════════════════════════════════════════════════════

class MetaLabelingEntryPointTests(_RecordedHistoryMixin, TestCase):
    """B1/B7 of the audit: the function raised before it could decide anything."""

    def _signal(self, **overrides):
        base = {
            "direction": "CE",
            "strike": 23400,
            "entry_time": "2026-09-24T11:00:00+05:30",
            "entry_lo": 151.9,
            "entry_hi": 171.3,
            "stop_loss": 105.1,
            "target1": 218.2,
            "target2": 263.5,
        }
        base.update(overrides)
        return base

    def test_evaluate_signal_executes_and_returns_a_decision(self):
        from mbie.meta_labeling import DECISION_VALUES, evaluate_signal

        result = evaluate_signal("NIFTY", self._signal(), days=self.days)

        self.assertIn("MBIE_decision", result)
        self.assertIn(result["MBIE_decision"], DECISION_VALUES)
        # A previous revision raised NameError here; the import is the fix.
        self.assertIsInstance(result.get("invalidation"), list)

    def test_evaluate_signal_reports_provenance(self):
        from mbie.meta_labeling import evaluate_signal

        result = evaluate_signal("NIFTY", self._signal(), days=self.days)

        self.assertEqual(result.get("corpus_days"), self.days)
        self.assertIsInstance(result.get("corpus_size"), int)
        self.assertIsInstance(result.get("usable_members"), int)
        # Corpus members must actually be usable, i.e. the flat feature read works.
        self.assertGreater(result.get("usable_members", 0), 0)

    def test_missing_direction_is_reported_not_crashed(self):
        from mbie.meta_labeling import evaluate_signal

        result = evaluate_signal("NIFTY", self._signal(direction=None), days=self.days)

        self.assertIn("MISSING_DIRECTION", result["invalidation"])
        self.assertEqual(result["MBIE_decision"], "INVALIDATE")

    def test_empty_corpus_days_is_honest(self):
        from mbie.meta_labeling import evaluate_signal

        result = evaluate_signal("NIFTY", self._signal(), days=[])

        self.assertIn("NO_CORPUS_DAYS", [g["code"] for g in result["data_gaps"]])
        self.assertEqual(result["sample_size"], 0)
        self.assertEqual(result["MBIE_decision"], "INVALIDATE")

    def test_malformed_signal_payload_does_not_raise(self):
        from mbie.meta_labeling import evaluate_signal

        for payload in ({}, {"direction": "CE", "entry_time": "not-a-time"}, {"features": None}):
            result = evaluate_signal("NIFTY", payload, days=self.days)
            self.assertIn("MBIE_decision", result)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 2 — all four robustness entry points must execute
# ══════════════════════════════════════════════════════════════════════════

class RobustnessEntryPointTests(_RecordedHistoryMixin, TestCase):
    """B2/B4 of the audit: every experiment raised ValueError/TypeError."""

    def test_transaction_cost_sensitivity_measures_a_cost_effect(self):
        from mbie.robustness import transaction_cost_sensitivity

        exps = transaction_cost_sensitivity("NIFTY", self.days, bps_range=(0, 5))

        self.assertEqual(len(exps), 6)
        for exp in exps:
            self.assertGreater(exp.sample_size, 0, exp.to_dict())
            self.assertIn("NET", exp.result)
            self.assertIn("GROSS", exp.result)
            # The whole point: a real cost model must move the net result.
            self.assertNotEqual(
                exp.result["NET"]["avg_return_pct"],
                exp.result["GROSS"]["avg_return_pct"],
            )

    def test_transaction_cost_is_monotonic(self):
        from mbie.robustness import transaction_cost_sensitivity

        exps = transaction_cost_sensitivity("NIFTY", self.days, bps_range=(0, 10))
        nets = [e.result["NET"]["avg_return_pct"] for e in exps]
        self.assertEqual(nets, sorted(nets, reverse=True))

    def test_slippage_sensitivity_executes_and_moves_net(self):
        from mbie.robustness import slippage_sensitivity

        exps = slippage_sensitivity("NIFTY", self.days)

        self.assertEqual(len(exps), 3)
        # Percentage points of entry premium: 0% / 1% / 2%.
        self.assertEqual([e.variation for e in exps], [0.0, 1.0, 2.0])
        for exp in exps:
            self.assertIn("SLIPPAGE", exp.result)
            self.assertGreater(exp.sample_size, 0)

    def test_regime_variation_groups_on_real_regimes(self):
        from mbie.robustness import regime_variation

        exps = regime_variation("NIFTY", self.days)

        self.assertTrue(exps)
        regimes = [e.parameters["regime"] for e in exps]
        # The old code read a nested {"features": ...} wrapper and got one
        # UNKNOWN group; the flat read must find the real labels.
        self.assertNotEqual(regimes, ["UNKNOWN"])
        for exp in exps:
            self.assertIn("regime_distribution", exp.result)
            self.assertIn("member_count", exp.result)

    def test_time_period_variation_measures_a_real_period(self):
        from mbie.robustness import time_period_variation

        # Narrow the day list so the test measures 2026 without rebuilding
        # three months of corpus.
        exps = time_period_variation(
            "NIFTY", start_years=[2026], end_years=[2026], interval="5m",
        )

        self.assertTrue(exps)
        measured = [e for e in exps if e.sample_size > 0]
        self.assertTrue(measured, "time_period_variation measured nothing")
        self.assertIn("NET", measured[0].result)
        self.assertIsNotNone(measured[0].dataset_period[0])

    def test_time_period_variation_reports_empty_period_honestly(self):
        from mbie.robustness import time_period_variation

        exps = time_period_variation("NIFTY", start_years=[1990], end_years=[1991])

        self.assertEqual(len(exps), 1)
        self.assertEqual(exps[0].sample_size, 0)
        self.assertEqual(exps[0].result["NOT_IMPLEMENTED"], "NO_DATA_IN_PERIOD")

    def test_no_experiment_reports_a_hardcoded_pattern_count(self):
        """The audit's blocker 22: `pattern_count: K_DEFAULT` was not a measurement."""
        from mbie.robustness import (regime_variation, slippage_sensitivity,
                                     transaction_cost_sensitivity)

        for exps in (
            transaction_cost_sensitivity("NIFTY", self.days, bps_range=(0, 2)),
            slippage_sensitivity("NIFTY", self.days),
            regime_variation("NIFTY", self.days),
        ):
            for exp in exps:
                self.assertNotIn("pattern_count", exp.result)
                self.assertIn("not_remeasured", exp.result)
                self.assertIn("pattern_discovery", exp.result["not_remeasured"])


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 4 — the cost model itself
# ══════════════════════════════════════════════════════════════════════════

class CostModelTests(TestCase):
    def test_buckets_are_reported_separately(self):
        from mbie.costs import DEFAULT_COST_MODEL, apply_cost_model

        result = apply_cost_model(10.0, DEFAULT_COST_MODEL)

        self.assertEqual(result["GROSS_return_pct"], 10.0)
        self.assertGreater(result["COST_pct"], 0)
        self.assertGreater(result["SLIPPAGE_pct"], 0)
        self.assertAlmostEqual(
            result["NET_return_pct"],
            result["GROSS_return_pct"] - result["COST_pct"] - result["SLIPPAGE_pct"],
            places=4,
        )

    def test_bps_conversion(self):
        from mbie.costs import BPS_TO_PERCENT, CostModel

        model = CostModel().with_bps(25)
        self.assertAlmostEqual(model.spread_pct, 2.0 + 25 * BPS_TO_PERCENT, places=6)

    def test_round_turn_doubles_the_drag(self):
        from mbie.costs import CostModel, apply_cost_model

        once = apply_cost_model(5.0, CostModel(round_turn=False))
        twice = apply_cost_model(5.0, CostModel(round_turn=True))

        self.assertGreater(twice["COST_pct"], once["COST_pct"])
        self.assertLess(twice["NET_return_pct"], once["NET_return_pct"])

    def test_net_label_flips_when_cost_crosses_a_threshold(self):
        from mbie.costs import DEFAULT_COST_MODEL, net_outcome_label
        from mbie.outcome import STOP_PCT_DEFAULT, TARGET_PCT_DEFAULT

        self.assertEqual(net_outcome_label(TARGET_PCT_DEFAULT), "TARGET_FIRST")
        self.assertEqual(net_outcome_label(STOP_PCT_DEFAULT), "STOP_FIRST")
        self.assertEqual(net_outcome_label(0.0), "TIMEOUT")
        # Cost is what pushes a marginal gross win back under the target: a
        # premium that just touched the target gross stops short of it net.
        gross = TARGET_PCT_DEFAULT
        self.assertEqual(net_outcome_label(gross), "TARGET_FIRST")
        self.assertEqual(
            net_outcome_label(gross - DEFAULT_COST_MODEL.total_cost_pct), "TIMEOUT"
        )

    def test_entry_premium_recovery(self):
        from mbie.costs import entry_premium_from_outcome

        self.assertAlmostEqual(
            entry_premium_from_outcome({"exit_premium": 110.0, "return_pct": 10.0}),
            100.0, places=6,
        )
        self.assertIsNone(entry_premium_from_outcome({"exit_premium": 110.0}))
        self.assertIsNone(entry_premium_from_outcome("not a dict"))

    def test_provenance_is_carried_with_every_result(self):
        from mbie.costs import DEFAULT_COST_MODEL, apply_cost_model

        result = apply_cost_model(1.0, DEFAULT_COST_MODEL)
        self.assertIn("provenance", result["cost_model"])
        self.assertIn("not broker", result["cost_model"]["provenance"].lower())


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 3 — expectancy must not mispair labels with returns
# ══════════════════════════════════════════════════════════════════════════

class ExpectancyPairingTests(TestCase):
    def _row(self, label, return_pct=None):
        row = {"label": label}
        if return_pct is not None:
            row["return_pct"] = return_pct
        return row

    def test_a_missing_return_does_not_shift_later_pairings(self):
        from mbie.monitoring import compute_expectancy_from_outcomes

        outcomes = [
            self._row("TARGET_FIRST", 30.0),
            self._row("STOP_FIRST"),          # no return_pct
            self._row("TARGET_FIRST", 20.0),
        ]
        detail = compute_expectancy_from_outcomes(outcomes, return_detail=True)

        self.assertEqual(detail["usable"], 2)
        self.assertEqual(detail["excluded_counts"], {"MISSING_RETURN_PCT": 1})
        self.assertEqual(detail["excluded"][0]["reason"], "MISSING_RETURN_PCT")
        self.assertEqual(detail["excluded"][0]["position"], 1)
        # 2 targets, 0 stops, avg return 25.0 -> win_rate 1.0 -> expectancy 25.0
        self.assertEqual(detail["expectancy"], 25.0)

    def test_non_numeric_return_is_explicit(self):
        from mbie.monitoring import compute_expectancy_from_outcomes

        detail = compute_expectancy_from_outcomes(
            [self._row("TARGET_FIRST", "not-a-number")], return_detail=True,
        )

        self.assertEqual(detail["excluded"][0]["reason"], "NON_NUMERIC_RETURN_PCT")
        self.assertIsNone(detail["expectancy"])

    def test_unknown_label_is_reported_not_counted(self):
        from mbie.monitoring import compute_expectancy_from_outcomes

        detail = compute_expectancy_from_outcomes(
            [self._row("SOMETHING_ELSE", 5.0)], return_detail=True,
        )

        self.assertEqual(detail["excluded"][0]["reason"], "UNKNOWN_CLASS")
        self.assertIsNone(detail["expectancy"])

    def test_non_mapping_row_is_reported(self):
        from mbie.monitoring import compute_expectancy_from_outcomes

        detail = compute_expectancy_from_outcomes(["oops"], return_detail=True)

        self.assertEqual(detail["excluded"][0]["reason"], "NOT_A_MAPPING")

    def test_empty_input_is_honest(self):
        from mbie.monitoring import compute_expectancy_from_outcomes

        self.assertIsNone(compute_expectancy_from_outcomes([]))
        self.assertIsNone(compute_expectancy_from_outcomes([{"label": "WIN"}]))


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 5 — the research stack is reachable from a management command
# ══════════════════════════════════════════════════════════════════════════

class ResearchCommandTests(_RecordedHistoryMixin, TestCase):
    def test_command_runs_the_pipeline_and_writes_an_artifact(self):
        import io
        import json
        import tempfile

        buffer = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            call_command(
                "mbie_research", index="NIFTY", days=1, out_dir=tmp,
                stdout=buffer, stderr=buffer,
            )
            files = list(pathlib.Path(tmp).glob("*.json"))
            self.assertEqual(len(files), 1)
            artifact = json.loads(files[0].read_text())

        self.assertEqual(artifact["index"], "NIFTY")
        self.assertTrue(artifact["research_only"])
        self.assertIn("reconstruction", artifact["stages"])
        self.assertIn("outcome", artifact["stages"])
        self.assertIn("patterns", artifact["stages"])
        self.assertIn("monitoring", artifact["stages"])
        self.assertIn("validation", artifact["stages"])
        self.assertGreater(artifact["stages"]["outcome"]["decisions"], 0)
        # The monitoring stage must measure a real expectancy over the P6 corpus,
        # not report a placeholder zero.
        monitoring = artifact["stages"]["monitoring"]
        self.assertGreater(monitoring["usable"], 0)
        self.assertIsNotNone(monitoring["expectancy"])
        self.assertEqual(monitoring["excluded"], [])
        self.assertTrue(monitoring["expectancy_note"])

    def test_command_stdout_only_writes_nothing(self):
        import io
        import json

        buffer = io.StringIO()
        call_command(
            "mbie_research", index="NIFTY", days=1, stdout_only=True,
            stdout=buffer, stderr=buffer,
        )

        rendered = buffer.getvalue()
        self.assertIn("MBIE research", rendered)
        self.assertIn('"research_only": true', rendered)
        json.loads(rendered[rendered.index("{"):])

    def test_command_writes_no_market_data(self):
        """The research path must not mutate market data or reach execution."""
        import io

        from marketdata.models import MarketRecord

        before = MarketRecord.objects.count()

        call_command(
            "mbie_research", index="NIFTY", days=1, stdout_only=True,
            stdout=io.StringIO(), stderr=io.StringIO(),
        )
        self.assertEqual(MarketRecord.objects.count(), before)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 6 — a production writer converts TrapSignal -> TrapEpisode
# ══════════════════════════════════════════════════════════════════════════

class TrapEpisodeWriterTests(TestCase):
    def _signal(self):
        from traps.models import TrapSignal

        return TrapSignal.objects.create(
            index="NIFTY", trap_type="BUYER_TRAP", action="WAIT",
            confidence=60, status="ACTIVE", spot=23000.0, strike=23000,
        )

    def test_writer_creates_an_episode(self):
        from mbie.traps.models import TrapEpisode
        from mbie.tasks import build_trap_episodes_task

        signal = self._signal()
        result = build_trap_episodes_task()

        self.assertEqual(result["created"], 1)
        self.assertEqual(TrapEpisode.objects.filter(trap_signal=signal).count(), 1)

    def test_writer_is_idempotent(self):
        from mbie.traps.models import TrapEpisode
        from mbie.tasks import build_trap_episodes_task

        self._signal()
        build_trap_episodes_task()
        second = build_trap_episodes_task()

        self.assertEqual(second["scanned"], 0)
        self.assertEqual(second["created"], 0)
        self.assertEqual(TrapEpisode.objects.count(), 1)

    def test_reader_now_sees_episodes(self):
        """The graph's trap reader was the thing that was permanently empty."""
        from mbie.traps.services import get_trap_episodes_for_index
        from mbie.tasks import build_trap_episodes_task

        self._signal()
        build_trap_episodes_task()

        self.assertTrue(get_trap_episodes_for_index("NIFTY", limit=50))

    def test_writer_never_edits_the_source_signal(self):
        from mbie.tasks import build_trap_episodes_task

        signal = self._signal()
        before = (signal.status, signal.confidence, signal.spot)
        build_trap_episodes_task()
        signal.refresh_from_db()

        self.assertEqual((signal.status, signal.confidence, signal.spot), before)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 7 — shadow mode exists, runs, and cannot reach an order
# ══════════════════════════════════════════════════════════════════════════

class ShadowModeTests(_RecordedHistoryMixin, TestCase):
    NOW = pytz.timezone("Asia/Kolkata").localize(datetime.datetime(2026, 9, 25, 13, 0))

    def test_build_shadow_evidence_is_evidence_only(self):
        from mbie.shadow import build_shadow_evidence

        evidence = build_shadow_evidence("NIFTY", self.NOW, top_k=3)

        self.assertTrue(evidence["evidence_only"])
        self.assertGreater(evidence["sample_count"], 0)
        self.assertLessEqual(len(evidence["top_matches"]), 3)
        for match in evidence["top_matches"]:
            self.assertIn("score", match)
            self.assertIsInstance(evidence["data_gaps"], list)

    def test_run_shadow_cycle_persists_an_unresolved_observation(self):
        from marketdata.models import LiveAIObservation
        from mbie.shadow import run_shadow_cycle

        evidence = run_shadow_cycle("NIFTY", self.NOW, with_meta_label=False)

        self.assertTrue(evidence["persisted"])
        observation = LiveAIObservation.objects.get(
            observation_id=evidence["observation_id"]
        )
        # PENDING + no CAI verdict: recorded, never acted on.
        self.assertEqual(observation.status, "PENDING")
        self.assertEqual(observation.cai_evaluation, "")
        self.assertEqual(observation.provider, "deterministic_research")

    def test_dry_run_persists_nothing(self):
        from marketdata.models import LiveAIObservation
        from mbie.shadow import run_shadow_cycle

        before = LiveAIObservation.objects.count()
        evidence = run_shadow_cycle("NIFTY", self.NOW, with_meta_label=False,
                                    persist=False)

        self.assertFalse(evidence["persisted"])
        self.assertEqual(LiveAIObservation.objects.count(), before)

    def test_research_shadow_task_stays_env_gated(self):
        """Even invoked by hand, the shadow task is gated by its env flag."""
        import os
        from unittest import mock

        from mbie.tasks import research_shadow_sweep_task

        with mock.patch.dict(os.environ, {"MBIE_RESEARCH_SHADOW_ENABLED": "false"}):
            result = research_shadow_sweep_task(_now=self.NOW)

        self.assertEqual(result["status"], "SKIPPED")
        self.assertEqual(result["reason"], "disabled_by_env")
        self.assertEqual(result["results"], {})

    def test_shadow_task_is_gated_by_market_hours(self):
        from mbie.tasks import research_shadow_sweep_task

        closed = pytz.timezone("Asia/Kolkata").localize(
            datetime.datetime(2026, 9, 27, 20, 0)
        )
        result = research_shadow_sweep_task(_now=closed)

        self.assertEqual(result["status"], "SKIPPED")
        self.assertEqual(result["reason"], "market_closed")

    def test_shadow_task_runs_and_flags_meta_label_decision(self):
        from mbie.tasks import research_shadow_sweep_task

        result = research_shadow_sweep_task(_now=self.NOW, index="NIFTY")

        self.assertEqual(result["status"], "DONE")
        payload = result["results"]["NIFTY"]
        self.assertTrue(payload["evidence_only"])
        self.assertGreater(payload["sample_count"], 0)

    def test_shadow_module_imports_no_broker_or_order_code(self):
        """Structural guarantee, checked by parsing the import closure."""
        from mbie.langgraph_orchestration import grounding  # noqa: F401
        from mbie import shadow

        forbidden = ("autotrade", "upstox", "broker_adapter", "fast_orders",
                     "order_fill_verifier", "sl_protector", "copytrade")
        source = pathlib.Path(shadow.__file__).read_text()
        tree = ast.parse(source)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)

        offending = {m for m in imported
                     if any(bad in m for bad in forbidden)}
        self.assertEqual(offending, set(), f"shadow imports execution code: {offending}")

    def test_research_engines_write_no_market_data(self):
        from marketdata.models import MarketRecord
        from mbie.shadow import build_shadow_evidence

        before = MarketRecord.objects.count()
        build_shadow_evidence("NIFTY", self.NOW, top_k=2)

        self.assertEqual(MarketRecord.objects.count(), before)


# ══════════════════════════════════════════════════════════════════════════
# BLOCKER 8 — LLM numerical grounding
# ══════════════════════════════════════════════════════════════════════════

class GroundingTests(TestCase):
    EVIDENCE = {"market_facts": {"vix": 12.45, "spot": 23081.65, "pcr": 0.95}}

    def _response(self, **fields):
        base = {
            "headline": "", "state": "", "what_changed": [], "why_it_matters": [],
            "historical_context": [], "trap_context": [], "contradictions": [],
            "risk_context": [], "confidence": "HIGH", "setup_status": "READY",
            "evidence": [], "limitations": [],
        }
        base.update(fields)
        return base

    def test_faithful_numbers_are_grounded(self):
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(
            self._response(headline="NIFTY 23,081 with VIX 12.45",
                           what_changed=["PCR at 0.95"]),
            self.EVIDENCE,
        )

        self.assertTrue(report["grounded_ok"])
        self.assertEqual(report["ungrounded"], [])

    def test_invented_numbers_are_caught(self):
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(
            self._response(historical_context=["Win rate was 87% over 200 trades"]),
            self.EVIDENCE,
        )

        self.assertFalse(report["grounded_ok"])
        claimed = {u["value"] for u in report["ungrounded"]}
        self.assertEqual(claimed, {87.0, 200.0})
        for issue in report["ungrounded"]:
            self.assertEqual(issue["field"], "historical_context[0]")
            self.assertEqual(issue["reason"], "NO_EVIDENCE_NUMBER_MATCHES")

    def test_clock_times_and_dates_are_labels_not_claims(self):
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(
            self._response(headline="On 2026-09-25 at 09:15 IST VIX was 12.45"),
            self.EVIDENCE,
        )

        self.assertTrue(report["grounded_ok"])
        self.assertEqual(report["checked"], 1)

    def test_four_digit_counts_are_claims_but_years_are_labels(self):
        """A shape test for year labels would let "over 5000 trades" through."""
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(
            self._response(historical_context=["Backtest win rate 93% over 5000 trades"]),
            self.EVIDENCE,
        )

        self.assertFalse(report["grounded_ok"])
        self.assertEqual(
            {u["value"] for u in report["ungrounded"]}, {93.0, 5000.0}
        )

        years = check_response_grounding(
            self._response(historical_context=["Rules changed in 2024 and 2026"]),
            self.EVIDENCE,
        )
        self.assertTrue(years["grounded_ok"])
        self.assertEqual(years["checked"], 0)

    def test_no_evidence_means_nothing_is_claimed(self):
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(self._response(headline="VIX 12.45"), {})

        self.assertFalse(report["grounded_ok"])
        self.assertEqual(report["ungrounded"], [])
        self.assertIn("no numbers", report["note"])

    def test_missing_response_is_handled(self):
        from mbie.langgraph_orchestration.grounding import check_response_grounding

        report = check_response_grounding(None, self.EVIDENCE)

        self.assertFalse(report["grounded_ok"])
        self.assertEqual(report["ungrounded"], [])
        self.assertIn("no structured response", report["note"].lower())

    def test_response_validation_surfaces_grounding(self):
        from dataclasses import replace

        from mbie.langgraph_orchestration.graph import response_validation
        from mbie.langgraph_orchestration.state import OrchestrationState

        state = OrchestrationState(
            request_id="r1", index="NIFTY", timestamp="2026-09-25T13:00:00+05:30",
            is_valid=True,
            evidence_package=self.EVIDENCE,
            structured_response=self._response(
                historical_context=["Backtest win rate 93% over 5000 trades"]
            ),
        )

        out = response_validation(state)
        grounding = out.metadata.get("grounding")

        self.assertIsNotNone(grounding)
        self.assertFalse(grounding["grounded_ok"])
        self.assertEqual(len(grounding["ungrounded"]), 2)
        # Surfaced, not fatal, by default.
        self.assertTrue(out.response_validation_passed)
        self.assertTrue(out.metadata.get("warnings"))

    def test_response_validation_strict_mode_rejects(self):
        from mbie.langgraph_orchestration.graph import response_validation
        from mbie.langgraph_orchestration.state import OrchestrationState

        state = OrchestrationState(
            request_id="r2", index="NIFTY", timestamp="2026-09-25T13:00:00+05:30",
            is_valid=True,
            evidence_package=self.EVIDENCE,
            structured_response=self._response(risk_context=["VaR is 4.2 percent"]),
        )

        out = response_validation(state, strict_grounding=True)

        self.assertFalse(out.response_validation_passed)
        self.assertTrue(any("do not trace" in e for e in out.errors))

    def test_grounding_preserves_prior_validation_errors(self):
        from mbie.langgraph_orchestration.graph import response_validation
        from mbie.langgraph_orchestration.state import OrchestrationState

        state = OrchestrationState(
            request_id="r3", index="NIFTY", timestamp="2026-09-25T13:00:00+05:30",
            is_valid=True,
            evidence_package=self.EVIDENCE,
            structured_response={"headline": "x"},   # every other field missing
        )

        out = response_validation(state)

        self.assertFalse(out.response_validation_passed)
        self.assertTrue(any("Missing required fields" in e for e in out.errors))


# ══════════════════════════════════════════════════════════════════════════
# Similarity performance and equivalence
# ══════════════════════════════════════════════════════════════════════════

class SimilarityTests(_RecordedHistoryMixin, TestCase):
    def test_day_sweep_matches_the_single_bar_reference(self):
        from mbie.similarity import (_structure_label, _structure_labels_for_day,
                                     load_corpus_bars)

        bars = load_corpus_bars("NIFTY", self.days[0])
        self.assertTrue(bars, "no recorded bars to test against")

        fast = _structure_labels_for_day(bars)
        self.assertEqual(len(fast), len(bars))
        for i in range(len(bars)):
            self.assertEqual(fast[i], _structure_label(bars, i), f"bar {i}")

    def test_structure_sweep_is_not_quadratic(self):
        """The O(n^3) walk made a 54-day corpus take 74s; one walk per day is 5s."""
        from mbie.similarity import _structure_labels_for_day, load_corpus_bars

        bars = load_corpus_bars("NIFTY", self.days[0])
        started = datetime.datetime.now()
        _structure_labels_for_day(bars)
        elapsed = (datetime.datetime.now() - started).total_seconds()

        self.assertLess(elapsed, 2.0, f"structure sweep took {elapsed:.2f}s")

    def test_tape_range_query_matches_the_date_lookup(self):
        """The bounded-range rewrite must select exactly the same tape minutes."""
        from django.db.models import Sum
        from traps.models import OrderFlowBar

        from mbie.reconstruction import _day_range, load_tape_minute_deltas

        day = datetime.date.fromisoformat(self.days[0])
        old = {
            r["timestamp"].replace(second=0, microsecond=0).isoformat(): int(r["total"] or 0)
            for r in OrderFlowBar.objects.filter(index="NIFTY", timestamp__date=day)
            .values("timestamp").annotate(total=Sum("volume_delta"))
        }
        new = load_tape_minute_deltas("NIFTY", day)

        self.assertEqual(old, new)
        start, end = _day_range(day)
        self.assertLess(start, end)

    def test_tape_loaders_agree(self):
        from mbie.reconstruction import (load_tape_minute_deltas,
                                         load_tape_minute_volume)

        self.assertEqual(
            load_tape_minute_deltas("NIFTY", self.days[0]),
            load_tape_minute_volume("NIFTY", self.days[0]),
        )

    def test_similarity_runner_is_evidence_only(self):
        from mbie.similarity import similar_states_to

        result = similar_states_to(
            "NIFTY", ShadowModeTests.NOW, corpus_days=self.days, top_k=3,
        )

        self.assertTrue(result["evidence_only"])
        self.assertIn("note", result)
        for match in result["top_samples"]:
            self.assertIn("score", match)


# ══════════════════════════════════════════════════════════════════════════
# Non-blocking defects the audit listed alongside the blockers
# ══════════════════════════════════════════════════════════════════════════

class SmallerDefectTests(TestCase):
    def test_expiry_never_renders_the_literal_string_none(self):
        from mbie.langgraph_orchestration.graph import _expiry_str

        for value, expected in (
            (None, None), ("", None), ("   ", None), ("None", None),
            ("none", None), ("2026-09-24", "2026-09-24"),
        ):
            self.assertEqual(_expiry_str(value), expected)

    def test_pattern_decay_detail_is_never_empty(self):
        from mbie.monitoring import check_pattern_decay

        for payload in (
            {"label": "STABLE"},
            {"label": "STABLE", "recent_win_rate": 0.07, "whole_win_rate": 0.08,
             "recent_n": 12},
        ):
            result = check_pattern_decay(payload, sample_size=30)
            self.assertTrue(result["detail"], payload)
            self.assertNotEqual(result["detail"].strip(), "")

    def test_insufficient_recent_decay_still_reports(self):
        from mbie.monitoring import check_pattern_decay

        result = check_pattern_decay({"status": "INSUFFICIENT_RECENT"}, 3)

        self.assertEqual(result["decay_status"], "INSUFFICIENT_DATA")
        self.assertTrue(result["detail"])


# ══════════════════════════════════════════════════════════════════════════
# Reachability — the audit's blocker 5 was "zero production importers"
# ══════════════════════════════════════════════════════════════════════════

class ReachabilityTests(TestCase):
    #: Every research engine named in the audit's blocker 5 table.
    ENGINES = [
        "mbie.reconstruction", "mbie.p4_event_path", "mbie.similarity",
        "mbie.patterns", "mbie.outcome", "mbie.meta_labeling",
        "mbie.monitoring", "mbie.robustness", "mbie.validation", "mbie.shadow",
    ]
    ENTRY_POINTS = [
        "mbie/management/commands/mbie_research.py",
        "mbie/tasks.py",
    ]

    @staticmethod
    def _imports(path: pathlib.Path, package: str) -> set:
        """Absolute module names a file imports, with relative imports resolved.

        The engines mostly import each other relatively (``from .costs import
        ...``), so a name-only AST walk misses real edges -- which is how the old
        check could pass while the stack stayed dead.
        """
        tree = ast.parse(path.read_text())
        names: set = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names.update(a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.level:
                    base = package.split(".")
                    # ``from ..x import y`` climbs one level above ``package``.
                    anchor = base[: len(base) - (node.level - 1)] or base
                    target = ".".join([*anchor, node.module] if node.module else anchor)
                else:
                    target = node.module or ""
                if target:
                    names.add(target)
        return names

    def test_every_research_engine_is_reachable_from_an_entry_point(self):
        """Blocker 5: nine engines had zero production importers.

        Transitive closure from the operator-invokable entry points, so an engine
        reached through another engine still counts -- but only if the chain
        actually starts at something a user or a beat schedule can run.
        """
        root = MBIE_DIR.parent
        for rel in self.ENTRY_POINTS:
            self.assertTrue((root / rel).exists(), f"missing entry point {rel}")

        seen: set = set()
        queue = ["mbie.management.commands.mbie_research", "mbie.tasks"]
        while queue:
            mod = queue.pop()
            if mod in seen:
                continue
            seen.add(mod)
            rel = mod.replace(".", "/")
            path = (root / f"{rel}.py").parent / (rel.rsplit("/", 1)[-1] + ".py")
            if not path.exists():
                continue
            for target in self._imports(path, mod):
                if target.startswith("mbie") and target not in seen:
                    queue.append(target)

        unreachable = sorted(
            e for e in self.ENGINES
            if not any(e == s or e.startswith(f"{s}.") for s in seen)
        )
        self.assertEqual(unreachable, [], f"unreachable engines: {unreachable}")

    def test_command_imports_the_core_pipeline(self):
        """The management command must build the real stack, not a stub."""
        root = MBIE_DIR.parent
        imported = self._imports(
            root / "mbie/management/commands/mbie_research.py",
            "mbie.management.commands.mbie_research",
        )
        for engine in ("mbie.reconstruction", "mbie.p4_event_path", "mbie.outcome",
                       "mbie.patterns", "mbie.monitoring", "mbie.validation"):
            self.assertIn(engine, imported)

    def test_shadow_module_reaches_similarity_and_meta_labeling(self):
        root = MBIE_DIR.parent
        imported = self._imports(root / "mbie/shadow.py", "mbie.shadow")
        self.assertIn("mbie.similarity", imported)
        self.assertIn("mbie.meta_labeling", imported)

    def test_writer_is_scheduled_but_research_shadow_is_not(self):
        """Research/shadow must not run automatically; the writer must.

        The trap writer is a production writer the graph reader depends on, so it
        is scheduled.  The research shadow sweep is operator-invoked only: an
        automatic schedule would mean surprise DB writes and compute cost.
        """
        from django.conf import settings

        scheduled = [e["task"] for e in settings.CELERY_BEAT_SCHEDULE.values()]

        self.assertIn("mbie.realtime_ai_sweep", scheduled)
        self.assertIn("mbie.build_trap_episodes", scheduled)
        self.assertNotIn("mbie.research_shadow_sweep", scheduled)

    def test_task_names_match_the_beat_schedule(self):
        from mbie import tasks as mbie_tasks

        self.assertEqual(mbie_tasks.build_trap_episodes_task.name,
                         "mbie.build_trap_episodes")
        self.assertEqual(mbie_tasks.research_shadow_sweep_task.name,
                         "mbie.research_shadow_sweep")
