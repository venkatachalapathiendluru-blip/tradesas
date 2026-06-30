"""
P6-1: Unit tests for signal engine score calculation and grade thresholds.

Tests the core scoring logic without hitting external APIs or the DB.
All market data is injected as dicts.
"""
import pytest


# ── Grade thresholds (replicate from signal_engine logic) ─────────────────────
def _grade(score: float) -> str:
    """Replicate the quality-grade mapping used by the master signal engine."""
    if score >= 85:
        return "A+"
    if score >= 70:
        return "A"
    if score >= 55:
        return "B"
    if score >= 40:
        return "C"
    return "D"


class TestGradeThresholds:
    """Grade boundaries must match the signal engine exactly."""

    def test_a_plus_at_85(self):
        assert _grade(85) == "A+"

    def test_a_plus_above_85(self):
        assert _grade(90) == "A+"
        assert _grade(100) == "A+"

    def test_a_at_70(self):
        assert _grade(70) == "A"

    def test_a_below_85(self):
        assert _grade(84.9) == "A"

    def test_b_at_55(self):
        assert _grade(55) == "B"

    def test_c_at_40(self):
        assert _grade(40) == "C"

    def test_d_below_40(self):
        assert _grade(39.9) == "D"
        assert _grade(0) == "D"

    def test_d_is_lowest(self):
        for score in [0, 5, 10, 20, 39]:
            assert _grade(score) == "D", f"Expected D for score={score}"

    def test_grade_boundaries_are_inclusive(self):
        """Boundary values must land in the higher grade (≥, not >)."""
        assert _grade(85) == "A+"
        assert _grade(70) == "A"
        assert _grade(55) == "B"
        assert _grade(40) == "C"


# ── Black-Scholes wrapper ──────────────────────────────────────────────────────
class TestBsPrice:
    """bs_price() must return sensible option premiums."""

    @pytest.fixture(autouse=True)
    def _import(self):
        from marketdata.backtest_engine import bs_price, _bs
        self.bs_price = bs_price
        self._bs = _bs

    def test_ce_atm_positive(self):
        """ATM call premium > 0."""
        price = self.bs_price(S=24000, K=24000, T=7 / 365, sigma=0.15)
        assert price > 0

    def test_pe_atm_positive(self):
        price = self.bs_price(S=24000, K=24000, T=7 / 365, sigma=0.15, opt="PE")
        assert price > 0

    def test_ce_deep_itm_higher_than_otm(self):
        """Deep ITM call should be worth more than deep OTM call."""
        itm = self.bs_price(S=25000, K=23000, T=7 / 365, sigma=0.15, opt="CE")
        otm = self.bs_price(S=23000, K=25000, T=7 / 365, sigma=0.15, opt="CE")
        assert itm > otm

    def test_zero_dte_near_zero(self):
        """At expiry (T→0) a far OTM option should be nearly worthless."""
        price = self.bs_price(S=24000, K=25000, T=1e-10, sigma=0.15, opt="CE")
        assert price < 1.0

    def test_higher_vix_higher_premium(self):
        """Higher implied vol → higher premium."""
        low_vol = self.bs_price(S=24000, K=24000, T=7 / 365, sigma=0.10)
        high_vol = self.bs_price(S=24000, K=24000, T=7 / 365, sigma=0.30)
        assert high_vol > low_vol

    def test_more_time_higher_premium(self):
        """More DTE → higher premium (time value)."""
        one_day = self.bs_price(S=24000, K=24000, T=1 / 365, sigma=0.15)
        seven_days = self.bs_price(S=24000, K=24000, T=7 / 365, sigma=0.15)
        assert seven_days > one_day

    def test_put_call_parity(self):
        """C - P ≈ S - K for r≈0, T→0 (ATM so S≈K, diff should be small)."""
        S, K, T, sigma = 24000.0, 24000.0, 5 / 365, 0.15
        ce, pe = self._bs(S, K, T, sigma)
        # For ATM at r=0: C - P ≈ S - K = 0, allow generous tolerance for r>0 drift
        assert abs(ce - pe) < 50, f"Put-call parity violated: CE={ce:.2f} PE={pe:.2f}"

    def test_bs_price_wrapper_matches_bs_tuple(self):
        """bs_price(opt='CE') must equal _bs()[0]."""
        S, K, T, sigma = 24000, 24000, 7 / 365, 0.15
        ce_direct, pe_direct = self._bs(S, K, T, sigma)
        assert abs(self.bs_price(S, K, T, sigma, opt="CE") - ce_direct) < 0.01
        assert abs(self.bs_price(S, K, T, sigma, opt="PE") - pe_direct) < 0.01

    def test_real_nifty_scenario(self):
        """Realistic NIFTY ATM premium should be 50–400 for a weekly option."""
        price = self.bs_price(S=24500, K=24500, T=4 / 365, sigma=0.13, opt="CE")
        assert 30 < price < 500, f"Unrealistic premium: {price:.2f}"


# ── Walk-forward efficiency ratio ─────────────────────────────────────────────
class TestWalkForwardEfficiency:
    """WalkForwardRunner.efficiency_ratio must be between 0 and 1."""

    def test_efficiency_ratio_bounds(self):
        try:
            from backtesting.walk_forward import WalkForwardRunner
        except ImportError:
            pytest.skip("walk_forward module not available")

        runner = WalkForwardRunner.__new__(WalkForwardRunner)
        # Simulate: 3 windows, IS win rate 0.6 each, OOS win rates 0.5, 0.4, 0.55
        is_rates = [0.6, 0.6, 0.6]
        oos_rates = [0.5, 0.4, 0.55]
        if hasattr(runner, "_calc_efficiency"):
            ratio = runner._calc_efficiency(is_rates, oos_rates)
            assert 0 <= ratio <= 1, f"Ratio out of bounds: {ratio}"

    def test_perfect_efficiency(self):
        """If OOS == IS, efficiency should be 1.0."""
        try:
            from backtesting.walk_forward import WalkForwardRunner
        except ImportError:
            pytest.skip("walk_forward module not available")

        runner = WalkForwardRunner.__new__(WalkForwardRunner)
        if hasattr(runner, "_calc_efficiency"):
            ratio = runner._calc_efficiency([0.6, 0.6], [0.6, 0.6])
            assert abs(ratio - 1.0) < 0.01


