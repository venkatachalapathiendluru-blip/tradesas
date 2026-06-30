from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("traps", "0001_initial"),
    ]

    operations = [
        migrations.CreateModel(
            name="OrderFlowBar",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False
                    ),
                ),
                ("index", models.CharField(max_length=20, db_index=True)),
                ("strike", models.IntegerField()),
                ("side", models.CharField(max_length=2)),  # CE / PE
                ("timestamp", models.DateTimeField(db_index=True)),
                ("ltp", models.FloatField(default=0)),
                ("bid", models.FloatField(default=0)),
                ("ask", models.FloatField(default=0)),
                ("mid", models.FloatField(default=0)),  # (bid+ask)/2
                ("spread", models.FloatField(default=0)),  # ask-bid
                ("volume", models.BigIntegerField(default=0)),  # cumulative vol
                ("oi", models.BigIntegerField(default=0)),
                ("iv", models.FloatField(default=0)),
                ("volume_delta", models.BigIntegerField(default=0)),  # new vol this bar
                (
                    "aggression",
                    models.FloatField(default=0),
                ),  # +1=buy -1=sell 0=neutral
                ("delta", models.FloatField(default=0)),  # vol_delta * aggression
                ("is_block", models.BooleanField(default=False)),  # vol spike >3x avg
            ],
            options={
                "ordering": ["-timestamp"],
                "indexes": [
                    models.Index(
                        fields=["index", "side", "timestamp"],
                        name="traps_ofbar_idx_ist",
                    ),
                    models.Index(
                        fields=["index", "strike", "side", "timestamp"],
                        name="traps_ofbar_idx_issit",
                    ),
                ],
            },
        ),
        # Add bid/ask columns to OISnapshot
        migrations.AddField(
            model_name="OISnapshot",
            name="call_bid",
            field=models.FloatField(default=0),
        ),
        migrations.AddField(
            model_name="OISnapshot",
            name="call_ask",
            field=models.FloatField(default=0),
        ),
        migrations.AddField(
            model_name="OISnapshot",
            name="put_bid",
            field=models.FloatField(default=0),
        ),
        migrations.AddField(
            model_name="OISnapshot",
            name="put_ask",
            field=models.FloatField(default=0),
        ),
    ]
