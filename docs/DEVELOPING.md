# Developer guide: which file do I change?

## 1. The map in one picture

```
 Excel sheet ─┐
              ├─▶ converter/  ──▶ configs/<p>/mapping.yml ──▶ config/ ──▶ engine/ ──▶ api/
 overrides.yml┘   (build time)      (generated, validated)     schema      plan→call→   HTTP
                                                              + checks    extract→     routes
                                                                          assemble
 settings.py + envfile.py (URL, credentials) ──▶ engine/auth.py ──▶ engine/client.py ──▶ upstream
```

| Folder | Job | Touch it when… |
|---|---|---|
| `src/api_wrapper/converter/` | Excel → `mapping.yml` + report | the sheet is read/mapped wrongly, a new warning is needed |
| `src/api_wrapper/config/` | the config schema and its safety checks | a new config key/rule is needed |
| `src/api_wrapper/engine/` | the runtime: plan, call, extract, convert types, build the response | request handling, values, retries, response shape |
| `src/api_wrapper/api/` | HTTP routes, API-key check, status codes | endpoints, headers, error responses |
| `src/api_wrapper/settings.py`, `envfile.py` | URL / credentials / `.env` | a new connection or auth setting |
| `src/api_wrapper/cli.py` | all commands (`convert`, `check`, `probe`, `serve`, `selftest`, …) | a new command or flag |
| `src/api_wrapper/mock_upstream.py`, `sample/`, `probe.py`, `contract.py` | testing tools | those tools behave wrongly |
| `tests/` | the test suite | always — with every change |

## 2. "I need to change X" → edit this

| Task / symptom | Edit | Its tests |
|---|---|---|
| **A value is formatted or typed wrongly** (decimal, date, boolean, trimming) | `engine/coerce.py` | `test_coerce_extract.py` |
| **A field is read from the wrong place / “missing_in_source”** | usually **not code**: `overrides.yml` (`settings.path_template`, `response_root`, `fields.<g>.<f>.path`). Code only if extraction itself is wrong: `engine/extract.py` | `test_coerce_extract.py` |
| **A new value transform** (e.g. strip dashes from a phone number) | `engine/transforms.py` (or a plugin module, see §4) | `test_coerce_extract.py` |
| **A new field type** | `engine/coerce.py` (`_COERCERS`) + `config/models.py` (`FieldType`) | `test_coerce_extract.py` |
| **Which endpoints are called / how many / in what order** | `engine/planner.py` | `test_engine.py`, `test_inputs.py` |
| **The calls themselves** — parallelism, line-by-line discovery, URL building, dependencies between endpoints | `engine/executor.py` | `test_engine.py` |
| **Retries, timeouts, 404 vs 5xx handling** | `engine/client.py` | `test_engine.py`, `test_auth.py` |
| **Shape of the response, field statuses, `complete`, errors list** | `engine/assemble.py` (+ `api/schemas.py`, `engine/runtime.py` for `meta`) | `test_engine.py`, `test_api.py` |
| **Request inputs** (`claim_id`, `associate_id`, validation, which fields are dropped) | `engine/runtime.py` (`check_inputs`), `engine/planner.py`, `config/models.py` (`RequestConfig`) | `test_inputs.py` |
| **HTTP routes, status codes, `X-Project`, API key, reload, readiness** | `api/app.py` | `test_api.py` |
| **How the wrapper logs in to the upstream** (new auth style) | `settings.py` + `engine/auth.py` (+ `cli.py` `cmd_check` display) | `test_auth.py` |
| **Login-then-token specifics**: building the login request, reading the token / lifetime from the answer, caching, one shared login, re-login on 401 | `engine/token.py` (+ the 401 handling in `engine/client.py` `get_json`; `probe.py` `_login` for diagnostics) | `test_token_auth.py` |
| **`.env` file parsing** | `envfile.py` | `test_envfile_check.py` |
| **Excel is read wrongly** (header not found, wrong columns, sections merged) | `converter/excel_reader.py` | `test_converter_layouts.py` |
| **A sheet URL is turned into the wrong endpoint / ID not replaced** | `converter/normalize.py` (`parse_url`) and `converter/defaults.py` (`path_param_rules`); usually just an `overrides.yml` setting | `test_converter.py` |
| **A sheet row is skipped (or not skipped) wrongly; types/required wrongly derived; new warning code** | `converter/build.py` → `convert()` | `test_converter.py`, `test_converter_layouts.py` |
| **Overrides file behaviour** | `converter/build.py` (`load_overrides`, `_apply_overrides`) | `test_converter.py` |
| **Output files / report layout** | `converter/build.py` (`write_outputs`, `render_report`) | `test_converter.py`, `test_cli.py` |
| **A new config key or a new rule (“this combination is invalid”)** | `config/models.py` (shape) + `config/validate.py` (rules) | `test_config_validation.py` |
| **Service refuses to start / error text is unclear** | `config/validate.py` (message says which rule) | `test_config_validation.py` |
| **A new CLI command / flag, `check` or `selftest` output** | `cli.py` | `test_cli.py`, `test_envfile_check.py` |
| **`probe` output / hints** | `probe.py` | `test_auth.py` |
| **Mock upstream behaviour** (magic IDs, required credentials) | `mock_upstream.py` | `test_auth.py`, `test_contract.py` |
| **Golden-case replay (`contract-test`)** | `contract.py` | `test_contract.py` |
| **The sample workbook** (used by `selftest` and most tests) | `sample/make_workbook.py` — changing it can ripple into many tests | whole suite |

