"""`.env` support and the `check` command."""
from __future__ import annotations

import pytest

from api_wrapper.cli import main
from api_wrapper.envfile import EnvFileError, load_environ, parse_env_text

SECRET = "S3cr3t-VALUE-xyz"


# ---- .env parsing ----------------------------------------------------------------------------
def test_parse_basics():
    t = '''
# a comment
UPSTREAM_X_BASE_URL=https://host:10408

export UPSTREAM_X_AUTH=header
UPSTREAM_X_TOKEN = "quoted value"
UPSTREAM_X_PASSWORD='single quoted'
UPSTREAM_X_EMPTY=
'''
    assert parse_env_text(t) == {
        "UPSTREAM_X_BASE_URL": "https://host:10408", "UPSTREAM_X_AUTH": "header",
        "UPSTREAM_X_TOKEN": "quoted value", "UPSTREAM_X_PASSWORD": "single quoted", "UPSTREAM_X_EMPTY": "",
    }


def test_values_are_not_mangled():
    got = parse_env_text('A=has # hash\nB=a=b=c\nC={"X-Tenant":"acme"}\nD=C:\\certs\\ca.pem\nE=it\'s')
    assert got["A"] == "has # hash"          # no inline-comment stripping
    assert got["B"] == "a=b=c" and got["C"] == '{"X-Tenant":"acme"}'
    assert got["D"] == "C:\\certs\\ca.pem" and got["E"] == "it's"


@pytest.mark.parametrize("bad", ["JUSTAWORD", "=novalue", "BAD KEY=1", "BAD-KEY=1"])
def test_bad_lines_report_the_line_number(bad):
    with pytest.raises(EnvFileError, match="line 2"):
        parse_env_text("OK=1\n" + bad)


def test_real_environment_wins_over_file(tmp_path):
    f = tmp_path / ".env"
    f.write_text("A=from_file\nB=from_file\n")
    env, used = load_environ(str(f), base={"B": "from_real_env"})
    assert env["A"] == "from_file" and env["B"] == "from_real_env" and used == str(f)


def test_default_dotenv_is_used_only_if_present_and_explicit_missing_file_is_an_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert load_environ(base={"X": "1"}) == ({"X": "1"}, None)
    (tmp_path / ".env").write_text("Y=2\n")
    env, used = load_environ(base={"X": "1"})
    assert env == {"Y": "2", "X": "1"} and used == ".env"
    with pytest.raises(EnvFileError, match="not found"):
        load_environ(str(tmp_path / "nope.env"), base={})


def test_malformed_env_file_names_the_file(tmp_path):
    f = tmp_path / "my.env"
    f.write_text("oops\n")
    with pytest.raises(EnvFileError, match="my.env: line 1"):
        load_environ(str(f), base={})


# ---- check command --------------------------------------------------------------------------
def run_check(converted, env_text, tmp_path, capsys, monkeypatch, real_env=None):
    for k in [k for k in __import__("os").environ if k.startswith(("UPSTREAM_", "WRAPPER_"))]:
        monkeypatch.delenv(k)
    for k, v in (real_env or {}).items():
        monkeypatch.setenv(k, v)
    f = tmp_path / "t.env"
    f.write_text(env_text)
    rc = main(["check", "--config-dir", str(converted[1]), "--env-file", str(f)])
    return rc, capsys.readouterr().out


def test_check_ready_project_shows_settings_but_no_secrets(converted, tmp_path, capsys, monkeypatch):
    rc, out = run_check(converted, f"""
UPSTREAM_DEMO_BASE_URL=https://user:{SECRET}@host.example:10408
UPSTREAM_DEMO_AUTH=header
UPSTREAM_DEMO_AUTH_HEADER_NAME=X-Key
UPSTREAM_DEMO_AUTH_HEADER_VALUE={SECRET}
UPSTREAM_DEMO_HEADERS={{"X-Tenant":"{SECRET}"}}
WRAPPER_API_KEY_DEMO={SECRET}
""", tmp_path, capsys, monkeypatch)
    assert rc == 0 and "STATUS .............. READY" in out
    assert "https://***@host.example:10408" in out            # URL shown, embedded credentials masked
    assert "header 'X-Key' value set" in out and "X-Tenant" in out
    assert "required from callers" in out
    assert SECRET not in out                                   # nothing secret is ever printed


def test_check_tells_you_exactly_what_is_missing(converted, tmp_path, capsys, monkeypatch):
    rc, out = run_check(converted, "UPSTREAM_DEMO_AUTH=header\n", tmp_path, capsys, monkeypatch)
    assert rc == 1 and "NOT READY" in out
    assert "UPSTREAM_DEMO_BASE_URL" in out                    # names the variable to set
    assert "AUTH_HEADER_VALUE" in out
    assert "OPEN" in out                                       # also warns the wrapper's own API is unprotected


def test_check_real_env_overrides_the_file(converted, tmp_path, capsys, monkeypatch):
    rc, out = run_check(converted, "UPSTREAM_DEMO_BASE_URL=http://from-file:1\n", tmp_path, capsys, monkeypatch,
                        real_env={"UPSTREAM_DEMO_BASE_URL": "http://from-real-env:2"})
    assert "from-real-env" in out and "from-file" not in out and rc == 0


def test_check_picks_up_dotenv_in_cwd(converted, tmp_path, capsys, monkeypatch):
    for k in [k for k in __import__("os").environ if k.startswith(("UPSTREAM_", "WRAPPER_"))]:
        monkeypatch.delenv(k)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("UPSTREAM_DEMO_BASE_URL=http://auto:1\n")
    assert main(["check", "--config-dir", str(converted[1])]) == 0
    out = capsys.readouterr().out
    assert "settings from .env" in out and "http://auto:1" in out


def test_check_flags_bad_mapping_config_and_empty_dir(tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert main(["check", "--config-dir", str(tmp_path / "nothing")]) == 1
    assert "No projects found" in capsys.readouterr().out
    d = tmp_path / "configs" / "p"
    d.mkdir(parents=True)
    (d / "mapping.yml").write_text("project: p\nsources: {}\nfields: []\n")
    assert main(["check", "--config-dir", str(tmp_path / "configs")]) == 1
    assert "MAPPING CONFIG INVALID" in capsys.readouterr().out


def test_check_with_missing_explicit_env_file_fails_clearly(converted, tmp_path, capsys):
    assert main(["check", "--config-dir", str(converted[1]), "--env-file", str(tmp_path / "missing.env")]) == 1
    assert "env file not found" in capsys.readouterr().out


# ---- probe reads the same .env ------------------------------------------------------------------
def test_probe_uses_the_env_file(tmp_path, capsys, monkeypatch):
    for k in [k for k in __import__("os").environ if k.startswith("UPSTREAM_")]:
        monkeypatch.delenv(k)
    f = tmp_path / "p.env"
    f.write_text("UPSTREAM_DEMO_BASE_URL=http://127.0.0.1:1\nUPSTREAM_DEMO_AUTH=bearer\n")   # token missing on purpose
    assert main(["probe", "--project", "demo", "--path", "/x", "--env-file", str(f)]) == 1
    assert "needs a token" in capsys.readouterr().out
