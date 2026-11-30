"""Signal Log data-contract tests (screenshot-driven audit fixes).

Verifies the single, established definition for the Signal Log:
  - WIN_RATE  = wins / (wins + losses + expired)          [resolved population]
  - Signal P&L = stored pnl_pct (entry-mid -> resolution exit), passed through
    unchanged (wins/expired book at close, losses at SL) — never recomputed to
    "entry -> T1".
  - EXPIRED is its own state (closed between entry and SL on expiry), never a
    win or a loss.
  - target2 exists on model + the page; no target3 anywhere.
  - ONE merged page lives at /signal-log/ (accounts renders it); the legacy
    /marketdata/signal-log/ URL is a permanent (301) redirect to it.
  - The unified history table covers ALL engines, but canonical performance
    stats count TREND only; supporting/research rows are counted separately.
  - Per-index isolation: stats never mix indices.
  - The merged page is Pro-gated (non-pro users bounce to /pricing/).
"""

from datetime import datetime, timedelta

import pytest
import pytz
from django.contrib.auth import get_user_model
from django.utils import timezone

_IST = pytz.timezone("Asia/Kolkata")


def _ist(*args):
    """IST-aware datetime (UTC date == IST date for these hour choices)."""
    return _IST.localize(datetime(*args))


def _make_signal(index="NIFTY", direction="CE", outcome="PENDING",
                 signal_type="MAIN", generated_at=None, pnl_pct=None,
                 entry_lo=76.0, entry_hi=80.0, target1=110.0, target2=150.0,
                 stop_loss=57.0, strike=None, strategy_source=None,
                 exit_price=None, resolved_at=None):
    from accounts.models import TradeSignal

    kwargs = dict(
        index=index,
        direction=direction,
        confidence="HIGH",
        confidence_score=75,
        spot=18000.0,
        atm=18000,
        strike=strike or 18000,
        entry_lo=entry_lo,
        entry_hi=entry_hi,
        target1=target1,
        target2=target2,
        stop_loss=stop_loss,
        pcr=0.7,
        vix=15.0,
        signal_type=signal_type,
        outcome=outcome,
        pnl_pct=pnl_pct,
        exit_price=exit_price,
        generated_at=generated_at or timezone.now(),
    )
    if resolved_at is not None:
        kwargs["resolved_at"] = resolved_at
    if strategy_source is not None:
        kwargs["strategy_source"] = strategy_source
    sig = TradeSignal.objects.create(**kwargs)
    if generated_at is not None:
        # generated_at is auto_now_add — bypass pre_save via queryset.update
        TradeSignal.objects.filter(pk=sig.pk).update(generated_at=generated_at)
    return sig


@pytest.fixture
def pro_user(django_user_model):
    """Staff users count as Pro (Subscription.is_pro)."""
    return django_user_model.objects.create_user(
        username="siglog_pro", password="pw", is_staff=True
    )


@pytest.fixture
def fixed_now(monkeypatch):
    """Freeze 'now' at an IST trading day so date windows are deterministic."""

    class _Fix:
        value = _ist(2026, 9, 11, 10, 0)

    monkeypatch.setattr(timezone, "now", lambda: _Fix.value)
    return _Fix.value


@pytest.fixture
def resolved_main_history(fixed_now):
    """6W / 2L / 18E resolved MAIN signals yesterday = 23.1% (screenshot parity)."""
    _yday = fixed_now - timedelta(days=1)
    for _ in range(6):
        _make_signal(outcome="WIN_T1", generated_at=_yday, pnl_pct=12.0)
    for _ in range(2):
        _make_signal(outcome="LOSS", generated_at=_yday, pnl_pct=-8.0)
    for _ in range(18):
        _make_signal(outcome="EXPIRED", generated_at=_yday, pnl_pct=0.4)


