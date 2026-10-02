#!/usr/bin/env python
"""Copy the live SQLite database into an (already migrated) PostgreSQL database.

Usage (run with services STOPPED so SQLite is quiescent):

    DATABASE_URL=postgres://USER:PASS@127.0.0.1:5433/DBNAME \
        venv/bin/python manage.py migrate --noinput
    DATABASE_URL=postgres://USER:PASS@127.0.0.1:5433/DBNAME \
        venv/bin/python scripts/sqlite_to_postgres.py --sqlite db.sqlite3

* Reads SQLite read-only; never modifies it.
* Copies every table Django created on PostgreSQL that also exists in SQLite,
  inside ONE transaction. Django's PostgreSQL foreign keys are DEFERRABLE
  INITIALLY DEFERRED, so table order does not matter; they are checked at commit.
* Converts SQLite storage to PostgreSQL types: 0/1 -> boolean, naive timestamp
  text interpreted as UTC (Django stores UTC in SQLite).
* Refuses to run into a non-empty target unless --truncate is given.
* Resets every sequence, then verifies per-table row counts match exactly.
"""
import argparse
import io
import os
import sqlite3
import sys
import time

import psycopg2
from psycopg2 import sql
from urllib.parse import urlparse

SKIP_TABLES = {"django_migrations"}  # created and filled by `manage.py migrate`


def pg_connect(url):
    u = urlparse(url)
    return psycopg2.connect(
        host=u.hostname, port=u.port or 5432, user=u.username,
        password=u.password, dbname=u.path.lstrip("/"),
    )


def pg_tables(cur):
    cur.execute(
        "SELECT table_name FROM information_schema.tables "
        "WHERE table_schema='public' AND table_type='BASE TABLE'"
    )
    return {r[0] for r in cur.fetchall()}


def pg_columns(cur, table):
    cur.execute(
        "SELECT column_name, data_type FROM information_schema.columns "
        "WHERE table_schema='public' AND table_name=%s ORDER BY ordinal_position",
        (table,),
    )
    return cur.fetchall()


def _copy_value(v, pg_type):
    if v is None:
        return r"\N"
    if pg_type == "boolean":
        if isinstance(v, str):
            return "t" if v.strip().lower() in ("1", "t", "true") else "f"
        return "t" if v else "f"
    if isinstance(v, bytes):
        return "\\\\x" + v.hex()
    s = str(v)
    return s.replace("\\", "\\\\").replace("\t", "\\t").replace("\n", "\\n").replace("\r", "\\r")


def copy_table(lite, cur, table, cols, batch=50000):
    names = [c for c, _ in cols]
    types = dict(cols)
    lite_cols = {r[1] for r in lite.execute(f'PRAGMA table_info("{table}")')}
    use = [c for c in names if c in lite_cols]
    if not use:
        return 0
    sel = "SELECT " + ", ".join(f'"{c}"' for c in use) + f' FROM "{table}"'
    rows = lite.execute(sel)
    total = 0
    target = sql.SQL("COPY {} ({}) FROM STDIN").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.Identifier(c) for c in use)
    )
    while True:
        chunk = rows.fetchmany(batch)
        if not chunk:
            break
        buf = io.StringIO()
        for r in chunk:
            buf.write("\t".join(_copy_value(v, types[c]) for v, c in zip(r, use)))
            buf.write("\n")
        buf.seek(0)
        cur.copy_expert(target.as_string(cur), buf)
        total += len(chunk)
    return total


def reset_sequences(cur):
    cur.execute(
        """
        SELECT c.table_name, c.column_name,
               pg_get_serial_sequence(quote_ident(c.table_name), c.column_name)
        FROM information_schema.columns c
        WHERE c.table_schema='public'
          AND pg_get_serial_sequence(quote_ident(c.table_name), c.column_name) IS NOT NULL
        """
    )
    for table, col, seq in cur.fetchall():
        cur.execute(
            sql.SQL("SELECT setval(%s, COALESCE((SELECT MAX({}) FROM {}), 0) + 1, false)").format(
                sql.Identifier(col), sql.Identifier(table)
            ),
            (seq,),
        )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sqlite", default="db.sqlite3")
    ap.add_argument("--truncate", action="store_true", help="empty target tables first")
    args = ap.parse_args()
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith(("postgres://", "postgresql://")):
        sys.exit("DATABASE_URL must point at the PostgreSQL target")

    lite = sqlite3.connect(f"file:{args.sqlite}?mode=ro", uri=True)
    lite_tables = {r[0] for r in lite.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    pg = pg_connect(url)
    pg.autocommit = False
    cur = pg.cursor()
    cur.execute("SET TIME ZONE 'UTC'")
    tables = sorted((pg_tables(cur) & lite_tables) - SKIP_TABLES)

    nonempty = []
    for t in tables:
        cur.execute(sql.SQL("SELECT EXISTS (SELECT 1 FROM {})").format(sql.Identifier(t)))
        if cur.fetchone()[0]:
            nonempty.append(t)
    if nonempty and not args.truncate:
        sys.exit(f"Target not empty ({len(nonempty)} tables, e.g. {nonempty[:3]}); use --truncate")
    if nonempty:
        cur.execute(sql.SQL("TRUNCATE {} CASCADE").format(
            sql.SQL(", ").join(sql.Identifier(t) for t in tables)))

    t0 = time.time()
    copied = {}
    for t in tables:
        copied[t] = copy_table(lite, cur, t, pg_columns(cur, t))
    reset_sequences(cur)
    pg.commit()  # deferred FK constraints are validated here

    bad = []
    for t in tables:
        n_lite = lite.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
        cur.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(sql.Identifier(t)))
        n_pg = cur.fetchone()[0]
        if n_lite != n_pg:
            bad.append((t, n_lite, n_pg))
    only_lite = sorted(lite_tables - set(tables) - SKIP_TABLES - {"sqlite_sequence"})
    print(f"copied {len(tables)} tables, {sum(copied.values())} rows in {time.time() - t0:.0f}s")
    if only_lite:
        print("tables only in SQLite (not copied):", only_lite)
    if bad:
        print("ROW COUNT MISMATCH:", bad)
        sys.exit(2)
    print("row counts: ALL MATCH")


if __name__ == "__main__":
    main()
