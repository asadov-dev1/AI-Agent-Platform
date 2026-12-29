"""Keep CLI configuration (API key, project index, project knowledge,
sessions) out of the developer's home directory during tests."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def isolated_aiagent_config(tmp_path, monkeypatch):
    monkeypatch.setenv("AIAGENT_CONFIG_DIR", str(tmp_path / ".aiagent-config"))
