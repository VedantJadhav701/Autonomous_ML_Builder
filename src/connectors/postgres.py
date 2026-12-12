"""
Read-only import from a customer's PostgreSQL database.

This lets users point the engine at a server of their choosing, so it is written defensively:

- **No free-form SQL and no connection strings.** Callers give host/port/database/user/password,
  then pick a table and columns that are checked against the database's own catalog and quoted.
- **No reaching into our network.** The host is resolved and every address must be public;
  the connection is then pinned to the checked address (no DNS-rebinding window).
  Self-hosted installs can opt out with ALLOW_PRIVATE_DB_HOSTS=true.
- **Read only, time limited, size limited.** The session is read-only with a statement timeout.
- **Credentials are never stored or logged.** They live for one request.
"""

from __future__ import annotations

import csv
import io
import ipaddress
import json
import os
import socket
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, Iterator, List, Optional

import psycopg
from psycopg import sql

CONNECT_TIMEOUT_SEC = 10
STATEMENT_TIMEOUT_MS = 60_000
MAX_TABLES = 500
SSL_MODES = ("require", "verify-ca", "verify-full", "prefer", "disable")


class ConnectorError(ValueError):
    """A problem the user can act on; safe to show (never contains the password)."""


@dataclass
class PgConnection:
    host: str
    database: str
    user: str
    password: str = field(repr=False)
    port: int = 5432
    sslmode: str = "require"


def _private_hosts_allowed() -> bool:
    return os.getenv("ALLOW_PRIVATE_DB_HOSTS", "").strip().lower() in ("1", "true", "yes")


def resolve_public_address(host: str, port: int) -> str:
    """Returns one IP for `host`, refusing anything that isn't a public internet address."""
    host = host.strip()
    if not host or len(host) > 253 or any(ch in host for ch in "/\\,\0 \t\r\n") or host.startswith("-"):
        raise ConnectorError("Enter a single hostname or IP address (no paths, spaces or lists).")
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except (socket.gaierror, UnicodeError):
        raise ConnectorError(f"Could not resolve the host '{host}'.")
    addresses = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if not addresses:
        raise ConnectorError(f"Could not resolve the host '{host}'.")
    if not _private_hosts_allowed():
        for a in addresses:
            a = getattr(a, "ipv4_mapped", None) or a
            if not a.is_global or a.is_multicast:
                raise ConnectorError("That address is private or internal. The engine only connects to publicly "
                                     "reachable databases. (Self-hosted? Set ALLOW_PRIVATE_DB_HOSTS=true.)")
    return str(addresses[0])


def _clean_error(e: Exception, password: str) -> str:
    text = (str(e).strip().splitlines() or ["unknown error"])[0]
    if password:
        text = text.replace(password, "***")
    return text[:300]


@contextmanager
def _session(c: PgConnection) -> Iterator[psycopg.Connection]:
    if c.sslmode not in SSL_MODES:
        raise ConnectorError(f"sslmode must be one of: {', '.join(SSL_MODES)}.")
    if not 1 <= c.port <= 65535:
        raise ConnectorError("Port must be between 1 and 65535.")
    if not c.database.strip() or not c.user.strip():
        raise ConnectorError("Database name and user are required.")
    address = resolve_public_address(c.host, c.port)
    try:
        conn = psycopg.connect(host=c.host.strip(), hostaddr=address, port=c.port, dbname=c.database, user=c.user,
                               password=c.password, sslmode=c.sslmode, connect_timeout=CONNECT_TIMEOUT_SEC,
                               application_name="autostack-import", prepare_threshold=None)
    except psycopg.Error as e:
        raise ConnectorError(f"Could not connect: {_clean_error(e, c.password)}")
    try:
        conn.read_only = True
        conn.execute(sql.SQL("SET statement_timeout = {}").format(sql.Literal(STATEMENT_TIMEOUT_MS)))
        yield conn
    except psycopg.errors.QueryCanceled:
        raise ConnectorError("The database took too long to answer. Try fewer columns or a smaller table or view.")
    except psycopg.errors.InsufficientPrivilege as e:
        raise ConnectorError(f"That user isn't allowed to read this: {_clean_error(e, c.password)}")
    except psycopg.Error as e:
        raise ConnectorError(f"Database error: {_clean_error(e, c.password)}")
    finally:
        conn.close()


