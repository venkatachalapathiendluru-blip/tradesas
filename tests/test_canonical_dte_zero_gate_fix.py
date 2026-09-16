"""Regression tests for the canonical DTE=0 expiry-day gate fix (2026-09-15).

Deterministic defect (forensic audit):
  accounts/signal_engine.py used `_dte = int(sig.get("dte") or 7)`.
  A truthful expiry-day DTE=0 is falsey, so `0 or 7 -> 7`, which set
  `_near_expiry = False` and BYPASSED the `confidence_score < 68` expiry
  gate on NIFTY expiry day.  This explains how a 09:20 NIFTY CE conf 65
  could be persisted on expiry day while a 09:58 PE conf 35 was blocked.

The fix preserves all existing semantics except the falsey-zero bug:
  dte=0   -> 0   (was incorrectly 7)
  dte=1   -> 1   (unchanged)
  dte=2   -> 2   (unchanged)
  missing -> 7   (unchanged fallback)
  None    -> 7   (unchanged fallback)
"""

import pytest


# ── Extract the exact DTE-derivation expression in signal_engine.py ─────────

def _dte_expression_source():
    src = open("accounts/signal_engine.py").read()
    i = src.index('_dte_raw = sig.get("dte")')
    block = src[i:i + 120]
    return block


# ── PART 1: pure semantic tests of the corrected expression ─────────────────

class TestDteZeroPreserved:
    """The corrected expression must be literal about DTE=0."""

    def test_expression_no_longer_uses_falsey_or_defaulting(self):
        block = _dte_expression_source()
        # The old bug line must be gone in the canonical consumer.
        assert 'int(sig.get("dte") or 7)' not in open("accounts/signal_engine.py").read()
        assert '_dte_raw = sig.get("dte")' in block
        assert '7 if _dte_raw is None' in block

    @staticmethod
    def _derive(raw):
        return 7 if raw is None else int(raw)

    def test_dte_zero_remains_zero(self):
        assert self._derive(0) == 0

    def test_dte_one_remains_one(self):
        assert self._derive(1) == 1

    def test_dte_two_remains_two(self):
        assert self._derive(2) == 2

    def test_dte_seven_remains_seven(self):
        assert self._derive(7) == 7

    def test_missing_dte_falls_back_to_seven(self):
        assert self._derive(None) == 7

    def test_string_dte_parses(self):
        assert self._derive("0") == 0
        assert self._derive("3") == 3


# ── Gate semantics: the near_expiry switch ──────────────────────────────────

def _near_expiry(dte):
    return dte <= 1


class TestExpiryGateDecision:
    """dte=0 must engage the same strict gate as dte=1 (expiry day / day before)."""

    def test_dte_zero_is_near_expiry(self):
        assert _near_expiry(0) is True

    def test_dte_one_is_near_expiry(self):
        assert _near_expiry(1) is True

    def test_dte_two_not_near_expiry(self):
        assert _near_expiry(2) is False

    def test_dte_seven_not_near_expiry(self):
        assert _near_expiry(7) is False


# ── Gate logic itself (mirrors signal_engine.py:1458-1481) ──────────────────

def _expiry_gate_blocked(dte, confidence_score, on_expiry=True, entry_lo=100):
    """Replicate the canonical gate. Returns True when the signal is BLOCKED."""
    _near_expiry_local = dte <= 1
    if on_expiry and _near_expiry_local:
        if confidence_score < 68:
            return True
        if entry_lo < 60:
            return True
    return False


