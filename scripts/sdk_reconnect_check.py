"""Python SDK against the ISOLATED E2E stack (scripts/e2e_stack.sh, :8110): auth,
error mapping, and reconnection across an API outage with ONE long-lived client.

    .venv/bin/python scripts/sdk_reconnect_check.py http://127.0.0.1:8110

Refuses any URL other than a loopback port that is not 8001 (the live API).
"""
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "sdks" / "python"))
from aiagent_platform import AuthenticationError, Client, PermissionDeniedError  # noqa: E402
from aiagent_platform.errors import ConnectionFailed, NotFoundError  # noqa: E402
from aiagent_platform.management import ManagementClient  # noqa: E402

URL = sys.argv[1].rstrip("/")
if not re.fullmatch(r"http://127\.0\.0\.1:(?!8001\b)\d+", URL):
    raise SystemExit("refusing: not an isolated loopback API")
REPO = Path(__file__).resolve().parents[1]
fails = 0


def check(name, ok, detail=""):
    global fails
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else ': ' + str(detail)[:200]}")
    fails += 0 if ok else 1


user, pw = f"sdkrc_{uuid.uuid4().hex[:8]}", "correct-horse-battery-staple"
httpx.post(f"{URL}/api/v1/auth/register", json={"username": user, "password": pw}).raise_for_status()
with ManagementClient(URL) as m:
    m.login(user, pw)
    key = m.create_key("reconnect", ["conversations:read", "conversations:write", "agents:read"])["key"]
    narrow = m.create_key("narrow", ["agents:read"])["key"]

c = Client(key, base_url=URL, max_retries=0, timeout=5)
check("API key auth: me()", c.me() is not None)
conv = c.conversations.create("reconnect-check")
check("create conversation", conv.id > 0)
try:
    Client("aiak_invalid_" + "x" * 30, base_url=URL, max_retries=0).me(); check("bad key -> AuthenticationError", False)
except AuthenticationError:
    check("bad key -> AuthenticationError", True)
try:
    Client(narrow, base_url=URL, max_retries=0).conversations.list(); check("narrow scope -> PermissionDeniedError", False)
except PermissionDeniedError:
    check("narrow scope -> PermissionDeniedError", True)
try:
    c.conversations.messages(2_000_000_000); check("unknown id -> NotFoundError", False)
except NotFoundError:
    check("unknown id -> NotFoundError", True)

print("  ..   stopping the isolated API (scripts/e2e_stack.sh down)")
subprocess.run([str(REPO / "scripts" / "e2e_stack.sh"), "down"], check=True, capture_output=True)
# `down` only signals (graceful shutdown): wait until nothing accepts on the port.
for _ in range(60):
    try:
        httpx.get(f"{URL}/health", timeout=1)
        time.sleep(0.5)
    except httpx.HTTPError:
        break
else:
    raise SystemExit("isolated API did not stop")
try:
    c.conversations.list(); check("during outage -> ConnectionFailed", False, "call succeeded")
except ConnectionFailed:
    check("during outage -> ConnectionFailed (typed, no hang)", True)
except Exception as exc:  # noqa: BLE001
    check("during outage -> ConnectionFailed", False, type(exc).__name__)

print("  ..   restarting the isolated API (scripts/e2e_stack.sh up)")
subprocess.run([str(REPO / "scripts" / "e2e_stack.sh"), "up"], check=True, capture_output=True)
for _ in range(60):
    try:
        if httpx.get(f"{URL}/health", timeout=2).status_code == 200:
            break
    except httpx.HTTPError:
        time.sleep(1)
ids = [x.id for x in c.conversations.list()]
check("same client works after restart (reconnect), data persisted", conv.id in ids, ids[:5])
c.close()
print(f"sdk reconnect check {'PASSED' if fails == 0 else f'FAILED ({fails})'}")
sys.exit(1 if fails else 0)
