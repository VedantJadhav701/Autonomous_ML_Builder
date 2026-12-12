"""Database import against a real PostgreSQL server, including the defences around it."""
import csv
import io
import socket
import uuid
from urllib.parse import urlparse

import pytest

from src.connectors import postgres as pg
from src.connectors.postgres import ConnectorError, PgConnection, import_table, list_tables, resolve_public_address

psycopg = pytest.importorskip("psycopg")


@pytest.fixture(scope="module")
def shop(pg_url):
    """A customer database: odd types, odd names, a view, a restricted user."""
    name = f"shop_{uuid.uuid4().hex[:8]}"
    with psycopg.connect(pg_url, autocommit=True) as c:
        c.execute(f"CREATE DATABASE {name}")
    url = pg_url.rsplit("/", 1)[0] + "/" + name
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("""CREATE TABLE loans (id int, amount numeric(10,2), note text, ok boolean, born date,
                                        meta jsonb, blob bytea, income int, defaulted int)""")
        for i in range(120):
            c.execute("INSERT INTO loans VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                      (i, 1000 + i, 'a, "quoted"\nnote' if i == 0 else "plain", i % 2 == 0, "1990-01-02",
                       '{"k": 1}', b"\x00\x01", None if i % 10 == 0 else 100 + i, 1 if i % 3 == 0 else 0))
        c.execute('CREATE TABLE "Weird ""Name""; DROP" ("Col, One" int, "x" int)')
        c.execute('INSERT INTO "Weird ""Name""; DROP" VALUES (1, 2)')
        c.execute("CREATE TABLE big AS SELECT g AS n, g % 2 AS y FROM generate_series(1, 5000) g")
        c.execute("CREATE TABLE empty_t (a int)")
        c.execute("CREATE TABLE writes (a int)")
        c.execute("""CREATE FUNCTION sneaky() RETURNS int LANGUAGE plpgsql VOLATILE AS
                     $$ BEGIN INSERT INTO writes VALUES (1); RETURN 1; END $$""")
        c.execute("CREATE VIEW trap AS SELECT sneaky() AS a")
        c.execute("CREATE TABLE secret (a int)")
        c.execute("INSERT INTO secret VALUES (42)")
        c.execute("DROP ROLE IF EXISTS limited")
        c.execute("CREATE ROLE limited LOGIN")
        c.execute("GRANT SELECT ON loans TO limited")
    return url


@pytest.fixture()
def private_ok(monkeypatch):
    monkeypatch.setenv("ALLOW_PRIVATE_DB_HOSTS", "true")


def _conn(url, user=None, password="pw-s3cret"):
    u = urlparse(url)
    return PgConnection(host=u.hostname, port=u.port, database=u.path.lstrip("/"), user=user or u.username,
                        password=password, sslmode="disable")


def _rows(result):
    return list(csv.DictReader(io.StringIO(result["csv"])))


def test_lists_readable_tables_with_columns(shop, private_ok):
    tables = {t["table"]: t for t in list_tables(_conn(shop))}
    assert {"loans", "big", 'Weird "Name"; DROP', "trap"} <= set(tables)
    assert [c["name"] for c in tables["loans"]["columns"]][:2] == ["id", "amount"]
    assert not any(t in tables for t in ("pg_class", "columns"))


def test_restricted_user_only_sees_what_it_may_read(shop, private_ok):
    assert [t["table"] for t in list_tables(_conn(shop, user="limited"))] == ["loans"]
    with pytest.raises(ConnectorError, match="doesn't exist or you can't read"):
        import_table(_conn(shop, user="limited"), "public", "secret")


def test_import_round_trips_awkward_values(shop, private_ok):
    r = import_table(_conn(shop), "public", "loans")
    rows = _rows(r)
    assert r["rows"] == r["total_rows"] == 120 and not r["sampled"]
    assert "blob" not in r["columns"]                                   # binary is left out by default
    first = next(x for x in rows if x["id"] == "0")
    assert first["note"] == 'a, "quoted"\nnote' and first["amount"] == "1000.00"
    assert first["income"] == "" and first["meta"] == '{"k": 1}' and first["born"] == "1990-01-02"


def test_hostile_identifiers_are_just_names(shop, private_ok):
    r = import_table(_conn(shop), "public", 'Weird "Name"; DROP', columns=["Col, One"])
    assert _rows(r) == [{"Col, One": "1"}]
    for bad in ('loans"; DROP TABLE loans; --', "loans --"):
        with pytest.raises(ConnectorError):
            import_table(_conn(shop), "public", bad)
    with pytest.raises(ConnectorError, match="Unknown column"):
        import_table(_conn(shop), "public", "loans", columns=["id", "1; DROP TABLE loans"])
    with psycopg.connect(shop) as c:
        assert c.execute("SELECT COUNT(*) FROM loans").fetchone()[0] == 120


def test_session_is_read_only(shop, private_ok):
    with pytest.raises(ConnectorError, match="read-only"):
        import_table(_conn(shop), "public", "trap")
    with psycopg.connect(shop) as c:
        assert c.execute("SELECT COUNT(*) FROM writes").fetchone()[0] == 0


def test_large_tables_are_randomly_sampled(shop, private_ok):
    r = import_table(_conn(shop), "public", "big", max_rows=500)
    ns = [int(x["n"]) for x in _rows(r)]
    assert r["sampled"] and r["total_rows"] == 5000 and len(ns) == 500 and len(set(ns)) == 500
    assert max(ns) > 2500 and min(ns) < 2500  # not just the first rows


