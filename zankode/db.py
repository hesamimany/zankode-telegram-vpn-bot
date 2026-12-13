# -*- coding: utf-8 -*-
"""Database access with an optional PostgreSQL backend.

Default stays SQLite (``DB_BACKEND=sqlite``) so existing deployments are
untouched. Set ``DB_BACKEND=postgres`` and ``DB_DSN=postgres://...`` to run on
PostgreSQL — useful here because the 3x-ui panel already runs on Postgres, so
one database system to back up, and no more SQLite-specific constraints.

Both backends are wrapped so the rest of the code keeps calling
``conn.execute(sql, params)`` with ``?`` placeholders and gets rows that support
``row["name"]`` *and* ``row[0]``.

Only the differences that matter are translated:

===========================  =====================  =====================
SQL                          SQLite                 PostgreSQL
===========================  =====================  =====================
placeholder                  ``?``                  ``%s``
``PRAGMA x``                 executed               skipped (no-op)
``BEGIN IMMEDIATE``          as-is                  ``BEGIN``
``AUTOINCREMENT``            as-is                  ``GENERATED ... AS IDENTITY``
``executescript``            native                 split on ``;``
``cursor.lastrowid``         native                 via ``RETURNING id``
===========================  =====================  =====================

Writes that both engines support are written portably in the callers
(``INSERT ... ON CONFLICT`` instead of ``INSERT OR REPLACE``), so no statement
rewriting happens here.
"""

import os
import re
import sqlite3

BACKEND_SQLITE = "sqlite"
BACKEND_POSTGRES = "postgres"

_PG_ALIASES = {"postgres", "postgresql", "pg"}


# Errors that mean "the write violated a constraint". Callers used to catch
# sqlite3.IntegrityError directly, which silently stops working on Postgres
# because psycopg raises its own classes.
try:                                    # pragma: no cover - driver present
    import psycopg
    _PG_INTEGRITY = (psycopg.errors.IntegrityError,)
    _PG_ERROR = (psycopg.Error,)
except ImportError:                     # pragma: no cover - SQLite-only install
    _PG_INTEGRITY = ()
    _PG_ERROR = ()

# Align every identity sequence with MAX(col). An identity column has no
# default, so this is the only reliable way to find them; after importing rows
# with explicit ids the sequences still point at 1 and the next INSERT fails
# with "duplicate key value violates unique constraint".
SYNC_SEQUENCES_SQL = """
DO $$
DECLARE r record;
BEGIN
    FOR r IN
        SELECT c.relname AS tbl, a.attname AS col
        FROM pg_class c
        JOIN pg_attribute a ON a.attrelid = c.oid
        WHERE c.relkind = 'r'
          AND a.attidentity IN ('a', 'd')
          AND c.relnamespace = current_schema()::regnamespace
    LOOP
        EXECUTE format(
            'SELECT setval(pg_get_serial_sequence(%L, %L), '
            'GREATEST(COALESCE((SELECT MAX(%I) FROM %I), 0), 1))',
            r.tbl, r.col, r.col, r.tbl);
    END LOOP;
END $$;
"""

INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + _PG_INTEGRITY
DATABASE_ERRORS = (sqlite3.Error,) + _PG_ERROR


def backend() -> str:
    """Active backend name: 'sqlite' or 'postgres'."""
    raw = (os.environ.get("DB_BACKEND", "") or "").strip().lower()
    if raw in _PG_ALIASES:
        return BACKEND_POSTGRES
    return BACKEND_SQLITE


def is_postgres() -> bool:
    return backend() == BACKEND_POSTGRES


def dsn() -> str:
    return (os.environ.get("DB_DSN", "") or "").strip()


class Row:
    """Row that behaves like sqlite3.Row: name and index access, both backends."""

    __slots__ = ("_cols", "_vals", "_idx")

    def __init__(self, cols, vals):
        self._cols = tuple(cols)
        self._vals = tuple(vals)
        self._idx = {c: i for i, c in enumerate(self._cols)}

    def __getitem__(self, key):
        if isinstance(key, str):
            return self._vals[self._idx[key]]
        return self._vals[key]

    def __contains__(self, key):
        return key in self._idx

    def __iter__(self):
        return iter(self._vals)

    def __len__(self):
        return len(self._vals)

    def get(self, key, default=None):
        try:
            return self[key]
        except (KeyError, IndexError):
            return default

    def keys(self):
        return list(self._cols)

    def values(self):
        return list(self._vals)

    def items(self):
        return list(zip(self._cols, self._vals))

    def as_dict(self) -> dict:
        return dict(zip(self._cols, self._vals))

    def __repr__(self):
        return f"Row({self.as_dict()!r})"


