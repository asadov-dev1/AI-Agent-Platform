"""Every write route under /api/v1/admin denies non-admins BEFORE doing anything.

Enumerated from the app's OpenAPI route table (app.routes holds lazily-included
routers in this FastAPI version), so a newly added admin write route is covered
automatically. Anonymous -> 401, ordinary user -> 403. A 422 (body validated
before the permission check) or any 2xx is a failure.
"""
import re

import pytest

from app.main import app
from tests.platform_helpers import register_and_login

WRITE = {"POST", "PUT", "PATCH", "DELETE"}


def _admin_write_routes():
    out = []
    for path, ops in app.openapi()["paths"].items():
        if path.startswith("/api/v1/admin"):
            for m in sorted(k.upper() for k in ops if k.upper() in WRITE):
                out.append((m, re.sub(r"\{[^}]+\}", "1", path)))
    return out


ROUTES = _admin_write_routes()


def test_sweep_found_the_admin_write_surface():
    assert len(ROUTES) >= 20, ROUTES


@pytest.mark.asyncio
async def test_admin_write_routes_deny_anonymous_and_ordinary_users(client):
    headers = await register_and_login(client, "sweep_plain_user")
    bad = []
    for method, path in ROUTES:
        anon = await client.request(method, path, json={})
        user = await client.request(method, path, json={}, headers=headers)
        if anon.status_code != 401 or user.status_code != 403:
            bad.append(f"{method} {path}: anon={anon.status_code} user={user.status_code}")
    assert not bad, f"{len(bad)}/{len(ROUTES)} routes:\n" + "\n".join(bad)
