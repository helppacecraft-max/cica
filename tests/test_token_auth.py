"""Login-then-use-token authentication."""
from __future__ import annotations

import asyncio
import json
import logging

import httpx
import pytest

from api_wrapper.cli import main
from api_wrapper.config.loader import parse_config
from api_wrapper.engine.runtime import ProjectRuntime
from api_wrapper.engine.token import TokenError, build_token_request, parse_token_response
from api_wrapper.mock_upstream import create_mock_app
from api_wrapper.probe import run_probe
from api_wrapper.settings import load_project_env

LOGIN = "/RestServices/core/api/v1/security/tokens"
PASSWORD = "Pa55-SECRET-word"
TOKEN_SECRET = "TOKEN-VALUE-SECRET"
BODY = {"Region": "EU", "Identity": "ID-SECRET-77", "SignonMethod": "ldap"}


def env_vars(**kw):
    base = {
        "UPSTREAM_DEMO_BASE_URL": "http://m", "UPSTREAM_DEMO_AUTH": "token", "UPSTREAM_DEMO_AUTH_TOKEN_URL": LOGIN,
        "UPSTREAM_DEMO_USERNAME": "user1", "UPSTREAM_DEMO_PASSWORD": PASSWORD,
        "UPSTREAM_DEMO_AUTH_TOKEN_BODY": json.dumps(BODY),
    }
    base.update({f"UPSTREAM_DEMO_{k}": v for k, v in kw.items()})
    return base


def mock(demo_cfg, **token):
    cfg = {"path": LOGIN, "basic": f"user1:{PASSWORD}", "body_require": BODY, **token}
    return create_mock_app(demo_cfg, 2, token=cfg)


def runtime(demo_cfg, app, **kw):
    return ProjectRuntime(demo_cfg, load_project_env("demo", env_vars(**kw)), httpx.ASGITransport(app=app))


def enrich_all(rt, n=1):
    async def go():
        outs = [await rt.enrich({"claim_id": "CLAIM000001"}) for _ in range(n)]
        return outs
    return asyncio.run(go())


# ---- end to end against the credential-demanding mock --------------------------------------------------
def test_login_happens_once_and_the_token_is_reused_across_sources_and_requests(demo_cfg):
    app = mock(demo_cfg)
    outs = enrich_all(runtime(demo_cfg, app), n=3)
    assert all(o["complete"] for o in outs) and len(outs[0]["data"]["line"]) == 2
    assert app.state.token_logins == 1                       # 5 endpoints x 3 requests, ONE login


def test_parallel_requests_share_a_single_login(demo_cfg):
    app = mock(demo_cfg)
    rt = runtime(demo_cfg, app)

    async def go():
        return await asyncio.gather(*(rt.enrich({"claim_id": "CLAIM000001"}) for _ in range(12)))
    assert all(o["complete"] for o in asyncio.run(go()))
    assert app.state.token_logins == 1                       # single-flight: no login stampede


def test_credentials_in_the_body_instead_of_basic(demo_cfg):
    app = create_mock_app(demo_cfg, 2, token={"path": LOGIN, "body_require": {**BODY, "uid": "user1", "pwd": PASSWORD}})
    rt = runtime(demo_cfg, app, AUTH_TOKEN_CREDENTIALS="body", AUTH_TOKEN_USER_FIELD="uid", AUTH_TOKEN_PASS_FIELD="pwd",
                 AUTH_TOKEN_BODY=json.dumps(BODY))
    assert enrich_all(rt)[0]["complete"] and app.state.token_logins == 1


def test_no_credentials_mode(demo_cfg):
    app = create_mock_app(demo_cfg, 2, token={"path": LOGIN, "body_require": BODY})
    rt = runtime(demo_cfg, app, AUTH_TOKEN_CREDENTIALS="none", USERNAME="", PASSWORD="")
    assert enrich_all(rt)[0]["complete"]


@pytest.mark.parametrize("override, code", [
    ({"PASSWORD": "wrong"}, "auth_token_http_401"),
    ({"AUTH_TOKEN_BODY": json.dumps({**BODY, "Region": "WRONG"})}, "auth_token_http_400"),
    ({"AUTH_TOKEN_URL": "/no/such/login"}, "auth_token_http_404"),
])
def test_failed_login_is_reported_with_a_code_and_no_data_calls_are_made(demo_cfg, override, code):
    app = mock(demo_cfg)
    out = enrich_all(runtime(demo_cfg, app, **override))[0]
    assert out["complete"] is False
    codes = {e["code"] for e in out["errors"] if "source" in e}
    assert code in codes                                                       # the login failure is named...
    assert all(c == code or c.startswith("dependency_") for c in codes), codes   # ...dependents are merely skipped
    assert all(s == "source_failed" for s in out["field_status"]["claim"].values())
    assert app.state.token_logins == 0