class _Cursor:
    """Uniform cursor over a sqlite3 or psycopg cursor."""

    __slots__ = ("_cur", "_rows", "_lastrowid")

    def __init__(self, cur, rows=None, lastrowid=None):
        self._cur = cur
        self._rows = rows
        self._lastrowid = lastrowid

    @property
    def lastrowid(self):
        return self._lastrowid

    @property
    def rowcount(self):
        try:
            return self._cur.rowcount
        except Exception:
            return -1

    @property
    def description(self):
        return getattr(self._cur, "description", None)

    def fetchone(self):
        if self._rows is not None:
            return self._rows.pop(0) if self._rows else None
        raw = self._cur.fetchone()
        return _wrap(raw, self._cur)

    def fetchall(self):
        if self._rows is not None:
            out, self._rows = self._rows, []
            return out
        return [_wrap(r, self._cur) for r in self._cur.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


def _wrap(raw, cur):
    if raw is None:
        return None
    if isinstance(raw, Row):
        return raw
    desc = getattr(cur, "description", None)
    if desc:
        return Row([d[0] for d in desc], raw)
    return raw


class _BaseConnection:
    """Shared behaviour: row_factory flag, context manager, helper accessors."""

    def __init__(self):
        self.row_factory = Row          # accepted and ignored; rows are always Row

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()
        return False

    # -- overridden -------------------------------------------------------
    def table_names(self):
        """User tables in the current schema, sorted."""
        rows = self.execute(
            "SELECT table_name AS n FROM information_schema.tables "
            "WHERE table_schema = current_schema() AND table_type = 'BASE TABLE' "
            "ORDER BY table_name").fetchall()
        return [r["n"] for r in rows]

    def execute(self, sql, params=()):  raise NotImplementedError
    def executemany(self, sql, seq):    raise NotImplementedError
    def executescript(self, script):    raise NotImplementedError
    def commit(self):                   raise NotImplementedError
    def rollback(self):                 raise NotImplementedError
    def close(self):                    raise NotImplementedError

    def table_columns(self, table: str) -> dict:
        """{column: {type, notnull, pk}} for schema inspection/migration."""
        raise NotImplementedError

    def table_exists(self, table: str) -> bool:
        return bool(self.table_columns(table))


class SQLiteConnection(_BaseConnection):
    def __init__(self, path, factory=None, timeout=20):
        super().__init__()
        kwargs = {"timeout": timeout, "check_same_thread": False}
        if factory is not None:
            kwargs["factory"] = factory
        self._conn = sqlite3.connect(str(path), **kwargs)  # type: ignore[arg-type]
        self._conn.row_factory = sqlite3.Row

    def execute(self, sql, params=()):
        cur = self._conn.execute(sql, params)
        return _Cursor(cur, lastrowid=getattr(cur, "lastrowid", None))

    def executemany(self, sql, seq):
        cur = self._conn.executemany(sql, seq)
        return _Cursor(cur, lastrowid=getattr(cur, "lastrowid", None))

    def executescript(self, script):
        return self._conn.executescript(script)

    def commit(self):   self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self):    self._conn.close()

    def table_columns(self, table):
        try:
            rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        except sqlite3.Error:
            return {}
        return {
            r["name"]: {"type": r["type"], "notnull": bool(r["notnull"]), "pk": bool(r["pk"])}
            for r in rows
        }


# ``?`` -> ``%s``, but never inside a quoted string literal.
_QUOTED = re.compile(r"'(?:[^']|'')*'")
_PRAGMA = re.compile(r"^\s*PRAGMA\b", re.I)
_BEGIN_IMMEDIATE = re.compile(r"\bBEGIN\s+IMMEDIATE\b", re.I)
_AUTOINC = re.compile(r"INTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT", re.I)
# SQLite-only clauses with no direct Postgres equivalent. Dropping NOCASE makes
# Postgres compare case-sensitively; callers that need case-insensitive lookups
# should use LOWER() or a citext column.
_COLLATE_NOCASE = re.compile(r"\s+COLLATE\s+NOCASE", re.I)
_COLLATE_BINARY = re.compile(r"\s+COLLATE\s+BINARY", re.I)
_SQLITE_ONLY = re.compile(r"\s+WITHOUT\s+ROWID", re.I)

# Columns that legitimately hold fractions. Postgres is strict about INTEGER,
# so these are widened when the schema is created.
_FRACTIONAL_COLUMNS = ("duration_days", "xui_traffic_gb", "xui_traffic_gb_snapshot")
_FRACTIONAL_RE = re.compile(
    r"\b(" + "|".join(_FRACTIONAL_COLUMNS) + r")\s+INTEGER\b", re.I)

# SQLite's INTEGER is a 64-bit type and it silently stores Telegram user ids
# (~10^10) in it. Postgres INTEGER is 32-bit and raises
# NumericValueOutOfRange, so every plain INTEGER becomes BIGINT.
_INTEGER_RE = re.compile(r"\bINTEGER\b", re.I)


