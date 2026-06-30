"""Seed EventCalendar with 2026 Indian market key dates."""
from django.core.management.base import BaseCommand
from accounts.models import EventCalendar


EVENTS_2026 = [
    # ── RBI MPC ────────────────────────────────────────────────────────────
    {"date": "2026-02-07", "title": "RBI MPC Rate Decision (Feb)", "event_type": "rbi", "impact": "high",
     "strategy_note": "Avoid naked CE/PE buy 2 days before. Consider short straddle 3 days prior."},
    {"date": "2026-04-09", "title": "RBI MPC Rate Decision (Apr)", "event_type": "rbi", "impact": "high",
     "strategy_note": "Expect VIX spike 1-2 days before. Exit open positions before 10 AM."},
    {"date": "2026-06-06", "title": "RBI MPC Rate Decision (Jun)", "event_type": "rbi", "impact": "high",
     "strategy_note": "Market moves 1-1.5% on RBI day. Keep stops tight; no overnight holds."},
    {"date": "2026-08-08", "title": "RBI MPC Rate Decision (Aug)", "event_type": "rbi", "impact": "high",
     "strategy_note": "Theta crush on expiry week if MPC coincides. Avoid straddle buying."},
    {"date": "2026-10-07", "title": "RBI MPC Rate Decision (Oct)", "event_type": "rbi", "impact": "high",
     "strategy_note": "October volatility often elevated. PCR compression before MPC is common."},
    {"date": "2026-12-05", "title": "RBI MPC Rate Decision (Dec)", "event_type": "rbi", "impact": "high",
     "strategy_note": "Year-end positioning + RBI = double volatility. Reduce position sizes."},

    # ── FOMC ───────────────────────────────────────────────────────────────
    {"date": "2026-01-29", "title": "US FOMC Rate Decision (Jan)", "event_type": "fomc", "impact": "high",
     "strategy_note": "FOMC affects GIFT Nifty overnight. Watch 8:45 AM IST futures reaction."},
    {"date": "2026-03-19", "title": "US FOMC Rate Decision (Mar)", "event_type": "fomc", "impact": "high",
     "strategy_note": "March FOMC often high-impact. FII flow shift expected on announcement."},
    {"date": "2026-05-07", "title": "US FOMC Rate Decision (May)", "event_type": "fomc", "impact": "high",
     "strategy_note": "DXY reaction cascades into NIFTY within 2 sessions. Track USD/INR."},
    {"date": "2026-06-18", "title": "US FOMC Rate Decision (Jun)", "event_type": "fomc", "impact": "high",
     "strategy_note": "Mid-year FOMC + budget season. Watch for gap-up/gap-down at open."},
    {"date": "2026-07-30", "title": "US FOMC Rate Decision (Jul)", "event_type": "fomc", "impact": "medium",
     "strategy_note": "Summer FOMC usually lower impact unless surprise cut/hike."},
    {"date": "2026-09-17", "title": "US FOMC Rate Decision (Sep)", "event_type": "fomc", "impact": "high",
     "strategy_note": "September historically volatile month. FOMC + FII rebalancing."},
    {"date": "2026-11-05", "title": "US FOMC Rate Decision (Nov)", "event_type": "fomc", "impact": "high",
     "strategy_note": "Post-election FOMC. Policy path clarity drives risk-on/risk-off."},
    {"date": "2026-12-17", "title": "US FOMC Rate Decision (Dec)", "event_type": "fomc", "impact": "high",
     "strategy_note": "Year-end FOMC. Low liquidity + high stakes = exaggerated moves."},

    # ── Budget ─────────────────────────────────────────────────────────────
    {"date": "2026-02-01", "title": "Union Budget 2026-27", "event_type": "budget", "impact": "high",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY",
     "strategy_note": "Budget day: highest VIX of the year. Short straddle/strangle 5 days prior is historical edge. Exit before 11 AM."},

    # ── Key Economic Data ──────────────────────────────────────────────────
    {"date": "2026-01-31", "title": "India Q3 GDP (Advance Estimate)", "event_type": "data", "impact": "medium",
     "strategy_note": "GDP beat/miss moves Nifty 0.3-0.8%. Usually range-bound day for options."},
    {"date": "2026-03-31", "title": "FY2026 Closing Day", "event_type": "data", "impact": "medium",
     "strategy_note": "F&O expiry positioning + year-end rebalancing. High volume, volatile last hour."},
    {"date": "2026-05-29", "title": "India Q4 GDP + CPI Data", "event_type": "data", "impact": "medium",
     "strategy_note": "Combined data dump. Avoid morning CE/PE buys until 10:30 AM dust settles."},

    # ── Market Holidays 2026 (NSE) ────────────────────────────────────────
    {"date": "2026-01-26", "title": "Republic Day", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-03-18", "title": "Holi", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-04-03", "title": "Good Friday", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-04-14", "title": "Dr Ambedkar Jayanti", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-05-01", "title": "Maharashtra Day", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-08-15", "title": "Independence Day", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-10-02", "title": "Gandhi Jayanti", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-10-22", "title": "Diwali Muhurat Trading", "event_type": "holiday", "impact": "medium",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY",
     "strategy_note": "Special 1-hour Muhurat session. Usually bullish sentiment + low volume."},
    {"date": "2026-11-27", "title": "Guru Nanak Jayanti", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},
    {"date": "2026-12-25", "title": "Christmas", "event_type": "holiday", "impact": "low",
     "index_affected": "NIFTY,SENSEX,BANKNIFTY", "strategy_note": "Markets closed."},

    # ── Major Q-Results ───────────────────────────────────────────────────
    {"date": "2026-01-15", "title": "Q3FY26 Earnings Season Begins (Infosys, TCS)", "event_type": "earnings",
     "impact": "high", "index_affected": "NIFTY,SENSEX",
     "strategy_note": "IT earnings move NIFTY IT index 3-5%. Watch IV expansion pre-results."},
    {"date": "2026-04-15", "title": "Q4FY26 Earnings Season Begins", "event_type": "earnings",
     "impact": "high", "index_affected": "NIFTY,SENSEX",
     "strategy_note": "Full-year results season. Expect sector rotation and index chop."},
    {"date": "2026-07-10", "title": "Q1FY27 Earnings Season Begins", "event_type": "earnings",
     "impact": "medium", "index_affected": "NIFTY,SENSEX",
     "strategy_note": "First quarter post-budget. Revenue commentary key for market direction."},
    {"date": "2026-10-10", "title": "Q2FY27 Earnings Season Begins", "event_type": "earnings",
     "impact": "medium", "index_affected": "NIFTY,SENSEX",
     "strategy_note": "Mid-year check on earnings trajectory. PCR watch for directional bias."},
]


class Command(BaseCommand):
    help = "Seed EventCalendar with 2026 Indian market key dates"

    def add_arguments(self, parser):
        parser.add_argument("--clear", action="store_true", help="Clear all existing events first")

    def handle(self, *args, **options):
        if options["clear"]:
            n = EventCalendar.objects.all().delete()[0]
            self.stdout.write(self.style.WARNING(f"Cleared {n} existing events."))

        created, skipped = 0, 0
        for ev in EVENTS_2026:
            _, was_created = EventCalendar.objects.get_or_create(
                date=ev["date"],
                title=ev["title"],
                defaults={
                    "event_type": ev["event_type"],
                    "impact": ev.get("impact", "medium"),
                    "index_affected": ev.get("index_affected", "NIFTY,SENSEX,BANKNIFTY"),
                    "strategy_note": ev.get("strategy_note", ""),
                },
            )
            if was_created:
                created += 1
            else:
                skipped += 1

        self.stdout.write(self.style.SUCCESS(
            f"EventCalendar seeded: {created} created, {skipped} already existed."
        ))
