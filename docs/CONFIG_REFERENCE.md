# `mapping.yml` reference

Normally generated (see [EXCEL_TO_CONFIG.md](EXCEL_TO_CONFIG.md)); read this to review or hand-write one.
Configs are **YAML**, named `mapping.yml` (`mapping.yaml` also loads). JSON config files are not supported. Unknown keys are rejected.

```yaml
schema_version: 1
project: myproject                       # [A-Za-z0-9_-]; selects the UPSTREAM_<PROJECT>_* env vars
version: 3                            # echoed in every response as meta.config_version
claim_id_pattern: '^[A-Za-z0-9]{6,20}$'   # default pattern for the input named claim_id

request:                              # OPTIONAL. Omitted => a single required input: claim_id
  inputs:                             # identifiers the caller sends as flat keys in the body (max 20)
    - {name: claim_id}                          # required: true by default; pattern defaults to claim_id_pattern
    - {name: associate_id, pattern: '^[0-9]{1,10}$', required: false, label: Associate ID}
  at_least_one_of: []                 # e.g. [claim_id, associate_id] => "either ID is enough" (make both required: false)
null_values: []                       # raw strings treated as null before coercion
meta: {...}                           # informational (generated_from, source_sha256, ...)

sources:
  claim_summary:                      # name: [a-z][a-z0-9_]*
    path: /RestServices/core/api/v1/Claims/{claim_id}/Inquiry/Summary   # starts with '/', no host, no '?'
    method: GET                       # only GET
    query: {}                         # query-string parameters; values may use {input} placeholders, e.g. {assoc: "{associate_id}"}
    params:                           # fill other placeholders from another source's response
      subscriber_key: {from_source: claim_summary, path: "$.SBSB_ID"}     # source must exist, not be foreach, no cycles
    foreach:                          # call once per item
      param: line_no                  # the placeholder to fill; also the row key in the output
      discovery:
        mode: probe                   # probe | fixed | from_source
        start: 1
        max: 50                       # hard safety cap (1..1000)
        # fixed:        values: [1, 2, 3]
        # from_source:  source: claim_summary, path: "$.lines[*].seq", kind: values   (or kind: count, path -> an integer)
    response_root: "$.data"           # JSONPath to unwrap the payload (must match exactly once)
    timeout_s: 15                     # per-source override
    notes: free text
    origin: {...}                     # informational

fields:
  - name: provider_name               # [a-z][a-z0-9_]*; unique within its group
    group: claim                      # output group name: [a-z][a-z0-9_]*
    source: claim_summary
    path: "$.PRPR_NAME"               # shorthand for paths: ["$.PRPR_NAME"]
    # paths: ["$.MEME_FIRST_NAME", "$.MEME_LAST_NAME"]   # several paths REQUIRE a multi-value transform
    type: string                      # string | integer | decimal | boolean | date | datetime | list | any
    required: true                    # not "ok" => listed in required_failures, complete=false
    transform: join_space             # optional, see below
    date_formats: ["%d.%m.%Y"]        # extra formats tried first (date/datetime only)
    label: Provider Name              # business label (informational; shown in /v1/catalog)
    backend: {table: CMC_PRPR_PROV, column: PRPR_NAME}   # informational (where the value lives upstream)
    notes: free text
```

JSONPath is `jsonpath-ng` (extended): `$.A.B`, `$.items[0].id`, `$.items[*].id`, `$.items[?(@.type=='X')].id`.
A scalar field whose path matches more than one value is an `ambiguous_path` error — use a more specific path or `type: list`.

## Request inputs — rules

* A **source needs an input** if `{name}` appears in its path or query, directly or through a source it depends on. Every declared input must be used by at least one source (an unused one is rejected as a likely typo).
* Names: `[a-z][a-z0-9_]*`, unique, not `groups`/`fields`/`strict`/`include_provenance`, at most 20. A `params` binding or `foreach.param` cannot reuse an input name.
* Supplying fewer inputs than declared is fine when they are optional: fields that need a missing input are **dropped and listed in `meta.skipped_fields`** for broad selections, and are a **422** if you ask for them by name.
* Inputs are strings (JSON numbers are accepted and converted). `null` counts as "not supplied".

## Type behaviour

| type | accepts | returns |
|---|---|---|
| `string` | str, int, float, bool | trimmed string (`true`/`false` for bool) |
| `integer` | int, integral float, digit string | int (bool rejected) |
| `decimal` | number or numeric string (no thousands separators, no NaN/Inf) | **exact string**, e.g. `"125.00"` |
| `boolean` | bool, 0/1, true/false/yes/no/y/n/t/f | bool |
| `date` | ISO, `YYYY-MM-DDTHH:MM:SS[Z]`, `MM/DD/YYYY`, `YYYYMMDD`, `date_formats` | `YYYY-MM-DD` (time part dropped) |
| `datetime` | same | ISO-8601 |
| `list` | list, or any scalar (wrapped) | list |
| `any` | anything | unchanged |

