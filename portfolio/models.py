from django.db import models
from django.contrib.auth.models import User


class Portfolio(models.Model):
    """Aggregated P&L view across all strategies for a user."""

    user = models.OneToOneField(
        User, on_delete=models.CASCADE, related_name="portfolio"
    )
    initial_capital = models.DecimalField(
        max_digits=12, decimal_places=2, default=100000
    )
    current_value = models.DecimalField(max_digits=12, decimal_places=2, default=100000)
    peak_capital = models.DecimalField(max_digits=12, decimal_places=2, default=100000)
    total_pnl = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    daily_pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    weekly_pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    monthly_pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    max_drawdown = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    sharpe_ratio = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    calmar_ratio = models.DecimalField(max_digits=6, decimal_places=3, default=0)
    win_rate = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    total_trades = models.IntegerField(default=0)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"{self.user.username} Portfolio (₹{self.current_value:,.0f})"

    @property
    def total_pnl_pct(self):
        if float(self.initial_capital) == 0:
            return 0
        return round(float(self.total_pnl) / float(self.initial_capital) * 100, 2)

    @property
    def drawdown_pct(self):
        if float(self.peak_capital) == 0:
            return 0
        return round(
            (float(self.peak_capital) - float(self.current_value))
            / float(self.peak_capital)
            * 100,
            2,
        )


class DailyPnL(models.Model):
    """Daily P&L snapshot — used for equity curve chart."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="daily_pnl")
    date = models.DateField()
    pnl = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    trades = models.IntegerField(default=0)
    win_trades = models.IntegerField(default=0)
    cumulative = models.DecimalField(max_digits=12, decimal_places=2, default=0)

    class Meta:
        unique_together = ["user", "date"]
        ordering = ["date"]

    def __str__(self):
        return f"{self.user.username} {self.date} ₹{self.pnl}"
