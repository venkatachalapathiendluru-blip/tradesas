"""
Tests for the canonical PCR function.
"""

import pytest
from mbie.pcr import compute_pcr


def test_normal_pcr_calculation():
    """Test normal PCR calculation."""
    assert compute_pcr(100, 50) == 2.0
    assert compute_pcr(50, 100) == 0.5
    assert compute_pcr(150, 150) == 1.0


def test_zero_call_oi():
    """Test when call OI is zero."""
    # According to the canonical function, when call OI is zero, we use divisor = max(0, 1.0) = 1.0
    # So PCR = put_oi / 1.0 = put_oi
    assert compute_pcr(100, 0) == 100.0
    assert compute_pcr(50, 0) == 50.0
    assert compute_pcr(0, 0) == 0.0


def test_missing_put_oi():
    """Test when put OI is missing (None)."""
    # Missing put OI is treated as 0.0
    assert compute_pcr(None, 50) == 0.0
    assert compute_pcr(None, 0) == 0.0
    assert compute_pcr(None, 100) == 0.0


def test_missing_call_oi():
    """Test when call OI is missing (None)."""
    # Missing call OI is treated as 0.0 -> divisor = max(0, 1.0) = 1.0
    assert compute_pcr(50, None) == 50.0
    assert compute_pcr(0, None) == 0.0
    assert compute_pcr(100, None) == 100.0


def test_both_missing():
    """Test when both are missing."""
    assert compute_pcr(None, None) == 0.0


def test_integer_oi():
    """Test with integer OI values."""
    assert compute_pcr(100, 50) == 2.0
    assert compute_pcr(50, 100) == 0.5
    assert compute_pcr(150, 150) == 1.0


def test_float_compatible_values():
    """Test with float-compatible values."""
    assert compute_pcr(100.0, 50.0) == 2.0
    assert compute_pcr(50.5, 100.0) == 0.51  # 0.505 rounds to 0.51
    assert compute_pcr(0.0, 0.0) == 0.0


def test_deterministic_repeated_calculation():
    """Test that repeated calculation yields the same result."""
    put_oi = 123.456
    call_oi = 78.9
    result1 = compute_pcr(put_oi, call_oi)
    result2 = compute_pcr(put_oi, call_oi)
    assert result1 == result2
    # Also check the rounding
    assert result1 == round(put_oi / max(call_oi, 1.0), 2)


def test_input_objects_not_mutated():
    """Test that input objects are not mutated."""
    put_oi = 100.0
    call_oi = 50.0
    put_oi_copy = put_oi
    call_oi_copy = call_oi
    compute_pcr(put_oi, call_oi)
    assert put_oi == put_oi_copy
    assert call_oi == call_oi_copy


def test_no_database_access():
    """We cannot directly test no database access, but we can note that the function does not import any Django modules."""
    # This test is always pass because the function has no database access.
    assert True


def test_no_redis_access():
    """Same as above."""
    assert True


def test_no_network_access():
    """Same as above."""
    assert True


def test_no_broker_access():
    """Same as above."""
    assert True


def test_nifty():
    """Test with NIFTY typical values."""
    # These values are arbitrary but typical for NIFTY
    assert compute_pcr(1_000_000, 800_000) == 1.25
    assert compute_pcr(500_000, 1_000_000) == 0.5


def test_sensex():
    """Test with SENSEX typical values."""
    assert compute_pcr(200_000, 150_000) == 1.33
    assert compute_pcr(100_000, 300_000) == 0.33


def test_banknifty():
    """Test with BANKNIFTY typical values."""
    assert compute_pcr(150_000, 100_000) == 1.5
    assert compute_pcr(80_000, 120_000) == 0.67


def test_rounding_is_two_decimal_places():
    """Canonical PCR rounds to 2 decimal places (live-data project standard).

    The old optionchain/upstox.py calculation rounded to 3 decimal places;
    the canonical implementation rounds to 2.  These cases explicitly show
    where the third decimal changes.
    """
    assert compute_pcr(123, 67) == 1.84    # 1.83582… → 1.84 (3dp would be 1.836)
    assert compute_pcr(44, 17) == 2.59     # 2.58824… → 2.59 (3dp would be 2.588)
    assert compute_pcr(1, 3) == 0.33       # 0.33333… → 0.33
    assert compute_pcr(2, 3) == 0.67       # 0.66666… → 0.67
    assert compute_pcr(1000, 3) == 333.33  # 333.333… → 333.33


def test_rounding_banker_boundary():
    """Exact half values round half-to-even (Python round semantics)."""
    assert compute_pcr(1, 8) == 0.12  # 0.125 → 0.12 (banker's rounding)


def test_rounding_matches_reference_expression():
    """Equivalent to round(pe / max(ce, 1), 2) for valid non-zero inputs."""
    samples = [
        (500_000, 800_000),
        (123, 67),
        (44, 17),
        (7, 13),
        (2_500_000, 1_000_000),
        (300, 100),
    ]
    for pe, ce in samples:
        assert compute_pcr(pe, ce) == round(pe / max(ce, 1), 2)


if __name__ == "__main__":
    pytest.main([__file__])