from django.core.management.base import BaseCommand
from autotrade.models import PreBuiltAlgo, AlgoComponent


ALGOS = [
    # ─── INDIVIDUAL ALGOS ───────────────────────────────────────────────────
    dict(
        name="Nifty Options Combo", slug="nifty-options-combo",
        description="A systematic, omni-directional options framework designed to operate across both upward and downward price regimes. The strategy is designed to capture trend-directional behavior and simultaneously adapt across changing market phases through disciplined, rule-based execution.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=150000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=100, profit_factor=2.57, rr_ratio=0.88, max_drawdown=-36.25,
        return_6m=89, return_1y=128, return_2y=188, return_3y=428,
        dm_return=100, deployed_users=3,
        is_featured=True, is_highest_win_rate=True, sort_order=1,
    ),
    dict(
        name="Nifty Bullish Options", slug="nifty-bullish-options",
        description="A directional bullish options strategy designed to capture upward price movements in NIFTY 50 using call options. The strategy identifies high-probability entry points based on trend strength.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=150000, is_bullish=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=42, profit_factor=1.82, rr_ratio=2.1, max_drawdown=-28.5,
        return_6m=45, return_1y=83, return_2y=140, return_3y=290,
        dm_return=83, deployed_users=2, sort_order=2,
    ),
    dict(
        name="Nifty Bearish Options", slug="nifty-bearish-options",
        description="A directional bearish options strategy that profits from NIFTY 50 downside using put options. Designed to capture bearish momentum with disciplined risk management.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="MEDIUM",
        min_investment=150000, is_bearish=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=38, profit_factor=1.65, rr_ratio=2.3, max_drawdown=-22.0,
        return_6m=32, return_1y=68, return_2y=115, return_3y=240,
        dm_return=68, deployed_users=1, sort_order=3,
    ),
    dict(
        name="Bank Nifty Options Combo", slug="banknifty-options-combo",
        description="A multi-directional Bank Nifty options strategy capturing volatility across both bullish and bearish regimes. Uses adaptive entry signals and strict SL management.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=200000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Medium",
        win_rate=45, profit_factor=1.9, rr_ratio=1.8, max_drawdown=-34.0,
        return_6m=58, return_1y=95, return_2y=170, return_3y=340,
        dm_return=95, deployed_users=4, sort_order=4,
    ),
    dict(
        name="Midcap Nifty Options Combo", slug="midcap-nifty-options-combo",
        description="A multi-directional options strategy on NIFTY MIDCAP 50. Captures directional moves in midcap stocks using index options with controlled risk parameters.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=150000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=46, profit_factor=1.78, rr_ratio=1.9, max_drawdown=-29.0,
        return_6m=48, return_1y=88, return_2y=155, return_3y=310,
        dm_return=88, deployed_users=2, sort_order=5,
    ),
    dict(
        name="Bank Nifty Bullish Options", slug="banknifty-bullish-options",
        description="A bullish Bank Nifty call-buying strategy triggered by momentum indicators and OI buildup. Designed for trending bullish phases.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="MEDIUM",
        min_investment=200000, is_bullish=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=40, profit_factor=1.6, rr_ratio=2.2, max_drawdown=-25.0,
        return_6m=38, return_1y=72, return_2y=120, return_3y=260,
        dm_return=72, deployed_users=1, sort_order=6,
    ),
    dict(
        name="Call Credit Spread Bank Nifty", slug="call-credit-spread-banknifty",
        description="A neutral-to-bearish Bank Nifty options selling strategy using call credit spreads. Profits from time decay and sideways movement with capped risk.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_SELL", risk_level="MEDIUM",
        min_investment=150000, is_neutral=True, is_bearish=True,
        market_type="Sideways Market", trade_frequency="Low",
        win_rate=68, profit_factor=1.4, rr_ratio=0.8, max_drawdown=-18.0,
        return_6m=22, return_1y=48, return_2y=88, return_3y=180,
        dm_return=48, deployed_users=2, sort_order=7,
    ),
    dict(
        name="Bank Nifty Short Straddle 2.0", slug="banknifty-short-straddle-2",
        description="A delta-neutral short straddle strategy on Bank Nifty. Collects premium from both CE and PE sides. Requires active monitoring and hedging. High capital efficiency.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_SELL", risk_level="HIGH",
        min_investment=200000, is_neutral=True,
        market_type="Sideways Market", trade_frequency="Medium",
        win_rate=72, profit_factor=1.85, rr_ratio=0.65, max_drawdown=-42.0,
        return_6m=30, return_1y=62, return_2y=110, return_3y=220,
        dm_return=62, deployed_users=3, sort_order=8,
    ),
    dict(
        name="Nifty Short Strangle", slug="nifty-short-strangle",
        description="A premium collection strategy using short strangle on NIFTY 50. Profits from low volatility and sideways market with weekly expiry theta decay.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_SELL", risk_level="HIGH",
        min_investment=350000, is_neutral=True,
        market_type="Sideways Market", trade_frequency="Low",
        win_rate=74, profit_factor=1.95, rr_ratio=0.55, max_drawdown=-38.0,
        return_6m=28, return_1y=55, return_2y=98, return_3y=195,
        dm_return=55, deployed_users=2, sort_order=9,
    ),
    dict(
        name="Bull Block Burst Stock Futures", slug="bull-block-burst-stock-futures",
        description="A high-momentum stock futures strategy targeting institutional accumulation breakouts. Enters on volume-price confirmation of block deal activity across large-cap stocks.",
        algo_type="INDIVIDUAL", category="STOCK_FUTURES", risk_level="HIGH",
        min_investment=500000, is_bullish=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=41, profit_factor=2.11, rr_ratio=3.2, max_drawdown=-35.0,
        return_6m=112, return_1y=248, return_2y=420, return_3y=780,
        dm_return=248, deployed_users=11,
        is_featured=True, is_most_profitable=True, sort_order=10,
    ),
    dict(
        name="Option Sniper", slug="option-sniper",
        description="A high-risk, high-intensity portfolio designed for decisive market phases. It focuses on directional conviction, momentum sensitivity, and timing precision. The framework uses multi-directional options buying to respond aggressively to market movements.",
        algo_type="INDIVIDUAL", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=300000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="High",
        win_rate=44, profit_factor=2.58, rr_ratio=3.5, max_drawdown=-15.0,
        return_6m=281, return_1y=488, return_2y=922, return_3y=460,
        dm_return=644, deployed_users=1, is_recommended=True, sort_order=11,
    ),

    # ─── BUNDLED ALGOS ──────────────────────────────────────────────────────
    dict(
        name="Nifty Options Bundle", slug="nifty-options-bundle",
        description="A systematic, omni-directional options framework designed to operate across both upward and downward price regimes. The strategy adapts across changing market phases through disciplined rule-based execution maintaining clear structure.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=150000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=100, profit_factor=2.57, rr_ratio=2.8, max_drawdown=-36.25,
        return_6m=89, return_1y=338, return_2y=722, return_3y=429,
        dm_return=100, deployed_users=5,
        is_featured=True, is_highest_win_rate=True, is_recommended=True, sort_order=20,
    ),
    dict(
        name="Bank Nifty Short Straddle Bundle", slug="banknifty-short-straddle-bundle",
        description="A multi-expiry short straddle bundle on Bank Nifty combining weekly and monthly theta collection with dynamic hedging.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_SELL", risk_level="HIGH",
        min_investment=300000, is_neutral=True,
        market_type="Sideways Market", trade_frequency="Medium",
        win_rate=70, profit_factor=1.8, rr_ratio=0.7, max_drawdown=-40.0,
        return_6m=25, return_1y=58, return_2y=105, return_3y=200,
        dm_return=58, deployed_users=3, sort_order=21,
    ),
    dict(
        name="Midcap Nifty Options Bundle", slug="midcap-nifty-options-bundle",
        description="A bundled multi-directional options strategy combining midcap bullish, bearish and combo algos for comprehensive market coverage.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=150000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Low",
        win_rate=48, profit_factor=1.9, rr_ratio=2.0, max_drawdown=-30.0,
        return_6m=52, return_1y=95, return_2y=165, return_3y=320,
        dm_return=95, deployed_users=2, sort_order=22,
    ),
    dict(
        name="Bank Nifty Futures Bundle", slug="banknifty-futures-bundle",
        description="A diversified Bank Nifty futures bundle combining long and short futures strategies across different timeframes for consistent returns.",
        algo_type="BUNDLED", category="INDEX_FUTURES", risk_level="HIGH",
        min_investment=500000, is_multi_directional=True,
        market_type="Trending Market", trade_frequency="Medium",
        win_rate=52, profit_factor=2.1, rr_ratio=1.8, max_drawdown=-32.0,
        return_6m=65, return_1y=118, return_2y=210, return_3y=400,
        dm_return=118, deployed_users=10,
        is_featured=True, is_most_deployed=True, is_recommended=True, sort_order=23,
    ),
    dict(
        name="Short Straddle Bundle", slug="short-straddle-bundle",
        description="A comprehensive short straddle bundle across NIFTY and BANKNIFTY combining multiple expiry cycles for maximum premium collection.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_SELL", risk_level="HIGH",
        min_investment=400000, is_neutral=True,
        market_type="Sideways Market", trade_frequency="Medium",
        win_rate=71, profit_factor=1.75, rr_ratio=0.6, max_drawdown=-36.0,
        return_6m=27, return_1y=53, return_2y=95, return_3y=185,
        dm_return=53, deployed_users=4, is_recommended=True, sort_order=24,
    ),
    dict(
        name="Short Strangle Bundle", slug="short-strangle-bundle",
        description="A premium collection bundle using short strangles across multiple indices. Optimized for sideways markets with theta decay as primary profit driver.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_SELL", risk_level="HIGH",
        min_investment=700000, is_neutral=True,
        market_type="Sideways Market", trade_frequency="Low",
        win_rate=73, profit_factor=1.9, rr_ratio=0.5, max_drawdown=-34.0,
        return_6m=24, return_1y=48, return_2y=88, return_3y=170,
        dm_return=48, deployed_users=3, is_recommended=True, sort_order=25,
    ),
    dict(
        name="Bank Nifty Batman", slug="banknifty-batman",
        description="A balanced multi-leg range strategy for decisive market phases during sideways conditions. The strategy is designed to reduce sensitivity to sudden directional exposure.A balanced multi leg range strategy created for steady performance during sideways market conditions.",
        algo_type="BUNDLED", category="INDEX_OPTIONS_BUY", risk_level="MEDIUM",
        min_investment=400000, is_multi_directional=True,
        market_type="Sideways Market", trade_frequency="Low",
        win_rate=49, profit_factor=3.0, rr_ratio=0.84, max_drawdown=-14.54,
        return_6m=66, return_1y=83, return_2y=131, return_3y=283,
        dm_return=83, deployed_users=1, sort_order=26,
    ),

    # ─── ALGOFOLIO ──────────────────────────────────────────────────────────
    dict(
        name="Quant Sphere", slug="quant-sphere",
        description="A quantitative multi-strategy portfolio combining Index Futures, Options buying, and Options selling strategies across multiple indices. Designed for sophisticated investors seeking diversified algorithmic exposure.",
        algo_type="ALGOFOLIO", category="INDEX_OPTIONS_BUY", risk_level="HIGH",
        min_investment=1000000, is_multi_directional=True,
        market_type="Mixed", trade_frequency="Medium",
        win_rate=48, profit_factor=2.88, rr_ratio=2.0, max_drawdown=-10.0,
        return_6m=74, return_1y=147, return_2y=277, return_3y=554,
        dm_return=147, deployed_users=2, is_recommended=True, sort_order=30,
    ),
]