**Never edit by hand:** `configs/<project>/mapping.yml` and `report.*` — they are regenerated. Change `overrides.yml` or the sheet and re-run `convert`.

## 3. The files you will touch most — and their risks

| File | Lines | Why it matters / risk |
|---|---|---|
| `converter/build.py` | ~510 | Everything about Excel → config. **`convert()` is one ~265-line function** — the hardest place to change safely. Change it in small steps with a test per step; splitting it into stages (read → classify rows → build sources → apply overrides → findings) is a worthwhile refactor when you next work here. |
| `engine/executor.py` | ~190 | Parallel calls, line discovery, security of URL parameters. Bugs here can hide *missing data*. Keep the rule: **a failure is reported, never swallowed** (`partial`/`failed`/`skipped`, never silently fewer rows). |
| `engine/assemble.py` | ~115 | Decides `complete` and every status. A change here changes what consumers trust. |
| `config/validate.py` | ~210 | The safety net: it is what makes the service *refuse to start* on a bad config. Loosening a rule is a risk decision; tightening can break existing configs. |
| `settings.py` | ~150 | Credentials. Must never put a secret into a message, log or response. |
| `cli.py` | ~385 | Many commands in one file, including `selftest`. Easy to change; keep output text in step with the docs. |

## 4. Recipes for common enhancements

### Add a value transform (no core change needed)
Create a module, e.g. `my_transforms.py`:
```python
from api_wrapper.engine.transforms import register_transform

@register_transform("digits_only")                     # one value in, one value out
def digits_only(v): return "".join(c for c in str(v) if c.isdigit()) or None

@register_transform("join_dash", multi=True)           # several paths in -> receives a list
def join_dash(values): return "-".join(str(v) for v in values if v) or None
```
Set `WRAPPER_PLUGINS=my_transforms` (in `.env`); the module can simply sit in the folder you run `api-wrapper` from. A missing or broken plugin stops startup with a clear message naming it. Use `transform: digits_only` in `overrides.yml` → `fields.<g>.<f>`.
To ship it with the product instead, add it to `engine/transforms.py`, a test to `test_coerce_extract.py`, and a row to the transforms table in `docs/CONFIG_REFERENCE.md`.

### Add a new upstream auth style
1. `settings.py`: document the variables in the module docstring, add fields to `ProjectEnv`, read them in `load_project_env`, validate in `problems()` (**messages must name variables, never values**).
2. `engine/auth.py`: return the header / param / auth object in `build_auth`.
3. `cli.py` → `cmd_check`: show it (as "set / NOT set").
4. `.env.example` and `docs/CONFIG_REFERENCE.md`.
5. `tests/test_auth.py`: what is sent, each misconfiguration, and that the secret never appears in output.

### Add a request control (a key like `strict`)
`api/schemas.py` (the field) → add the name to `RESERVED_INPUT_NAMES` in `config/validate.py` (so no project can declare an input with that name) → read it in `api/app.py` → pass it through `engine/runtime.py`.