## Built-in transforms

| name | takes | does |
|---|---|---|
| `identity`, `strip`, `upper`, `lower` | 1 path | as named |
| `join_space`, `join_comma` | ≥1 paths | joins non-empty parts; null if none |
| `first_non_null` | ≥1 paths | first non-empty |
| `list_non_null` | ≥1 paths | list of non-empty (use `type: list`) |

Custom: `@register_transform("name", multi=False|True)` in a module listed in `WRAPPER_PLUGINS`.

## Environment variables

Secrets and environment-specific values live **only** here (never in `mapping.yml`, which is committed).
Put them in a **`.env` file** next to where you run `api-wrapper` (template: `.env.example`; or `--env-file path`) or set them as real
environment variables — real variables win over the file. `api-wrapper check` shows what is set and what is missing. When to set what: [SETUP.md](SETUP.md).
`<P>` = project name upper-cased, non-alphanumerics → `_` (`myproject-uat` → `MYPROJECT_UAT`).

### Authenticating TO the upstream (outbound)

Pick **one mode** with `UPSTREAM_<P>_AUTH`. Any mode can also add extra headers.

| `AUTH` | What you set | What is sent |
|---|---|---|
| `none` (default) | — | no credentials |
| `basic` | `_USERNAME`, `_PASSWORD` | `Authorization: Basic base64(user:pass)` |
| `bearer` | `_TOKEN` | `Authorization: Bearer <token>` |
| `header` *(API key)* | `_AUTH_HEADER_VALUE` (secret), `_AUTH_HEADER_NAME` (default `X-API-Key`), `_AUTH_HEADER_PREFIX` (optional) | `<NAME>: <PREFIX><VALUE>` — e.g. `X-Upstream-Key: abc`, or `Authorization: ApiKey abc` |
| `query` | `_AUTH_QUERY_NAME`, `_AUTH_QUERY_VALUE` | `?<name>=<value>` added to every call (API keys in URLs can end up in upstream/proxy logs — prefer a header) |
| **`token`** *(log in first)* | `_AUTH_TOKEN_URL` + credentials/body, see below | the wrapper **calls a login endpoint**, keeps the token it returns, sends it on every API call, and logs in again when it expires or is rejected |
| *(any mode)* | `_HEADERS` = JSON object | extra fixed headers, e.g. `{"X-Tenant":"acme","X-Client-Id":"wrapper"}` |

```bash
# API key in a custom header
export UPSTREAM_MYPROJECT_AUTH=header UPSTREAM_MYPROJECT_AUTH_HEADER_NAME=X-Upstream-Key UPSTREAM_MYPROJECT_AUTH_HEADER_VALUE='…'
# bearer token + a tenant header
export UPSTREAM_MYPROJECT_AUTH=bearer UPSTREAM_MYPROJECT_TOKEN='…' UPSTREAM_MYPROJECT_HEADERS='{"X-Tenant":"acme"}'
```
```powershell
$env:UPSTREAM_MYPROJECT_AUTH = "header"
$env:UPSTREAM_MYPROJECT_AUTH_HEADER_NAME = "X-Upstream-Key"
$env:UPSTREAM_MYPROJECT_AUTH_HEADER_VALUE = "…"
$env:UPSTREAM_MYPROJECT_HEADERS = '{"X-Tenant":"acme"}'        # single quotes keep the JSON intact
```
Checked before any call (a problem makes the project *not ready*, 503, with the reason shown but never the secret): unknown mode,
missing values, header names with spaces, `Host`/`Content-Length`-style forbidden headers, CR/LF in values (header injection),
an extra header that would collide with the auth header and, for `token`: missing/invalid login URL, bad method, bad credentials mode,
bad JSON body or JSONPath, bad lifetime.

#### `AUTH=token` — log in first, then use the token it returns

For services where one call (usually a `POST`) returns a token and every other call must carry it.
You describe the login call and where the token goes; the wrapper does the rest:

