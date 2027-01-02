"""SQLite-compatible adapter: PostgreSQL on Render, SQLite for local development."""
import re
import sqlite3 as _sqlite3

Row = _sqlite3.Row
try:
    import psycopg
    from psycopg.rows import tuple_row
    IntegrityError = psycopg.IntegrityError
except ImportError:
    psycopg = None
    tuple_row = None
    IntegrityError = _sqlite3.IntegrityError

_AUTO_ID_TABLES = {
    "orders", "games", "packages", "stock_logs", "promotions", "coupon_redemptions",
    "customers", "wallet_topups", "wallet_transactions", "wallet_spends",
    "wallet_admin_adjustments", "live_chat_conversations", "live_chat_messages",
    "mod_products", "mod_keys", "mod_orders",
}

class CompatRow:
    def __init__(self, names, values):
        self._names, self._values = list(names), tuple(values)
        self._mapping = dict(zip(self._names, self._values))
    def __getitem__(self, key):
        return self._mapping[key] if isinstance(key, str) else self._values[key]
    def __iter__(self): return iter(self._values)
    def __len__(self): return len(self._values)
    def keys(self): return self._names
    def get(self, key, default=None): return self._mapping.get(key, default)

def _translate(sql):
    statement = str(sql).strip()
    if re.match(r"PRAGMA\s+foreign_keys\s*=", statement, re.I):
        return None
    pragma = re.match(r"PRAGMA\s+table_info\((\w+)\)", statement, re.I)
    if pragma:
        table = pragma.group(1).lower()
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", table):
            raise ValueError("Invalid table name")
        return ("SELECT column_name AS name FROM information_schema.columns "
                "WHERE table_schema=current_schema() AND table_name=%s ORDER BY ordinal_position", (table,))
    if re.match(r"PRAGMA\s+", statement, re.I):
        return None
    if re.match(r"BEGIN\s+IMMEDIATE\s*;?$", statement, re.I):
        return ("BEGIN", ())
    statement = re.sub(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", "BIGSERIAL PRIMARY KEY", statement, flags=re.I)
    statement = re.sub(r"TEXT\s+NOT\s+NULL\s+COLLATE\s+NOCASE", "CITEXT NOT NULL", statement, flags=re.I)
    ignored = bool(re.match(r"INSERT\s+OR\s+IGNORE\s+INTO", statement, re.I))
    statement = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", statement, flags=re.I)
    statement = statement.replace("?", "%s")
    if ignored:
        statement = statement.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return statement, ()

class CompatCursor:
    def __init__(self, cursor):
        self._cursor = cursor
        self.lastrowid = None
        self._names = []
        self._pending = None
    def execute(self, sql, params=()):
        ignored = bool(re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO", str(sql), re.I))
        translated = _translate(sql)
        if translated is None: return self
        if isinstance(translated, tuple):
            sql, fixed = translated
            if fixed: params = fixed
        else: sql = translated
        match = re.match(r"\s*INSERT\s+(?:OR\s+IGNORE\s+)?INTO\s+([a-z_][a-z0-9_]*)", str(sql), re.I)
        table = match.group(1).lower() if match else ""
        if ignored and "ON CONFLICT" not in sql.upper():
            sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        if table in _AUTO_ID_TABLES and not re.search(r"\bRETURNING\b", sql, re.I):
            sql = sql.rstrip().rstrip(";") + " RETURNING id"
        self._cursor.execute(sql, params or ())
        self._names = [d.name for d in self._cursor.description] if self._cursor.description else []
        self._pending = None
        if table in _AUTO_ID_TABLES and self._names and self._names[-1] == "id":
            row = self._cursor.fetchone()
            if row is not None:
                self.lastrowid = row[-1]
                self._pending = row
        return self
    def executemany(self, sql, seq):
        ignored = bool(re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO", str(sql), re.I))
        translated = _translate(sql)
        if translated is None: return self
        sql = translated[0] if isinstance(translated, tuple) else translated
        if ignored and "ON CONFLICT" not in sql.upper():
            sql = sql.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        self._cursor.executemany(sql, seq)
        self._names = [d.name for d in self._cursor.description] if self._cursor.description else []
        self._pending = None
        return self
    def fetchone(self):
        if self._pending is not None:
            row, self._pending = self._pending, None
            return CompatRow(self._names, row)
        row = self._cursor.fetchone()
        return CompatRow(self._names, row) if row is not None else None
    def fetchall(self):
        rows = []
        if self._pending is not None:
            rows.append(CompatRow(self._names, self._pending))
            self._pending = None
        rows.extend(CompatRow(self._names, row) for row in self._cursor.fetchall())
        return rows
    def __iter__(self):
        while True:
            row = self.fetchone()
            if row is None: break
            yield row
    def __getattr__(self, name): return getattr(self._cursor, name)

class CompatConnection:
    def __init__(self, conn): self._conn, self.row_factory = conn, Row
    def execute(self, sql, params=()): return CompatCursor(self._conn.cursor()).execute(sql, params)
    def executemany(self, sql, params): return CompatCursor(self._conn.cursor()).executemany(sql, params)
    def commit(self): self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self): self._conn.close()
    def __enter__(self): return self
    def __exit__(self, exc_type, exc, tb):
        try:
            self.commit() if exc_type is None else self.rollback()
        finally: self.close()
        return False
    def __getattr__(self, name): return getattr(self._conn, name)

def connect(database, timeout=20, **kwargs):
    target = str(database)
    if target.startswith(("postgres://", "postgresql://")):
        if psycopg is None:
            raise RuntimeError("Install psycopg[binary] to use PostgreSQL.")
        conn = psycopg.connect(target, connect_timeout=max(1, int(timeout)), row_factory=tuple_row)
        with conn.cursor() as cur: cur.execute("CREATE EXTENSION IF NOT EXISTS citext")
        conn.commit()
        return CompatConnection(conn)
    return _sqlite3.connect(database, timeout=timeout, **kwargs)
