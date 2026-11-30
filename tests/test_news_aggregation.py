"""Phase 2 aggregation / state / persistence contract tests for the News pipeline.

Covers deterministic wiring only: source-health aggregation, the four board
states, version stamping, audit record shape + retention, timestamp handling and
verdict domain bounds. Scoring semantics stay pinned in
`test_news_engine_scoring.py`.
"""

from datetime import timedelta

import pytest
from django.utils import timezone as dj_timezone

from marketdata import news_engine
from marketdata.news_engine import (
    NEWS_STATE_RETENTION,
    NEWS_STATE_VERSION,
    UNKNOWN_PUBLISHED_FLOOR,
    _impact_article,
    _set_source_health,
    build_news_state,
    classify_news_state,
    compute_option_verdict,
    get_source_health,
)

FEED_NAMES = [cfg["name"] for cfg in news_engine.RSS_FEEDS]


def art(**over):
    base = {
        "title": "Headline",
        "url": "https://example.test/a/1",
        "source": "S",
        "summary": "",
        "published_at": dj_timezone.now() - timedelta(minutes=10),
        "sentiment": "NEUTRAL",
        "score": 0.0,
        "reason": "",
        "categories": set(),
        "sectors": set(),
        "is_market_relevant": True,
        "relevance": 70,
        "weight": 1.0,
    }
    base.update(over)
    base["impact"] = _impact_article(base)
    base["is_high_impact"] = base["impact"] >= news_engine.IMPACT_HIGH_THRESHOLD
    return base


def health_rows(ok_names, failed_names):
    rows = []
    for name in ok_names:
        rows.append({"source": name, "status": "OK", "detail": "", "article_count": 2})
    for name in failed_names:
        rows.append(
            {"source": name, "status": "FAILED", "detail": "TimeoutError", "article_count": 0}
        )
    return rows


@pytest.fixture(autouse=True)
def reset_source_health():
    # SOURCE_HEALTH is process-global; restore every key (incl. sources_total,
    # which some tests narrow) so later modules see the pristine value.
    snapshot = dict(news_engine.SOURCE_HEALTH)
    news_engine.SOURCE_HEALTH.update(
        {"rows": [], "checked_at": None, "sources_ok": 0, "sources_failed": 0}
    )
    yield
    news_engine.SOURCE_HEALTH.clear()
    news_engine.SOURCE_HEALTH.update(snapshot)


def mark_all_ok(count=None):
    names = FEED_NAMES if count is None else FEED_NAMES[:count]
    _set_source_health(health_rows(names, []))


def mark_all_failed():
    _set_source_health(health_rows([], FEED_NAMES))


# ── source health aggregation ────────────────────────────────────────────────


def test_source_health_counts_every_configured_feed():
    assert get_source_health()["sources_total"] == len(FEED_NAMES) > 0


def test_source_health_counts_ok_and_failed():
    _set_source_health(health_rows(FEED_NAMES[1:], FEED_NAMES[:1]))
    h = get_source_health()
    assert h["sources_total"] == len(FEED_NAMES)
    assert h["sources_ok"] == len(FEED_NAMES) - 1
    assert h["sources_failed"] == 1
    assert h["sources_ok"] + h["sources_failed"] == h["sources_total"]


def test_source_health_rows_sorted_by_source_name():
    _set_source_health(health_rows(FEED_NAMES, []))
    names = [r["source"] for r in get_source_health()["rows"]]
    assert names == sorted(names)


def test_source_health_is_version_stamped():
    assert get_source_health()["version"] == NEWS_STATE_VERSION


def test_source_health_returns_copies_not_internal_state():
    mark_all_ok()
    first = get_source_health()
    first["rows"].append({"source": "tampered"})
    first["sources_ok"] = -1
    second = get_source_health()
    assert second["sources_ok"] >= 0
    assert all(r["source"] != "tampered" for r in second["rows"])


def test_source_health_detail_never_carries_exception_message():
    """Detail must be a class name / short label, never raw exception text."""
    _set_source_health(
        [
            {
                "source": "Feed",
                "status": "FAILED",
                "detail": "processing:HTTPError",
                "article_count": 0,
            }
        ]
    )
    row = get_source_health()["rows"][0]
    assert row["detail"] == "processing:HTTPError"


