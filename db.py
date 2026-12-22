"""SQLite for local use; PostgreSQL when DATABASE_URL is set."""
import os, re, sqlite3

URL = os.environ.get("DATABASE_URL", "")
IntegrityError = (sqlite3.IntegrityError,)
if URL:
    import psycopg
    IntegrityError += (psycopg.IntegrityError,)

def pg_schema(sql):
    sql = re.sub(r"CREATE TRIGGER[^\n]*END;", "", sql)
    sql = sql.replace("INTEGER PRIMARY KEY", "SERIAL PRIMARY KEY").replace("BLOB", "BYTEA").replace(" REAL ", " DOUBLE PRECISION ")
    sql += "ALTER TABLE trades ALTER COLUMN qty TYPE BIGINT; ALTER TABLE positions ALTER COLUMN qty TYPE BIGINT; ALTER TABLE mpos ALTER COLUMN qty TYPE BIGINT;"  # coins priced below 1 USD need more than 32 bits
    sql += """CREATE OR REPLACE FUNCTION tp_immutable() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN RAISE EXCEPTION 'immutable'; END $$;"""
    for table in ("txns", "entries"):
        sql += f"CREATE OR REPLACE TRIGGER no_change_{table} BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW EXECUTE FUNCTION tp_immutable();"
    return sql

class Postgres:
    ready = False
    def __init__(self, schema):
        self.c = psycopg.connect(URL, autocommit=True)
        if not Postgres.ready:
            with self.c.transaction():
                self.c.execute("SELECT pg_advisory_xact_lock(7401)")
                self.c.execute(pg_schema(schema))
            Postgres.ready = True
    def execute(self, sql, args=()):
        if sql == "BEGIN IMMEDIATE":  # one ledger posting at a time, like SQLite
            self.c.execute("BEGIN")
            return self.c.execute("SELECT pg_advisory_xact_lock(7402)")
        return self.c.execute(sql.replace("?", "%s") if args else sql, args or None)
    def executemany(self, sql, rows):
        self.c.cursor().executemany(sql.replace("?", "%s"), rows)
    def close(self): self.c.close()

def connect(path, schema):
    if URL: return Postgres(schema)
    c = sqlite3.connect(path, timeout=10, isolation_level=None)
    c.execute("PRAGMA foreign_keys=ON")
    c.executescript(schema)
    return c