| Variable (`UPSTREAM_<P>_…`) | Default | Meaning |
|---|---|---|
| `AUTH=token` | | switches this mode on |
| `AUTH_TOKEN_URL` | — **required** | login endpoint: a path starting with `/` (relative to `BASE_URL`) or a full `https://…` URL |
| `AUTH_TOKEN_METHOD` | `POST` | `POST` or `GET` |
| `AUTH_TOKEN_BODY` | none | JSON **object** sent as the login body, e.g. `{"Region":"EU","SignonMethod":"ldap"}`. Treated as secret (values never printed) |
| `USERNAME`, `PASSWORD` | — | the login credentials |
| `AUTH_TOKEN_CREDENTIALS` | `basic` | how they are sent: `basic` = HTTP Basic header · `body` = added to the JSON body (as `AUTH_TOKEN_USER_FIELD` / `AUTH_TOKEN_PASS_FIELD`, default `username` / `password`) · `none` = not sent |
| `AUTH_TOKEN_PATH` | auto-detect | JSONPath of the token in the answer, e.g. `$.data.accessToken`. Auto-detect looks for a top-level `token`, `access_token`, `accessToken`, `id_token`, `jwt` …; a plain-text answer that looks like a token also works. If none or several match, `probe` tells you to set this |
| `AUTH_TOKEN_EXPIRES_PATH` / `AUTH_TOKEN_TTL_S` | `expires_in` if present | token lifetime: JSONPath of a seconds value, or a fixed number of seconds. Unknown lifetime ⇒ the token is reused until the API rejects it |
| `AUTH_TOKEN_APPLY_HEADER` | `Authorization` | header that carries the token on API calls |
| `AUTH_TOKEN_APPLY_PREFIX` | `Bearer ` | text before the token (set it empty for none) |
| `AUTH_TOKEN_APPLY_QUERY` | — | send the token as this **query parameter** instead of a header |

```ini
# .env — login with HTTP Basic + a JSON body, token sent as "Authorization: Bearer <token>"
UPSTREAM_MYPROJECT_AUTH=token
UPSTREAM_MYPROJECT_AUTH_TOKEN_URL=/RestServices/core/api/v1/security/tokens
UPSTREAM_MYPROJECT_AUTH_TOKEN_BODY={"Region":"EU","SignonMethod":"ldap"}
UPSTREAM_MYPROJECT_USERNAME=…
UPSTREAM_MYPROJECT_PASSWORD=…
```
Behaviour you can rely on: **one login is shared** by all parallel calls and requests (no login stampede); the token is refreshed
a little *before* a known expiry; if an API call is still answered `401`, the wrapper **logs in again once and retries that
call** (never in a loop); a failed login is reported as `auth_token_http_401` / `auth_token_timeout` / … and no API calls are
made without a token; the token, password and body values are never logged, returned or printed.
If you are unsure how the credentials or the token must be sent, run `api-wrapper probe` — it does the login step by step and
says which setting to change (see [TESTING.md](TESTING.md) §4.0).

**Not supported (yet):** `refresh_token` / OAuth grant flows, client-certificate mTLS.

**Don't know which style the upstream uses?** Run `api-wrapper probe` — see [TESTING.md](TESTING.md) §4.0.

### Connection and the wrapper's own API

| Variable | Default | |
|---|---|---|
| `WRAPPER_CONFIG_DIR` | `configs` | where `<project>/mapping.*` live |
| `UPSTREAM_<P>_BASE_URL` | — (**required**) | e.g. `https://upstream-host:10408`; project is *not ready* (503) without it |
| `UPSTREAM_<P>_VERIFY_TLS` / `_CA_BUNDLE` | `true` / — | TLS verification / custom CA file |
| `UPSTREAM_<P>_TIMEOUT_S` / `_RETRIES` / `_MAX_CONCURRENCY` | `15` / `2` / `8` | |
| `WRAPPER_API_KEY_<P>` | unset = open | **inbound**: callers of the wrapper send `X-API-Key` (unrelated to the outbound auth above) |
| `WRAPPER_ADMIN_KEY` | unset = reload disabled | `POST /admin/reload` with `X-Admin-Key` |
| `WRAPPER_PLUGINS` | — | comma-separated module names |
| `WRAPPER_LOG_LEVEL` | `INFO` | |

## HTTP API

| Endpoint | |
|---|---|
| `POST /v1/claims/enrich` | body: the project's **inputs** (flat keys, e.g. `claim_id`, `associate_id`) + controls `groups?`, `fields?`, `strict?`, `include_provenance?` · headers: `X-Project`, `X-API-Key`, `X-Correlation-ID` |
| `GET /v1/catalog` | the project's request inputs (name/required/pattern/label, `at_least_one_of`), groups, fields (type/required/label/source), sources |
| `GET /v1/projects` | loaded projects |
| `GET /healthz` · `GET /readyz` | liveness · readiness (503 if any project lacks base URL/credentials) |
| `POST /admin/reload` | atomic config reload |
| `GET /docs` | OpenAPI UI |