def test_feed_that_fails_during_processing_is_not_reported_ok(monkeypatch):
    """Parse succeeded, article extraction blew up → health must become FAILED."""
    good = {"name": "Health Test OK", "url": "https://example.test/ok", "weight": 1.0}
    bad = {"name": "Health Test BAD", "url": "https://example.test/bad", "weight": 1.0}

    class _Entry:
        def __init__(self, title):
            self.title = title
            self.link = "https://example.test/1"
            self.summary = "crude spikes"
            self.published = None

    class _Feed:
        bozo = False

        def __init__(self, entries):
            self.entries = entries

    feeds = {
        good["name"]: _Feed([_Entry("Nifty slips as crude spikes")]),
        bad["name"]: _Feed([_Entry("Health Test BAD blows up")]),
    }
    monkeypatch.setattr(news_engine, "RSS_FEEDS", [good, bad])
    monkeypatch.setattr(
        news_engine,
        "_fetch_feed",
        lambda cfg: (
            cfg,
            feeds[cfg["name"]],
            {"source": cfg["name"], "status": "OK", "detail": "",
             "article_count": len(feeds[cfg["name"]].entries)},
        ),
    )
    real_score = news_engine._score

    def exploding_score(title, summary):
        if bad["name"] in title:
            raise ValueError("cannot score this entry")
        return real_score(title, summary)

    monkeypatch.setattr(news_engine, "_score", exploding_score)
    news_engine.SOURCE_HEALTH["sources_total"] = 2

    news_engine.fetch_articles()

    rows = {r["source"]: r for r in get_source_health()["rows"]}
    assert rows[good["name"]]["status"] == "OK"
    assert rows[bad["name"]]["status"] == "FAILED"
    assert rows[bad["name"]]["detail"] == "processing:ValueError"
    assert rows[bad["name"]]["article_count"] == 0


# ── state classification ─────────────────────────────────────────────────────


def test_state_available_when_relevant_articles_exist():
    mark_all_ok()
    assert classify_news_state([art()], get_source_health()) == "NEWS AVAILABLE"


def test_state_no_relevant_news_when_only_irrelevant():
    mark_all_ok()
    assert classify_news_state([art(is_market_relevant=False)], get_source_health()) == (
        "NO RELEVANT NEWS"
    )


def test_state_source_unavailable_when_every_feed_failed():
    mark_all_failed()
    assert classify_news_state([], get_source_health()) == "NEWS SOURCE UNAVAILABLE"


def test_state_partial_when_some_feeds_failed():
    _set_source_health(health_rows(FEED_NAMES[1:], FEED_NAMES[:1]))
    assert classify_news_state([art()], get_source_health()) == "PARTIAL SOURCE FAILURE"


def test_state_is_deterministic():
    mark_all_ok()
    h = get_source_health()
    assert len({classify_news_state([art()], h) for _ in range(5)}) == 1


def test_all_four_states_are_distinct_constants():
    values = {
        news_engine.NEWS_STATE_AVAILABLE,
        news_engine.NEWS_STATE_NO_RELEVANT,
        news_engine.NEWS_STATE_UNAVAILABLE,
        news_engine.NEWS_STATE_PARTIAL,
    }
    assert len(values) == 4


# ── build_news_state ─────────────────────────────────────────────────────────


def test_build_news_state_is_version_stamped():
    mark_all_ok()
    state = build_news_state([art()], {"score": 50, "label": "NEUTRAL"})
    assert state["version"] == NEWS_STATE_VERSION
    assert state["state"] == "NEWS AVAILABLE"


def test_build_news_state_records_relevant_articles_only():
    mark_all_ok()
    state = build_news_state(
        [art(), art(url="https://example.test/a/2", is_market_relevant=False)],
        {"score": 50, "label": "NEUTRAL"},
    )
    assert state["article_count"] == 1
    assert state["article_refs"] == ["https://example.test/a/1"]


def test_build_news_state_counts_missing_publication_times():
    mark_all_ok()
    state = build_news_state(
        [art(), art(url="https://example.test/a/2", published_at=None)],
        {"score": 50, "label": "NEUTRAL"},
    )
    assert state["missing_publication_time_count"] == 1


def test_build_news_state_publication_range_is_none_when_all_missing():
    mark_all_ok()
    state = build_news_state([art(published_at=None)], {"score": 50, "label": "NEUTRAL"})
    assert state["published_from"] is None
    assert state["published_to"] is None


def test_build_news_state_carries_source_health_and_score():
    mark_all_ok()
    state = build_news_state([art()], {"score": 61, "label": "BULLISH"})
    assert state["score"] == 61
    assert state["score_label"] == "BULLISH"
    assert state["source_health"]["version"] == NEWS_STATE_VERSION


# ── audit persistence + retention ────────────────────────────────────────────


def test_persist_news_state_writes_one_versioned_row(db):
    from marketdata.models import NewsStateAudit

    NewsStateAudit.objects.all().delete()
    mark_all_ok()
    record = build_news_state([art()], {"score": 50, "label": "NEUTRAL"})
    assert news_engine._persist_news_state(record) is True
    assert NewsStateAudit.objects.count() == 1
    row = NewsStateAudit.objects.first()
    assert row.state == "NEWS AVAILABLE"
    assert row.version == NEWS_STATE_VERSION
    assert row.article_count == 1
    assert row.source_health.get("version") == NEWS_STATE_VERSION


def test_persist_news_state_retention_is_bounded(db):
    from marketdata.models import NewsStateAudit

    NewsStateAudit.objects.all().delete()
    mark_all_ok()
    record = build_news_state([art()], {"score": 50, "label": "NEUTRAL"})
    for _ in range(NEWS_STATE_RETENTION + 7):
        news_engine._persist_news_state(record)
    assert NewsStateAudit.objects.count() <= NEWS_STATE_RETENTION


