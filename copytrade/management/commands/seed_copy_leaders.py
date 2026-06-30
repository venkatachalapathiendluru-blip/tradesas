"""Seed verified trader profiles for copy trading leaderboard."""
from django.core.management.base import BaseCommand
from django.contrib.auth.models import User


LEADERS = [
    {"username": "arjun_trader",   "display": "Arjun K.",    "win_rate": 68.5, "avg_return": 12.3, "drawdown": 8.2,  "sharpe": 2.1, "trades": 142, "followers": 84},
    {"username": "priya_nifty",    "display": "Priya S.",    "win_rate": 62.0, "avg_return": 8.7,  "drawdown": 11.5, "sharpe": 1.7, "trades": 201, "followers": 61},
    {"username": "vikram_algo",    "display": "Vikram R.",   "win_rate": 71.2, "avg_return": 15.1, "drawdown": 14.3, "sharpe": 2.4, "trades": 98,  "followers": 112},
    {"username": "meera_options",  "display": "Meera P.",    "win_rate": 58.9, "avg_return": 6.2,  "drawdown": 9.8,  "sharpe": 1.4, "trades": 267, "followers": 38},
    {"username": "rajan_f&o",      "display": "Rajan M.",    "win_rate": 64.4, "avg_return": 10.8, "drawdown": 12.1, "sharpe": 1.9, "trades": 183, "followers": 95},
    {"username": "deepika_quant",  "display": "Deepika V.",  "win_rate": 74.0, "avg_return": 18.5, "drawdown": 16.9, "sharpe": 2.8, "trades": 67,  "followers": 203},
]


class Command(BaseCommand):
    help = "Seed verified copy trading leader profiles"

    def handle(self, *args, **kwargs):
        from copytrade.models import TraderProfile

        created = 0
        for data in LEADERS:
            user, user_created = User.objects.get_or_create(
                username=data["username"],
                defaults={"first_name": data["display"].split()[0], "email": f"{data['username']}@tradeassist.in"}
            )
            if user_created:
                user.set_unusable_password()
                user.save()

            profile, p_created = TraderProfile.objects.get_or_create(
                user=user,
                defaults={
                    "display_name": data["display"],
                    "is_public": True,
                    "is_verified": True,
                    "total_trades": data["trades"],
                    "win_rate": data["win_rate"],
                    "avg_return_pct": data["avg_return"],
                    "max_drawdown_pct": data["drawdown"],
                    "sharpe_ratio": data["sharpe"],
                    "follower_count": data["followers"],
                }
            )
            if not p_created:
                profile.win_rate = data["win_rate"]
                profile.avg_return_pct = data["avg_return"]
                profile.max_drawdown_pct = data["drawdown"]
                profile.sharpe_ratio = data["sharpe"]
                profile.follower_count = data["followers"]
                profile.is_verified = True
                profile.save()
            created += 1
            self.stdout.write(f"  {'Created' if p_created else 'Updated'}: {data['display']} ({data['win_rate']}% WR)")

        self.stdout.write(self.style.SUCCESS(f"Seeded {created} copy trading leader profiles."))