def test_token_is_refreshed_when_it_expires_by_lifetime(demo_cfg):
    app = mock(demo_cfg)
    rt = runtime(demo_cfg, app, AUTH_TOKEN_TTL_S="0.3")

    async def go():
        a = await rt.enrich({"claim_id": "CLAIM000001"})
        await asyncio.sleep(0.4)
        b = await rt.enrich({"claim_id": "CLAIM000001"})
        return a, b
    a, b = asyncio.run(go())
    assert a["complete"] and b["complete"] and app.state.token_logins == 2


def test_a_rejected_token_triggers_one_relogin_and_the_call_is_retried(demo_cfg):
    app = mock(demo_cfg)
    rt = runtime(demo_cfg, app)

    async def go():
        first = await rt.enrich({"claim_id": "CLAIM000001"})
        app.state.revoke_all_tokens()                         # the server forgets every token
        second = await rt.enrich({"claim_id": "CLAIM000001"})
        return first, second
    first, second = asyncio.run(go())
    assert first["complete"] and second["complete"]
    assert app.state.token_logins == 2                        # exactly one re-login, shared by the 5 parallel calls


def test_persistent_401_does_not_loop(demo_cfg):
    logins, api_calls = [], []

    def h(req: httpx.Request):
        if req.url.path == LOGIN:
            logins.append(1)
            return httpx.Response(200, json={"token": "t"})
        api_calls.append(req.url.path)
        return httpx.Response(401)

    rt = ProjectRuntime(demo_cfg, load_project_env("demo", env_vars()), httpx.MockTransport(h))
    out = asyncio.run(rt.enrich({"claim_id": "CLAIM000001"}, fields=["claim.provider_name"]))
    assert out["complete"] is False and out["errors"][0]["code"] == "http_401"
    assert len(logins) == 2 and len(api_calls) == 2           # initial login + ONE refresh; each call tried at most twice


def test_login_retries_on_5xx_then_succeeds_and_timeout_is_reported(demo_cfg):
    state = {"n": 0}

    def flaky(req: httpx.Request):
        if req.url.path == LOGIN:
            state["n"] += 1
            return httpx.Response(503) if state["n"] < 3 else httpx.Response(200, json={"token": "t"})
        return httpx.Response(200, json={"PRPR_NAME": "x"})

    rt = ProjectRuntime(demo_cfg, load_project_env("demo", env_vars(RETRIES="2")), httpx.MockTransport(flaky))
    assert asyncio.run(rt.enrich({"claim_id": "CLAIM000001"}, fields=["claim.provider_name"]))["complete"] and state["n"] == 3

    def boom(req):
        raise httpx.ConnectTimeout("t")
    rt = ProjectRuntime(demo_cfg, load_project_env("demo", env_vars(RETRIES="0")), httpx.MockTransport(boom))
    out = asyncio.run(rt.enrich({"claim_id": "CLAIM000001"}, fields=["claim.provider_name"]))
    assert out["errors"][0]["code"] == "auth_token_timeout"


# ---- how the token is presented ---------------------------------------------------------------------------
def capture(demo_cfg, **kw):
    seen = {}

    def h(req: httpx.Request):
        if req.url.path == LOGIN:
            return httpx.Response(200, json={"token": TOKEN_SECRET})
        seen["headers"], seen["params"] = dict(req.headers), dict(req.url.params)
        return httpx.Response(200, json={"PRPR_NAME": "x"})

    rt = ProjectRuntime(demo_cfg, load_project_env("demo", env_vars(**kw)), httpx.MockTransport(h))
    asyncio.run(rt.enrich({"claim_id": "CLAIM000001"}, fields=["claim.provider_name"]))
    return seen


def test_default_is_authorization_bearer(demo_cfg):
    assert capture(demo_cfg)["headers"]["authorization"] == f"Bearer {TOKEN_SECRET}"


