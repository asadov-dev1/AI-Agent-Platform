"""CLI credential storage: ``$XDG_CONFIG_HOME/aiagent/config.json`` (mode 0600).

Only the API key and base URL are stored -- never the account password.
Environment variables (AIAGENT_API_KEY, AIAGENT_BASE_URL) override the file.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

DEFAULT_BASE_URL = "http://localhost:8000"


def config_path() -> Path:
    base = os.environ.get("AIAGENT_CONFIG_DIR") or os.path.join(
        os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "aiagent")
    return Path(base) / "config.json"


def load() -> dict:
    try:
        data = json.loads(config_path().read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save(data: dict) -> None:
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Create with 0600 from the first byte; never write the key into a
    # world-readable file, even briefly.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2)
    os.chmod(path, 0o600)


def clear() -> bool:
    try:
        config_path().unlink()
        return True
    except FileNotFoundError:
        return False


def resolve() -> tuple[str | None, str]:
    cfg = load()
    key = os.environ.get("AIAGENT_API_KEY") or cfg.get("api_key")
    url = os.environ.get("AIAGENT_BASE_URL") or cfg.get("base_url") or DEFAULT_BASE_URL
    return key, url
