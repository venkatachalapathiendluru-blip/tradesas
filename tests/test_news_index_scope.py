"""Index-scope rule (news_engine._index_scope) — real headlines from the
2026-10-16 audit of the code score against 5,147 Claude reads.

A story has to be ABOUT the index to carry a BULLISH/BEARISH label: single-stock
moves, commentary and foreign-only stories are capped below the label threshold;
falling crude / a firmer rupee in the lead of the headline is bullish.
"""
import pytest

from marketdata.news_engine import _score


@pytest.mark.parametrize("title,summary", [
    # single stock / small basket
    ("Bandhan Bank shares jump 7% as Abu Dhabi’s IHC explores stake in promoter Bandhan Financial Services", ""),
    ("IDBI Bank shares fall 7% as investors book profit after Fairfax deal gets cabinet nod", ""),
    ("Paytm, Pine Labs, Mobikwik shares crash up to 7% as UPI MPR fee rollout delayed beyond Diwali", ""),
    ("8 midcap stocks rally up to 135% in a year; 2 turn multibaggers", ""),
    ("Canara Bank’s Q2 net profit rises to ₹5,175 crore; global business crosses ₹30.72 lakh crore",
     "Gross non-performing asset ratio improved; NPA lower"),
    # commentary / previews
    ("Ahead of Market: 10 things that will decide stock market action on Thursday",
     "FII selling continued as the Nifty plunged and banks fell."),
    ("The Friday test: Will Nifty extend its historic losing streak to nine weeks?", ""),
    ("Indian markets may rebound in case of this 'turning point', says research arm of fund", ""),
    ("Stock market outlook today, 12 Oct: Sensex, Nifty prediction - DJIA, S&P, NASDAQ, GIFT Nifty",
     "GIFT Nifty points to a positive start for the Indian market."),
    # foreign only
    ("TSX posts biggest gain in five weeks as rate hike bets recede", ""),
    ("Global Market: BoE's Megan Greene says UK interest rates may not be restrictive enough", ""),
    ("US Telecom Stocks Sink: Verizon, AT&T, T-Mobile Fall Up To 9% After SpaceX Deal", ""),
])
def test_no_index_direction(title, summary):
    assert _score(title, summary)[0] == "NEUTRAL"


@pytest.mark.parametrize("title,summary,label", [
    # crude falling / rupee firming lead the headline → bullish for India
    ("Oil Price Today (October 9): Crude oil dips 1% to $103 as Trump rules out Iran attack before midterm elections",
     "", "BULLISH"),
    ("Oil ticks lower as Russia diesel supply prospects counter Gulf supply risks", "", "BULLISH"),
    ("Rupee jumps 177 paise in 2 days against dollar after RBI's strong defence", "FII outflow eased", "BULLISH"),
    ("Rupee weakens to record low against the dollar", "", "BEARISH"),
    # still index evidence: index moves, global cues, heavy sectors, flows
    ("Rs 26,340 crore added in minutes! Why HCL Tech, TCS and other IT stocks rallied up to 7%", "", "BULLISH"),
    ("US yield above 5% triggers ₹75,000 crore FPI outflow, says DSP Finance's Jayesh Mehta", "", "BEARISH"),
    ("Stock Market Today, GIFT Nifty Live: Sensex, Nifty 50 Set To Open Lower; Asia Mixed", "", "BEARISH"),
])
def test_index_direction_kept(title, summary, label):
    assert _score(title, summary)[0] == label


@pytest.mark.parametrize("title", [
    # global cues are index evidence — the scope rule must not cap them
    "US stocks: Nasdaq ends sharply lower as hot inflation data stirs rate-hike worries",
    "Asian Stock Markets Today: Kospi Crashes 6%, Nikkei Sinks 3% As SK Hynix Leads Tech Rout",
    "Global chip-stock rout deepens as rate fears collide with AI funding woes",
])
def test_global_cues_not_capped(title):
    assert not _score(title, "Stocks fell sharply; the selloff deepened.")[2].startswith("=")


@pytest.mark.parametrize("title", [
    # a side note, a reversal, or a negated move is not the story
    "Global Market Today: Asian stocks drop on tech jitters, oil edges lower",
    "Rupee rises to intra-day high, then slips on dollar demand",
    "Trump's shadow fleet loophole: Easing US sanctions on oil tankers may not lower fuel costs",
])
def test_crude_rupee_override_needs_lead_subject(title):
    assert "+crude falls" not in _score(title)[2] and "+rupee firms" not in _score(title)[2]


def test_scope_reason_is_shown():
    sentiment, score, reason = _score("Bandhan Bank Shares Jump 8% On Report Of Abu Dhabi Investors' Stake Talks")
    assert sentiment == "NEUTRAL" and abs(score) <= 1.5 and reason.startswith("=stock-specific")


@pytest.mark.django_db
def test_code_agreement_counts_false_bearish_against_claude_reads():
    from django.utils import timezone

    from marketdata import news_verdict as nv
    from marketdata.models import NewsFlowItem, NewsVerdict
    from marketdata.news_flow import article_key

    def read(title, url, status, sentiment="", score=None):
        it = NewsFlowItem.objects.create(key=article_key({"title": title, "url": url}), title=title, source="Test",
                                         url=url, published_at=timezone.now(), sentiment="NEUTRAL", score=0.0,
                                         impact=20, is_market_relevant=True, excerpt="")
        NewsVerdict.objects.create(item=it, status=status, sentiment=sentiment, score=score)

    read("Sensex, Nifty crash 2% as FII selling intensifies", "https://x.test/1", NewsVerdict.STATUS_DONE,
         "BEARISH", -3.0)
    read("Nifty falls 1% as crude oil prices surge to record high", "https://x.test/2", NewsVerdict.STATUS_DONE,
         "NEUTRAL", 0.0)
    read("Cricket: India win the toss", "https://x.test/3", NewsVerdict.STATUS_SKIPPED)

    r = nv.code_agreement()
    assert r["stories"] == 3 and r["right"] == 1
    assert r["false_bearish"] == 1 and r["no_effect_called"] == 1
    assert r["mismatches"][0]["claude"] == "NEUTRAL"