COMPONENTS = {
    "nifty-options-bundle": [
        ("Nifty Bullish Options", "nifty-bullish-options", 50),
        ("Nifty Bearish Options", "nifty-bearish-options", 50),
    ],
    "banknifty-short-straddle-bundle": [
        ("Bank Nifty Short Straddle 2.0", "banknifty-short-straddle-2", 60),
        ("Call Credit Spread Bank Nifty", "call-credit-spread-banknifty", 40),
    ],
    "midcap-nifty-options-bundle": [
        ("Midcap Nifty Options Combo", "midcap-nifty-options-combo", 100),
    ],
    "banknifty-futures-bundle": [
        ("Bank Nifty Options Combo", "banknifty-options-combo", 50),
        ("Bank Nifty Bullish Options", "banknifty-bullish-options", 50),
    ],
    "short-straddle-bundle": [
        ("Bank Nifty Short Straddle 2.0", "banknifty-short-straddle-2", 60),
        ("Nifty Options Combo", "nifty-options-combo", 40),
    ],
    "short-strangle-bundle": [
        ("Nifty Short Strangle", "nifty-short-strangle", 60),
        ("Call Credit Spread Bank Nifty", "call-credit-spread-banknifty", 40),
    ],
    "banknifty-batman": [
        ("Bank Nifty Options Combo", "banknifty-options-combo", 50),
        ("Bank Nifty Short Straddle 2.0", "banknifty-short-straddle-2", 50),
    ],
    "option-sniper": [
        ("Bank Nifty Options Combo", "banknifty-options-combo", 35),
        ("Nifty Options Combo", "nifty-options-combo", 25),
        ("Midcap Nifty Options Combo", "midcap-nifty-options-combo", 40),
    ],
    "quant-sphere": [
        ("Bank Nifty Futures Bundle", "banknifty-futures-bundle", 33),
        ("Midcap Nifty Options Combo", "midcap-nifty-options-combo", 17),
        ("Nifty Options Combo", "nifty-options-combo", 17),
        ("Nifty Options Bundle", "nifty-options-bundle", 17),
        ("Block Burst Options Combo", None, 17),
    ],
}


