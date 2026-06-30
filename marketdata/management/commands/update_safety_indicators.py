# marketdata/management/commands/update_safety_indicators.py
"""
Django Management Command to Update Safety Indicators
Usage: python manage.py update_safety_indicators --index=NIFTY
"""

from django.core.management.base import BaseCommand, CommandError
from marketdata.data_fetcher import IndicatorUpdater
from datetime import datetime


class Command(BaseCommand):
    help = "Update safety indicators for option buyer safety system"

    def add_arguments(self, parser):
        parser.add_argument(
            "--index", type=str, default="NIFTY", help="Index to update (NIFTY/SENSEX)"
        )
        parser.add_argument(
            "--all", action="store_true", help="Update all indices (NIFTY, SENSEX)"
        )
        parser.add_argument("--verbose", action="store_true", help="Verbose output")

    def handle(self, *args, **options):
        indices = []

        if options["all"]:
            indices = ["NIFTY", "SENSEX"]
            self.stdout.write(self.style.WARNING("📊 Updating all indices..."))
        else:
            index = options["index"].upper()
            if index not in ["NIFTY", "SENSEX"]:
                raise CommandError(f"Invalid index: {index}. Use NIFTY or SENSEX")
            indices = [index]

        verbose = options["verbose"]

        # Update each index
        for index in indices:
            self.stdout.write(self.style.HTTP_INFO(f"\n📈 Updating {index}..."))
            self.stdout.write(
                f'Timestamp: {datetime.now().strftime("%Y-%m-%d %H:%M:%S")}'
            )

            try:
                updater = IndicatorUpdater(index=index)
                results = updater.update_all_indicators()

                # Display results
                self.stdout.write("\n" + "=" * 60)
                self.stdout.write(self.style.SUCCESS(f"✅ {index} Update Complete"))
                self.stdout.write("=" * 60)

                # ATR
                if results["atr"]:
                    self.stdout.write(self.style.SUCCESS("  ✓ ATR Updated"))
                    if verbose:
                        atr = results["atr"]
                        self.stdout.write(f"    - ATR: {atr.atr_14}")
                        self.stdout.write(f"    - State: {atr.volatility_state}")
                        self.stdout.write(f"    - Safe: {atr.safe_for_buying}")
                else:
                    self.stdout.write(self.style.ERROR("  ✗ ATR Failed"))

                # VIX
                if results["vix"]:
                    self.stdout.write(self.style.SUCCESS("  ✓ VIX Updated"))
                    if verbose:
                        vix = results["vix"]
                        self.stdout.write(f"    - VIX: {vix.vix_value}")
                        self.stdout.write(f"    - Trend: {vix.trend}")
                        self.stdout.write(f"    - State: {vix.vix_state}")
                else:
                    self.stdout.write(self.style.ERROR("  ✗ VIX Failed"))

                # OI
                if results["oi"]:
                    self.stdout.write(self.style.SUCCESS("  ✓ Open Interest Updated"))
                    if verbose:
                        oi = results["oi"]
                        self.stdout.write(f"    - PCR: {oi.pcr_oi}")
                        self.stdout.write(f"    - Sentiment: {oi.sentiment}")
                        self.stdout.write(
                            f"    - Interpretation: {oi.oi_interpretation}"
                        )
                else:
                    self.stdout.write(self.style.ERROR("  ✗ Open Interest Failed"))

                # IV
                if results["iv"]:
                    self.stdout.write(
                        self.style.SUCCESS("  ✓ Implied Volatility Updated")
                    )
                    if verbose:
                        iv = results["iv"]
                        self.stdout.write(f"    - ATM IV: {iv.avg_atm_iv}%")
                        self.stdout.write(f"    - Trend: {iv.iv_trend}")
                        self.stdout.write(f"    - Crush: {iv.iv_crush_detected}")
                else:
                    self.stdout.write(self.style.ERROR("  ✗ Implied Volatility Failed"))

                # Structure
                if results["structure"]:
                    self.stdout.write(
                        self.style.SUCCESS("  ✓ Market Structure Updated")
                    )
                    if verbose:
                        structure = results["structure"]
                        self.stdout.write(f"    - Type: {structure.structure_type}")
                        self.stdout.write(
                            f"    - Strength: {structure.trend_strength}/100"
                        )
                else:
                    self.stdout.write(self.style.ERROR("  ✗ Market Structure Failed"))

                # Safety Score
                if results["safety_score"]:
                    self.stdout.write(self.style.SUCCESS("  ✓ Safety Score Calculated"))
                    safety = results["safety_score"]

                    # Display safety score with color
                    score = safety.overall_score
                    if score >= 70:
                        score_style = self.style.SUCCESS
                    elif score >= 50:
                        score_style = self.style.WARNING
                    else:
                        score_style = self.style.ERROR

                    self.stdout.write("\n" + "-" * 60)
                    self.stdout.write(score_style(f"  📊 SAFETY SCORE: {score}/100"))
                    self.stdout.write(f"  Verdict: {safety.verdict}")
                    self.stdout.write(f"  Risk Level: {safety.risk_level}")
                    self.stdout.write(f"  Suggested Side: {safety.suggested_side}")
                    self.stdout.write(f"  Confidence: {safety.confidence_level}%")
                    self.stdout.write("-" * 60)

                    if verbose:
                        self.stdout.write("\n  Individual Scores:")
                        self.stdout.write(f"    - ATR Score: {safety.atr_score}/100")
                        self.stdout.write(f"    - VIX Score: {safety.vix_score}/100")
                        self.stdout.write(f"    - OI Score: {safety.oi_score}/100")
                        self.stdout.write(f"    - IV Score: {safety.iv_score}/100")
                        self.stdout.write(
                            f"    - Structure Score: {safety.structure_score}/100"
                        )

                        self.stdout.write("\n  ✅ Positive Factors:")
                        for factor in safety.positive_factors[:3]:
                            self.stdout.write(f"    • {factor}")

                        self.stdout.write("\n  ❌ Risk Factors:")
                        for factor in safety.negative_factors[:3]:
                            self.stdout.write(f"    • {factor}")
                else:
                    self.stdout.write(self.style.ERROR("  ✗ Safety Score Failed"))

                # Errors
                if results.get("errors"):
                    self.stdout.write("\n  ⚠️  Errors:")
                    for error in results["errors"]:
                        self.stdout.write(self.style.ERROR(f"    - {error}"))

            except Exception as e:
                self.stdout.write(
                    self.style.ERROR(f"\n❌ Error updating {index}: {str(e)}")
                )
                if verbose:
                    import traceback

                    self.stdout.write(traceback.format_exc())

        self.stdout.write("\n" + "=" * 60)
        self.stdout.write(self.style.SUCCESS("🎉 All updates complete!"))
        self.stdout.write("=" * 60 + "\n")
