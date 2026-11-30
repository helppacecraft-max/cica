"""Optional `.env` file support (no extra dependency).

Format: one ``KEY=VALUE`` per line. Blank lines and lines starting with ``#`` are ignored; an optional
leading ``export `` is accepted; a value wrapped in matching single or double quotes is unwrapped; there
is NO inline-comment stripping (values such as JSON or URLs may legitimately contain ``#``).
Real environment variables always win over the file, so a deployment can override it.
"""

from __future__ import annotations

import os
from pathlib import Path


class EnvFileError(Exception):
    pass


def parse_env_text(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].lstrip()
        key, sep, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or not key or not key.replace("_", "").isalnum():
            raise EnvFileError(f"line {n}: expected KEY=VALUE (a key is letters, digits and underscores)")
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        out[key] = value
    return out


def load_environ(env_file: str | None = None, base: dict[str, str] | None = None) -> tuple[dict[str, str], str | None]:
    """Merge ``.env`` (given path, else ./.env if present) under the real environment.

    Returns (environment, path actually used or None)."""
    real = dict(os.environ if base is None else base)
    path = Path(env_file) if env_file else Path(".env")
    if not path.is_file():
        if env_file:
            raise EnvFileError(f"env file not found: {path}")
        return real, None
    try:
        from_file = parse_env_text(path.read_text(encoding="utf-8"))
    except EnvFileError as e:
        raise EnvFileError(f"{path}: {e}") from None
    return {**from_file, **real}, str(path)  # real environment wins
