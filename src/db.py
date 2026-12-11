"""
Tiny database layer so the registry runs on SQLite (local/dev) or PostgreSQL (production).

Callers write SQL with `?` placeholders and get plain dict rows; this module adapts both. It is
deliberately small: connect, execute, fetch, transaction. Nothing else.

- SQLite: one fresh connection per operation (WAL), explicit `BEGIN IMMEDIATE` transactions.
- PostgreSQL: a connection pool (psycopg 3), autocommit, real transactions. Works behind
  Supabase's pooler (prepared statements are disabled for PgBouncer transaction mode).
"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Sequence


class Cursor:
    def __init__(self, raw: Any):
        self._raw = raw

    def fetchone(self) -> Optional[Dict[str, Any]]:
        row = self._raw.fetchone()
        return None if row is None else dict(row)

    def fetchall(self) -> List[Dict[str, Any]]:
        return [dict(r) for r in self._raw.fetchall()]

    def scalar(self) -> Any:
        row = self._raw.fetchone()
        if row is None:
            return None
        return row[0] if not isinstance(row, dict) else next(iter(row.values()))

    @property
    def rowcount(self) -> int:
        return self._raw.rowcount


class Conn:
    """Common surface over a sqlite3 / psycopg connection."""

    for_update = ""  # appended to SELECTs that must lock rows inside a transaction

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Cursor:
        raise NotImplementedError

    @contextmanager
    def transaction(self) -> Iterator[None]:
        raise NotImplementedError


class _SqliteConn(Conn):
    def __init__(self, raw: sqlite3.Connection):
        self._c = raw

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Cursor:
        return Cursor(self._c.execute(sql, tuple(params)))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        self._c.execute("BEGIN IMMEDIATE")  # take the write lock up front: no lost-update races
        try:
            yield
        except BaseException:
            self._c.execute("ROLLBACK")
            raise
        else:
            self._c.execute("COMMIT")


class _PgConn(Conn):
    for_update = " FOR UPDATE"

    def __init__(self, raw: Any):
        self._c = raw

    @staticmethod
    def _adapt(sql: str) -> str:
        return sql.replace("%", "%%").replace("?", "%s")

    def execute(self, sql: str, params: Sequence[Any] = ()) -> Cursor:
        return Cursor(self._c.execute(self._adapt(sql), tuple(params)))

    @contextmanager
    def transaction(self) -> Iterator[None]:
        with self._c.transaction():  # BEGIN … COMMIT, ROLLBACK on exception
            yield


class Db:
    dialect = ""

    def connect(self):  # -> context manager yielding Conn
        raise NotImplementedError

    def init_schema(self, schema_sql: str) -> None:
        raise NotImplementedError

    def close(self) -> None:
        pass


class SqliteDb(Db):
    dialect = "sqlite"

    def __init__(self, path: Path):
        self.path = Path(path)

    @contextmanager
    def connect(self) -> Iterator[Conn]:
        raw = sqlite3.connect(self.path, timeout=30, isolation_level=None)  # autocommit; transactions are explicit
        raw.row_factory = sqlite3.Row
        try:
            raw.execute("PRAGMA journal_mode=WAL")
            raw.execute("PRAGMA foreign_keys=ON")
            raw.execute("PRAGMA busy_timeout=30000")
            yield _SqliteConn(raw)
        finally:
            raw.close()

    def init_schema(self, schema_sql: str) -> None:
        with self.connect() as c:
            c._c.executescript(schema_sql.replace("{REAL}", "REAL"))  # type: ignore[attr-defined]


class PostgresDb(Db):
    dialect = "postgres"
    _SCHEMA_LOCK_ID = 727_274_001  # serialises concurrent schema creation across app instances

    def __init__(self, url: str, max_size: int = 10):
        try:
            from psycopg.rows import dict_row
            from psycopg_pool import ConnectionPool
        except ImportError as e:  # pragma: no cover
            raise RuntimeError("DATABASE_URL is set but psycopg is not installed. "
                               "Run: pip install 'psycopg[binary,pool]'") from e
        self.url = url
        self._pool = ConnectionPool(
            url, min_size=1, max_size=max_size, open=False,
            kwargs={"autocommit": True, "row_factory": dict_row, "prepare_threshold": None},
            check=ConnectionPool.check_connection,  # drop connections the server/pooler closed while idle
        )
        self._pool.open(wait=True, timeout=30)

    @contextmanager
    def connect(self) -> Iterator[Conn]:
        with self._pool.connection() as raw:
            yield _PgConn(raw)

    def init_schema(self, schema_sql: str) -> None:
        statements = [s.strip() for s in schema_sql.replace("{REAL}", "DOUBLE PRECISION").split(";") if s.strip()]
        with self.connect() as c:
            with c.transaction():
                c.execute("SELECT pg_advisory_xact_lock(?)", (self._SCHEMA_LOCK_ID,))
                for stmt in statements:
                    c.execute(stmt)

    def close(self) -> None:
        self._pool.close()


def open_db(database_url: Optional[str], sqlite_path: Path) -> Db:
    if database_url and database_url.startswith(("postgres://", "postgresql://")):
        return PostgresDb(database_url)
    if database_url:
        raise RuntimeError("DATABASE_URL must start with postgresql:// (or leave it unset to use local SQLite).")
    return SqliteDb(sqlite_path)
