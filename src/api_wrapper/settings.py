"""Deployment settings come from environment variables -- never from the mapping YAML.

Per project (``<P>`` = project name upper-cased, non-alphanumerics -> ``_``):

    UPSTREAM_<P>_BASE_URL          required, e.g. https://upstream-host:10408

  How the wrapper authenticates TO the upstream (pick one mode):
    UPSTREAM_<P>_AUTH              none (default) | basic | bearer | header | query
      basic   : UPSTREAM_<P>_USERNAME, UPSTREAM_<P>_PASSWORD
      bearer  : UPSTREAM_<P>_TOKEN                          -> Authorization: Bearer <token>
      header  : UPSTREAM_<P>_AUTH_HEADER_NAME  (default X-API-Key)
                UPSTREAM_<P>_AUTH_HEADER_VALUE (secret)
                UPSTREAM_<P>_AUTH_HEADER_PREFIX (optional, e.g. "Token " or "ApiKey ")
      query   : UPSTREAM_<P>_AUTH_QUERY_NAME, UPSTREAM_<P>_AUTH_QUERY_VALUE   -> ?name=value on every call
      token   : LOG IN FIRST, then send the token it returns (and log in again when it expires / is rejected):
                UPSTREAM_<P>_AUTH_TOKEN_URL          path (starts with /) or full URL of the login call   [required]
                UPSTREAM_<P>_AUTH_TOKEN_METHOD       POST (default) | GET
                UPSTREAM_<P>_AUTH_TOKEN_BODY         JSON object sent as the login body (field values may be secret)
                UPSTREAM_<P>_AUTH_TOKEN_CREDENTIALS  how USERNAME / PASSWORD are sent on the login call:
                                                     basic (default, HTTP Basic) | body (as JSON fields) | none
                UPSTREAM_<P>_AUTH_TOKEN_USER_FIELD / _PASS_FIELD   body field names for "body" mode (username / password)
                UPSTREAM_<P>_AUTH_TOKEN_PATH         JSONPath of the token in the login response (default: auto-detect)
                UPSTREAM_<P>_AUTH_TOKEN_EXPIRES_PATH JSONPath of the lifetime in seconds (default: expires_in if present)
                UPSTREAM_<P>_AUTH_TOKEN_TTL_S        fixed lifetime in seconds (overrides the above)
                UPSTREAM_<P>_AUTH_TOKEN_APPLY_HEADER header that carries the token (default Authorization)
                UPSTREAM_<P>_AUTH_TOKEN_APPLY_PREFIX text before the token (default "Bearer "; set empty for none)
                UPSTREAM_<P>_AUTH_TOKEN_APPLY_QUERY  send the token as this query parameter instead of a header
    UPSTREAM_<P>_HEADERS           optional, ANY mode: JSON object of extra headers, e.g.
                                 {"X-Tenant": "acme", "X-Client-Id": "wrapper"}

  Connection:
    UPSTREAM_<P>_VERIFY_TLS        true (default) | false
    UPSTREAM_<P>_CA_BUNDLE         path to a CA bundle (overrides VERIFY_TLS)
    UPSTREAM_<P>_TIMEOUT_S         default 15
    UPSTREAM_<P>_RETRIES           default 2   (timeouts / connection errors / 5xx only)
    UPSTREAM_<P>_MAX_CONCURRENCY   default 8   (parallel upstream calls per project)

  Protecting the WRAPPER's own API (inbound, unrelated to the above):
    WRAPPER_API_KEY_<P>   if set, callers must send  X-API-Key

Global:  WRAPPER_CONFIG_DIR, WRAPPER_ADMIN_KEY, WRAPPER_PLUGINS
Secrets are never logged and never appear in /readyz or error responses.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

_HEADER_NAME = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
_FORBIDDEN_HEADERS = {"host", "content-length", "transfer-encoding", "connection"}


def bad_header(name: str, value: str) -> str | None:
    """Return a problem description (never containing the value) or None."""
    if not _HEADER_NAME.match(name or ""):
        return f"invalid header name {name!r}"
    if name.lower() in _FORBIDDEN_HEADERS:
        return f"header {name!r} may not be set"
    if any(c in value for c in "\r\n\x00"):
        return f"value of header {name!r} contains control characters"
    return None


def mask_url(url: str) -> str:
    """Hide credentials embedded in a URL (https://user:pass@host -> https://***@host)."""
    return re.sub(r"(://)[^/@\s]*@", r"\1***@", url)


def env_key(project: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "_", project).upper()


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in ("1", "true", "yes", "y", "on")


@dataclass(frozen=True)
class ProjectEnv:
    base_url: str | None
    auth: str = "none"
    username: str | None = None
    password: str | None = None
    token: str | None = None
    verify: bool | str = True
    timeout_s: float = 15.0
    retries: int = 2
    backoff_s: float = 0.2
    max_concurrency: int = 8
    api_key: str | None = None
    auth_header_name: str = "X-API-Key"
    auth_header_value: str | None = None
    auth_header_prefix: str = ""
    auth_query_name: str | None = None
    auth_query_value: str | None = None
    extra_headers: dict[str, str] = field(default_factory=dict)
    config_errors: tuple[str, ...] = ()
    # --- auth = token (login first, then use the returned token) ---
    token_url: str | None = None
    token_method: str = "POST"
    token_body: dict[str, Any] = field(default_factory=dict)
    token_credentials: str = "basic"
    token_user_field: str = "username"
    token_pass_field: str = "password"
    token_path: str | None = None
    token_expires_path: str | None = None
    token_ttl_s: float | None = None
    token_apply_header: str = "Authorization"
    token_apply_prefix: str = "Bearer "
    token_apply_query: str | None = None

    def problems(self) -> list[str]:
        """Why this project cannot call the upstream yet. Never includes secret values."""
        out = list(self.config_errors)
        if not self.base_url:
            out.append("base URL not configured")
        if self.auth not in ("none", "basic", "bearer", "header", "query", "token"):
            out.append(f"unknown auth type {self.auth!r} (use none, basic, bearer, header, query or token)")
        if self.auth == "basic" and not (self.username and self.password):
            out.append("basic auth needs username and password")
        if self.auth == "bearer" and not self.token:
            out.append("bearer auth needs a token")
        if self.auth == "header":
            if not self.auth_header_value:
                out.append("header auth needs UPSTREAM_<P>_AUTH_HEADER_VALUE")
            elif (p := bad_header(self.auth_header_name, self.auth_header_prefix + self.auth_header_value)):
                out.append(p)
        if self.auth == "query" and not (self.auth_query_name and self.auth_query_value):
            out.append("query auth needs UPSTREAM_<P>_AUTH_QUERY_NAME and UPSTREAM_<P>_AUTH_QUERY_VALUE")
        if self.auth == "bearer" and self.token and (p := bad_header("Authorization", self.token)):
            out.append(p)
        if self.auth == "token":
            out += self._token_problems()
        reserved = {"authorization"} if self.auth in ("basic", "bearer") else set()
        if self.auth == "header":
            reserved.add(self.auth_header_name.lower())
        if self.auth == "token" and not self.token_apply_query:
            reserved.add(self.token_apply_header.lower())
        for n, v in self.extra_headers.items():
            if (p := bad_header(n, v)):
                out.append(p)
            elif n.lower() in reserved:
                out.append(f"extra header {n!r} conflicts with the {self.auth} auth header")
        return out

    def _token_problems(self) -> list[str]:
        from .engine.extract import compile_path  # local import: engine depends on settings

        out: list[str] = []
        if not self.token_url:
            out.append("token auth needs UPSTREAM_<P>_AUTH_TOKEN_URL (the login endpoint)")
        elif not (self.token_url.startswith("/") or re.match(r"^https?://", self.token_url)):
            out.append("AUTH_TOKEN_URL must be a path starting with '/' (relative to the base URL) or a full http(s) URL")
        if self.token_method not in ("POST", "GET"):
            out.append(f"AUTH_TOKEN_METHOD must be POST or GET, not {self.token_method!r}")
        if self.token_credentials not in ("basic", "body", "none"):
            out.append(f"AUTH_TOKEN_CREDENTIALS must be basic, body or none, not {self.token_credentials!r}")
        if self.token_credentials in ("basic", "body") and not (self.username and self.password):
            out.append(f"token auth with credentials={self.token_credentials} needs USERNAME and PASSWORD")
        if self.token_credentials == "body" and not (self.token_user_field and self.token_pass_field):
            out.append("credentials=body needs AUTH_TOKEN_USER_FIELD and AUTH_TOKEN_PASS_FIELD")
        for label, expr in (("AUTH_TOKEN_PATH", self.token_path), ("AUTH_TOKEN_EXPIRES_PATH", self.token_expires_path)):
            if expr:
                try:
                    compile_path(expr)
                except Exception:
                    out.append(f"{label} is not a valid JSONPath")
        if self.token_apply_query:
            if not re.match(r"^[A-Za-z0-9_.\-]+$", self.token_apply_query):
                out.append("AUTH_TOKEN_APPLY_QUERY is not a valid parameter name")
        elif (p := bad_header(self.token_apply_header, self.token_apply_prefix)):
            out.append(p)
        return out


def load_project_env(project: str, environ: dict[str, str]) -> ProjectEnv:
    k = env_key(project)
    g = lambda suffix: environ.get(f"UPSTREAM_{k}_{suffix}")  # noqa: E731
    errors: list[str] = []
    extra: dict[str, str] = {}
    if g("HEADERS"):
        try:
            parsed = json.loads(g("HEADERS"))  # type: ignore[arg-type]
            if not isinstance(parsed, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
                raise ValueError
            extra = parsed
        except ValueError:
            errors.append(f"UPSTREAM_{k}_HEADERS must be a JSON object of string keys and string values")
    token_body: dict[str, Any] = {}
    if g("AUTH_TOKEN_BODY"):
        try:
            parsed_body = json.loads(g("AUTH_TOKEN_BODY"))  # type: ignore[arg-type]
            if not isinstance(parsed_body, dict):
                raise ValueError
            token_body = parsed_body
        except ValueError:
            errors.append(f"UPSTREAM_{k}_AUTH_TOKEN_BODY must be a JSON object")  # never echo the content: it may hold secrets
    ttl: float | None = None
    if g("AUTH_TOKEN_TTL_S"):
        try:
            ttl = float(g("AUTH_TOKEN_TTL_S"))  # type: ignore[arg-type]
            if ttl <= 0:
                raise ValueError
        except ValueError:
            ttl = None
            errors.append(f"UPSTREAM_{k}_AUTH_TOKEN_TTL_S must be a positive number of seconds")
    prefix = g("AUTH_TOKEN_APPLY_PREFIX")  # unset -> "Bearer ", set-but-empty -> no prefix
    verify: bool | str = _bool(g("VERIFY_TLS"), True)
    if g("CA_BUNDLE"):
        verify = g("CA_BUNDLE")  # type: ignore[assignment]
    return ProjectEnv(
        base_url=(g("BASE_URL") or "").rstrip("/") or None,
        auth=(g("AUTH") or "none").lower(),
        username=g("USERNAME"),
        password=g("PASSWORD"),
        token=g("TOKEN"),
        verify=verify,
        timeout_s=float(g("TIMEOUT_S") or 15),
        retries=int(g("RETRIES") or 2),
        max_concurrency=int(g("MAX_CONCURRENCY") or 8),
        api_key=environ.get(f"WRAPPER_API_KEY_{k}") or None,
        auth_header_name=g("AUTH_HEADER_NAME") or "X-API-Key",
        auth_header_value=g("AUTH_HEADER_VALUE"),
        auth_header_prefix=g("AUTH_HEADER_PREFIX") or "",
        auth_query_name=g("AUTH_QUERY_NAME"),
        auth_query_value=g("AUTH_QUERY_VALUE"),
        extra_headers=extra,
        config_errors=tuple(errors),
        token_url=g("AUTH_TOKEN_URL"),
        token_method=(g("AUTH_TOKEN_METHOD") or "POST").upper(),
        token_body=token_body,
        token_credentials=(g("AUTH_TOKEN_CREDENTIALS") or "basic").lower(),
        token_user_field=g("AUTH_TOKEN_USER_FIELD") or "username",
        token_pass_field=g("AUTH_TOKEN_PASS_FIELD") or "password",
        token_path=g("AUTH_TOKEN_PATH"),
        token_expires_path=g("AUTH_TOKEN_EXPIRES_PATH"),
        token_ttl_s=ttl,
        token_apply_header=g("AUTH_TOKEN_APPLY_HEADER") or "Authorization",
        token_apply_prefix="Bearer " if prefix is None else prefix,
        token_apply_query=g("AUTH_TOKEN_APPLY_QUERY"),
    )