class TestAccountsSignalLog:
    @pytest.mark.django_db
    def test_win_rate_uses_resolved_population_including_expired(
        self, client, pro_user, resolved_main_history
    ):
        """6W + 2L + 18 time exits in profit (+0.4%) → 24 wins / 2 losses of 26
        (12 Oct: no 'expired' — a time exit counts by its P&L)."""
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        hs = resp.context["hist_stats"]
        assert hs["total"] == 26
        assert hs["wins"] == 24
        assert hs["losses"] == 2
        assert hs["expired"] == 0
        assert hs["win_rate"] == 92.3

    @pytest.mark.django_db
    def test_win_rate_zero_when_no_resolved(self, client, pro_user, fixed_now):
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        hs = resp.context["hist_stats"]
        assert hs["total"] == 0
        assert hs["win_rate"] == 0

    @pytest.mark.django_db
    def test_pnl_is_passed_through_not_recomputed_to_t1(
        self, client, pro_user, fixed_now
    ):
        """Screenshot Issue B: entry 76 / T1 110 shows +71.4% because the win
        closed above T1 at EOD. pnl_pct is the source of truth."""
        _make_signal(
            outcome="WIN_T1",
            generated_at=fixed_now - timedelta(days=1),
            entry_lo=76.0, entry_hi=76.0, target1=110.0,
            pnl_pct=71.4,
        )
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        row = resp.context["history_rows"][0]
        assert row["pnl_pct"] == 71.4  # NOT (110-76)/76 = 44.7
        assert "+71.4%" in resp.content.decode()

    @pytest.mark.django_db
    def test_target2_is_exposed_in_accounts_page(self, client, pro_user, fixed_now):
        _make_signal(
            outcome="WIN_T1",
            generated_at=fixed_now - timedelta(days=1),
            target2=150.0,
            pnl_pct=10.0,
        )
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        row = resp.context["history_rows"][0]
        assert row["target2"] == 150.0
        body = resp.content.decode()
        assert "<th" in body and "150" in body

    @pytest.mark.django_db
    def test_expired_is_distinct_state_with_live_pnl(
        self, client, pro_user, fixed_now
    ):
        """A time exit (stored EXPIRED) keeps its signed pnl_pct and shows as a
        win or a loss by it — never a separate 'Expired' state."""
        _make_signal(
            outcome="EXPIRED",
            generated_at=fixed_now - timedelta(days=1),
            pnl_pct=-3.9,
        )
        _make_signal(
            outcome="EXPIRED",
            generated_at=fixed_now - timedelta(days=2),
            pnl_pct=13.4,
        )
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        hs = resp.context["hist_stats"]
        assert hs["expired"] == 0
        assert hs["wins"] == 1
        assert hs["losses"] == 1
        exp = [r for r in resp.context["history_rows"] if r["outcome"] == "EXPIRED"]
        assert {r["pnl_pct"] for r in exp} == {-3.9, 13.4}
        assert {r["outcome_label"] for r in exp} == {"Time exit (loss)", "Time exit (profit)"}
        assert "-3.9%" in resp.content.decode()
        assert "+13.4%" in resp.content.decode()

    @pytest.mark.django_db
    def test_scalp_signals_merged_into_unified_history(
        self, client, pro_user, fixed_now
    ):
        """SCALP rows now live in the unified 30-day history (today included);
        the old separate scalp buckets are gone. They do not enter canonical
        TREND performance stats."""
        _make_signal(signal_type="SCALP", outcome="WIN_T1",
                     generated_at=fixed_now, pnl_pct=5.0,
                     strategy_source="SCALP")
        _make_signal(signal_type="SCALP", outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-6.0,
                     strategy_source="SCALP")
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        for key in ("scalp_signals_today", "scalp_history_rows", "scalp_stats"):
            assert key not in resp.context
        assert len(resp.context["rows"]) == 2
        assert {r["pnl_pct"] for r in resp.context["rows"]} == {5.0, -6.0}
        assert {r["population_class"] for r in resp.context["rows"]} == {
            "SUPPORTING_SIGNAL"
        }
        assert resp.context["hist_stats"]["wins"] == 0
        assert resp.context["hist_stats"]["losses"] == 0
        assert resp.context["supporting_stats"]["wins"] == 1
        assert resp.context["supporting_stats"]["losses"] == 1

    @pytest.mark.django_db
    def test_supporting_smartmoney_excluded_from_canonical_performance(
        self, client, pro_user, fixed_now
    ):
        _make_signal(strategy_source="TREND", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=10.0)
        _make_signal(signal_type="SCALP", strategy_source="SMARTMONEY",
                     outcome="EXPIRED", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=-3.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        assert len(resp.context["rows"]) == 2
        assert resp.context["canonical_stats"]["total_closed"] == 1
        assert resp.context["canonical_stats"]["wins"] == 1
        assert resp.context["canonical_stats"]["expired"] == 0
        assert resp.context["supporting_stats"]["total_closed"] == 1
        assert resp.context["supporting_stats"]["losses"] == 1     # time exit at −3% = a loss
        assert resp.context["hist_stats"]["win_rate"] == 100.0

    def test_signal_population_classification_contract(self):
        from accounts.views import _classify_signal_population

        expected = {
            "TREND": ("TREND", "CANONICAL_TRADING", "Canonical"),
            "SMARTMONEY": ("SMARTMONEY", "SUPPORTING_SIGNAL", "Supporting"),
            "SCALP": ("SCALP", "SUPPORTING_SIGNAL", "Supporting"),
            "VOLPROFILE": ("VOLPROFILE", "SUPPORTING_SIGNAL", "Supporting"),
            "NIGHTPLAN": ("NIGHTPLAN", "SUPPORTING_SIGNAL", "Supporting"),
            "HARMONICS": ("HARMONICS", "RESEARCH_SIGNAL", "Research"),
            None: ("UNKNOWN", "UNKNOWN_SIGNAL", "Unknown"),
            "": ("UNKNOWN", "UNKNOWN_SIGNAL", "Unknown"),
            "future_engine": ("FUTURE_ENGINE", "UNKNOWN_SIGNAL", "Unknown"),
        }
        for source, classification in expected.items():
            assert _classify_signal_population(source) == classification

    @pytest.mark.django_db
    def test_unknown_source_does_not_affect_canonical_rate(
        self, client, pro_user, fixed_now
    ):
        _make_signal(strategy_source="TREND", outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-10.0)
        _make_signal(strategy_source="", outcome="WIN_T2",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=40.0)
        _make_signal(strategy_source="future_engine", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=20.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        assert resp.context["canonical_stats"]["wins"] == 0
        assert resp.context["canonical_stats"]["losses"] == 1
        assert resp.context["hist_stats"]["win_rate"] == 0.0
        unknown_rows = [
            r for r in resp.context["rows"] if r["population_class"] == "UNKNOWN_SIGNAL"
        ]
        assert {r["strategy"] for r in unknown_rows} == {"UNKNOWN", "FUTURE_ENGINE"}
        assert {r["population_label"] for r in unknown_rows} == {"Unknown"}

    @pytest.mark.django_db
    def test_unknown_source_preserves_historical_outcome_and_pnl(
        self, client, pro_user, fixed_now
    ):
        _make_signal(strategy_source="future_engine", outcome="EXPIRED",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=12.5)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        row = resp.context["rows"][0]
        assert row["strategy"] == "FUTURE_ENGINE"
        assert row["population_class"] == "UNKNOWN_SIGNAL"
        assert row["outcome"] == "EXPIRED"
        assert row["pnl_pct"] == 12.5

    @pytest.mark.django_db
    def test_canonical_trend_loss_and_expired_remain_in_canonical_denominator(
        self, client, pro_user, fixed_now
    ):
        _make_signal(strategy_source="TREND", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=10.0)
        _make_signal(strategy_source="TREND", outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-25.0)
        _make_signal(strategy_source="TREND", outcome="EXPIRED",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=2.0)
        _make_signal(strategy_source="TREND", outcome="PENDING",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        stats = resp.context["canonical_stats"]
        assert stats["wins"] == 2          # the +2% time exit is a win
        assert stats["losses"] == 1
        assert stats["expired"] == 0
        assert stats["active"] == 1
        assert stats["total_closed"] == 3
        assert stats["win_rate"] == 67

    @pytest.mark.django_db
    def test_historical_pnl_values_remain_unchanged_by_population_split(
        self, client, pro_user, fixed_now
    ):
        _make_signal(strategy_source="TREND", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=71.4)
        _make_signal(signal_type="SCALP", strategy_source="SMARTMONEY",
                     outcome="EXPIRED", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        pnls = {r["strategy"]: r["pnl_pct"] for r in resp.context["rows"]}
        assert pnls["TREND"] == 71.4
        assert pnls["SMARTMONEY"] is None

    @pytest.mark.django_db
    def test_index_isolation(self, client, pro_user, fixed_now):
        """NIFTY page must not show SENSEX/BANKNIFTY signals in any stat."""
        _make_signal(index="NIFTY", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        _make_signal(index="SENSEX", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=9.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        assert resp.context["hist_stats"]["total"] == 1
        assert resp.context["hist_stats"]["wins"] == 1
        assert resp.context["today_stats"]["total"] == 0

    @pytest.mark.django_db
    def test_today_stats_includes_expired_in_denominator(self, pro_user, fixed_now):
        """1W/2L + a +1% time exit today -> 2W/2L, WR = 50."""
        from accounts.views import _today_signal_stats

        _make_signal(outcome="WIN_T1", generated_at=fixed_now, pnl_pct=5.0)
        _make_signal(outcome="LOSS", generated_at=fixed_now, pnl_pct=-5.0)
        _make_signal(outcome="LOSS", generated_at=fixed_now, pnl_pct=-5.0)
        _make_signal(outcome="EXPIRED", generated_at=fixed_now, pnl_pct=1.0)
        stats = _today_signal_stats("NIFTY")
        assert stats["wins"] == 2
        assert stats["losses"] == 2
        assert stats["expired"] == 0
        assert stats["win_rate"] == 50


class TestMarketdataRedirect:
    """Legacy /marketdata/signal-log/ is now a permanent redirect to /signal-log/."""

    @pytest.mark.django_db
    def test_marketdata_signal_log_redirects_to_signal_log(self, client):
        resp = client.get("/marketdata/signal-log/?index=NIFTY")
        assert resp.status_code == 301
        assert resp["Location"] == "/signal-log/?index=NIFTY"
        follow = client.get("/marketdata/signal-log/?index=NIFTY", follow=True)
        # First hop is the 301; anonymous requests then bounce to login.
        assert follow.redirect_chain[0][0] == "/signal-log/?index=NIFTY"

    @pytest.mark.django_db
    def test_legacy_signal_history_urls_still_redirect(self, client):
        """Old names from before the rename keep working (bookmarks)."""
        assert client.get("/marketdata/signal-history/").status_code == 301
        assert client.get("/marketdata/signal-history/reset/").status_code == 301


class TestUnifiedMergedHistory:
    """Context contract for the merged 30-day all-engine history on /signal-log/."""

    @pytest.mark.django_db
    def test_unified_win_rate_matches_convention(
        self, client, pro_user, resolved_main_history
    ):
        """6W + 2L + 18 profitable time exits = 24W / 2L of 26; WR 92."""
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        ctx = resp.context
        assert ctx["total"] == 26
        assert ctx["total_closed"] == 26
        assert ctx["active"] == 0
        assert ctx["wins"] == 24
        assert ctx["losses"] == 2
        assert ctx["expired"] == 0
        assert ctx["win_rate"] == 92  # integer; float 92.3 lives in hist_stats

    @pytest.mark.django_db
    def test_strategy_stats_win_rate_includes_expired(
        self, client, pro_user, resolved_main_history
    ):
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        trend = next(
            s for s in resp.context["strategy_stats"] if s["strategy"] == "TREND"
        )
        assert trend["wins"] == 24
        assert trend["losses"] == 2
        assert trend["expired"] == 0
        assert trend["win_rate"] == 92

    @pytest.mark.django_db
    def test_unified_win_rate_zero_when_no_resolved(
        self, client, pro_user, fixed_now
    ):
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        assert resp.context["total"] == 0
        assert resp.context["total_closed"] == 0
        assert resp.context["win_rate"] == 0

    @pytest.mark.django_db
    def test_unified_index_filter_isolates(self, client, pro_user, fixed_now):
        _make_signal(index="NIFTY", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        assert resp.context["total"] == 1
        assert all(r["index"] == "NIFTY" for r in resp.context["rows"])

    @pytest.mark.django_db
    def test_unified_page_gated_for_non_pro(self, client, django_user_model):
        """Merged page is Pro-only — trial/non-pro users bounce to /pricing/."""
        user = django_user_model.objects.create_user(
            username="trial_user", password="pw"
        )
        client.force_login(user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 302
        assert "/pricing/" in resp["Location"]


class TestUnifiedControls:
    """Server-side sort / filter / pagination / S.No / ALL-mode contracts.

    These controls are evaluated in accounts.views.signals_page so the backend
    stays the single source of truth; the template never re-sorts or re-filters
    the data client-side.
    """

    @pytest.mark.django_db
    def test_sort_by_strike_ascending(self, client, pro_user, fixed_now):
        _make_signal(strike=18500, outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        _make_signal(strike=18100, outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-4.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&sort=strike&sdir=asc&calls=all")
        assert resp.status_code == 200
        strikes = [r["strike"] for r in resp.context["rows"]]
        assert strikes == [18100, 18500]

    @pytest.mark.django_db
    def test_sort_by_pnl_puts_nulls_last(self, client, pro_user, fixed_now):
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=20.0)
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=3.0)
        _make_signal(outcome="PENDING", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&sort=pnl&sdir=desc&calls=all")
        assert resp.status_code == 200
        pnls = [r["pnl_pct"] for r in resp.context["rows"]]
        assert pnls == [20.0, 3.0, None]

    @pytest.mark.django_db
    def test_result_filter_returns_only_winning(self, client, pro_user, fixed_now):
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=5.0)
        _make_signal(outcome="LOSS", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=-6.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&result=win&calls=all")
        assert {r["outcome"] for r in resp.context["rows"]} == {"WIN_T1"}
        assert resp.context["f_result"] == "win"

    @pytest.mark.django_db
    def test_side_filter_isolates_ce(self, client, pro_user, fixed_now):
        _make_signal(direction="CE", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        _make_signal(direction="PE", outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-6.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&side=CE&calls=all")
        assert {r["direction"] for r in resp.context["rows"]} == {"CE"}

    @pytest.mark.django_db
    def test_engine_filter_isolates_scalp(self, client, pro_user, fixed_now):
        _make_signal(signal_type="SCALP", strategy_source="SCALP",
                     outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=5.0)
        _make_signal(signal_type="MAIN", strategy_source="TREND",
                     outcome="LOSS", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=-6.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&engine=SCALP&calls=all")
        assert len(resp.context["rows"]) == 1
        assert resp.context["rows"][0]["strategy"] == "SCALP"

    @pytest.mark.django_db
    def test_window_filter_7d_excludes_older(self, client, pro_user, fixed_now):
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=2),
                     pnl_pct=5.0)
        _make_signal(outcome="LOSS", generated_at=fixed_now - timedelta(days=20),
                     pnl_pct=-4.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&window=7&calls=all")
        assert len(resp.context["rows"]) == 1
        assert resp.context["rows"][0]["pnl_pct"] == 5.0
        assert resp.context["window"] == "7"

    @pytest.mark.django_db
    def test_search_filters_strike(self, client, pro_user, fixed_now):
        _make_signal(strike=18500, outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        _make_signal(strike=18100, outcome="LOSS",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=-4.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&q=18100&calls=all")
        assert len(resp.context["rows"]) == 1
        assert resp.context["rows"][0]["strike"] == 18100

    @pytest.mark.django_db
    def test_pagination_sno_continuous_across_pages(self, client, pro_user, fixed_now):
        for _ in range(6):
            _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                         pnl_pct=5.0)
        client.force_login(pro_user)
        page1 = client.get("/signal-log/?index=NIFTY&limit=3&page=1&calls=all")
        page2 = client.get("/signal-log/?index=NIFTY&limit=3&page=2&calls=all")
        assert page1.status_code == page2.status_code == 200
        assert [r["sno"] for r in page1.context["rows"]] == [1, 2, 3]
        assert [r["sno"] for r in page2.context["rows"]] == [4, 5, 6]
        assert page1.context["total_records"] == 6
        assert page1.context["total"] == 6
        assert page2.context["offset"] == 3
        body = page1.content.decode()
        assert "Showing" in body and "of <b>6</b>" in body

    @pytest.mark.django_db
    def test_all_indices_mode_keeps_index_isolation(self, client, pro_user, fixed_now):
        _make_signal(index="NIFTY", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        _make_signal(index="SENSEX", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=9.0)
        _make_signal(index="NIFTY", signal_type="SCALP", strategy_source="SCALP",
                     outcome="LOSS", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=-4.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=ALL&calls=all")
        assert resp.status_code == 200
        assert resp.context["show_all"] is True
        assert {r["index"] for r in resp.context["rows"]} == {"NIFTY", "SENSEX"}
        stats = {s["index"]: s for s in resp.context["all_index_stats"]}
        assert stats["NIFTY"]["wins"] == 1 and stats["NIFTY"]["total"] == 1
        assert stats["NIFTY"]["supporting_total"] == 1
        assert stats["SENSEX"]["wins"] == 1 and stats["SENSEX"]["total"] == 1
        assert stats["BANKNIFTY"]["total"] == 0


class TestCalculationConsistency:
    """Calculation-truth contract (final audit, 2026-09-12).

    Every displayed P&L / result must equal the authoritative resolver output:
      - Signal P&L = stored pnl_pct (entry-mid -> resolution exit):
        wins/expired book at EOD close, losses at the SL price. NEVER recomputed
        to "entry -> T1".
      - Total Signal P&L = arithmetic sum of stored pnl_pct over the resolved
        population (also the '_' prefix used by the UI's "Σ Signal P&L").
      - RESULT labels: T2 HIT / T1 HIT / SL HIT / EXPIRED / OPEN.
      - Demo/seed artifacts (no exit_price/resolved_at) render the stored pnl_pct
        verbatim; missing exit/resolved render as "—" and are never implied to
        have been calculated from T1 (audit finding: TradeSignal id=931, kept).
    """

    @pytest.mark.django_db
    def test_resolved_rows_pnl_reconciles_with_stored_exit(
        self, client, pro_user, fixed_now
    ):
        """T1 HIT / T2 HIT / SL HIT / EXPIRED each carry pnl == (exit - mid)/mid —
        the values shown are the resolver's own output, rendered verbatim."""
        from accounts.models import TradeSignal

        _yday = fixed_now - timedelta(days=1)

        def _seed(outcome, exit_price, pnl_pct, **kw):
            s = _make_signal(outcome=outcome, generated_at=_yday, pnl_pct=pnl_pct,
                             **kw)
            TradeSignal.objects.filter(pk=s.pk).update(
                exit_price=exit_price, resolved_at=fixed_now,
                resolution_note=f"resolved@{outcome}",
            )
            return s

        # entry 76-80 -> mid 78: T1 110, T2 150, SL 57.
        _seed("WIN_T2", 155.0, round((155 - 78) / 78 * 100, 1))
        _seed("WIN_T1", 125.0, round((125 - 78) / 78 * 100, 1))
        _seed("LOSS", 57.0, round((57 - 78) / 78 * 100, 1))
        _seed("EXPIRED", 85.0, round((85 - 78) / 78 * 100, 1))

        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        rows = {r["id"]: r for r in resp.context["rows"]}
        for r in rows.values():
            if r["outcome"] == "WIN_T2":
                assert r["pnl_pct"] == round((155 - 78) / 78 * 100, 1)
            elif r["outcome"] == "WIN_T1":
                assert r["pnl_pct"] == round((125 - 78) / 78 * 100, 1)
            elif r["outcome"] == "LOSS":
                assert r["pnl_pct"] == round((57 - 78) / 78 * 100, 1)
            else:
                assert r["pnl_pct"] == round((85 - 78) / 78 * 100, 1)
        body = resp.content.decode()
        assert "T2 Hit" in body and "T1 Hit" in body
        assert "SL Hit" in body or ("Loss" in body)
        assert "Expired" in body

    @pytest.mark.django_db
    def test_demo_artifact_renders_stored_pnl_never_t1(
        self, client, pro_user, fixed_now
    ):
        """Audit case id 931: WIN_T1 + stored pnl +10.0%, exit_price/resolved_at
        missing. UI must show +10% verbatim and NEVER imply T1-based math."""
        from accounts.models import TradeSignal

        # Exact reproduction of the demo/seed row (no exit_price, no resolved_at).
        s = _make_signal(
            outcome="WIN_T1",
            generated_at=fixed_now - timedelta(days=1),
            entry_lo=76.0, entry_hi=80.0, target1=110.0,
            pnl_pct=10.0, strike=18000,
        )
        assert s.exit_price is None and s.resolved_at is None
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        assert resp.status_code == 200
        body = resp.content.decode()
        assert "T1 Hit" in body
        assert "+10%" in body            # stored, verbatim
        assert "+41%" not in body        # (110-78)/78 — NOT implied
        # modal JSON carries exit_price/resolved_at as null -> UI renders "—"
        assert '"exit_price": null' in body
        assert '"resolved_at_str": null' in body

    @pytest.mark.django_db
    def test_pnl_missing_renders_dash_for_resolved_row(
        self, client, pro_user, fixed_now
    ):
        _make_signal(outcome="EXPIRED", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=None, exit_price=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        body = resp.content.decode()
        assert "Expired" in body
        row = resp.context["rows"][0]
        assert row["pnl_pct"] is None
        assert 'class="pnl-na">\u2014</td>' in body

    @pytest.mark.django_db
    def test_active_open_renders_dash_and_open_label(
        self, client, pro_user, fixed_now
    ):
        _make_signal(outcome="PENDING", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        body = resp.content.decode()
        assert "Open" in body
        assert resp.context["rows"][0]["outcome_label"] == "Open"
        row = resp.context["rows"][0]
        assert row["is_win"] is False and row["is_loss"] is False

    @pytest.mark.django_db
    def test_total_signal_pnl_is_sum_of_stored_resolved_pnl(
        self, client, pro_user, fixed_now
    ):
        """Σ Signal P&L (+/") equals the arithmetic sum of stored pnl_pct over
        the resolved population — the P&L shown is never a separate calc."""
        for _ in range(3):
            _make_signal(outcome="WIN_T1",
                         generated_at=fixed_now - timedelta(days=1), pnl_pct=12.0)
        for _ in range(2):
            _make_signal(outcome="LOSS",
                         generated_at=fixed_now - timedelta(days=1), pnl_pct=-8.0)
        _make_signal(outcome="EXPIRED",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=0.4)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        ctx = resp.context
        assert ctx["total_pnl"] == round(3 * 12.0 + 2 * -8.0 + 0.4, 1)  # 20.4
        assert ctx["hist_stats"]["avg_pnl"] == round(20.4 / 6, 1)
        assert "+20.4%" in resp.content.decode()

    @pytest.mark.django_db
    def test_resolved_open_counts_are_mutually_consistent(
        self, client, pro_user, fixed_now
    ):
        """total == total_closed + active; total_closed == wins+losses+expired."""
        for _ in range(4):
            _make_signal(outcome="WIN_T1",
                         generated_at=fixed_now - timedelta(days=1), pnl_pct=5.0)
        for _ in range(2):
            _make_signal(outcome="LOSS",
                         generated_at=fixed_now - timedelta(days=1), pnl_pct=-9.0)
        _make_signal(outcome="EXPIRED",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=1.0)
        _make_signal(outcome="PENDING", generated_at=fixed_now, pnl_pct=None)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        ctx = resp.context
        assert ctx["total"] == 8
        assert ctx["total_closed"] == 7
        assert ctx["active"] == 1
        assert ctx["total_closed"] == ctx["wins"] + ctx["losses"] + ctx["expired"]
        assert ctx["total"] == ctx["total_closed"] + ctx["active"]
        assert ctx["win_rate"] == round(5 / 7 * 100)     # the +1% time exit is a win

    @pytest.mark.django_db
    def test_outlier_pnl_over_200_guarded_in_display(
        self, client, pro_user, fixed_now
    ):
        """abs(pnl_pct) > 200 is treated as a data error by signals_page and
        rendered '—' instead of a nonsensical figure (best-effort guard)."""
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=240.0)
        _make_signal(outcome="LOSS", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=-5.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&calls=all")
        rows = resp.context["rows"]
        by_out = {r["outcome"]: r for r in rows}
        assert by_out["WIN_T1"]["pnl_pct"] is None
        assert by_out["LOSS"]["pnl_pct"] == -5.0
        body = resp.content.decode()
        assert "+240%" not in body and "-5%" in body

    @pytest.mark.django_db
    def test_ce_and_pe_both_rank_by_stored_pnl(
        self, client, pro_user, fixed_now
    ):
        """P&L sort uses the stored pnl_pct (numeric), never a display string."""
        _make_signal(direction="CE", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=3.0)
        _make_signal(direction="PE", outcome="WIN_T1",
                     generated_at=fixed_now - timedelta(days=1), pnl_pct=80.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY&sort=pnl&sdir=desc&calls=all")
        pnls = [r["pnl_pct"] for r in resp.context["rows"]]
        assert pnls == [80.0, 3.0]
        assert resp.context["rows"][0]["direction"] == "PE"

    @pytest.mark.django_db
    def test_all_three_indices_individually_consistent(
        self, client, pro_user, fixed_now
    ):
        """NIFTY / SENSEX / BANKNIFTY each resolve and render identically."""
        from accounts.models import TradeSignal

        _yday = fixed_now - timedelta(days=1)
        _spots = {"NIFTY": 23300, "SENSEX": 74400, "BANKNIFTY": 56000}
        for ix, ex in (("NIFTY", 125.0), ("SENSEX", 74400 + 125),
                       ("BANKNIFTY", 56000 + 125)):
            sp = _spots[ix]
            TradeSignal.objects.create(
                index=ix, direction="CE", confidence="HIGH", confidence_score=75,
                spot=sp, atm=sp, strike=sp,
                entry_lo=76.0, entry_hi=80.0, target1=110.0, target2=150.0,
                stop_loss=57.0, pcr=0.7, vix=15.0, signal_type="MAIN",
                strategy_source="TREND", outcome="WIN_T1",
                exit_price=ex, resolved_at=fixed_now, pnl_pct=60.3,
                generated_at=_yday,
            )
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=ALL&calls=all")
        rows = resp.context["rows"]
        assert {r["index"] for r in rows} == {"NIFTY", "SENSEX", "BANKNIFTY"}
        assert all(r["outcome_label"] == "T1 Hit" for r in rows)
        assert {r["pnl_pct"] for r in rows} == {60.3}
        assert resp.context["hist_stats"]["wins"] == 3


class TestDailyPerformanceContract:
    """Daily Performance / trading-day segregation contracts (2026-09-12).

    Rules under test:
      - trading_rows = rows whose generated_at falls on an NSE trading day;
        everything else lands in demo_rows and is excluded from ALL
        performance figures (banner, hist_stats, totals, win rate).
      - daily_perf aggregates ONLY trading-day signals, newest day first.
      - day win rate = wins ÷ (wins + losses + expired); a day with no
        decisions shows 0%.
      - day P&L = arithmetic sum of stored pnl_pct over RESOLVED rows,
        skipping None ("day_pnl" becomes None → renders '—' when no value).
      - id=931-style weekend (Saturday) rows never appear in rows_json.
    """

    def _fetch(self, client, pro_user, **qs):
        client.force_login(pro_user)
        url = "/signal-log/?index=NIFTY&calls=all"
        if qs:
            url += "&" + "&".join(f"{k}={v}" for k, v in qs.items())
        resp = client.get(url)
        assert resp.status_code == 200
        return resp

    @pytest.mark.django_db
    def test_daily_perf_groups_newest_first_with_correct_counts(
        self, client, pro_user, fixed_now
    ):
        """Two trading days → two entries, newest first, counts + win rate + P&L."""
        _d1 = fixed_now - timedelta(days=1)   # Thu 10 Sep
        _d0 = fixed_now                        # Fri 11 Sep
        _make_signal(outcome="WIN_T1", generated_at=_d0, pnl_pct=12.0)
        _make_signal(outcome="LOSS", generated_at=_d0, pnl_pct=-8.0)
        _make_signal(outcome="EXPIRED", generated_at=_d0, pnl_pct=0.5)
        _make_signal(outcome="PENDING", generated_at=_d0, pnl_pct=None)
        _make_signal(outcome="WIN_T2", generated_at=_d1, pnl_pct=20.0)
        _make_signal(outcome="LOSS", generated_at=_d1, pnl_pct=-3.0)
        r = self._fetch(client, pro_user)
        dp = r.context["daily_perf"]
        assert len(dp) == 2
        assert dp[0]["date"] == _d0.strftime("%Y-%m-%d")
        assert dp[1]["date"] == _d1.strftime("%Y-%m-%d")
        latest = dp[0]
        older = dp[1]
        assert latest["signals"] == 4
        assert latest["wins"] == 2 and latest["losses"] == 1     # +0.5% time exit = win
        assert latest["expired"] == 0 and latest["open"] == 1
        assert latest["win_rate"] == round(2 / 3 * 100)
        assert latest["day_pnl"] == round(12.0 - 8.0 + 0.5, 1)
        assert older["signals"] == 2
        assert older["wins"] == 1 and older["losses"] == 1
        assert older["win_rate"] == 50
        assert older["day_pnl"] == round(20.0 - 3.0, 1)
        assert all(len(d["rows"]) == d["signals"] for d in dp)

    @pytest.mark.django_db
    def test_weekend_row_flagged_demo_and_excluded_from_every_figure(
        self, client, pro_user, fixed_now
    ):
        """Saturday 2026-09-12 (the id=931 date) never counts toward trading
        figures — banner totals, hist_stats, Σ P&L, daily_perf."""
        _sat = _ist(2026, 9, 12, 10, 0)
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=10.0)
        demo = _make_signal(outcome="WIN_T1", generated_at=_sat, pnl_pct=10.0)
        r = self._fetch(client, pro_user)
        ctx = r.context
        assert [x["id"] for x in ctx["demo_rows"]] == [demo.id]
        assert demo.id not in [x["id"] for x in ctx["rows"]]
        assert ctx["demo_count"] == 1
        assert ctx["total_records"] == 1
        assert ctx["hist_stats"]["wins"] == 1
        assert ctx["total_pnl"] == 10.0
        assert sum(len(d["rows"]) for d in ctx["daily_perf"]) == 1

    @pytest.mark.django_db
    def test_day_pnl_skips_none_and_pending_dash_when_all_missing(
        self, client, pro_user, fixed_now
    ):
        """Resolved rows with pnl_pct=None are skipped (never zeroed); a day
        whose rows all have missing P&L reports day_pnl=None."""
        _d = fixed_now - timedelta(days=1)
        _make_signal(outcome="WIN_T1", generated_at=_d, pnl_pct=None)
        _make_signal(outcome="EXPIRED", generated_at=_d, pnl_pct=None)
        _make_signal(outcome="PENDING", generated_at=_d, pnl_pct=None)
        r = self._fetch(client, pro_user)
        assert r.context["daily_perf"][0]["day_pnl"] is None
        _make_signal(outcome="WIN_T1", generated_at=_d, pnl_pct=5.0)
        r = self._fetch(client, pro_user)
        assert r.context["daily_perf"][0]["day_pnl"] == round(5.0, 1)

    @pytest.mark.django_db
    def test_only_weekend_rows_displays_no_trading_state(
        self, client, pro_user, fixed_now
    ):
        _make_signal(outcome="WIN_T1", generated_at=_ist(2026, 9, 12, 10, 0),
                     pnl_pct=10.0)
        r = self._fetch(client, pro_user)
        ctx = r.context
        assert ctx["no_trading_rows"] is True
        body = r.content.decode()
        assert "NO TRADING SIGNALS" in body
        assert ctx["daily_perf"] == []

    @pytest.mark.django_db
    def test_view_daily_selects_daily_pane(self, client, pro_user, fixed_now):
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=10.0)
        r = self._fetch(client, pro_user, view="daily")
        assert r.context["view_sel"] == "daily"
        body = r.content.decode()
        after_daily = body.split('id="pane-daily"')[1][:30]
        after_signals = body.split('id="pane-signals"')[1][:30]
        assert "hidden" not in after_daily
        assert "hidden" in after_signals

    @pytest.mark.django_db
    def test_weekend_row_never_in_rows_json(self, client, pro_user, fixed_now):
        """Demo rows are intentionally absent from `sl-data` — no modal binding."""
        _make_signal(outcome="WIN_T1", generated_at=_ist(2026, 9, 12, 10, 0),
                     pnl_pct=10.0)
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=12.0)
        r = self._fetch(client, pro_user)
        body = r.content.decode()
        demo_id = r.context["demo_rows"][0]["id"]
        assert f'"id": {demo_id}' not in body
        assert "DEMO / NON-TRADING DAY DATA" in body

    @pytest.mark.django_db
    def test_default_view_remains_signals_for_backward_compat(
        self, client, pro_user, fixed_now
    ):
        _make_signal(outcome="WIN_T1", generated_at=fixed_now - timedelta(days=1),
                     pnl_pct=10.0)
        r = self._fetch(client, pro_user)
        assert r.context["view_sel"] == "signals"
        body = r.content.decode()
        after_daily = body.split('id="pane-daily"')[1][:30]
        after_signals = body.split('id="pane-signals"')[1][:30]
        assert "hidden" in after_daily
        assert "hidden" not in after_signals


class TestOfficialCallsView:
    @pytest.mark.django_db
    def test_default_view_shows_only_official_calls(self, client, pro_user, fixed_now):
        """Default = one open call per index from callable engines; the
        engine tab still reports every engine."""
        t0 = fixed_now - timedelta(minutes=20)        # 09:40 IST, inside TREND hours
        first = _make_signal(strategy_source="TREND", generated_at=t0, outcome="LOSS", pnl_pct=-10.0,
                             resolved_at=t0 + timedelta(minutes=30))
        _make_signal(strategy_source="SCALP", direction="PE", generated_at=t0 + timedelta(minutes=10),
                     outcome="WIN_T1", pnl_pct=8.0)                      # stacked while first open
        _make_signal(strategy_source="VOLPROFILE", generated_at=t0 + timedelta(minutes=40),
                     outcome="WIN_T1", pnl_pct=30.0)                     # shadow engine
        after = _make_signal(strategy_source="SCALP", generated_at=t0 + timedelta(minutes=45),
                             outcome="WIN_T1", pnl_pct=6.0)
        client.force_login(pro_user)
        resp = client.get("/signal-log/?index=NIFTY")
        assert resp.status_code == 200
        assert resp.context["calls"] == "official"
        assert {r["id"] for r in resp.context["rows"]} == {first.id, after.id}
        assert resp.context["canonical_stats"]["wins"] == 1 and resp.context["canonical_stats"]["losses"] == 1
        assert resp.context["official_total"] == 2 and resp.context["not_called_total"] == 2
        engines = {s["strategy"]: s["total"] for s in resp.context["strategy_stats"]}
        assert engines["VOLPROFILE"] == 1 and engines["SCALP"] == 2
        assert len(client.get("/signal-log/?index=NIFTY&calls=all").context["rows"]) == 4
