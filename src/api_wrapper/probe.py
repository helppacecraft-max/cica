"""`api-wrapper probe`: make ONE real GET to the upstream with the project's configured credentials and
report what came back -- without ever printing a value.

Use it to (1) find out which authentication the upstream accepts, (2) see the JSON structure (key names,
types) so you can set ``path_template`` / ``response_root`` correctly, (3) optionally save the raw
response as a sample for ``validate --samples`` / ``contract-test`` (``--save`` writes REAL DATA to disk).
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

import httpx

from .engine.auth import build_auth
from .engine.token import TokenError, apply_token, build_token_request, parse_token_response
from .settings import ProjectEnv, load_project_env, mask_url


def outline(v: Any, depth: int = 0, max_depth: int = 4, max_keys: int = 60, indent: str = "") -> list[str]:
    """Key names and value TYPES only -- never values."""
    lines: list[str] = []
    if isinstance(v, dict):
        for i, (k, x) in enumerate(v.items()):
            if i >= max_keys:
                lines.append(f"{indent}... ({len(v) - max_keys} more keys)")
                break
            if isinstance(x, (dict, list)) and depth < max_depth:
                kind = f"object ({len(x)} keys)" if isinstance(x, dict) else f"array ({len(x)} items)"
                lines.append(f"{indent}{k}: {kind}")
                lines += outline(x if isinstance(x, dict) else (x[0] if x else None), depth + 1, max_depth, max_keys, indent + "    ")
            else:
                lines.append(f"{indent}{k}: {type(x).__name__}")
    elif isinstance(v, list) and v:
        lines += outline(v[0], depth + 1, max_depth, max_keys, indent)
    return lines


def _login(c: httpx.Client, env: ProjectEnv, out: Callable[[str], None]):
    """Step 1 of token auth: call the login endpoint. Returns (headers, params) that carry the token, or None."""
    req = build_token_request(env)
    out(f"Step 1/2 - login: {req.method} {mask_url(req.url)}  credentials={env.token_credentials}"
        f"  body fields={sorted(req.json_body) if req.json_body else 'none'} (values hidden)")
    try:
        resp = c.request(req.method, req.url, json=req.json_body, headers=req.headers,
                         auth=httpx.BasicAuth(*req.basic) if req.basic else None)
    except httpx.TimeoutException:
        out("RESULT: the login call timed out -- host reachable? wrong AUTH_TOKEN_URL host/port?")
        return None
    except httpx.TransportError as e:
        out(f"RESULT: the login call could not connect ({type(e).__name__}) -- check BASE_URL / AUTH_TOKEN_URL, VPN, TLS (CA_BUNDLE)")
        return None
    out(f"        login answered HTTP {resp.status_code}")
    try:
        result = parse_token_response(env, resp.status_code, resp.text)
    except TokenError as e:
        out(f"RESULT: login failed ({e.code}).")
        hints = {
            "token_http_401": "Credentials rejected. Check USERNAME / PASSWORD, and whether they belong in an HTTP Basic header "
                              "(AUTH_TOKEN_CREDENTIALS=basic) or in the JSON body (=body, with AUTH_TOKEN_USER_FIELD / _PASS_FIELD).",
            "token_http_403": "Credentials accepted but not allowed, or a required body field/header is missing or wrong (AUTH_TOKEN_BODY, HEADERS).",
            "token_http_400": "The server rejected the login request body. Check AUTH_TOKEN_BODY (field names and values).",
            "token_http_415": "The server did not like the body format. Check AUTH_TOKEN_BODY and AUTH_TOKEN_METHOD.",
            "token_http_422": "The server rejected the login request body. Check AUTH_TOKEN_BODY (field names and values).",
            "token_http_404": "Login URL not found. Check AUTH_TOKEN_URL (a path starting with '/', relative to BASE_URL).",
            "token_http_405": "Wrong method for the login URL. Check AUTH_TOKEN_METHOD.",
            "token_invalid_response": "The login answered, but not with something usable as a token (not JSON, or an HTML page?).",
        }
        if e.code == "token_not_found_in_response":
            try:
                keys = outline(json.loads(resp.text))
            except ValueError:
                keys = []
            out("  The login worked but I could not find the token field. Set AUTH_TOKEN_PATH to the JSONPath of the token.")
            out("  Response structure (names and types only):")
            for line in keys or ["(not JSON)"]:
                out("    " + line)
        else:
            out("  " + hints.get(e.code, "Unexpected answer from the login endpoint."))
        return None
    life = f"valid for about {int(result.ttl_s)} s" if result.ttl_s else "lifetime unknown (the wrapper logs in again whenever the API rejects it)"
    out(f"        token received, {life}. It is NOT printed.")
    h, q = apply_token(env, result.token)
    where = f"query parameter '{env.token_apply_query}'" if env.token_apply_query else f"header '{env.token_apply_header}' (prefix {env.token_apply_prefix!r})"
    out(f"Step 2/2 - API call, token sent as {where}")
    return h, q


def run_probe(
    project: str,
    path: str,
    environ: dict[str, str],
    save: str | None = None,
    transport: httpx.BaseTransport | None = None,
    out: Callable[[str], None] = print,
) -> int:
    env: ProjectEnv = load_project_env(project, environ)
    probs = [p for p in env.problems() if not (transport is not None and p == "base URL not configured")]
    if probs:
        out("Cannot probe -- fix the configuration first:")
        for p in probs:
            out(f"  - {p}")
        return 1
    if not path.startswith("/") or "://" in path:
        out("--path must be a path starting with '/', e.g. /RestServices/core/api/v1/Claims/<ID>/Inquiry/Summary")
        return 1

    auth, headers, params = build_auth(env)
    out(f"Probing project '{project}'  auth={env.auth}  extra_headers={sorted(env.extra_headers) or 'none'}")
    t0 = time.perf_counter()
    try:
        with httpx.Client(
            base_url=env.base_url or "http://upstream.invalid", auth=auth, headers={"Accept": "application/json", **headers},
            params=params or None, timeout=env.timeout_s, verify=env.verify, transport=transport,
        ) as c:
            call_headers: dict[str, str] = {}
            if env.auth == "token":
                step = _login(c, env, out)
                if step is None:
                    return 1
                call_headers, call_params = step
                t0 = time.perf_counter()
                r = c.get(path, headers=call_headers, params=call_params or None)
            else:
                r = c.get(path)
    except httpx.TimeoutException:
        out("RESULT: timeout -- host reachable? firewall / VPN / wrong port?")
        return 1
    except httpx.TransportError as e:
        out(f"RESULT: connection error ({type(e).__name__}) -- wrong host/port, TLS problem (see UPSTREAM_<P>_CA_BUNDLE), or VPN?")
        return 1
    ms = int((time.perf_counter() - t0) * 1000)
    out(f"HTTP {r.status_code} in {ms} ms   content-type: {r.headers.get('content-type', '-')}")

    if r.status_code in (401, 403):
        wa = r.headers.get("www-authenticate")
        out(f"RESULT: credentials rejected.{'  Server says www-authenticate: ' + wa if wa else ''}")
        out("  Hints: 'Basic' -> AUTH=basic | 'Bearer' -> AUTH=bearer | an 'X-...-Key' header name in the docs/Postman -> AUTH=header "
            "with UPSTREAM_<P>_AUTH_HEADER_NAME. Compare with a request that works in Postman/browser dev tools (Headers tab).")
        out("  403 with valid credentials can also mean the account lacks permission for this endpoint, or a required extra header "
            "(e.g. tenant/application id) is missing -> UPSTREAM_<P>_HEADERS.")
        return 1
    if r.status_code == 404:
        out("RESULT: authenticated OK (or auth not enforced) but this path/ID does not exist -- check the path and claim ID.")
        return 1
    if not (200 <= r.status_code < 300):
        out(f"RESULT: unexpected status {r.status_code}.")
        return 1
    try:
        body = r.json()
    except ValueError:
        out(f"RESULT: HTTP OK but the body is not JSON ({len(r.content)} bytes) -- wrong URL or an HTML login page?")
        return 1
    out("RESULT: OK -- authenticated and JSON received.")
    out("Structure (names and types only, no values):")
    for line in outline(body) or ["(empty or scalar JSON)"]:
        out("  " + line)
    if save:
        p = Path(save)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps(body, indent=2, ensure_ascii=False), encoding="utf-8")
        out(f"Saved the RAW response to {p}  <-- contains real data: sanitise PHI before sharing or committing.")
    return 0