def to_pg_sql(sql: str) -> str:
    """Translate a SQLite-flavoured statement to PostgreSQL.

    A single character scan keeps quoted literals intact, so a ``?`` inside
    ``'...'`` stays literal while real placeholders become ``%s``.
    """
    out = []
    in_quote = False
    i = 0
    n = len(sql)
    # first pass: rewrite placeholders outside quotes
    while i < n:
        ch = sql[i]
        if ch == "'":
            if in_quote and i + 1 < n and sql[i + 1] == "'":
                out.append("''")
                i += 2
                continue
            in_quote = not in_quote
            out.append(ch)
        elif ch == "?" and not in_quote:
            out.append("%s")
        elif ch == "%":
            # psycopg treats % as a placeholder marker anywhere in the string,
            # including inside literals, so every literal % must be doubled.
            out.append("%%")
        else:
            out.append(ch)
        i += 1
    stmt = "".join(out)
    stmt = _BEGIN_IMMEDIATE.sub("BEGIN", stmt)
    stmt = _AUTOINC.sub("BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY", stmt)
    stmt = _FRACTIONAL_RE.sub(lambda m: f"{m.group(1)} DOUBLE PRECISION", stmt)
    # Anything still declared INTEGER is a plain 64-bit SQLite integer.
    stmt = _INTEGER_RE.sub("BIGINT", stmt)
    stmt = _COLLATE_NOCASE.sub("", stmt)
    stmt = _COLLATE_BINARY.sub("", stmt)
    stmt = _SQLITE_ONLY.sub("", stmt)
    return stmt


class PostgresConnection(_BaseConnection):
    def __init__(self, connection):
        super().__init__()
        self._conn = connection
        self._conn.autocommit = False

    def execute(self, sql, params=()):
        if _PRAGMA.match(sql):
            return _Cursor(_NullCursor())
        translated = to_pg_sql(sql)
        cur = self._conn.cursor()
        cur.execute(translated, params or ())
        return _Cursor(cur)

    def executemany(self, sql, seq):
        cur = self._conn.cursor()
        cur.executemany(to_pg_sql(sql), seq)
        return _Cursor(cur)

    def executescript(self, script):
        cur = self._conn.cursor()
        for stmt in _split_statements(script):
            if _PRAGMA.match(stmt):
                continue
            cur.execute(to_pg_sql(stmt))
        cur.close()

    def insert_returning_id(self, sql, params=()):
        """INSERT and return the new id (Postgres has no lastrowid)."""
        stmt = to_pg_sql(sql).rstrip().rstrip(";")
        if "returning" not in stmt.lower():
            stmt += " RETURNING id"
        cur = self._conn.cursor()
        cur.execute(stmt, params or ())
        row = cur.fetchone()
        cur.close()
        return int(row[0]) if row else None

    def commit(self):   self._conn.commit()
    def rollback(self): self._conn.rollback()
    def close(self):    self._conn.close()

    def table_columns(self, table):
        cur = self._conn.cursor()
        cur.execute(
            "SELECT column_name, data_type, is_nullable "
            "FROM information_schema.columns WHERE table_name=%s", (table,))
        rows = cur.fetchall()
        cur.close()
        return {
            name: {"type": typ, "notnull": (nullable == "NO"), "pk": False}
            for name, typ, nullable in rows
        }


class _NullCursor:
    rowcount = -1
    description = None
    lastrowid = None

    def fetchone(self):  return None
    def fetchall(self):  return []


def _split_statements(script: str):
    """Split a script on ';' while respecting quoted strings."""
    out, buf, in_quote = [], [], False
    i = 0
    while i < len(script):
        ch = script[i]
        if ch == "'":
            if in_quote and i + 1 < len(script) and script[i + 1] == "'":
                buf.append("''")
                i += 2
                continue
            in_quote = not in_quote
        if ch == ";" and not in_quote:
            stmt = "".join(buf).strip()
            if stmt:
                out.append(stmt)
            buf = []
        else:
            buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        out.append(tail)
    return out


def connect_sqlite(path, factory=None, timeout=20):
    return SQLiteConnection(path, factory=factory, timeout=timeout)


def connect_postgres(dsn_string=None):
    try:
        import psycopg            # psycopg 3
    except ImportError as exc:      # pragma: no cover - optional dependency
        raise RuntimeError(
            "DB_BACKEND=postgres needs the 'psycopg' package "
            "(pip install 'psycopg[binary]>=3.1')"
        ) from exc
    conn = psycopg.connect(dsn_string or dsn())
    return PostgresConnection(conn)


def connect(sqlite_path, factory=None, timeout=20):
    """Open the configured backend."""
    if is_postgres():
        return connect_postgres()
    return connect_sqlite(sqlite_path, factory=factory, timeout=timeout)