def test_custom_header_and_prefix_or_no_prefix(demo_cfg):
    s = capture(demo_cfg, AUTH_TOKEN_APPLY_HEADER="X-Auth-Token", AUTH_TOKEN_APPLY_PREFIX="")
    assert s["headers"]["x-auth-token"] == TOKEN_SECRET and "authorization" not in s["headers"]
    assert capture(demo_cfg, AUTH_TOKEN_APPLY_PREFIX="Token ")["headers"]["authorization"] == f"Token {TOKEN_SECRET}"


def test_token_as_query_parameter(demo_cfg):
    s = capture(demo_cfg, AUTH_TOKEN_APPLY_QUERY="access_token")
    assert s["params"] == {"access_token": TOKEN_SECRET} and "authorization" not in s["headers"]


def test_extra_headers_still_sent_alongside_the_token(demo_cfg):
    s = capture(demo_cfg, HEADERS='{"X-Tenant": "acme"}')
    assert s["headers"]["x-tenant"] == "acme" and s["headers"]["authorization"].startswith("Bearer ")


# ---- secrecy ---------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("apply_query", [False, True])
def test_no_secret_reaches_responses_or_logs(demo_cfg, caplog, apply_query):
    caplog.set_level(logging.DEBUG)
    extra = {"AUTH_TOKEN_APPLY_QUERY": "access_token"} if apply_query else {}
    results = []
    for override in ({}, {"PASSWORD": "wrong-" + PASSWORD}):
        rt = ProjectRuntime(demo_cfg, load_project_env("demo", env_vars(**extra, **override)), httpx.ASGITransport(app=mock(demo_cfg)))
        results.append(json.dumps(asyncio.run(rt.enrich({"claim_id": "CLAIM000001"}, include_provenance=True))))
    blob = "\n".join(results) + caplog.text
    for secret in (PASSWORD, TOKEN_SECRET, "ID-SECRET-77"):
        assert secret not in blob, secret
    assert "tok-" not in blob                                   # nor any issued token


def test_http_library_request_urls_are_not_logged_even_at_debug_level(demo_cfg, caplog):
    """Regression: httpx logs full URLs at INFO. With query-string auth that printed the API key; always printed claim IDs."""
    caplog.set_level(logging.DEBUG)
    env = load_project_env("demo", {"UPSTREAM_DEMO_BASE_URL": "http://m", "UPSTREAM_DEMO_AUTH": "query",
                                    "UPSTREAM_DEMO_AUTH_QUERY_NAME": "apikey", "UPSTREAM_DEMO_AUTH_QUERY_VALUE": "QUERY-KEY-SECRET"})
    rt = ProjectRuntime(demo_cfg, env, httpx.MockTransport(lambda r: httpx.Response(200, json={"PRPR_NAME": "x"})))
    asyncio.run(rt.enrich({"claim_id": "CLAIMZZ9999"}, fields=["claim.provider_name"]))
    assert "QUERY-KEY-SECRET" not in caplog.text and "CLAIMZZ9999" not in caplog.text


# ---- parsing the login response -----------------------------------------------------------------------------------
def penv(**kw):
    return load_project_env("demo", env_vars(**kw))


@pytest.mark.parametrize("body", [
    '{"token": "abc"}', '{"access_token": "abc"}', '{"AccessToken": "abc"}', '{"jwt": "abc", "user": "x"}', '"abc"', "abc", '"abc"\n',
])
def test_token_is_auto_detected(body):
    assert parse_token_response(penv(), 200, body).token == "abc"


def test_explicit_nested_path():
    e = penv(AUTH_TOKEN_PATH="$.data.session.key")
    assert parse_token_response(e, 200, '{"data": {"session": {"key": "abc"}}, "token": "decoy"}').token == "abc"


@pytest.mark.parametrize("body", ['{"user": "x"}', '{"token": "a", "access_token": "b"}', '{"token": ""}', '{"token": 123}', "[]", "{}"])
def test_ambiguous_or_missing_token_is_an_error_asking_for_a_path(body):
    with pytest.raises(TokenError) as e:
        parse_token_response(penv(), 200, body)
    assert e.value.code == "token_not_found_in_response"


def test_unusable_answers():
    for text in ("<html>login</html>", "two words", ""):
        with pytest.raises(TokenError) as e:
            parse_token_response(penv(), 200, text)
        assert e.value.code == "token_invalid_response"
    with pytest.raises(TokenError) as e:
        parse_token_response(penv(AUTH_TOKEN_PATH="$.t"), 200, "plain-text-token")   # explicit path => must be JSON
    assert e.value.code == "token_invalid_response"
    for status in (400, 401, 403, 500):
        with pytest.raises(TokenError) as e:
            parse_token_response(penv(), status, '{"token": "abc"}')
        assert e.value.code == f"token_http_{status}"


