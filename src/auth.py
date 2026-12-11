"""
Authentication for the engine.

Two kinds of caller:
- a signed-in *user*  -> `Authorization: Bearer <Supabase access token>`; may manage everything they own.
- an *API key*        -> `X-API-Key: ask_...`; bound to ONE model; may only run predictions on it.

Configuration is read from the environment on every call (so it can be changed in tests):
- AUTH_MODE                 "required" (default) or "disabled". "disabled" is for local development only.
                            Any other value is treated as "required" (fail closed).
- SUPABASE_JWT_SECRET       HS256 secret of the Supabase project (legacy signing).
- SUPABASE_URL              e.g. https://abcd.supabase.co. Enables RS256/ES256 verification through the project's JWKS
                            and pins the token issuer to "<SUPABASE_URL>/auth/v1".
- SUPABASE_JWT_AUDIENCE     default "authenticated".

If auth is required but no verification key is configured, every request gets 503 (never a free pass).
"""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from typing import Any, Dict, Optional

import jwt
from fastapi import HTTPException, Request
from jwt import PyJWKClient
from jwt.exceptions import PyJWKClientConnectionError, PyJWKClientError

from src.monitoring.logger import get_logger

logger = get_logger(__name__)

LOCAL_DEV_OWNER = "local-dev"
MAX_SUB_LEN = 128
ASYMMETRIC_ALGS = ("RS256", "ES256")


@dataclass(frozen=True)
class Principal:
    owner_id: str
    kind: str  # "user" | "api_key"
    model_id: Optional[str] = None  # set for API keys
    key_id: Optional[str] = None


# ── configuration ────────────────────────────────────────────────────────────

def auth_mode() -> str:
    return "disabled" if os.getenv("AUTH_MODE", "required").strip().lower() == "disabled" else "required"


def config_problems() -> list[str]:
    """Human-readable startup warnings about the auth setup."""
    if auth_mode() == "disabled":
        return ["AUTH_MODE=disabled: ALL requests are treated as one local user. Never use this in production."]
    if not os.getenv("SUPABASE_JWT_SECRET") and not os.getenv("SUPABASE_URL"):
        return ["Auth is required but neither SUPABASE_JWT_SECRET nor SUPABASE_URL is set: "
                "every request will be rejected with 503 until one is configured."]
    return []


_jwks_lock = threading.Lock()
_jwks_clients: Dict[str, PyJWKClient] = {}


def _jwks_client(supabase_url: str) -> PyJWKClient:
    url = supabase_url.rstrip("/") + "/auth/v1/.well-known/jwks.json"
    with _jwks_lock:
        if url not in _jwks_clients:
            _jwks_clients[url] = PyJWKClient(url, cache_keys=True, lifespan=3600, timeout=5)
        return _jwks_clients[url]


# ── token verification ───────────────────────────────────────────────────────

def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=401, detail=detail, headers={"WWW-Authenticate": "Bearer"})


def verify_token(token: str) -> Dict[str, Any]:
    """Returns the verified claims of a Supabase access token or raises HTTPException (401/503)."""
    secret = os.getenv("SUPABASE_JWT_SECRET") or None
    supabase_url = (os.getenv("SUPABASE_URL") or "").strip() or None
    if not secret and not supabase_url:
        raise HTTPException(status_code=503, detail="Authentication is not configured on this server.")

    try:
        alg = jwt.get_unverified_header(token).get("alg")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid token.")

    # Exactly one algorithm is allowed per token, chosen by which key we hold, never by the token alone.
    if alg == "HS256" and secret:
        key: Any = secret
    elif alg in ASYMMETRIC_ALGS and supabase_url:
        try:
            key = _jwks_client(supabase_url).get_signing_key_from_jwt(token).key
        except PyJWKClientConnectionError as e:
            logger.error(f"JWKS fetch failed: {e}")
            raise HTTPException(status_code=503, detail="Could not reach the identity provider to verify the token.")
        except (PyJWKClientError, jwt.PyJWTError):
            raise _unauthorized("Invalid token.")
    else:
        raise _unauthorized("Invalid token.")

    options = {"require": ["exp", "sub"], "verify_signature": True, "verify_exp": True, "verify_aud": True}
    kwargs: Dict[str, Any] = {"audience": os.getenv("SUPABASE_JWT_AUDIENCE", "authenticated")}
    if supabase_url:
        kwargs["issuer"] = supabase_url.rstrip("/") + "/auth/v1"
        options["verify_iss"] = True
    try:
        claims = jwt.decode(token, key, algorithms=[alg], options=options, **kwargs)
    except jwt.ExpiredSignatureError:
        raise _unauthorized("Token expired.")
    except jwt.PyJWTError:
        raise _unauthorized("Invalid token.")

    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub.strip() or len(sub) > MAX_SUB_LEN:
        raise _unauthorized("Invalid token.")
    return claims


# ── FastAPI dependencies ─────────────────────────────────────────────────────

def _bearer(request: Request) -> Optional[str]:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, value = header.partition(" ")
    if scheme.lower() != "bearer" or not value.strip():
        raise _unauthorized("Malformed Authorization header.")
    return value.strip()


def require_user(request: Request) -> Principal:
    """A signed-in user. API keys are not accepted here."""
    if auth_mode() == "disabled":
        return Principal(owner_id=LOCAL_DEV_OWNER, kind="user")
    token = _bearer(request)
    if token is None:
        raise _unauthorized("Sign in required.")
    claims = verify_token(token)
    return Principal(owner_id=claims["sub"], kind="user")


def require_principal(request: Request) -> Principal:
    """A signed-in user OR an API key (for prediction endpoints)."""
    if auth_mode() == "disabled":
        return Principal(owner_id=LOCAL_DEV_OWNER, kind="user")
    token = _bearer(request)
    if token is not None:  # a presented bearer token must be valid; never fall through to the API key
        return Principal(owner_id=verify_token(token)["sub"], kind="user")
    api_key = request.headers.get("x-api-key")
    if api_key:
        rec = request.app.state.store.find_api_key(api_key.strip())
        if rec is None:
            raise HTTPException(status_code=401, detail="Invalid API key.")
        request.app.state.store.touch_api_key(rec["id"])
        return Principal(owner_id=rec["owner_id"], kind="api_key", model_id=rec["model_id"], key_id=rec["id"])
    raise _unauthorized("Sign in or provide an API key.")
