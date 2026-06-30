import datetime
from django.core.management.base import BaseCommand
from autotrade.models import AlgoLeaderboardEntry


class Command(BaseCommand):
    help = "Seed demo data for the Algo Leaderboard"

    def handle(self, *args, **kwargs):
        AlgoLeaderboardEntry.objects.all().delete()
        entries = [
            dict(name="NIFTY Bull Pulse", index="NIFTY", strategy_type="Trend Following",
                 period_days=90, total_trades=87, win_rate=61.2, avg_return_pct=18.4,
                 max_drawdown_pct=12.3, sharpe_ratio=1.82, verified=True,
                 live_since=datetime.date(2026, 1, 15),
                 description="Buys CE on strong momentum, exits at 35% profit or 25% SL."),
            dict(name="Expiry Theta Crusher", index="NIFTY", strategy_type="Short Straddle",
                 period_days=90, total_trades=36, win_rate=72.2, avg_return_pct=14.7,
                 max_drawdown_pct=28.5, sharpe_ratio=1.41, verified=True,
                 live_since=datetime.date(2026, 2, 1),
                 description="Sells ATM straddle on expiry Tuesday, exits at 50% profit or EOD."),
            dict(name="SENSEX Reversal Pro", index="SENSEX", strategy_type="Mean Reversion",
                 period_days=60, total_trades=54, win_rate=58.9, avg_return_pct=11.2,
                 max_drawdown_pct=15.7, sharpe_ratio=1.22, verified=True,
                 live_since=datetime.date(2026, 3, 1),
                 description="Fades extremes using PCR + VIX divergence signals."),
            dict(name="BankNifty Scalper", index="BANKNIFTY", strategy_type="Scalping",
                 period_days=30, total_trades=42, win_rate=66.7, avg_return_pct=22.1,
                 max_drawdown_pct=18.9, sharpe_ratio=2.01, verified=False,
                 live_since=datetime.date(2026, 5, 1),
                 description="High-frequency options scalper on BankNifty monthly expiry."),
            dict(name="Iron Condor Master", index="NIFTY", strategy_type="Iron Condor",
                 period_days=90, total_trades=28, win_rate=78.6, avg_return_pct=9.8,
                 max_drawdown_pct=22.0, sharpe_ratio=1.35, verified=True,
                 live_since=datetime.date(2026, 1, 20),
                 description="Sells OTM iron condor on NIFTY, targets 50% credit collection."),
            dict(name="Global Cue Rider", index="ALL", strategy_type="Gap Trading",
                 period_days=60, total_trades=63, win_rate=55.6, avg_return_pct=8.3,
                 max_drawdown_pct=9.8, sharpe_ratio=1.18, verified=False,
                 live_since=datetime.date(2026, 4, 1),
                 description="Trades opening gap based on SGX + Dow futures alignment."),
        ]
        for e in entries:
            AlgoLeaderboardEntry.objects.create(**e)
        self.stdout.write(self.style.SUCCESS(f"Seeded {len(entries)} leaderboard entries"))