def test_token_that_could_inject_a_header_is_refused():
    with pytest.raises(TokenError) as e:
        parse_token_response(penv(), 200, json.dumps({"token": "abc\r\nX-Evil: 1"}))
    assert e.value.code == "token_invalid_response"


def test_lifetime_detection_and_precedence():
    assert parse_token_response(penv(), 200, '{"token": "a", "expires_in": 3600}').ttl_s == 3600
    assert parse_token_response(penv(), 200, '{"token": "a", "expiresIn": "120"}').ttl_s == 120
    assert parse_token_response(penv(AUTH_TOKEN_EXPIRES_PATH="$.meta.life"), 200, '{"token": "a", "meta": {"life": 90}}').ttl_s == 90
    assert parse_token_response(penv(AUTH_TOKEN_TTL_S="45"), 200, '{"token": "a", "expires_in": 3600}').ttl_s == 45   # fixed value wins
    assert parse_token_response(penv(), 200, '{"token": "a"}').ttl_s is None
    assert parse_token_response(penv(), 200, '{"token": "a", "expires_in": -5}').ttl_s is None


# ---- building the login request ------------------------------------------------------------------------------------
def test_login_request_variants_and_no_mutation_of_settings():
    e = penv()
    r = build_token_request(e)
    assert (r.method, r.url, r.basic, r.json_body) == ("POST", LOGIN, ("user1", PASSWORD), BODY)
    e = penv(AUTH_TOKEN_CREDENTIALS="body")
    r1, r2 = build_token_request(e), build_token_request(e)
    assert r1.basic is None and r1.json_body == {**BODY, "username": "user1", "password": PASSWORD} == r2.json_body
    assert "username" not in e.token_body                      # credentials were not written back into the settings
    assert build_token_request(penv(AUTH_TOKEN_CREDENTIALS="none", AUTH_TOKEN_BODY="")).json_body is None
    assert build_token_request(penv(AUTH_TOKEN_METHOD="get")).method == "GET"


# ---- configuration problems (named variables, never values) ------------------------------------------------------
@pytest.mark.parametrize("kw, fragment", [
    ({"AUTH_TOKEN_URL": ""}, "AUTH_TOKEN_URL"),
    ({"AUTH_TOKEN_URL": "security/tokens"}, "path starting with '/'"),
    ({"AUTH_TOKEN_METHOD": "DELETE"}, "POST or GET"),
    ({"AUTH_TOKEN_CREDENTIALS": "magic"}, "basic, body or none"),
    ({"USERNAME": ""}, "needs USERNAME and PASSWORD"),
    ({"PASSWORD": ""}, "needs USERNAME and PASSWORD"),
    ({"AUTH_TOKEN_PATH": "$.[[["}, "AUTH_TOKEN_PATH is not a valid JSONPath"),
    ({"AUTH_TOKEN_BODY": '["not an object"]'}, "must be a JSON object"),
    ({"AUTH_TOKEN_BODY": "not json at all " + PASSWORD}, "must be a JSON object"),
    ({"AUTH_TOKEN_TTL_S": "abc"}, "positive number"),
    ({"AUTH_TOKEN_TTL_S": "-3"}, "positive number"),
    ({"AUTH_TOKEN_APPLY_HEADER": "Bad Name"}, "invalid header name"),
    ({"AUTH_TOKEN_APPLY_QUERY": "bad name!"}, "not a valid parameter name"),
    ({"HEADERS": '{"Authorization": "x"}'}, "conflicts"),
])
def test_misconfiguration_is_reported(kw, fragment):
    problems = " | ".join(penv(**kw).problems())
    assert fragment in problems, problems
    for secret in (PASSWORD, "ID-SECRET-77"):
        assert secret not in problems


def test_valid_configurations_have_no_problems():
    assert penv().problems() == []
    assert penv(AUTH_TOKEN_URL="https://auth.example/login").problems() == []
    assert penv(AUTH_TOKEN_APPLY_QUERY="t", HEADERS='{"Authorization": "fine, token goes to the query"}').problems() == []