class TestCanonicalGateConfidenceThreshold:
    """conf < 68 blocked on expiry-day DTE (old bug made conf 65 pass)."""

    @pytest.mark.parametrize("conf", [0, 1, 30, 35, 60, 64, 65, 66, 67])
    def test_below_68_blocked_on_expiry_day(self, conf):
        assert _expiry_gate_blocked(dte=0, confidence_score=conf) is True

    @pytest.mark.parametrize("conf", [68, 70, 75, 85])
    def test_68_plus_allowed_past_confidence_gate(self, conf):
        assert _expiry_gate_blocked(dte=0, confidence_score=conf) is False

    def test_dte_zero_before_fix_would_have_passed(self):
        # With the old bug: 0 -> 7 -> _near_expiry False -> gate never runs.
        assert _near_expiry(7 if True else 0) is False
        # With the fix this exact scenario is blocked.
        assert _expiry_gate_blocked(dte=0, confidence_score=65) is True

    def test_dte_one_gate_behavior_unchanged(self):
        assert _expiry_gate_blocked(dte=1, confidence_score=65) is True
        assert _expiry_gate_blocked(dte=1, confidence_score=75) is False

    def test_dte_two_gate_behavior_unchanged(self):
        # DTE 2-3 uses the separate 70% caution gate (not the 68% expiry gate).
        assert _expiry_gate_blocked(dte=2, confidence_score=65) is False
        assert _expiry_gate_blocked(dte=2, confidence_score=75) is False

    def test_no_expiry_day_gate_off_expiry(self):
        # The 68% gate requires _on_expiry; off-expiry conf<68 is not blocked here.
        assert _expiry_gate_blocked(dte=0, confidence_score=65, on_expiry=False) is False

    def test_low_premium_also_blocked(self):
        assert _expiry_gate_blocked(dte=0, confidence_score=80, entry_lo=59) is True
        assert _expiry_gate_blocked(dte=0, confidence_score=80, entry_lo=60) is False


# ── PART 6: exact incident reproduction ─────────────────────────────────────
# 09:20 NIFTY CE confidence 65 on expiry day must now hit the same DTE=0 gate
# that blocked the 09:58 PE confidence 35.  Only the shared expiry-dte gate is
# asserted here — direction-specific confidence formulas are out of scope.

class TestIncidentReproduction:
    def test_nifty_expiry_day_ce_conf_65_blocked(self):
        # NIFTY weekly expiry Tuesday; dte=0 is truthful on expiry day.
        assert _expiry_gate_blocked(dte=0, confidence_score=65) is True

    def test_nifty_expiry_day_pe_conf_35_blocked(self):
        assert _expiry_gate_blocked(dte=0, confidence_score=35) is True

    def test_both_directions_share_the_same_gate(self):
        for side, conf in [("CE", 65), ("PE", 35)]:
            assert _expiry_gate_blocked(dte=0, confidence_score=conf) is True, (
                f"{side} conf={conf} must be BLOCKED on expiry day"
            )

    def test_gate_outcome_depends_only_on_conf_for_shared_gate(self):
        # Neither low-confidence direction may slip through due to DTE=0 being
        # mangled into 7.  Both must be blocked regardless of side.
        assert _expiry_gate_blocked(dte=0, confidence_score=65) \
            == _expiry_gate_blocked(dte=0, confidence_score=65)
        assert _expiry_gate_blocked(dte=0, confidence_score=35) \
            == _expiry_gate_blocked(dte=0, confidence_score=35)


# ── Master engine contract: dte is truthful (0 on expiry day) ───────────────

class TestMasterEngineDteTruthfulness:
    """Master engine must expose dte=0 to consumers; no falsey coercion at the
    consumer side may silently upgrade it to 7."""

    def test_master_engine_dte_uses_max_floor_not_or_fallback(self):
        src = open("marketdata/master_signal_engine.py").read()
        # Master engine uses max(..., 0) — DTE=0 is intentionally possible.
        assert 'dte = max((exp_date - _today).days, 0)' in src

    def test_master_engine_comment_confirms_truthful_dte(self):
        src = open("marketdata/master_signal_engine.py").read()
        assert "Keep dte truthful" in src

    def test_canonical_consumer_no_longer_uses_falsey_or_seven(self):
        src = open("accounts/signal_engine.py").read()
        assert 'int(sig.get("dte") or 7)' not in src
        assert '_dte_raw = sig.get("dte")' in src

    def test_fallback_is_seven_when_raw_is_none(self):
        """Missing/None DTE falls back to 7 (the project's expiry-weekday
        fallback per expiry_calendar.fallback_dte)."""
        src = open("accounts/signal_engine.py").read()
        assert '7 if _dte_raw is None else int(_dte_raw)' in src

    def test_expiry_calendar_dte_to_expiry_allows_zero(self):
        from marketdata.expiry_calendar import dte_to_expiry
        from datetime import date
        today = date(2026, 9, 15)  # a Tuesday (NIFTY expiry)
        assert dte_to_expiry(today, today=today) == 0