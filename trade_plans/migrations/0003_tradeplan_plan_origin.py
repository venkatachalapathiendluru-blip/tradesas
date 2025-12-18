# Generated migration for plan_origin field

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('trade_plans', '0002_rename_trade_plans_status_c0a7c5_idx_trade_plans_status_35979d_idx_and_more'),
    ]

    operations = [
        migrations.AddField(
            model_name='tradeplan',
            name='plan_origin',
            field=models.CharField(
                choices=[('LIVE', 'Live Trading Plan'), ('HISTORICAL', 'Historical Backfill Plan')],
                default='LIVE',
                help_text='Whether this plan was generated live or from historical backfill',
                max_length=20
            ),
        ),
    ]
