import base64
import json
import time

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from src import auth
from src.store import Store

SECRET = "test-secret-that-is-at-least-32-bytes-long!!"
URL = "https://proj.supabase.co"
ISS = URL + "/auth/v1"


def mint(sub="user-1", secret=SECRET, alg="HS256", aud="authenticated", exp_in=3600, iss=None, extra=None, drop=()):
    claims = {"sub": sub, "aud": aud, "exp": int(time.time()) + exp_in, "role": "authenticated"}
    if iss:
        claims["iss"] = iss
    claims.update(extra or {})
    for k in drop:
        claims.pop(k, None)
    return jwt.encode(claims, secret, algorithm=alg)


@pytest.fixture(autouse=True)
def env(monkeypatch):
    monkeypatch.delenv("AUTH_MODE", raising=False)
    monkeypatch.delenv("SUPABASE_URL", raising=False)
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    monkeypatch.delenv("SUPABASE_JWT_AUDIENCE", raising=False)


@pytest.fixture()
def client(tmp_path):
    app = FastAPI()
    app.state.store = Store(tmp_path / "d")

    @app.get("/user")
    def user(p: auth.Principal = Depends(auth.require_user)):
        return {"owner": p.owner_id, "kind": p.kind}

    @app.get("/any")
    def any_(p: auth.Principal = Depends(auth.require_principal)):
        return {"owner": p.owner_id, "kind": p.kind, "model": p.model_id}

    return TestClient(app)


def bearer(t):
    return {"Authorization": f"Bearer {t}"}


def test_valid_token(client):
    r = client.get("/user", headers=bearer(mint("abc")))
    assert r.status_code == 200 and r.json() == {"owner": "abc", "kind": "user"}


@pytest.mark.parametrize("token,detail", [
    (mint(exp_in=-10), "expired"),
    (mint(secret="x" * 40), "Invalid"),
    (mint(aud="other"), "Invalid"),
    (mint(drop=("sub",)), "Invalid"),
    (mint(sub=""), "Invalid"),
    (mint(sub="x" * 500), "Invalid"),
    (mint(drop=("exp",)), "Invalid"),
    ("garbage", "Invalid"),
    ("a.b.c", "Invalid"),
])
def test_bad_tokens_rejected(client, token, detail):
    r = client.get("/user", headers=bearer(token))
    assert r.status_code == 401 and detail in r.json()["detail"]
    assert r.headers["www-authenticate"] == "Bearer"


def test_alg_none_is_rejected(client):
    def b64(d):
        return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
    forged = b64({"alg": "none", "typ": "JWT"}) + "." + b64({"sub": "admin", "aud": "authenticated", "exp": int(time.time()) + 999}) + "."
    assert client.get("/user", headers=bearer(forged)).status_code == 401


def test_missing_or_malformed_header(client):
    assert client.get("/user").status_code == 401
    assert client.get("/user", headers={"Authorization": "Basic abc"}).status_code == 401
    assert client.get("/user", headers={"Authorization": "Bearer"}).status_code == 401
    assert client.get("/user", headers={"Authorization": "Bearer   "}).status_code == 401


def test_fails_closed_when_not_configured(client, monkeypatch):
    monkeypatch.delenv("SUPABASE_JWT_SECRET")
    r = client.get("/user", headers=bearer(mint()))
    assert r.status_code == 503
    assert any("rejected" in p for p in auth.config_problems())


def test_disabled_mode_is_explicit_only(client, monkeypatch):
    monkeypatch.setenv("AUTH_MODE", "disabled")
    assert client.get("/user").json() == {"owner": auth.LOCAL_DEV_OWNER, "kind": "user"}
    assert any("disabled" in p for p in auth.config_problems())
    for junk in ("", "false", "off", "DISABLE", "0"):  # anything but "disabled" keeps auth on
        monkeypatch.setenv("AUTH_MODE", junk)
        assert client.get("/user").status_code == 401, junk


def test_custom_audience(client, monkeypatch):
    monkeypatch.setenv("SUPABASE_JWT_AUDIENCE", "my-aud")
    assert client.get("/user", headers=bearer(mint(aud="my-aud"))).status_code == 200
    assert client.get("/user", headers=bearer(mint())).status_code == 401