class Command(BaseCommand):
    help = "Seed PreBuiltAlgo marketplace data"

    def add_arguments(self, parser):
        parser.add_argument('--reset', action='store_true', help='Delete all existing algos first')

    def handle(self, *args, **options):
        if options['reset']:
            AlgoComponent.objects.all().delete()
            PreBuiltAlgo.objects.all().delete()
            self.stdout.write("Cleared existing algos.")

        created = updated = 0
        slug_map = {}

        for d in ALGOS:
            slug = d['slug']
            obj, is_new = PreBuiltAlgo.objects.update_or_create(slug=slug, defaults=d)
            slug_map[slug] = obj
            if is_new:
                created += 1
            else:
                updated += 1

        # Create components for bundled algos
        for parent_slug, comps in COMPONENTS.items():
            parent = slug_map.get(parent_slug)
            if not parent:
                continue
            AlgoComponent.objects.filter(algo=parent).delete()
            for i, (name, sub_slug, weight) in enumerate(comps):
                sub = slug_map.get(sub_slug) if sub_slug else None
                AlgoComponent.objects.create(
                    algo=parent, sub_algo=sub,
                    name=name, weight=weight, sort_order=i,
                )

        self.stdout.write(self.style.SUCCESS(
            f"Done: {created} created, {updated} updated. Components seeded for {len(COMPONENTS)} algos."
        ))