_CATALOG = """
SELECT c.table_schema AS schema, c.table_name AS table, c.column_name AS column, c.data_type AS type
FROM information_schema.columns c
JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name
WHERE c.table_schema NOT IN ('pg_catalog', 'information_schema')
  AND has_table_privilege(format('%I.%I', c.table_schema, c.table_name), 'SELECT')
ORDER BY c.table_schema, c.table_name, c.ordinal_position
"""


def _catalog(conn: psycopg.Connection) -> Dict[tuple, List[Dict[str, str]]]:
    tables: Dict[tuple, List[Dict[str, str]]] = {}
    for schema, table, column, dtype in conn.execute(_CATALOG):
        key = (schema, table)
        if key not in tables:
            if len(tables) >= MAX_TABLES:
                continue
            tables[key] = []
        tables[key].append({"name": column, "type": dtype})
    return tables


def list_tables(c: PgConnection) -> List[Dict[str, Any]]:
    with _session(c) as conn:
        return [{"schema": s, "table": t, "columns": cols} for (s, t), cols in _catalog(conn).items()]


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str)
    return str(v)


def import_table(c: PgConnection, schema: str, table: str, columns: Optional[List[str]] = None,
                 max_rows: int = 50_000, max_bytes: int = 5 * 1024 * 1024) -> Dict[str, Any]:
    """CSV text of (a random sample of) a table, within row and byte limits."""
    with _session(c) as conn:
        catalog = _catalog(conn)
        if (schema, table) not in catalog:
            raise ConnectorError("That table doesn't exist or you can't read it.")
        available = {col["name"]: col["type"] for col in catalog[(schema, table)]}
        wanted = list(dict.fromkeys(columns)) if columns else [n for n, t in available.items() if t != "bytea"]
        unknown = [n for n in wanted if n not in available]
        if unknown:
            raise ConnectorError(f"Unknown column(s): {', '.join(unknown[:5])}")
        if not wanted:
            raise ConnectorError("Choose at least one column.")
        target = sql.Identifier(schema, table)
        total = conn.execute(sql.SQL("SELECT COUNT(*) FROM {}").format(target)).fetchone()[0]
        if total == 0:
            raise ConnectorError("That table is empty.")
        sampled = total > max_rows
        query = sql.SQL("SELECT {cols} FROM {table}").format(
            cols=sql.SQL(", ").join(sql.Identifier(n) for n in wanted), table=target)
        if sampled:  # a random sample: the first N rows would be biased (often oldest or one region)
            query = sql.SQL("{q} ORDER BY random() LIMIT {n}").format(q=query, n=sql.Literal(max_rows))

        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(wanted)
        size, rows, truncated_by_size = len(out.getvalue().encode("utf-8")), 0, False
        with conn.cursor(name="autostack_import") as cur:  # server-side cursor: don't load it all in memory
            cur.itersize = 2000
            cur.execute(query)
            for record in cur:
                line = io.StringIO()
                csv.writer(line, lineterminator="\n").writerow([_cell(v) for v in record])
                text = line.getvalue()
                size += len(text.encode("utf-8"))
                if size > max_bytes:
                    truncated_by_size = True
                    break
                out.write(text)
                rows += 1
        if rows == 0:
            raise ConnectorError("Even one row exceeds the size limit. Choose fewer columns.")
    if truncated_by_size and not sampled:
        # the server returned rows in storage order, so a cut-off prefix would be biased: resample instead
        return import_table(c, schema, table, columns, max_rows=max(1, int(rows * 0.95)), max_bytes=max_bytes)
    return {"csv": out.getvalue(), "rows": rows, "total_rows": total, "sampled": rows < total, "columns": wanted}