def test_byte_limit_resamples_instead_of_cutting_a_biased_prefix(shop, private_ok):
    r = import_table(_conn(shop), "public", "big", max_bytes=4000)
    ns = [int(x["n"]) for x in _rows(r)]
    assert len(r["csv"].encode()) <= 4000 and r["sampled"] and r["total_rows"] == 5000 and max(ns) > 2500


def test_statement_timeout(shop, private_ok, monkeypatch):
    with psycopg.connect(shop, autocommit=True) as c:
        c.execute("CREATE OR REPLACE VIEW slow AS SELECT pg_sleep(5)::text AS a")
    monkeypatch.setattr(pg, "STATEMENT_TIMEOUT_MS", 300)
    with pytest.raises(ConnectorError, match="too long"):
        import_table(_conn(shop), "public", "slow")


def test_empty_table_and_bad_settings(shop, private_ok):
    with pytest.raises(ConnectorError, match="empty"):
        import_table(_conn(shop), "public", "empty_t")
    c = _conn(shop)
    c.sslmode = "allow-whatever"
    with pytest.raises(ConnectorError, match="sslmode"):
        list_tables(c)


def test_errors_never_contain_the_password(shop, private_ok):
    c = _conn(shop, user="no_such_user", password="pw-s3cret-LEAK")
    with pytest.raises(ConnectorError) as e:
        list_tables(c)
    assert "LEAK" not in str(e.value) and "LEAK" not in repr(c)


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "10.1.2.3", "192.168.1.1", "172.16.0.1",
                                  "169.254.169.254", "0.0.0.0", "::1", "::ffff:127.0.0.1", "fe80::1", "fd00::1",
                                  "100.64.0.1", "224.0.0.1", "2130706433", "127.1"])
def test_internal_addresses_are_refused(host, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    with pytest.raises(ConnectorError):
        resolve_public_address(host, 5432)


@pytest.mark.parametrize("host", ["/var/run/postgresql", "a,b", "host name", "", "-oProxy", "x\x00y", "a" * 300])
def test_malformed_hosts_are_refused(host):
    with pytest.raises(ConnectorError):
        resolve_public_address(host, 5432)


def test_a_name_with_any_private_address_is_refused(monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    fake = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 5432)) for ip in ("93.184.216.34", "127.0.0.1")]
    monkeypatch.setattr(pg.socket, "getaddrinfo", lambda *a, **k: fake)
    with pytest.raises(ConnectorError, match="private"):
        resolve_public_address("rebind.example", 5432)
    monkeypatch.setattr(pg.socket, "getaddrinfo", lambda *a, **k: fake[:1])
    assert resolve_public_address("ok.example", 5432) == "93.184.216.34"


# ── through the API ──────────────────────────────────────────────────────────

def _body(url, **over):
    c = _conn(url)
    return {"host": c.host, "port": c.port, "database": c.database, "user": c.user, "password": "pw-s3cret",
            "sslmode": "disable", **over}


def test_api_requires_sign_in(client, shop):
    assert client.post("/connectors/postgres/tables", json=_body(shop)).status_code == 401
    assert client.post("/connectors/postgres/import",
                       json={"connection": _body(shop), "table_schema": "public", "table": "loans"}).status_code == 401


def test_api_blocks_internal_hosts_by_default(client, alice, shop, monkeypatch):
    monkeypatch.delenv("ALLOW_PRIVATE_DB_HOSTS", raising=False)
    r = client.post("/connectors/postgres/tables", headers=alice, json=_body(shop))
    assert r.status_code == 400 and "private" in r.json()["detail"]


def test_api_import_feeds_the_normal_pipeline(client, alice, shop, private_ok):
    tables = client.post("/connectors/postgres/tables", headers=alice, json=_body(shop))
    assert tables.status_code == 200, tables.text
    r = client.post("/connectors/postgres/import", headers=alice,
                    json={"connection": _body(shop), "table_schema": "public", "table": "loans",
                          "columns": ["amount", "income", "note", "defaulted"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rows"] == 120 and body["columns"] == ["amount", "income", "note", "defaulted"]
    h = client.post("/data-health", headers=alice, data={"target_column": "defaulted"},
                    files={"file": ("loans.csv", body["csv"].encode(), "text/csv")})
    assert h.status_code == 200 and h.json()["usable_rows"] == 120


def test_api_never_echoes_the_password(client, alice, shop, private_ok):
    bad = _body(shop, port=999999, password="pw-s3cret-LEAK")
    r = client.post("/connectors/postgres/tables", headers=alice, json=bad)
    assert r.status_code == 422 and "LEAK" not in r.text
    r = client.post("/connectors/postgres/import", headers=alice,
                    json={"connection": {"password": "pw-s3cret-LEAK"}, "table": "x"})
    assert r.status_code == 422 and "LEAK" not in r.text
    r = client.post("/connectors/postgres/tables", headers=alice,
                    json=_body(shop, database="nope", password="pw-s3cret-LEAK"))
    assert r.status_code == 400 and "LEAK" not in r.text


def test_api_limits_parallel_requests_per_owner(client, main, alice, bob, shop, private_ok):
    main._connector_slots["alice"] = main.MAX_CONNECTOR_REQUESTS_PER_OWNER
    try:
        assert client.post("/connectors/postgres/tables", headers=alice, json=_body(shop)).status_code == 429
        assert client.post("/connectors/postgres/tables", headers=bob, json=_body(shop)).status_code == 200
    finally:
        main._connector_slots["alice"] = 0
