"""Display-only "news against this call" caution (2026-10-11)."""
from marketdata.news_engine import news_against_call


def _a(title, sent, score, impact=50, rel=True):
    return {"title": title, "url": f"http://x/{title}", "source": "T", "sentiment": sent,
            "score": score, "impact": impact, "is_market_relevant": rel}


WAR = [_a("Tanker exploded in Hormuz", "BEARISH", -2.5, 51),
       _a("US diesel up 70% amid Iran war", "BEARISH", -3.0, 60)]


def test_strong_bearish_news_cautions_a_ce_call():
    c = news_against_call("CE", WAR)
    assert c["count"] == 2 and c["items"][0]["title"] == "US diesel up 70% amid Iran war"
    assert "2 strong bearish headlines against this CE" in c["text"]


def test_same_news_does_not_caution_a_pe_call():
    assert news_against_call("PE", WAR) is None


def test_weak_irrelevant_or_outweighed_news_is_ignored():
    assert news_against_call("CE", [_a("Fed preview", "BEARISH", -2.0)]) is None          # below 2.5
    assert news_against_call("CE", [_a("Noise", "BEARISH", -4.0, rel=False)]) is None    # not market news
    balanced = WAR + [_a("Nifty hits record", "BULLISH", 3.0), _a("FII buying", "BULLISH", 2.5)]
    assert news_against_call("CE", balanced) is None


def test_no_side_or_cold_cache_is_silent():
    assert news_against_call("", WAR) is None and news_against_call("WAIT", WAR) is None
    assert news_against_call("CE", []) is None
