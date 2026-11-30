"""Headline labels from the 2026-09-30 manual audit (trader review)."""

import pytest

from marketdata.news_engine import _score


@pytest.mark.parametrize(
    "title,summary,expected",
    [
        # "fuelling/fueling" is figurative — not a fuel-price spike
        ("Upper circuit bonanza! STL Networks, Sterlite Tech rally 5% - What's fuelling surge",
         # small-cap pair, no index scope (2026-10-16 index-scope rule)
         "STL Networks and Sterlite Technologies shares rose nearly 5%", "NEUTRAL"),
        ("Sun TV Share Price On A September Sprint: Up Over 30% In A Month, What's Fueling The Rally?",
         "", "NEUTRAL"),
        # real fuel-price spikes stay bearish
        ("Diesel prices surge to record high", "", "BEARISH"),
        # common move verbs
        # A single small-cap's move carries no index direction (index-scope
        # rule, 2026-10-16 audit vs Claude reads) — the move verb still scores,
        # but the label stays NEUTRAL.
        ("STL Networks shares jump 5% after emerging as L1 bidder for RailTel contract", "", "NEUTRAL"),
        ("Molbio Diagnostics Stock Soars 9% As It Becomes Jefferies Top Med Tech Pick", "", "NEUTRAL"),
        ("Stock Market Today Live: Sensex Jumps 250 Points, Nifty Pares Early Losses", "", "BULLISH"),
        ("TCS, Wipro, other IT stocks rebound up to 6%, snapping 8-day losing streak", "", "BULLISH"),
        # index positioning language
        ("Nifty shorts hit a six-month high in worst September F&O series in 25 years",
         "FII index shorts rose as foreign investors sharply increased bearish bets", "BEARISH"),
        # move verbs about non-Indian-equity subjects do not count
        ("Gold jumps Rs 1,600 on safe-haven demand", "", "NEUTRAL"),
        # "Why …" explainers are retrospective, not a fresh signal
        ("Why uniQure shares are sinking after AMT-130 update", "Shares plunged 40%", "NEUTRAL"),
    ],
)
def test_audit_labels(title, summary, expected):
    assert _score(title, summary)[0] == expected


@pytest.mark.parametrize(
    "title,summary",
    [
        ("India vs West Indies 2nd ODI: Live Streaming, Telecast, Probable XI, Venue, Head-To-Head", ""),
        ("Zimbabwe Women vs West Indies Women Live Streaming: When And Where To Watch", "Highlights shared widely"),
    ],
)
def test_cricket_coverage_is_not_market_relevant(title, summary):
    from marketdata.news_engine import _relevance

    assert _relevance(title, summary)[0] is False


def test_market_guard_needs_whole_words():
    import re

    from marketdata.news_engine import _NOISE_MARKET_GUARD

    assert not re.search(_NOISE_MARKET_GUARD, "clips shared during the marketing launch")
    assert re.search(_NOISE_MARKET_GUARD, "sensex and bank shares slip after cricket loss")
