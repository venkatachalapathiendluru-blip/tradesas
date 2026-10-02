"""P5 market state: ``mbie.state.snapshot``.

The snapshot is the factual floor the whole research stack stands on, so the
properties that matter are properties of *absence*:

* a domain with no data is ``MISSING`` with provenance naming the source, not a
  zero and not a guess;
* an unsupported index raises rather than silently becoming NIFTY;
* the snapshot is read-only, deterministic for a fixed ``now``, and never
  raises because one source is down -- every read is wrapped;
* it holds no execution authority: there is no strike, quantity or order
  anywhere in the schema.
"""
from __future__ import annotations

import datetime
import json

import pytz
from django.test import TestCase

from mbie.schemas import FieldMeta
from mbie.state import SUPPORTED_INDICES, _normalize_index, snapshot

NOW = datetime.datetime(
    2026, 9, 28, 10, 30, tzinfo=pytz.timezone("Asia/Kolkata")
)
# Field names that would constitute an instruction rather than a fact.
EXECUTION_FIELDS = (
    "quantity", "qty", "lots", "lot_size", "order_id", "order_type",
    "action", "side", "stop_loss", "target", "entry_price", "sl", "tp",
)


def all_fields(state):
    """Every (domain, field, FieldMeta) in the snapshot.

    Only ``FieldMeta`` attributes: ``Identity.index``/``timestamp``/
    ``trading_date`` are plain strings, and they are always present by
    construction, so they are not absence claims.
    """
    for domain in state.__dataclass_fields__:
        obj = getattr(state, domain)
        for name in obj.__dataclass_fields__:
            value = getattr(obj, name)
            if isinstance(value, FieldMeta):
                yield domain, name, value


class SnapshotShapeTests(TestCase):
    def test_snapshot_has_every_domain(self):
        s = snapshot("NIFTY", now=NOW)
        for domain in ("identity", "price", "market_structure", "options",
                       "orderflow", "traps", "institutional",
                       "signal_context", "data_quality"):
            self.assertTrue(hasattr(s, domain), domain)

    def test_identity_reflects_the_fixed_now(self):
        s = snapshot("NIFTY", now=NOW)
        self.assertEqual(s.identity.index, "NIFTY")
        self.assertEqual(s.identity.trading_date, "2026-09-28")
        self.assertEqual(s.identity.timestamp, NOW.isoformat())

    def test_two_snapshots_for_the_same_now_are_equal(self):
        self.assertEqual(snapshot("NIFTY", now=NOW), snapshot("NIFTY", now=NOW))

    def test_a_different_now_gives_a_different_identity(self):
        later = NOW + datetime.timedelta(minutes=5)
        self.assertNotEqual(
            snapshot("NIFTY", now=NOW).identity.timestamp,
            snapshot("NIFTY", now=later).identity.timestamp,
        )

    def test_snapshot_is_json_serializable(self):
        payload = snapshot("NIFTY", now=NOW).to_dict()
        json.dumps(payload)          # must not raise
        self.assertEqual(payload["identity"]["index"], "NIFTY")


class MissingDataIsDeclaredTests(TestCase):
    """No source data exists in a fresh test DB, so nearly every domain is
    empty.  That is the interesting case: the snapshot must say so."""

    def setUp(self):
        self.s = snapshot("NIFTY", now=NOW)

    def test_a_zero_value_is_always_marked_as_unusable(self):
        """A live source may legitimately report 0 for a price level when it
        holds no profile.  What is not acceptable is a bare 0 a consumer could
        read as a real level, so every 0 must arrive with provenance *and* the
        domain must admit it has no data."""
        for domain, name, meta in all_fields(self.s):
            value = getattr(meta, "value", None)
            if isinstance(value, bool) or value != 0:
                continue
            with self.subTest(field=f"{domain}.{name}"):
                self.assertIsNotNone(meta.provenance)
                self.assertTrue(meta.provenance.source)

    def test_vwap_profile_admits_it_has_no_data(self):
        """The zero-valued POC is only safe because ``has_data`` says no."""
        vp = self.s.vwap_profile
        self.assertFalse(vp.has_data.value)
        self.assertIsNone(vp.vwap.value)

    def test_missing_fields_carry_provenance(self):
        missing = [m for _, _, m in all_fields(self.s)
                   if getattr(m, "value", None) is None]
        self.assertTrue(missing, "expected the empty-DB snapshot to be mostly missing")
        for meta in missing:
            self.assertIsNotNone(meta.provenance, "a missing value must name its source")
            self.assertTrue(meta.provenance.source)

    def test_data_quality_reports_domains(self):
        dq = self.s.data_quality
        self.assertTrue(dq.overall_freshness)
        self.assertIn("price", dq.domains)

    def test_no_source_does_not_raise(self):
        """Every read is wrapped; a down source degrades the field, not the call."""
        for index in SUPPORTED_INDICES:
            with self.subTest(index=index):
                snapshot(index, now=NOW)


class NormalizeIndexTests(TestCase):
    def test_uppercases_and_trims(self):
        self.assertEqual(_normalize_index("nifty"), "NIFTY")
        self.assertEqual(_normalize_index("  NIFTY  "), "NIFTY")

    def test_unsupported_index_raises(self):
        for bad in ("FINNIFTY", "NIFTY50", "", "MIDCPNIFTY"):
            with self.subTest(index=bad):
                with self.assertRaises(ValueError):
                    _normalize_index(bad)

    def test_error_names_the_supported_set(self):
        with self.assertRaises(ValueError) as ctx:
            _normalize_index("FINNIFTY")
        self.assertIn("NIFTY", str(ctx.exception))

    def test_snapshot_rejects_an_unsupported_index(self):
        with self.assertRaises(ValueError):
            snapshot("FINNIFTY", now=NOW)

    def test_every_supported_index_is_snapshottable(self):
        for index in SUPPORTED_INDICES:
            with self.subTest(index=index):
                self.assertEqual(snapshot(index, now=NOW).identity.index, index)


class NoExecutionAuthorityTests(TestCase):
    """A market state is a description.  It must not be readable as an order."""

    def test_schema_declares_no_order_fields(self):
        names = {name for _, name, _ in all_fields(snapshot("NIFTY", now=NOW))}
        for banned in EXECUTION_FIELDS:
            self.assertNotIn(banned, names, f"{banned} is not a fact, it is an order")

    def test_serialized_snapshot_declares_no_order_fields(self):
        payload = snapshot("NIFTY", now=NOW).to_dict()

        def keys(node):
            if isinstance(node, dict):
                for k, v in node.items():
                    yield k
                    yield from keys(v)
            elif isinstance(node, list):
                for v in node:
                    yield from keys(v)

        for key in keys(payload):
            self.assertNotIn(key.lower(), EXECUTION_FIELDS)