# ── asymmetric (JWKS) path ───────────────────────────────────────────────────

class _FakeJWKS:
    def __init__(self, public_key):
        self.public_key = public_key

    def get_signing_key_from_jwt(self, token):
        class K:
            key = self.public_key
        return K()


@pytest.fixture()
def rsa_keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def test_jwks_token_valid_and_issuer_pinned(client, monkeypatch, rsa_keys):
    monkeypatch.setenv("SUPABASE_URL", URL)
    monkeypatch.setattr(auth, "_jwks_client", lambda url: _FakeJWKS(rsa_keys.public_key()))
    good = mint(secret=rsa_keys, alg="RS256", iss=ISS)
    assert client.get("/user", headers=bearer(good)).status_code == 200
    # wrong issuer, missing issuer, wrong signing key
    assert client.get("/user", headers=bearer(mint(secret=rsa_keys, alg="RS256", iss="https://evil.example/auth/v1"))).status_code == 401
    assert client.get("/user", headers=bearer(mint(secret=rsa_keys, alg="RS256"))).status_code == 401
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert client.get("/user", headers=bearer(mint(secret=other, alg="RS256", iss=ISS))).status_code == 401


def test_algorithm_confusion_blocked(client, monkeypatch, rsa_keys):
    # Only JWKS configured: an HS256 token must not be accepted, whatever it is signed with.
    monkeypatch.delenv("SUPABASE_JWT_SECRET")
    monkeypatch.setenv("SUPABASE_URL", URL)
    monkeypatch.setattr(auth, "_jwks_client", lambda url: _FakeJWKS(rsa_keys.public_key()))
    assert client.get("/user", headers=bearer(mint(iss=ISS))).status_code == 401
    # Only the HS256 secret configured: an RS256 token is rejected without any key lookup.
    monkeypatch.delenv("SUPABASE_URL")
    monkeypatch.setenv("SUPABASE_JWT_SECRET", SECRET)
    assert client.get("/user", headers=bearer(mint(secret=rsa_keys, alg="RS256"))).status_code == 401


def test_jwks_outage_is_503_not_a_pass(client, monkeypatch):
    from jwt.exceptions import PyJWKClientConnectionError

    class Down:
        def get_signing_key_from_jwt(self, token):
            raise PyJWKClientConnectionError("down")

    monkeypatch.setenv("SUPABASE_URL", URL)
    monkeypatch.setattr(auth, "_jwks_client", lambda url: Down())
    k = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert client.get("/user", headers=bearer(mint(secret=k, alg="RS256", iss=ISS))).status_code == 503


# ── API keys ─────────────────────────────────────────────────────────────────

def test_api_key_principal_and_scope(client):
    store = client.app.state.store
    m = store.create_model("owner-1", "m", "classification", "y")
    _, plain = store.create_api_key("owner-1", m["id"], "k")

    r = client.get("/any", headers={"X-API-Key": plain})
    assert r.status_code == 200 and r.json() == {"owner": "owner-1", "kind": "api_key", "model": m["id"]}
    assert store.list_api_keys("owner-1", m["id"])[0]["last_used_at"] is not None
    # API keys can't reach user-only endpoints
    assert client.get("/user", headers={"X-API-Key": plain}).status_code == 401
    # bad / revoked / missing
    assert client.get("/any", headers={"X-API-Key": plain + "x"}).status_code == 401
    assert client.get("/any").status_code == 401
    store.revoke_api_key("owner-1", store.list_api_keys("owner-1", m["id"])[0]["id"])
    assert client.get("/any", headers={"X-API-Key": plain}).status_code == 401


def test_bad_bearer_does_not_fall_back_to_api_key(client):
    store = client.app.state.store
    m = store.create_model("owner-1", "m", "classification", "y")
    _, plain = store.create_api_key("owner-1", m["id"], "k")
    r = client.get("/any", headers={**bearer("garbage"), "X-API-Key": plain})
    assert r.status_code == 401
    # a valid token wins over the key
    r = client.get("/any", headers={**bearer(mint("user-9")), "X-API-Key": plain})
    assert r.json()["owner"] == "user-9" and r.json()["kind"] == "user"