# ---- probe ----------------------------------------------------------------------------------------------------------------
def probe(handler, **kw):
    lines: list[str] = []
    rc = run_probe("demo", "/RestServices/core/api/v1/Claims/CLAIM1/Inquiry/Summary", env_vars(**kw),
                   transport=httpx.MockTransport(handler), out=lines.append)
    return rc, "\n".join(lines)


def good_handler(req: httpx.Request):
    if req.url.path == LOGIN:
        return httpx.Response(200, json={"token": TOKEN_SECRET, "expires_in": 600})
    ok = req.headers.get("authorization") == f"Bearer {TOKEN_SECRET}"
    return httpx.Response(200, json={"CLCL_ID": "SECRETCLAIM1"}) if ok else httpx.Response(401)


def test_probe_walks_through_both_steps_without_printing_secrets():
    rc, text = probe(good_handler)
    assert rc == 0 and "Step 1/2 - login" in text and "Step 2/2" in text and "token received, valid for about 600 s" in text
    assert "CLCL_ID: str" in text and "Region" in text                         # body FIELD NAMES are shown...
    for secret in (PASSWORD, TOKEN_SECRET, "ID-SECRET-77", "SECRETCLAIM1", "user1"):
        assert secret not in text, secret                                       # ...values never are


@pytest.mark.parametrize("status, hint", [
    (401, "Credentials rejected"), (400, "login request body"), (404, "Login URL not found"), (405, "Wrong method"), (403, "not allowed"),
])
def test_probe_explains_login_failures(status, hint):
    rc, text = probe(lambda r: httpx.Response(status))
    assert rc == 1 and hint in text and "Step 2/2" not in text


def test_probe_shows_structure_when_it_cannot_find_the_token():
    rc, text = probe(lambda r: httpx.Response(200, json={"session": {"key": "SECRET-SESSION"}, "user": "u"}))
    assert rc == 1 and "AUTH_TOKEN_PATH" in text and "session: object (1 keys)" in text and "SECRET-SESSION" not in text


def test_probe_reports_a_token_the_api_still_rejects():
    rc, text = probe(lambda r: httpx.Response(200, json={"token": "t"}) if r.url.path == LOGIN else httpx.Response(401))
    assert rc == 1 and "credentials rejected" in text and "Step 2/2" in text


def test_probe_query_style_application():
    seen = {}

    def h(req):
        if req.url.path == LOGIN:
            return httpx.Response(200, json={"token": TOKEN_SECRET})
        seen.update(dict(req.url.params))
        return httpx.Response(200, json={"a": 1})
    rc, text = probe(h, AUTH_TOKEN_APPLY_QUERY="access_token")
    assert rc == 0 and seen == {"access_token": TOKEN_SECRET} and "query parameter 'access_token'" in text and TOKEN_SECRET not in text


# ---- check ---------------------------------------------------------------------------------------------------------------------
def test_check_describes_the_token_setup_without_secrets(converted, tmp_path, capsys, monkeypatch):
    for k in [k for k in __import__("os").environ if k.startswith(("UPSTREAM_", "WRAPPER_"))]:
        monkeypatch.delenv(k)
    f = tmp_path / "t.env"
    f.write_text("\n".join(f"{k.replace('DEMO', 'DEMO')}={v}" for k, v in env_vars(
        AUTH_TOKEN_URL="https://auth.other-host.example/login").items()))
    assert main(["check", "--config-dir", str(converted[1]), "--env-file", str(f)]) == 0
    out = capsys.readouterr().out
    assert "upstream auth ....... token" in out and "login call" in out and "POST https://auth.other-host.example/login" in out
    assert "different host" in out and "Identity, Region, SignonMethod" in out and "username set, password set -> sent as HTTP Basic" in out
    assert "header 'Authorization', prefix 'Bearer '" in out
    for secret in (PASSWORD, "ID-SECRET-77"):
        assert secret not in out


def test_check_names_the_missing_login_url(converted, tmp_path, capsys, monkeypatch):
    for k in [k for k in __import__("os").environ if k.startswith(("UPSTREAM_", "WRAPPER_"))]:
        monkeypatch.delenv(k)
    f = tmp_path / "t.env"
    f.write_text("UPSTREAM_DEMO_BASE_URL=http://m\nUPSTREAM_DEMO_AUTH=token\n")
    assert main(["check", "--config-dir", str(converted[1]), "--env-file", str(f)]) == 1
    out = capsys.readouterr().out
    assert "UPSTREAM_DEMO_AUTH_TOKEN_URL" in out and "NOT READY" in out
