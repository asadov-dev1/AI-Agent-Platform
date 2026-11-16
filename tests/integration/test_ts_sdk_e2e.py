"""The TypeScript SDK (compiled build) against the real application over HTTP."""
import asyncio
import json
import shutil
import sys
from pathlib import Path

import pytest

from tests.integration.test_sdk_e2e import _register, base_url  # noqa: F401  (fixture re-export)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "sdks" / "python"))
from aiagent_platform.management import ManagementClient  # noqa: E402

TS = Path(__file__).resolve().parents[2] / "sdks" / "typescript"
pytestmark = [
    pytest.mark.asyncio,
    pytest.mark.skipif(shutil.which("node") is None or not (TS / "dist" / "index.js").exists(),
                       reason="needs node and a built sdks/typescript (npm run build)"),
]


async def test_typescript_sdk_end_to_end(base_url):  # noqa: F811
    def keys():
        _register(base_url, "ts_user")
        with ManagementClient(base_url) as m:
            m.login("ts_user", "correct-horse-battery")
            full = m.create_key("ts", ["conversations:read", "conversations:write", "goals:read", "goals:write", "agents:read"])
            narrow = m.create_key("narrow", ["agents:read"])
            return full["key"], narrow["key"]

    full, narrow = await asyncio.to_thread(keys)
    proc = await asyncio.create_subprocess_exec(
        "node", str(TS / "test" / "e2e.mjs"),
        env={"PATH": "/usr/bin:/bin:/usr/local/bin", "BASE_URL": base_url, "FULL_KEY": full, "NARROW_KEY": narrow},
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    stdout, stderr = await asyncio.wait_for(proc.communicate(), 60)
    assert proc.returncode == 0, stderr.decode()
    out = json.loads(stdout)
    assert out["me"]["username"] == "ts_user" and out["listed"] == [out["convId"]]
    assert out["paused"] == "paused" and out["agents"] >= 1
    assert out["narrowDenied"] is True and out["badKey"] is True
