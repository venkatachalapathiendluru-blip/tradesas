# Generated migration for MBIE Trap Intelligence - Phase 4 TrapEpisode model
from __future__ import annotations

from django.db import migrations, models
import django.db.models.deletion
import django.utils.timezone


class Migration(migrations.Migration):

    initial = True

    dependencies = [
        ('mbie', '0001_initial'),  # Depends on mbie's initial migration
        ('traps', '0001_initial'),  # Depends on traps' initial migration
    ]

    operations = [
        migrations.CreateModel(
            name='TrapEpisode',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('episode_id', models.CharField(max_length=64, unique=True, help_text='Deterministic ID based on trap_signal index + trap_type + created_at')),
                ('index', models.CharField(db_index=True, max_length=20, help_text='Market index (NIFTY/SENSEX/BANKNIFTY) - denormalized from trap_signal')),
                ('trap_type', models.CharField(max_length=30, help_text='Type of trap detected (BUYER_TRAP, SELLER_TRAP, etc.)')),
                ('action', models.CharField(max_length=10, help_text='Suggested action (BUY_CE, BUY_PE, WAIT, etc.)')),
                ('confidence', models.IntegerField(help_text='Original trap signal confidence (0-100)')),
                ('detection_timestamp', models.DateTimeField(help_text='When the trap was first detected (trap_signal.created_at)')),
                ('expires_at', models.DateTimeField(blank=True, help_text='When the trap signal expires (from trap_signal.expires_at)', null=True)),
                ('spot', models.FloatField(help_text='Spot price at detection time')),
                ('strike', models.IntegerField(help_text='Strike price of the trap signal')),
                ('entry_lo', models.FloatField(help_text='Lower entry bound from trap signal')),
                ('entry_hi', models.FloatField(help_text='Upper entry bound from trap signal')),
                ('target1', models.FloatField(help_text='First target level from trap signal')),
                ('target2', models.FloatField(help_text='Second target level from trap signal (may be 0 for grade D traps)')),
                ('stop_loss', models.FloatField(help_text='Stop loss level from trap signal')),
                ('lifecycle_status', models.CharField(max_length=20, help_text='Deterministic lifecycle status: DETECTED, ACTIVE, TRIGGERED, INVALIDATED, EXPIRED')),
                ('trigger_reasons', models.JSONField(default=list, help_text='Original trigger reasons from trap signal')),
                ('missed_reasons', models.JSONField(default=list, help_text='Original missed reasons from trap signal')),
                ('outcome', models.CharField(blank=True, help_text='Deterministic outcome if proven: TRIGGERED_TARGET1, TRIGGERED_TARGET2, STOP_LOSS_HIT, EXPIRED_NO_TRIGGER, INVALIDATED', max_length=20, null=True)),
                ('outcome_timestamp', models.DateTimeField(blank=True, help_text='When outcome was deterministically known (if applicable)', null=True)),
                ('provenance', models.CharField(default='mbie.traps.phase4', help_text='Source of this episode determination', max_length=50)),
                ('data_quality', models.CharField(help_text='Worst data freshness across associated historical states', max_length=20)),
                ('is_synthetic', models.BooleanField(default=False, help_text='True if episode relies on synthetic/fallback data')),
                ('created_at', models.DateTimeField(auto_now_add=True, help_text='When this episode record was persisted')),
                ('updated_at', models.DateTimeField(auto_now=True, help_text='When this episode record was last updated')),
                ('trap_signal', models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name='trap_episode', to='traps.trapsignal', help_text='Source TrapSignal this episode is built from')),
            ],
            options={
                'indexes': [
                    models.Index(fields=['index', 'detection_timestamp'], name='mbie_trap_ep_index_detec_012345_idx'),
                    models.Index(fields=['index', 'lifecycle_status'], name='mbie_trap_ep_index_lifecy_012345_idx'),
                    models.Index(fields=['episode_id'], name='mbie_trap_ep_episode_id_012345_idx'),
                ],
                'ordering': ['-detection_timestamp'],
            },
        ),
    ]