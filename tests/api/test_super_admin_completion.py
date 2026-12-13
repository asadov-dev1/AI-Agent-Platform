"""Super-admin completion: model policy, consent-based support access and
managed documentation/changelog content."""
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app.agents.model_router import ModelRouter
from app.core.config import get_settings
from app.domain.audit.models import AuditLog
from app.domain.conversations.models import Conversation, Message
from app.domain.platform.models import SupportAccessGrant
from app.services.platform_settings_service import get_settings_document
from tests.api.test_super_admin import _superadmin
from tests.org_helpers import relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")
SA = "/api/v1/super-admin"


async def test_model_policy_is_validated_and_enforced(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    settings = get_settings()
    configured = sorted(ModelRouter.configured_models(settings))
    catalog = (await client.get(f"{SA}/models", headers=headers)).json()
    assert catalog["configured_models"] == configured

    # An arbitrary, unconfigured model can never be added.
    bad = await client.put(f"{SA}/settings/model_policy", headers=headers,
                           json={"allowed_models": ["evil/unbudgeted-model"]})
    assert bad.status_code == 422
    assert (await client.put(f"{SA}/settings/model_policy", headers=headers, json={"allowed_models": []})).status_code == 422

    default = settings.openrouter_model
    ok = await client.put(f"{SA}/settings/model_policy", headers=headers,
                          json={"allowed_models": [default], "default_model": default, "fallback_models": []})
    assert ok.status_code == 200, ok.text

    await get_settings_document(db_session)
    router = ModelRouter(settings)
    assert {e["model_id"] for e in router.catalog()} == {default}
    others = [m for m in configured if m != default]
    for model in others:
        assert not router.is_allowed_model(model)
    audit = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "superadmin.settings.update", AuditLog.resource_id == "model_policy")
    )).scalar_one()
    assert audit.details["after"]["allowed_models"] == [default]


async def test_support_access_requires_consent_and_expires(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    user_headers = await register_and_login(client, "support_target")
    uid = await user_id_of(client, user_headers)
    other_headers = await register_and_login(client, "bystander")
    conv = Conversation(user_id=uid, title="private thread")
    db_session.add(conv)
    await db_session.flush()
    db_session.add(Message(conversation_id=conv.id, role="user", content="my secret plan"))
    await db_session.commit()

    short = await client.post(f"{SA}/users/{uid}/support-access", headers=headers, json={"reason": "short"})
    assert short.status_code == 422
    created = await client.post(f"{SA}/users/{uid}/support-access", headers=headers,
                                json={"reason": "Investigating a failed chat reply", "duration_minutes": 30})
    assert created.status_code == 201, created.text
    grant_id = created.json()["id"]

    # Nothing is visible before consent.
    assert (await client.get(f"{SA}/support-access/{grant_id}/conversations", headers=headers)).status_code == 403
    # Another user cannot approve someone else's grant.
    assert (await client.post(f"/api/v1/account/support-access/{grant_id}/approve", headers=other_headers)).status_code == 404

    mine = (await client.get("/api/v1/account/support-access", headers=user_headers)).json()
    assert mine[0]["status"] == "pending" and mine[0]["reason"].startswith("Investigating")
    approved = await client.post(f"/api/v1/account/support-access/{grant_id}/approve", headers=user_headers)
    assert approved.status_code == 200 and approved.json()["status"] == "approved"

    convs = (await client.get(f"{SA}/support-access/{grant_id}/conversations", headers=headers)).json()
    assert [c["id"] for c in convs] == [conv.id]
    msgs = (await client.get(f"{SA}/support-access/{grant_id}/conversations/{conv.id}", headers=headers)).json()
    assert msgs[0]["content"] == "my secret plan"
    assert set(msgs[0]) == {"id", "role", "content", "status", "created_at"}
    views = (await db_session.execute(
        select(AuditLog).where(AuditLog.action == "superadmin.support_access.view", AuditLog.outcome == "success")
    )).scalars().all()
    assert len(views) == 2

    # Expiry is enforced on read, without a background job.
    await db_session.execute(update(SupportAccessGrant).where(SupportAccessGrant.id == grant_id)
                             .values(expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    await db_session.commit()
    assert (await client.get(f"{SA}/support-access/{grant_id}/conversations", headers=headers)).status_code == 403

    # Revocation by the user.
    second = (await client.post(f"{SA}/users/{uid}/support-access", headers=headers,
                                json={"reason": "Second look at the same thread"})).json()["id"]
    await client.post(f"/api/v1/account/support-access/{second}/approve", headers=user_headers)
    assert (await client.post(f"/api/v1/account/support-access/{second}/revoke", headers=user_headers)).status_code == 200
    assert (await client.get(f"{SA}/support-access/{second}/conversations", headers=headers)).status_code == 403


async def test_content_draft_publish_and_history(client, db_session):
    headers, _ = await _superadmin(client, db_session)
    created = await client.post(f"{SA}/content", headers=headers, json={
        "kind": "docs", "slug": "getting-started", "title": "Getting started", "body": "v1 body"})
    assert created.status_code == 201, created.text
    entry = created.json()
    assert (await client.post(f"{SA}/content", headers=headers, json={
        "kind": "docs", "slug": "Bad Slug", "title": "x", "body": "x"})).status_code == 422
    assert (await client.get("/api/v1/public/content/docs/getting-started")).status_code == 404

    await client.post(f"{SA}/content/{entry['id']}/publish", headers=headers, json={})
    saved = await client.put(f"{SA}/content/{entry['id']}", headers=headers,
                             json={"title": "Getting started", "body": "v2 draft", "expected_version": 1})
    assert saved.json()["version"] == 2
    stale = await client.put(f"{SA}/content/{entry['id']}", headers=headers,
                             json={"title": "x", "body": "x", "expected_version": 1})
    assert stale.status_code == 409

    public = (await client.get("/api/v1/public/content/docs/getting-started")).json()
    assert public["body"] == "v1 body"  # the draft is never served
    await client.post(f"{SA}/content/{entry['id']}/publish", headers=headers, json={"version": 2})
    assert (await client.get("/api/v1/public/content/docs/getting-started")).json()["body"] == "v2 draft"

    restored = await client.post(f"{SA}/content/{entry['id']}/restore", headers=headers, json={"version": 1})
    assert restored.json()["version"] == 3 and restored.json()["body"] == "v1 body"
    revisions = (await client.get(f"{SA}/content/{entry['id']}/revisions", headers=headers)).json()
    assert [r["version"] for r in revisions] == [3, 2, 1]
    assert [e["slug"] for e in (await client.get("/api/v1/public/content/docs")).json()] == ["getting-started"]
    user = await register_and_login(client, "nosy_user")
    assert (await client.get(f"{SA}/content", headers=user)).status_code == 403