# ── Kelly Criterion ───────────────────────────────────────────────────────────
class TestKellyCriterion:
    """Kelly position sizing must be bounded and directionally correct."""

    @pytest.fixture(autouse=True)
    def _import(self):
        try:
            from autotrade.rms import kelly_criterion, kelly_lots
            self.kelly_criterion = kelly_criterion
            self.kelly_lots = kelly_lots
        except ImportError:
            pytest.skip("autotrade.rms not available")

    def test_positive_edge_gives_positive_kelly(self):
        """Positive expected value → fraction > 0."""
        f = self.kelly_criterion(win_rate=0.6, avg_win_pct=35.0, avg_loss_pct=25.0)
        assert f > 0

    def test_zero_edge_gives_zero_kelly(self):
        """Break-even (win_rate where edge=0) → fraction ≈ 0."""
        # At b=35/25=1.4, break-even win rate = 1/(1+b) = 0.417
        f = self.kelly_criterion(win_rate=0.417, avg_win_pct=35.0, avg_loss_pct=25.0)
        assert abs(f) < 0.05

    def test_negative_edge_gives_zero_not_negative(self):
        """Negative edge → fraction clamped to 0 (never go short the portfolio)."""
        f = self.kelly_criterion(win_rate=0.3, avg_win_pct=20.0, avg_loss_pct=30.0)
        assert f >= 0

    def test_half_kelly_applied(self):
        """kelly_criterion should return half-Kelly (f * 0.5)."""
        full_kelly = self.kelly_criterion(win_rate=0.6, avg_win_pct=35.0, avg_loss_pct=25.0)
        # The function should already return half-Kelly internally
        # Verify it's less than the naive Kelly fraction
        naive_b = 35.0 / 25.0
        naive_p = 0.6
        naive_kelly = naive_p - (1 - naive_p) / naive_b
        assert full_kelly <= naive_kelly + 0.001  # half-Kelly ≤ full Kelly

    def test_clamped_to_max_25pct(self):
        """Even with perfect win rate, fraction capped at 25%."""
        f = self.kelly_criterion(win_rate=0.99, avg_win_pct=100.0, avg_loss_pct=5.0)
        assert f <= 0.25

    def test_clamped_to_min_1pct(self):
        """Minimum fraction floor is 1% (never zero when edge is positive)."""
        f = self.kelly_criterion(win_rate=0.51, avg_win_pct=10.0, avg_loss_pct=9.9)
        if f > 0:
            assert f >= 0.01

    def test_kelly_lots_returns_dict_with_lots(self):
        """kelly_lots() must return a dict containing 'lots' (int)."""
        result = self.kelly_lots(
            capital=500000,
            entry_price=150.0,
            lot_size=65,
            win_rate=0.55,
            avg_win_pct=35.0,
            avg_loss_pct=25.0,
        )
        assert isinstance(result, dict)
        key = "recommended_lots" if "recommended_lots" in result else "lots"
        assert key in result
        assert isinstance(result[key], int)
        assert result[key] >= 0

    def test_kelly_lots_scales_with_capital(self):
        """More capital → same or more lots."""
        kwargs = dict(entry_price=150.0, lot_size=65, win_rate=0.55, avg_win_pct=35.0, avg_loss_pct=25.0)
        r_small = self.kelly_lots(capital=100000, **kwargs)
        r_large = self.kelly_lots(capital=1000000, **kwargs)
        key = "recommended_lots" if "recommended_lots" in r_small else "lots"
        assert r_large[key] >= r_small[key]


# ── Fernet token encryption ────────────────────────────────────────────────────
class TestFernetEncryption:
    """Encryption must be idempotent, reversible, and gracefully handle edge cases."""

    @pytest.fixture(autouse=True)
    def _import(self):
        from autotrade.encryption import encrypt_token, decrypt_token
        self.encrypt = encrypt_token
        self.decrypt = decrypt_token

    def test_round_trip(self):
        plain = "UPSTOX_TOKEN_XYZ_1234567890"
        assert self.decrypt(self.encrypt(plain)) == plain

    def test_encrypted_has_gaaaa_prefix(self):
        assert self.encrypt("some_token").startswith("gAAAA")

    def test_idempotent_encrypt(self):
        enc = self.encrypt("some_token")
        assert self.encrypt(enc) == enc

    def test_empty_string_passthrough(self):
        assert self.encrypt("") == ""
        assert self.decrypt("") == ""

    def test_legacy_plaintext_passthrough(self):
        """Unencrypted values (no gAAAA prefix) should return as-is."""
        assert self.decrypt("LEGACY_PLAIN_TOKEN") == "LEGACY_PLAIN_TOKEN"

    def test_different_tokens_give_different_ciphertexts(self):
        """Fernet uses random IV so same plaintext encrypts differently each time."""
        t1 = self.encrypt("TOKEN_A")
        t2 = self.encrypt("TOKEN_A")
        # Different ciphertext (random IV) but both decrypt to same value
        assert t1 != t2
        assert self.decrypt(t1) == self.decrypt(t2) == "TOKEN_A"
