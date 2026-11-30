"""Login-then-use-token authentication.

Three small pieces, deliberately separate so each is easy to test:

* ``build_token_request``  -- what to send to the login endpoint (pure)
* ``parse_token_response`` -- how to pull the token (and its lifetime) out of the answer (pure)
* ``TokenProvider``        -- caches the token, logs in again when it expires or is rejected, and makes
                              concurrent callers share ONE login (single-flight)

The token, the login body and the credentials are secrets: they are never logged, never put into an
error message and never returned to callers. Failures are reported as short codes (``token_http_401`` ...).
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

import httpx

from ..settings import ProjectEnv, bad_header
from .extract import find

# Top-level keys auto-detected as "the token" when AUTH_TOKEN_PATH is not set (compared case-insensitively).
KNOWN_TOKEN_KEYS = ("access_token", "accesstoken", "token", "id_token", "idtoken", "jwt", "bearertoken", "authtoken")
KNOWN_TTL_KEYS = ("expires_in", "expiresin")
MAX_PLAIN_TOKEN_CHARS = 8192
# A plain-text answer is only taken as a token if it looks like one (base64 / JWT / opaque id) -- never an HTML page or an error text.
_PLAIN_TOKEN = re.compile(r"[A-Za-z0-9._~+/=:\-]+")


class TokenError(Exception):
    """``code`` is a short, value-free identifier such as ``token_http_401``."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass
class TokenRequest:
    method: str
    url: str
    headers: dict[str, str]
    json_body: dict[str, Any] | None
    basic: tuple[str, str] | None


@dataclass
class TokenResult:
    token: str
    ttl_s: float | None


def build_token_request(env: ProjectEnv) -> TokenRequest:
    body = copy.deepcopy(env.token_body)
    basic: tuple[str, str] | None = None
    if env.token_credentials == "basic":
        basic = (env.username or "", env.password or "")
    elif env.token_credentials == "body":
        body[env.token_user_field] = env.username
        body[env.token_pass_field] = env.password
    return TokenRequest(
        method=env.token_method,
        url=env.token_url or "",
        headers={"Accept": "application/json"},
        json_body=body if (body or env.token_body) else None,
        basic=basic,
    )


def _number(v: Any) -> float | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)) and v > 0:
        return float(v)
    if isinstance(v, str):
        try:
            f = float(v.strip())
            return f if f > 0 else None
        except ValueError:
            return None
    return None


def parse_token_response(env: ProjectEnv, status: int, text: str) -> TokenResult:
    if not 200 <= status < 300:
        raise TokenError(f"token_http_{status}")
    try:
        data: Any = json.loads(text)
    except ValueError:
        data = None

    token: Any = None
    if data is None:
        plain = text.strip().strip("\"'")
        if env.token_path is None and plain and len(plain) <= MAX_PLAIN_TOKEN_CHARS and _PLAIN_TOKEN.fullmatch(plain):
            token = plain  # the whole body is the token (some services answer with plain text)
        else:
            raise TokenError("token_invalid_response")
    elif env.token_path:
        matches = find(env.token_path, data)
        token = matches[0] if len(matches) == 1 else None
    elif isinstance(data, str):
        token = data
    elif isinstance(data, dict):
        found = [v for k, v in data.items() if k.lower() in KNOWN_TOKEN_KEYS and isinstance(v, str) and v.strip()]
        token = found[0] if len(found) == 1 else None  # none or several -> ask the operator to set AUTH_TOKEN_PATH

    if not isinstance(token, str) or not token.strip():
        raise TokenError("token_not_found_in_response")
    token = token.strip()
    # an upstream-supplied value goes into a header: refuse anything that could inject another header
    if not env.token_apply_query and bad_header(env.token_apply_header, env.token_apply_prefix + token):
        raise TokenError("token_invalid_response")

    ttl = env.token_ttl_s
    if ttl is None and data is not None:
        if env.token_expires_path:
            m = find(env.token_expires_path, data)
            ttl = _number(m[0]) if len(m) == 1 else None
        elif isinstance(data, dict):
            ttl = next((_number(v) for k, v in data.items() if k.lower() in KNOWN_TTL_KEYS and _number(v)), None)
    return TokenResult(token, ttl)


def apply_token(env: ProjectEnv, token: str) -> tuple[dict[str, str], dict[str, str]]:
    """-> (headers, query params) that carry the token on an API call."""
    if env.token_apply_query:
        return {}, {env.token_apply_query: token}
    return {env.token_apply_header: env.token_apply_prefix + token}, {}


Send = Callable[[TokenRequest], Awaitable[httpx.Response]]


class TokenProvider:
    def __init__(self, env: ProjectEnv, send: Send, clock: Callable[[], float] = time.monotonic):
        self._env = env
        self._send = send
        self._clock = clock
        self._token: str | None = None
        self._expires_at: float | None = None
        self._lock = asyncio.Lock()
        self.fetch_count = 0  # how many logins were made (diagnostics / tests; not secret)

    def _fresh(self) -> bool:
        return self._token is not None and (self._expires_at is None or self._clock() < self._expires_at)

    async def get(self) -> str:
        if self._fresh():
            return self._token  # type: ignore[return-value]
        async with self._lock:
            if not self._fresh():  # someone else may have logged in while we waited for the lock
                await self._login()
        return self._token  # type: ignore[return-value]

    async def refresh(self, stale: str | None) -> None:
        """The upstream rejected ``stale``. Log in again -- unless another caller already did."""
        async with self._lock:
            if self._token is not None and self._token != stale and self._fresh():
                return
            await self._login()

    def apply(self, token: str) -> tuple[dict[str, str], dict[str, str]]:
        return apply_token(self._env, token)

    async def _login(self) -> None:
        req = build_token_request(self._env)
        attempts = 0
        while True:
            attempts += 1
            try:
                resp = await self._send(req)
            except httpx.TimeoutException:
                err = TokenError("token_timeout")
            except httpx.TransportError:
                err = TokenError("token_connect_error")
            else:
                if resp.status_code < 500:
                    result = parse_token_response(self._env, resp.status_code, resp.text)  # raises TokenError
                    self._token = result.token
                    if result.ttl_s:
                        # refresh a little BEFORE expiry (10% of the lifetime, at most 30 s)
                        self._expires_at = self._clock() + result.ttl_s - min(30.0, result.ttl_s * 0.1)
                    else:
                        self._expires_at = None  # unknown lifetime: reused until the upstream rejects it
                    self.fetch_count += 1
                    return
                err = TokenError(f"token_http_{resp.status_code}")
            if attempts > self._env.retries:
                self._token = None
                raise err
            await asyncio.sleep(self._env.backoff_s * (2 ** (attempts - 1)))