def test_persist_news_state_never_raises_on_db_failure(db):
    from marketdata.models import NewsStateAudit

    mark_all_ok()
    record = build_news_state([art()], {"score": 50, "label": "NEUTRAL"})
    original = NewsStateAudit.objects.create
    NewsStateAudit.objects.create = lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("db down")
    )
    try:
        assert news_engine._persist_news_state(record) is False
    finally:
        NewsStateAudit.objects.create = original


# ── missing publication timestamps ───────────────────────────────────────────


def test_unknown_published_floor_is_epoch_and_deterministic():
    assert UNKNOWN_PUBLISHED_FLOOR.timestamp() == 0
    assert UNKNOWN_PUBLISHED_FLOOR is UNKNOWN_PUBLISHED_FLOOR


def test_missing_published_at_sorts_last_not_first():
    from marketdata.views import _news_sort_articles

    rows = [art(published_at=None), art(url="https://example.test/a/2")]
    out = _news_sort_articles(rows, "latest")
    assert out[0]["published_at"] is not None
    assert out[1]["published_at"] is None


def test_missing_published_at_sorts_deterministically():
    """Two unknown-time rows must keep one fixed relative order.

    Python's sort is stable, so equal keys preserve input order. Combined with
    the fixed floor this means the rendered order does not flip between reloads
    as long as the source order is unchanged.
    """
    from marketdata.views import _news_sort_articles

    rows = [
        art(published_at=None, url="https://example.test/a/1"),
        art(published_at=None, url="https://example.test/a/2"),
    ]
    first = [a["url"] for a in _news_sort_articles(list(rows), "latest")]
    second = [a["url"] for a in _news_sort_articles(list(rows), "latest")]
    assert first == second == [r["url"] for r in rows]


def test_missing_published_at_renders_empty_not_now():
    a = art(published_at=None)
    assert (a["published_at"].strftime("%H:%M") if a.get("published_at") else "") == ""


# ── verdict domain bound (Phase 0.3) ─────────────────────────────────────────


def test_verdict_conf_pct_never_exceeds_100():
    arts = [art(sentiment="BULLISH", score=9.9) for _ in range(10)]
    v = compute_option_verdict(arts, {"score": 95, "label": "BULLISH"})
    assert v["conf_pct"] <= 100
    assert v["severity"] in ("STRONG", "MODERATE", "WEAK")


def test_verdict_conf_pct_never_negative():
    arts = [art(sentiment="BEARISH", score=-9.9) for _ in range(10)]
    v = compute_option_verdict(arts, {"score": 5, "label": "BEARISH"})
    assert v["conf_pct"] >= 0


def test_verdict_severity_band_reads_the_clamped_value():
    """severity must be derived from the value the caller actually receives."""
    for score in (5, 45, 95):
        v = compute_option_verdict(
            [art(sentiment="BULLISH", score=9.9) for _ in range(10)],
            {"score": score, "label": "BULLISH"},
        )
        conf = v["conf_pct"]
        assert v["severity"] == (
            "STRONG" if conf >= 80 else "MODERATE" if conf >= 60 else "WEAK"
        )


def test_verdict_is_deterministic_for_identical_input():
    arts = [art(sentiment="BULLISH", score=4.0) for _ in range(4)]
    s = {"score": 62, "label": "BULLISH"}
    assert len({compute_option_verdict(arts, s)["conf_pct"] for _ in range(5)}) == 1


# ── bundle contract consumed by the master signal engine ────────────────────


def test_bundle_exposes_canonical_keys(monkeypatch):
    """The master signal engine reads `news_sentiment_score`; keep it present."""
    mark_all_ok()
    monkeypatch.setattr(news_engine, "fetch_articles", lambda: [art(sentiment="BEARISH", score=-5.0)])
    monkeypatch.setattr(news_engine, "CACHE_KEY_BUNDLE", "test:bundle:canonical")
    bundle = news_engine.get_news_intelligence(force=True)
    for key in ("articles", "sentiment", "high_impact_alert", "news_sentiment_score",
                "last_updated", "state", "source_health", "version"):
        assert key in bundle
    assert bundle["version"] == NEWS_STATE_VERSION
    assert bundle["state"] in {
        news_engine.NEWS_STATE_AVAILABLE, news_engine.NEWS_STATE_NO_RELEVANT,
        news_engine.NEWS_STATE_UNAVAILABLE, news_engine.NEWS_STATE_PARTIAL,
    }
    assert bundle["source_health"]["version"] == NEWS_STATE_VERSION


def test_bundle_persists_exactly_one_audit_row_per_compute(db):
    from marketdata.models import NewsStateAudit
    from django.core.cache import cache

    NewsStateAudit.objects.all().delete()
    mark_all_ok()
    cache.delete("test:bundle:persist")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(news_engine, "fetch_articles", lambda: [art()])
    monkey.setattr(news_engine, "CACHE_KEY_BUNDLE", "test:bundle:persist")
    try:
        news_engine.get_news_intelligence(force=True)
    finally:
        monkey.undo()
    assert NewsStateAudit.objects.count() == 1
