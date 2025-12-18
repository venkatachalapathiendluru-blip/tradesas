# trade_plans/migrations/0001_initial.py

from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


def get_next_weekly_expiry():
    from datetime import date, timedelta, datetime
    today = date.today()
    days_ahead = (3 - today.weekday()) % 7
    if days_ahead == 0 and datetime.now().hour >= 15:
        days_ahead = 7
    return today + timedelta(days=days_ahead)


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name='TradePlanSettings',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('base_lot', models.IntegerField(default=1)),
                ('max_lots', models.IntegerField(default=5)),
                ('risk_per_trade_pct', models.DecimalField(decimal_places=2, default=2.00, help_text='Max risk % per trade', max_digits=5)),
                ('account_size', models.DecimalField(decimal_places=2, default=100000.00, help_text='Account size for lot calculation', max_digits=12)),
                ('default_sl_pct', models.DecimalField(decimal_places=2, default=25.00, max_digits=5)),
                ('default_target_pct', models.DecimalField(decimal_places=2, default=40.00, max_digits=5)),
                ('entry_window_minutes', models.IntegerField(default=15)),
                ('min_confidence_for_plan', models.IntegerField(default=35)),
                ('min_confidence_for_auto', models.IntegerField(default=70)),
                ('max_vix_threshold', models.DecimalField(decimal_places=2, default=25.00, max_digits=5)),
                ('skip_first_n_minutes', models.IntegerField(default=15)),
                ('max_days_to_expiry', models.IntegerField(default=7)),
                ('enabled', models.BooleanField(default=True)),
                ('auto_execute_enabled', models.BooleanField(default=False)),
                ('backtest_lookback_days', models.IntegerField(default=730)),
                ('min_backtest_samples', models.IntegerField(default=5)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'verbose_name': 'Trade Plan Settings',
                'verbose_name_plural': 'Trade Plan Settings',
            },
        ),
        migrations.CreateModel(
            name='TradePlan',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('predicted_at', models.DateTimeField(default=django.utils.timezone.now)),
                ('instrument', models.CharField(choices=[('NIFTY', 'Nifty 50'), ('BANKNIFTY', 'Bank Nifty'), ('SENSEX', 'Sensex 30')], default='NIFTY', max_length=20)),
                ('expiry_date', models.DateField(default=get_next_weekly_expiry)),
                ('side', models.CharField(choices=[('CE', 'Call Option'), ('PE', 'Put Option')], max_length=2)),
                ('strike', models.IntegerField(help_text='Suggested strike price')),
                ('spot_price', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('entry_price_est', models.DecimalField(blank=True, decimal_places=2, help_text='Estimated premium at plan creation', max_digits=10, null=True)),
                ('entry_window_from', models.DateTimeField(help_text='Entry window start')),
                ('entry_window_to', models.DateTimeField(help_text='Entry window end')),
                ('wait_time_est_seconds', models.IntegerField(default=600, help_text='Estimated seconds to wait for entry')),
                ('stop_loss_price', models.DecimalField(blank=True, decimal_places=2, help_text='Absolute SL price', max_digits=10, null=True)),
                ('stop_loss_pct', models.DecimalField(decimal_places=2, default=25.00, help_text='Stop loss percentage', max_digits=5)),
                ('target_price', models.DecimalField(blank=True, decimal_places=2, help_text='Absolute target price', max_digits=10, null=True)),
                ('target_pct', models.DecimalField(decimal_places=2, default=40.00, help_text='Target percentage', max_digits=5)),
                ('target_1_pct', models.DecimalField(decimal_places=2, default=30.00, max_digits=5)),
                ('target_2_pct', models.DecimalField(decimal_places=2, default=50.00, max_digits=5)),
                ('target_3_pct', models.DecimalField(decimal_places=2, default=100.00, max_digits=5)),
                ('suggested_lots', models.IntegerField(default=1)),
                ('lot_size', models.IntegerField(default=75, help_text='Lot size for instrument')),
                ('confidence_score', models.DecimalField(decimal_places=2, default=50.00, help_text='0-100 confidence score', max_digits=5)),
                ('confidence_bucket', models.CharField(choices=[('LOW', 'Low Confidence (<45%)'), ('MEDIUM', 'Medium Confidence (45-69%)'), ('HIGH', 'High Confidence (>=70%)')], default='MEDIUM', max_length=10)),
                ('reason_text', models.TextField(blank=True, help_text='Natural language explanation for the plan')),
                ('backtest_matches', models.JSONField(blank=True, default=dict, help_text='Summary of pattern matches found')),
                ('backtest_result_stats', models.JSONField(blank=True, default=dict, help_text='Success rate, avg hold, avg pnl')),
                ('market_context', models.JSONField(blank=True, default=dict, help_text='VIX, PCR, trend, signals at creation')),
                ('status', models.CharField(choices=[('PENDING', 'Pending Entry'), ('READY', 'Ready to Execute'), ('EXECUTED', 'Executed'), ('EXPIRED', 'Entry Window Expired'), ('CANCELLED', 'Cancelled by User'), ('CLOSED', 'Trade Closed')], default='PENDING', max_length=20)),
                ('executed_at', models.DateTimeField(blank=True, null=True)),
                ('executed_price', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('result', models.CharField(blank=True, choices=[('WIN', 'Target Hit - Profit'), ('LOSS', 'Stop Loss Hit - Loss'), ('BREAKEVEN', 'Breakeven'), ('PARTIAL', 'Partial Target Hit'), ('EXPIRED_WORTHLESS', 'Expired Worthless')], max_length=20, null=True)),
                ('result_reason', models.TextField(blank=True, help_text='Why the plan succeeded/failed', null=True)),
                ('final_pnl', models.DecimalField(blank=True, decimal_places=2, help_text='Final P&L in points/rupees', max_digits=10, null=True)),
                ('final_pnl_pct', models.DecimalField(blank=True, decimal_places=2, help_text='Final P&L percentage', max_digits=6, null=True)),
                ('auto_execute', models.BooleanField(default=False, help_text='Auto-execute when conditions met')),
                ('force_auto_low', models.BooleanField(default=False, help_text='Force auto-execute even for LOW confidence')),
                ('notes', models.TextField(blank=True, null=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
            ],
            options={
                'ordering': ['-created_at'],
            },
        ),
        migrations.CreateModel(
            name='TradeExecution',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('actual_entry_time', models.DateTimeField()),
                ('actual_entry_price', models.DecimalField(decimal_places=2, max_digits=10)),
                ('quantity', models.IntegerField(default=1, help_text='Number of lots')),
                ('exit_time', models.DateTimeField(blank=True, null=True)),
                ('exit_price', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('pnl', models.DecimalField(blank=True, decimal_places=2, help_text='P&L in absolute terms', max_digits=10, null=True)),
                ('pnl_pct', models.DecimalField(blank=True, decimal_places=2, max_digits=6, null=True)),
                ('sl_hit', models.BooleanField(default=False)),
                ('target_hit', models.BooleanField(default=False)),
                ('target_level', models.IntegerField(blank=True, help_text='Which target was hit (1, 2, or 3)', null=True)),
                ('closed_by_user', models.BooleanField(default=False)),
                ('auto_closed', models.BooleanField(default=False)),
                ('expired', models.BooleanField(default=False)),
                ('max_profit_reached', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('max_drawdown', models.DecimalField(blank=True, decimal_places=2, max_digits=10, null=True)),
                ('reason_text', models.TextField(blank=True, null=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('tradeplan', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='executions', to='trade_plans.tradeplan')),
            ],
            options={
                'ordering': ['-actual_entry_time'],
            },
        ),
        migrations.AddIndex(
            model_name='tradeplan',
            index=models.Index(fields=['status', 'expiry_date'], name='trade_plans_status_c0a7c5_idx'),
        ),
        migrations.AddIndex(
            model_name='tradeplan',
            index=models.Index(fields=['instrument', 'created_at'], name='trade_plans_instrum_e28f5e_idx'),
        ),
        migrations.AddIndex(
            model_name='tradeplan',
            index=models.Index(fields=['confidence_bucket'], name='trade_plans_confide_7ec44e_idx'),
        ),
    ]
