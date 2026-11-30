# Setup: what to configure, where, and when

## The short answer

There are **three kinds of settings**. They live in different places and are needed at different moments.

| | What it decides | Where it lives | When you set it | In git? |
|---|---|---|---|---|
| **A. The mapping** | *What* to fetch: which endpoints (their **paths**), which fields, types, required flags | `configs/<project>/mapping.yml` — **generated** from your Excel sheet + `overrides.yml` | once per project; again whenever the sheet changes | yes |
| **B. The connection** | *Where* the upstream service is (**host + port**) and *how* to log in (API key, token, …) | **`.env`** file or environment variables | before the first real call; once per environment (dev / test / prod) | **never** |
| **C. The request** | *Which claim* and *which fields* this one call wants | JSON body of each API call | every call | n/a |

**Where does the URL come from?** It is split in two:

```
https://upstream-host:10408        /RestServices/core/api/v1/Claims/{claim_id}/Inquiry/Summary
└────── B: host + port ──────┘      └──────────────── A: path, from your Excel sheet ─────────────┘
        (.env, per environment)                    (mapping.yml, generated)
```
The converter **discards the host and port** it finds in the sheet on purpose, so one mapping works in every environment.
The host and port come from `UPSTREAM_<PROJECT>_BASE_URL` in your `.env`.

> **You do not need the URL or any credentials to convert the Excel sheet.** They are first needed at step 5 below,
> when you make the first real call.

## Step by step, in order

| # | Step | Needs the URL / credentials? | Command |
|---|---|---|---|
| 1 | Install | no | `pip install -e ".[dev]"` |
| 2 | **Convert the Excel sheet** → `mapping.yml` + `report.md` | **no** | `api-wrapper convert --excel MappingSheet.xlsx --project myproject --out configs` |
| 3 | Read `report.md`; add `overrides.yml` for anything it asks (see [EXCEL_TO_CONFIG.md](EXCEL_TO_CONFIG.md)); convert again until it says *loadable: YES* | no | same command + `--overrides overrides.yml` |
| 4 | **Create `.env`** — URL and login (copy `.env.example`; use the style that works in Postman) | — this *is* the step | `copy .env.example .env` (Windows) / `cp .env.example .env` |
| 5 | **Check** what is set / missing (no network, secrets never shown) | reads `.env` | `api-wrapper check` |
| 6 | **Probe**: one real call to confirm the URL and login work, and see the JSON structure | **yes** | `api-wrapper probe --project myproject --path /RestServices/core/api/v1/Claims/<REAL-ID>/Inquiry/Summary` |
| 7 | Verify field paths against real responses; add contract cases | yes | see [TESTING.md](TESTING.md) §4 |
| 8 | **Run the service** | yes | `api-wrapper serve --port 8000` |
| 9 | Call it | — | `POST /v1/claims/enrich` with `{"claim_id": "…"}` |

Steps 4–6 are the ones people mix up: **`check` tells you whether the settings exist; `probe` tells you whether they work.**

## Creating your `.env`

Put it in the folder you run `api-wrapper` from (it is picked up automatically; or pass `--env-file path`).
`.env.example` in the repo lists every variable with comments. The minimum:

```ini
# .env   (never commit this file -- it is already in .gitignore)
UPSTREAM_MYPROJECT_BASE_URL=https://upstream-host:10408

# pick the style that works in Postman (Authorization tab) -- details in CONFIG_REFERENCE.md
UPSTREAM_MYPROJECT_AUTH=header
UPSTREAM_MYPROJECT_AUTH_HEADER_NAME=X-API-Key
UPSTREAM_MYPROJECT_AUTH_HEADER_VALUE=paste-the-key-here
```
**If the service makes you log in first** (a `POST` to a token URL returns a token that every other call must carry — typical when
Postman shows a "get token" request, or a collection that stores `{{token}}`), use token mode instead:
```ini
UPSTREAM_MYPROJECT_AUTH=token
UPSTREAM_MYPROJECT_AUTH_TOKEN_URL=/RestServices/core/api/v1/security/tokens   # path of the login call (host comes from BASE_URL)
UPSTREAM_MYPROJECT_AUTH_TOKEN_BODY={"Region":"…","SignonMethod":"…"}          # the JSON body of the login call
UPSTREAM_MYPROJECT_USERNAME=…
UPSTREAM_MYPROJECT_PASSWORD=…
```
The wrapper logs in, keeps the token, re-uses it, and logs in again when it expires. If the login credentials go in the JSON body
instead of an HTTP Basic header, add `UPSTREAM_MYPROJECT_AUTH_TOKEN_CREDENTIALS=body`. Not sure about a detail? `api-wrapper probe`
walks through the login and tells you what to change. The login URL, body and credentials are **connection settings (kind B)** — they
never go in the Excel sheet or `mapping.yml`.
- `MYPROJECT` is your project name upper-cased, other characters → `_` (`acme-uat` → `ACME_UAT`). It must match `--project`.
- **Real environment variables beat `.env`**, so a server or pipeline can override a value without editing the file.
- Format: `KEY=VALUE`, one per line, `#` for full-line comments, optional quotes. No inline comments (a `#` inside a value is kept).

What `check` shows once that file exists (real output):

