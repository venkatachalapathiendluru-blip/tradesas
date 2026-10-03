"""
One-shot SQLite -> PostgreSQL data copy for TradeAssist Pro.

    # 1. empty target schema (run once):   DATABASE_URL=postgresql://... python manage.py migrate
    # 2. stop Celery + Daphne so SQLite stops changing
    # 3. copy:
    DATABASE_URL=postgresql://... venv/bin/python scripts/sqlite_to_postgres.py [--sqlite db.sqlite3] [--yes]

Why not dumpdata/loaddata: 1M+ rows would be built in memory, and bulk_create
re-stamps auto_now fields. This copies column values verbatim, in chunks, with
FK triggers off (session_replication_role=replica), then resets every
sequence and prints a per-table row-count comparison. Target tables are
TRUNCATED first (django_migrations is kept), so never point it at a live DB.
"""
import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "trading_assistant.settings")

import django  # noqa: E402

CHUNK = 5000


def reset_sequences(pg, models):
    """Point every identity/serial sequence just past the largest copied id."""
    with pg.cursor() as cur:
        for m in models:
            pk = m._meta.pk
            if pk is None or not pk.get_internal_type().endswith("AutoField"):
                continue
            tbl, col = pg.ops.quote_name(m._meta.db_table), pk.column
            cur.execute(f"SELECT pg_get_serial_sequence(%s, %s)", [m._meta.db_table, col])
            seq = cur.fetchone()[0]
            if not seq:
                continue
            cur.execute(
                f"SELECT setval(%s, COALESCE((SELECT MAX({pg.ops.quote_name(col)}) FROM {tbl}), 1), "
                f"(SELECT MAX({pg.ops.quote_name(col)}) FROM {tbl}) IS NOT NULL)", [seq]
            )
    print("sequences reset")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", default="db.sqlite3")
    ap.add_argument("--yes", action="store_true", help="skip the confirmation prompt")
    ap.add_argument("--sequences-only", action="store_true", help="only reset sequences on the target")
    args = ap.parse_args()

    django.setup()
    from django.apps import apps
    from django.conf import settings
    from django.db import connections
    from psycopg2.extras import execute_values

    if "postgresql" not in settings.DATABASES["default"]["ENGINE"]:
        sys.exit("DATABASE_URL must point at PostgreSQL (target is the default DB).")
    settings.DATABASES["sqlite"] = {
        **settings.DATABASES["default"],
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.path.abspath(args.sqlite),
        "OPTIONS": {},
        "HOST": "", "PORT": "", "USER": "", "PASSWORD": "",
    }
    connections.databases["sqlite"] = settings.DATABASES["sqlite"]
    pg, lite = connections["default"], connections["sqlite"]

    models = [m for m in apps.get_models(include_auto_created=True) if m._meta.managed and not m._meta.proxy]
    lite_tables = set(lite.introspection.table_names())
    models = [m for m in models if m._meta.db_table in lite_tables]
    if args.sequences_only:
        reset_sequences(pg, models)
        return
    print(f"{len(models)} tables to copy from {args.sqlite}")
    if not args.yes and input("TRUNCATE the target PostgreSQL tables and copy? type 'yes': ") != "yes":
        sys.exit("aborted")

    with pg.cursor() as cur:
        cur.execute("SET session_replication_role = replica")
        tables = ", ".join(pg.ops.quote_name(m._meta.db_table) for m in models if m._meta.db_table != "django_migrations")
        cur.execute(f"TRUNCATE {tables} RESTART IDENTITY CASCADE")
        report = []
        for m in models:
            tbl = m._meta.db_table
            if tbl == "django_migrations":
                continue
            fields = [f for f in m._meta.concrete_fields]
            cols = ", ".join(pg.ops.quote_name(f.column) for f in fields)
            sql = f"INSERT INTO {pg.ops.quote_name(tbl)} ({cols}) VALUES %s"
            n = 0
            batch = []
            for obj in m._base_manager.using("sqlite").iterator(chunk_size=CHUNK):
                batch.append(tuple(f.get_db_prep_save(getattr(obj, f.attname), pg) for f in fields))
                if len(batch) >= CHUNK:
                    execute_values(cur, sql, batch, page_size=CHUNK)
                    n += len(batch)
                    batch = []
            if batch:
                execute_values(cur, sql, batch, page_size=len(batch))
                n += len(batch)
            report.append((tbl, m._base_manager.using("sqlite").count(), n))
            print(f"  {tbl:55s} {n}", flush=True)
        cur.execute("SET session_replication_role = DEFAULT")

    reset_sequences(pg, models)

    bad = [(t, a, b) for t, a, b in report if a != b]
    print(f"\nDone: {sum(b for _, _, b in report)} rows in {len(report)} tables; mismatches: {bad or 'none'}")
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