### Add a converter warning
In `converter/build.py` → `convert()`: `issues.append(Issue("MY_CODE", "warn", "message", row, section))`. Add the code to the table in `docs/EXCEL_TO_CONFIG.md` and a test in `test_converter.py` that builds a tiny sheet triggering it (the helper `book()` in `test_converter_layouts.py` makes one in a few lines).

### Add a config key
`config/models.py` (the key, with a default so old configs still load) → `config/validate.py` (any rule) → use it in `engine/` → `docs/CONFIG_REFERENCE.md`. If the converter should generate it, set it in `converter/build.py`; if it is a hand decision, allow it under `project:` in `ALLOWED_PROJECT_KEYS` (same file).

### Change the response
`engine/assemble.py` (data) / `api/schemas.py` (documented model) / `engine/runtime.py` (`meta`). This is a **breaking change for consumers** — update `docs/ARCHITECTURE.md` §4 and say so in the PR.

## 5. Bug-fixing workflow

1. **Reproduce first, as a test.** Best: a failing test in the file listed in §2. For a mapping/value bug seen against the real system, save the real response (`api-wrapper probe … --save`, then sanitise) and add a **contract case** (`docs/TESTING.md` §4.4) — it keeps guarding that scenario forever.
2. **Fix** the smallest thing in the file from §2.
3. **Run**
   ```bash
   pytest                       # whole suite (about 5 s)
   pytest tests/test_engine.py -k retry      # just what you changed, while iterating
   api-wrapper selftest         # end-to-end sanity
   ```
4. **Prove the test can fail:** temporarily break the fix and confirm the test goes red (we did this for the riskiest logic; do it for yours).
5. **Update the docs** touched by the behaviour (§6), and the test count if the docs quote it.
6. **Audit** before pushing: `grep -rniE "<old vendor or project names>" .` returns nothing (see conventions).

## 6. Which docs to update with which change

| You changed | Update |
|---|---|
| a config key / rule | `docs/CONFIG_REFERENCE.md` |
| Excel reading, warnings, overrides | `docs/EXCEL_TO_CONFIG.md` |
| settings / auth / `.env` / `check` | `.env.example`, `docs/CONFIG_REFERENCE.md`, `docs/SETUP.md` |
| request/response, statuses, security behaviour | `docs/ARCHITECTURE.md` |
| a command or a test procedure | `docs/TESTING.md`, `README.md` command table |

## 7. House rules (they keep the guarantees true)

- **Fail closed, never guess.** A row, value or call that cannot be handled with certainty is *skipped and reported*, never defaulted. A `null` must always have a status that says why.
- **Never put upstream values or secrets into** logs, error messages, `field_status`, `/readyz`, `/v1/catalog` or the `probe`/`check` output. Error codes name *what* went wrong, not *the data*.
- **YAML only** (`.yml`) for config, overrides and reports. Recorded upstream responses and contract fixtures stay `.json`.
- **Vendor-neutral naming:** no product or customer names in code, docs, samples, messages or PR text; say “the upstream”.
- **Deterministic output:** the converter writes no timestamps, so a regenerated `mapping.yml` diffs cleanly in git.
- **Anything that goes into a URL is validated and URL-encoded** (`engine/executor.py`); do not build URLs by string concatenation elsewhere.

## 8. Test map

| Test file | Covers |
|---|---|
| `test_coerce_extract.py` | type conversion, JSONPath extraction, statuses |
| `test_config_validation.py` | every config rule |
| `test_converter.py` | Excel → config, warnings, overrides, determinism, no host/ID leakage |
| `test_converter_layouts.py` | different sheet layouts, header-label variants, path rules |
| `test_engine.py` | planner + executor + assembler against scripted upstream responses |
| `test_inputs.py` | request inputs |
| `test_auth.py` | outbound credentials, secrecy, `probe`, credential-demanding mock |
| `test_api.py` | HTTP behaviour, multi-project, API key, reload, readiness |
| `test_envfile_check.py` | `.env` parsing, `check` |
| `test_cli.py` | commands, `selftest`, `validate --samples` |
| `test_contract.py` | golden-case replay |
| `conftest.py` | shared fixtures: sample sheet → converted config → wrapper wired to the mock |