```
(settings from .env; real environment variables take precedence)

Project 'myproject'  (mapping v1: 26 fields, 5 endpoints, inputs: claim_id)
  upstream URL ........ https://upstream-host:10408
  upstream auth ....... header   header 'X-API-Key' value set
  extra headers ....... none
  TLS verification .... on
  timeout / retries ... 15s / 2    max parallel calls 8
  wrapper's own key ... none -> the wrapper API is OPEN
  STATUS .............. READY
```
and before it exists:
```
  upstream URL ........ NOT set  -> set UPSTREAM_MYPROJECT_BASE_URL
  STATUS .............. NOT READY
      - base URL not configured
```
`READY` means *configured*, not *working* — run `probe` next.

## "I changed X — what do I touch?"

| Situation | Change this | Then |
|---|---|---|
| The upstream host, port or base URL changed | `UPSTREAM_<P>_BASE_URL` in `.env` | restart the service |
| Password / API key / token rotated | `UPSTREAM_<P>_…` auth variables in `.env` | restart |
| Moving from test to production | a different `.env` (`--env-file .env.prod`) — **same `mapping.yml`** | `check`, `probe`, restart |
| The Excel sheet changed (fields, endpoints) | re-run `convert` (with your `overrides.yml`) | review the diff of `mapping.yml`, re-verify (TESTING §4.3–4.4) |
| Starting a **new project** | new sheet → `convert --project newname` → new folder under `configs/`; new variables `UPSTREAM_NEWNAME_…` in `.env` | `check` |
| Real JSON keys differ from the sheet's API names (camelCase, wrapped in `data`…) | `overrides.yml` → `settings.path_template` or `sources.<name>.response_root` | re-convert, `validate --samples` |
| A group or field name should read differently | `overrides.yml` → `settings.group_aliases` / `fields` | re-convert |
| The request needs another identifier (e.g. `associate_id`) | `overrides.yml` → `project.request.inputs` (+ `settings.extra_path_param_rules` if it appears in sheet URLs) | re-convert |
| Calls are slow because lines are probed one by one | `overrides.yml` → `sources.<name>.foreach.discovery` | re-convert |
| Upstream is slow / flaky | `UPSTREAM_<P>_TIMEOUT_S`, `_RETRIES`, `_MAX_CONCURRENCY` | restart |
| Protect the wrapper's own API | `WRAPPER_API_KEY_<P>` (callers then send `X-API-Key`) | restart |
| Upstream uses an internal CA / TLS error | `UPSTREAM_<P>_CA_BUNDLE=path\to\ca.pem` | restart |
| Change the port the wrapper listens on | `api-wrapper serve --port 9000` | — |
| Pick up a new `mapping.yml` without restarting | set `WRAPPER_ADMIN_KEY`, then `POST /admin/reload` with `X-Admin-Key` | — |

**Rule of thumb:** *a change of place or secret → `.env`. A change of what is fetched → the sheet or `overrides.yml`, then re-convert.
Never edit `mapping.yml` by hand* — the next conversion would overwrite it.

## What goes where in your working folder

```
my-deployment/
├── .env                      B  URL + credentials             (NOT in git)
├── .env.example              template, no secrets             (in git)
├── MappingSheet.xlsx         input for step 2                 (keep out of git: may contain internal hosts / IDs)
├── overrides.yml             A  your hand decisions           (in git)
├── configs/
│   └── myproject/
│       ├── mapping.yml       A  GENERATED, loaded by the service   (in git)
│       ├── report.md         what the converter could not map      (read it, optional in git)
│       └── report.yml        same, machine-readable
├── samples/myproject/        real responses for `validate --samples`   (sanitise PHI)
└── cases/myproject/          golden cases for `contract-test`          (sanitise PHI)
```

## Several projects and several environments

- **One `.env` can serve several projects** — each uses its own prefix:
  ```ini
  UPSTREAM_ALPHA_BASE_URL=https://alpha-host:10408
  UPSTREAM_BETA_BASE_URL=https://beta-host:8443
  UPSTREAM_BETA_AUTH=bearer
  UPSTREAM_BETA_TOKEN=…
  ```
  Each project has its own folder under `configs/`; callers pick one with the `X-Project` header (optional if only one is loaded).
- **Environments**: keep `.env.test`, `.env.prod`, … and choose with `--env-file`. The mapping does not change between them.

## Production

A `.env` file is convenient for a laptop or a single server. For production prefer real environment variables or your
platform's secret store (Kubernetes secrets, a vault, the CI/CD variable store…) — they override the file and never touch disk.
Also set `WRAPPER_API_KEY_<P>` (or put the wrapper behind your gateway) so its own API is not open.

## Common mistakes

| Symptom | Cause |
|---|---|
| `check` says *NOT set* although you wrote it in `.env` | the file is not in the folder you run from (use `--env-file`), or the project part of the name differs: `acme-uat` must be `UPSTREAM_ACME_UAT_…` |
| `check` says READY but real calls fail | READY only means configured. Run `probe` and read §4.0 of [TESTING.md](TESTING.md) |
| You changed `.env` and nothing happened | restart `api-wrapper serve` — settings are read at startup |
| Put the host in the Excel sheet / `overrides.yml` | not used: the host comes only from `UPSTREAM_<P>_BASE_URL` |
| Edited `mapping.yml` by hand and lost it | it is regenerated; put the change in `overrides.yml` |
| Committed `.env` | rotate the credentials; `.env` is in `.gitignore` but `git add -f` bypasses it |

Full variable reference: [CONFIG_REFERENCE.md](CONFIG_REFERENCE.md#environment-variables).
