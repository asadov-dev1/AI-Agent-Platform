"""Version-independent API smoke test for rollback drills (stdlib only).

    python api_smoke.py <base-url> <username> [--existing] [--check-file=ID:SHA256]

Without --existing: register, then the full flow. With --existing: log in as a
user created by a different image version (cross-version session/data check).
Flow: /health, /ready, login, /auth/me, refresh rotation + replay
rejection, workspace + project, file upload and byte-exact download, file list,
conversation create + list. Prints one PASS/FAIL line per step; exit 0 only if all pass.
Only ever pointed at a disposable drill stack.
"""
from __future__ import annotations

import hashlib
import json
import sys
import urllib.error
import urllib.request
import uuid

BASE, USER = sys.argv[1].rstrip("/"), sys.argv[2]
EXISTING = "--existing" in sys.argv
PW = "Drill-Passw0rd-not-secret-" + "x" * 8
failures = 0


def call(method, path, body=None, token=None, raw=None, ctype=None, expect=None):
    data, headers = None, {}
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    if raw is not None:
        data, headers["Content-Type"] = raw, ctype
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(BASE + path, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def check(name, ok, detail=""):
    global failures
    print(f"  {'PASS' if ok else 'FAIL'}  {name}{'' if ok else ': ' + detail[:300]}")
    failures += 0 if ok else 1
    return ok


s, b = call("GET", "/health"); check("/health", s == 200, f"{s} {b!r}")
s, b = call("GET", "/ready"); check("/ready", s == 200, f"{s} {b!r}")
if not EXISTING:
    s, b = call("POST", "/api/v1/auth/register", {"username": USER, "password": PW})
    check("register", s == 201, f"{s} {b!r}")
s, b = call("POST", "/api/v1/auth/login", {"username": USER, "password": PW})
if not check("login", s == 200, f"{s} {b!r}"):
    sys.exit(1)
tok = json.loads(b)
s, b = call("GET", "/api/v1/auth/me", token=tok["access_token"])
check("/auth/me", s == 200 and json.loads(b).get("username") == USER, f"{s} {b!r}")
s, b = call("POST", "/api/v1/auth/refresh", {"refresh_token": tok["refresh_token"]})
check("refresh rotation", s == 200, f"{s} {b!r}")
new = json.loads(b) if s == 200 else tok
s2, b2 = call("POST", "/api/v1/auth/refresh", {"refresh_token": tok["refresh_token"]})
check("refresh replay rejected", s2 == 401, f"{s2} {b2!r}")
# Replay revokes the family (by design): log in again for the rest of the flow.
s, b = call("POST", "/api/v1/auth/login", {"username": USER, "password": PW})
at = json.loads(b)["access_token"] if s == 200 else new["access_token"]

s, b = call("POST", "/api/v1/workspaces", {"name": "ws-" + uuid.uuid4().hex[:6]}, token=at)
check("create workspace", s == 201, f"{s} {b!r}")
wid = json.loads(b).get("id") if s == 201 else None
s, b = call("POST", f"/api/v1/projects?workspace_id={wid}", {"name": "p-" + uuid.uuid4().hex[:6]}, token=at)
check("create project", s == 201, f"{s} {b!r}")
pid = json.loads(b).get("id") if s == 201 else None

payload = ("rollback drill " + uuid.uuid4().hex + "\n").encode() * 50
boundary = uuid.uuid4().hex
body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"drill.txt\"\r\n"
        f"Content-Type: text/plain\r\n\r\n").encode() + payload + f"\r\n--{boundary}--\r\n".encode()
s, b = call("POST", f"/api/v1/projects/{pid}/files", token=at, raw=body, ctype=f"multipart/form-data; boundary={boundary}")
check("upload file", s == 201, f"{s} {b!r}")
fid = json.loads(b).get("id") if s == 201 else None
s, b = call("GET", f"/api/v1/files/{fid}/content", token=at)
check("download file byte-exact", s == 200 and b == payload, f"{s} len={len(b)}")
s, b = call("GET", f"/api/v1/projects/{pid}/files", token=at)
check("list files", s == 200 and any(f.get("id") == fid for f in json.loads(b)), f"{s} {b!r}")
s, b = call("POST", "/api/v1/conversations", {"title": "drill"}, token=at)
check("create conversation", s == 201, f"{s} {b!r}")
s, b = call("GET", "/api/v1/conversations", token=at)
check("list conversations", s == 200, f"{s} {b!r}")
if fid:
    print(f"  STATE file={fid}:{hashlib.sha256(payload).hexdigest()}")
print(f"  STATE token={at}")
for arg in sys.argv:
    if arg.startswith("--check-token="):
        # an access token issued by the OTHER image version (same APP_SECRET_KEY)
        s, b = call("GET", "/api/v1/auth/me", token=arg.split("=", 1)[1])
        check("access token from the other version accepted", s == 200, f"{s} {b!r}")
    if arg.startswith("--check-file="):
        # a file uploaded by the OTHER image version must still download byte-exact
        prior_id, prior_sha = arg.split("=", 1)[1].split(":")
        s, b = call("GET", f"/api/v1/files/{prior_id}/content", token=at)
        check(f"file {prior_id} from the other version byte-exact", s == 200 and hashlib.sha256(b).hexdigest() == prior_sha,
              f"{s} len={len(b)}")
print(f"smoke {'PASSED' if failures == 0 else f'FAILED ({failures})'} against {BASE} as {USER}")
sys.exit(1 if failures else 0)