@pytest.mark.parametrize("title,label", [
    # live misreads on the night of 15→16 Oct 2026
    ("AI stock selloff eases as investors buy on dips amid falling bond yields", "BULLISH"),
    ("Nifty bucks global AI selloff as heavyweights flex muscle", "BULLISH"),
    ("USD rate: Why is US Dollar down from 18-month peak?", "NEUTRAL"),
    ("Market selloff deepens as Nifty falls 2%", "BEARISH"),
])
def test_eased_or_defied_selloff_is_not_bearish(title, label):
    assert _score(title)[0] == label


@pytest.mark.parametrize("title", [
    "Indian shares set to open higher as oil eases, RBI moves to support rupee",
    "Stock markets open higher amid easing oil prices",
])
def test_ease_after_another_clause_does_not_flip(title):
    assert _score(title)[0] == "BULLISH"


@pytest.mark.parametrize("title,label", [
    # CE side — 2026-10-16 audit: false bullish calls
    ("US bull market nears fourth anniversary, but narrow rally raises risks", "NEUTRAL"),
    ("Bandhan Bank share price jumps 8% today after 4% fall in a month | What's fuelling surge in banking stock",
     "NEUTRAL"),
    ("These three capital goods stocks surged up to 7% after upgrades from Kotak Institutional Equities", "NEUTRAL"),
    ("R Systems International skyrockets 15% today after it was down 34% in a year — Book profit or buy more?",
     "NEUTRAL"),
    ("Sensex, Nifty muted a day after sharp rally, IT stocks extend gains. What lies ahead for Dalal Street?",
     "NEUTRAL"),
    ("SBI economists call for scrapping LTCG tax on equities", "NEUTRAL"),
    ("FIIs sell ₹1,305 crore of Indian shares as domestic investors buy ₹2,439 crore", "BEARISH"),
    ("Zelenskyy urges U.S. to ensure Russia respects energy ceasefire", "NEUTRAL"),
    # CE side — bullish stories the rules missed
    ("Russia, Ukraine Agree To 'Energy Ceasefire', Says Donald Trump", "BULLISH"),
    ("Trump says U.S. will not resume military strikes on Iran before Nov. 3 midterm elections", "BULLISH"),
    ("India’s exports jump 23% in September; trade deficit narrows to $30.21 billion", "BULLISH"),
    ("IMF raises India’s FY27 growth forecast to 7%, warns of global slowdown amid West Asia conflict", "BULLISH"),
    ("RBI to meet daily dollar needs of 3 state-run oil firms to ease rupee pressure", "BULLISH"),
    ("Rupee rebounds nearly 1% after RBI moves to curb speculative trades", "BULLISH"),
    ("Indian Rupee Strengthens In Offshore Market After RBI Measures", "BULLISH"),
    ("Oil Prices Today: Brent Crude Near $104 As Russia-Ukraine Energy Ceasefire Eases Supply Concerns", "BULLISH"),
])
def test_ce_side_audit(title, label):
    assert _score(title)[0] == label


def test_truce_in_trouble_is_not_bullish():
    t = "$4 Spike From Day's Lows: Brent Tops $106/Barrel As Russia-Ukraine 'Energy Truce' Comes Under Cloud"
    assert _score(t)[0] != "BULLISH"


def test_india_growth_cut_is_bearish():
    assert _score("Moody's cuts India's FY27 growth forecast to 6% on oil shock")[0] == "BEARISH"


# ── 2026-10-18 page audit: weekend bank results and war-word false positives ──

@pytest.mark.parametrize("title,summary", [
    ("Axis Bank Q2 Results: Net profit jumps 38% YoY- Check asset quality, stock trend, and other key highlights",
     "Gross and net NPA ratios fell to 1.16% and 0.35%, respectively."),
    ("Axis Bank Q2 Results: Core Income beats; Asset Quality, slippages better sequentially",
     "gross NPA in absolute terms at ₹16,778 crore from ₹17,124.3 crore in June, while Net NPAs stood at ₹5,054 crore"),
    ("Central Bank of India Q2 profit rises 21% as loans grow 30%",
     "Asset quality improved, with net NPA declining to 0.31%."),
])
def test_routine_npa_figures_in_results_are_not_bearish(title, summary):
    assert _score(title, summary)[0] != "BEARISH"


def test_npa_rise_is_still_bearish():
    assert _score("Bank NPAs rise sharply as defaults jump")[0] == "BEARISH"


def test_fpi_pull_out_is_bearish():
    assert _score("FPIs pull out Rs 52,100 cr from equities in Oct so far amid global headwinds")[0] == "BEARISH"


@pytest.mark.parametrize("title", [
    "US military says Hormuz remains open, 97% of ships cross safely despite Iran attacks",
    "‘You can’t die like this’: Indian pilot Machchhar recounts cockpit attack, fight to survive in flydubai flight",
])
def test_reassurance_and_retrospective_are_not_war_escalation(title):
    assert "-war escalation" not in _score(title)[2]
