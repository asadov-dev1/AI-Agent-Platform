"""Super-admin control center API (``/api/v1/super-admin``).

Access: ``Permission.superadmin_access`` (role ``superadmin`` only; a
denial is audited) plus an explicit role check, interactive login only
(API keys never carry platform permissions), and a dedicated per-user
rate limit. Requests are bearer-token authenticated, so they are not
exposed to CSRF (no ambient cookie credentials).

Ordinary administration (/api/v1/admin/*: quotas, ops, billing,
marketplace moderation, organizations) is reused by the control center
UI directly; super administrators hold every one of those permissions.
"""
from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Body, Depends, Path, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies.auth import require_permission
from app.api.dependencies.params import POSTGRES_INTEGER_MAX
from app.api.dependencies.rate_limit import rate_limiter
from app.core.permissions import Permission
from app.database.session import get_db_session
from app.domain.users.models import User
from app.schemas.admin import AuditLogResponse
from app.services.audit_service import AuditService
from app.services.platform_settings_service import PlatformSettingsService
from app.services.super_admin_service import SuperAdminService, require_superadmin_role


async def _superadmin(
    user: User = Depends(require_permission(Permission.superadmin_access)),
) -> User:
    require_superadmin_role(user)
    return user


router = APIRouter(
    prefix="/api/v1/super-admin",
    tags=["super-admin"],
    dependencies=[Depends(rate_limiter("super_admin", 240))],
)

IdPath = Annotated[int, Path(ge=1, le=POSTGRES_INTEGER_MAX)]
Admin = Annotated[User, Depends(_superadmin)]
Session = Annotated[AsyncSession, Depends(get_db_session)]


class ReasonBody(BaseModel):
    reason: str = Field(default="", max_length=300)


class DeleteBody(BaseModel):
    confirm_username: str = Field(min_length=1, max_length=64)
    reason: str = Field(default="", max_length=300)


class RoleBody(BaseModel):
    role: Literal["user", "admin", "superadmin"]


class ContactStatusBody(BaseModel):
    status: Literal["new", "handled", "spam"]


class ContactMessageResponse(BaseModel):
    id: int
    kind: str
    name: str
    email: str
    subject: str
    message: str
    status: str
    handled_by: int | None
    created_at: datetime

    model_config = {"from_attributes": True}


@router.get("/dashboard")
async def dashboard(_admin: Admin, session: Session) -> dict:
    return await SuperAdminService(session).dashboard()


# ----- users -------------------------------------------------------------------


@router.get("/users")
async def list_users(
    _admin: Admin, session: Session,
    search: str | None = Query(default=None, min_length=1, max_length=64),
    status: Literal["active", "suspended", "deleted"] | None = None,
    role: Literal["user", "admin", "superadmin"] | None = None,
    before_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    limit: int = Query(default=50, ge=1, le=200),
) -> list[dict]:
    return await SuperAdminService(session).list_users(
        search=search, status=status, role=role, before_id=before_id, limit=limit
    )


@router.get("/users/{user_id}")
async def user_detail(user_id: IdPath, _admin: Admin, session: Session) -> dict:
    return await SuperAdminService(session).user_detail(user_id)


async def _commit(session: AsyncSession, result):
    await session.commit()
    return result


@router.post("/users/{user_id}/suspend")
async def suspend_user(user_id: IdPath, request: Request, admin: Admin, session: Session,
                       body: ReasonBody = Body(default_factory=ReasonBody)) -> dict:
    return await _commit(session, await SuperAdminService(session).set_active(admin, user_id, False, body.reason, request))


@router.post("/users/{user_id}/reactivate")
async def reactivate_user(user_id: IdPath, request: Request, admin: Admin, session: Session,
                          body: ReasonBody = Body(default_factory=ReasonBody)) -> dict:
    return await _commit(session, await SuperAdminService(session).set_active(admin, user_id, True, body.reason, request))


@router.post("/users/{user_id}/delete")
async def delete_user(user_id: IdPath, body: DeleteBody, request: Request, admin: Admin, session: Session) -> dict:
    """Soft delete: deactivates, ends sessions, revokes API keys and keeps
    all data. Reversible with /restore."""
    return await _commit(
        session, await SuperAdminService(session).soft_delete(admin, user_id, body.confirm_username, body.reason, request)
    )


@router.post("/users/{user_id}/restore")
async def restore_user(user_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).restore(admin, user_id, request))


@router.post("/users/{user_id}/revoke-sessions")
async def revoke_sessions(user_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).revoke_sessions(admin, user_id, request))


@router.post("/users/{user_id}/revoke-api-keys")
async def revoke_api_keys(user_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).revoke_api_keys(admin, user_id, request))


@router.post("/users/{user_id}/force-password-reset")
async def force_password_reset(user_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).force_password_reset(admin, user_id, request))


@router.put("/users/{user_id}/role")
async def set_role(user_id: IdPath, body: RoleBody, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).set_role(admin, user_id, body.role, request))


# ----- organizations, jobs, executions -------------------------------------------


@router.get("/organizations")
async def list_organizations(
    _admin: Admin, session: Session,
    search: str | None = Query(default=None, min_length=1, max_length=64),
    status: Literal["active", "suspended", "deleted"] | None = None,
    limit: int = Query(default=100, ge=1, le=200),
) -> list[dict]:
    return await SuperAdminService(session).list_organizations(search=search, status=status, limit=limit)


@router.get("/jobs")
async def list_jobs(
    _admin: Admin, session: Session,
    status: Literal["queued", "running", "completed", "failed", "cancelled"] | None = None,
    job_type: str | None = Query(default=None, min_length=1, max_length=48),
    limit: int = Query(default=100, ge=1, le=200),
) -> list[dict]:
    return await SuperAdminService(session).list_jobs(status=status, job_type=job_type, limit=limit)


@router.post("/jobs/{job_id}/cancel")
async def cancel_job(job_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).cancel_job(admin, job_id, request))


@router.post("/jobs/{job_id}/retry")
async def retry_job(job_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    return await _commit(session, await SuperAdminService(session).retry_job(admin, job_id, request))


@router.get("/executions")
async def list_executions(
    _admin: Admin, session: Session,
    status: str | None = Query(default=None, min_length=1, max_length=16),
    limit: int = Query(default=100, ge=1, le=200),
) -> list[dict]:
    return await SuperAdminService(session).list_executions(status=status, limit=limit)


# ----- global configuration ----------------------------------------------------


@router.get("/settings")
async def get_settings_document(_admin: Admin, session: Session) -> dict:
    return (await PlatformSettingsService(session).current()).model_dump()


@router.put("/settings/{key}")
async def put_setting(
    key: Literal["feature_flags", "registration", "maintenance", "announcement", "model_policy"],
    request: Request, admin: Admin, session: Session, value: dict = Body(...),
) -> dict:
    before, after = await PlatformSettingsService(session).update(key, value, admin.id)
    await AuditService(session).record(
        "superadmin.settings.update", actor_user_id=admin.id, resource_type="platform_setting",
        resource_id=key, details={"before": before, "after": after}, request=request,
    )
    await session.commit()
    return after


@router.get("/models")
async def model_catalog(_admin: Admin, session: Session) -> dict:
    """The environment-configured models (the universe the policy may
    narrow), the stored policy and what is effective now. No keys."""
    from app.agents.model_router import ModelRouter
    from app.core.config import get_settings

    settings = get_settings()
    policy = (await PlatformSettingsService(session).current()).model_policy
    router = ModelRouter(settings)
    return {
        "configured_models": sorted(ModelRouter.configured_models(settings)),
        "environment_default_model": settings.openrouter_model,
        "environment_fallbacks": settings.model_fallback_map().get("*", []),
        "policy": policy.model_dump(),
        "effective_default_model": router.default_model,
        "effective_allowed_models": [e["model_id"] for e in router.catalog()],
        "effective_fallbacks": router.fallbacks_for(router.default_model),
    }


# ----- AI providers (added here; no env or code change) ---------------------------


class ProviderCreateBody(BaseModel):
    slug: str = Field(min_length=2, max_length=40, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")
    display_name: str = Field(min_length=1, max_length=80)
    endpoint: str = Field(min_length=12, max_length=280)
    api_key: str = Field(min_length=8, max_length=500)
    models: list[str] = Field(default_factory=list, max_length=200)


class ProviderUpdateBody(BaseModel):
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    endpoint: str | None = Field(default=None, min_length=12, max_length=280)
    api_key: str | None = Field(default=None, min_length=8, max_length=500)
    models: list[str] | None = Field(default=None, max_length=200)
    enabled: bool | None = None


def _provider_service(session):
    from app.core.config import get_settings
    from app.services.llm_provider_admin_service import LlmProviderAdminService

    return LlmProviderAdminService(session, get_settings())


async def _provider_audit(session, admin, action, row, request, **details):
    # Never the key: only which fields changed.
    await AuditService(session).record(
        f"superadmin.provider.{action}", actor_user_id=admin.id, resource_type="llm_provider",
        resource_id=row.id, details={"slug": row.slug, **details}, request=request,
    )


@router.get("/providers")
async def list_providers(_admin: Admin, session: Session) -> list[dict]:
    return await _provider_service(session).list()


@router.post("/providers", status_code=201)
async def create_provider(body: ProviderCreateBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.llm_provider_admin_service import view

    row = await _provider_service(session).create(
        body.slug, body.display_name, body.endpoint, body.api_key, body.models, admin.id
    )
    await _provider_audit(session, admin, "create", row, request, endpoint=row.endpoint, models=len(row.models))
    await session.commit()
    await session.refresh(row)
    return view(row)


@router.patch("/providers/{provider_id}")
async def update_provider(provider_id: IdPath, body: ProviderUpdateBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.llm_provider_admin_service import view

    row, changed = await _provider_service(session).update(
        provider_id, display_name=body.display_name, endpoint=body.endpoint, api_key=body.api_key,
        models=body.models, enabled=body.enabled, actor=admin.id,
    )
    await _provider_audit(session, admin, "update", row, request, changed=changed)
    await session.commit()
    await session.refresh(row)
    return view(row)


@router.delete("/providers/{provider_id}", status_code=204)
async def delete_provider(provider_id: IdPath, request: Request, admin: Admin, session: Session) -> None:
    row = await _provider_service(session).delete(provider_id)
    await _provider_audit(session, admin, "delete", row, request)
    await session.commit()


@router.post("/providers/{provider_id}/test")
async def test_provider(provider_id: IdPath, admin: Admin, session: Session, discover: bool = False) -> dict:
    return await _provider_service(session).test(provider_id, discover)


# ----- support access (consent-based, time-limited) ------------------------------


class SupportRequestBody(BaseModel):
    reason: str = Field(min_length=10, max_length=300)
    duration_minutes: int = Field(default=60, ge=15, le=1440)


@router.get("/support-access")
async def list_support_access(
    _admin: Admin, session: Session,
    user_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
) -> list[dict]:
    from app.services.support_access_service import SupportAccessService

    return await SupportAccessService(session).list_for_admin(user_id)


@router.post("/users/{user_id}/support-access", status_code=201)
async def request_support_access(
    user_id: IdPath, body: SupportRequestBody, request: Request, admin: Admin, session: Session
) -> dict:
    from app.services.support_access_service import SupportAccessService

    grant = await SupportAccessService(session).request(admin, user_id, body.reason, body.duration_minutes, request)
    await session.commit()
    return grant


@router.post("/support-access/{grant_id}/revoke")
async def revoke_support_access(grant_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.support_access_service import SupportAccessService

    grant = await SupportAccessService(session).admin_revoke(admin, grant_id, request)
    await session.commit()
    return grant


@router.get("/support-access/{grant_id}/conversations")
async def support_conversations(grant_id: IdPath, request: Request, admin: Admin, session: Session) -> list[dict]:
    from app.services.support_access_service import SupportAccessService

    rows = await SupportAccessService(session).list_conversations(admin, grant_id, request)
    await session.commit()  # the view audit row
    return rows


@router.get("/support-access/{grant_id}/conversations/{conversation_id}")
async def support_conversation_messages(
    grant_id: IdPath, conversation_id: IdPath, request: Request, admin: Admin, session: Session
) -> list[dict]:
    from app.services.support_access_service import SupportAccessService

    rows = await SupportAccessService(session).conversation_messages(admin, grant_id, conversation_id, request)
    await session.commit()
    return rows


# ----- documentation and changelog ------------------------------------------------


Slug = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[a-z0-9]+(-[a-z0-9]+)*$")]


class ContentCreateBody(BaseModel):
    kind: Literal["docs", "changelog"]
    slug: Slug
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=400)
    body: str = Field(min_length=1, max_length=100_000)


class ContentSaveBody(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    summary: str = Field(default="", max_length=400)
    body: str = Field(min_length=1, max_length=100_000)
    expected_version: int = Field(ge=1)


class PublishBody(BaseModel):
    version: int | None = Field(default=None, ge=1)


class RestoreBody(BaseModel):
    version: int = Field(ge=1)


async def _content_audit(session, admin, action, entry, request, **details):
    await AuditService(session).record(
        f"superadmin.content.{action}", actor_user_id=admin.id, resource_type="content_entry",
        resource_id=entry.id, details={"kind": entry.kind, "slug": entry.slug, "version": entry.version, **details},
        request=request,
    )


@router.get("/content")
async def list_content(
    _admin: Admin, session: Session, kind: Literal["docs", "changelog"] | None = None
) -> list[dict]:
    from app.services.content_service import ContentService

    return await ContentService(session).list(kind)


@router.post("/content", status_code=201)
async def create_content(body: ContentCreateBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.content_service import ContentService, entry_view

    entry = await ContentService(session).create(body.kind, body.slug, body.title, body.summary, body.body, admin.id)
    await _content_audit(session, admin, "create", entry, request)
    await session.commit()
    await session.refresh(entry)
    return entry_view(entry)


@router.put("/content/{entry_id}")
async def save_content(entry_id: IdPath, body: ContentSaveBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.content_service import ContentService, entry_view

    entry = await ContentService(session).save(
        entry_id, body.title, body.summary, body.body, body.expected_version, admin.id
    )
    await _content_audit(session, admin, "save", entry, request)
    await session.commit()
    await session.refresh(entry)
    return entry_view(entry)


@router.post("/content/{entry_id}/publish")
async def publish_content(entry_id: IdPath, body: PublishBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.content_service import ContentService, entry_view

    entry = await ContentService(session).publish(entry_id, body.version)
    await _content_audit(session, admin, "publish", entry, request, published_version=entry.published_version)
    await session.commit()
    await session.refresh(entry)
    return entry_view(entry)


@router.post("/content/{entry_id}/unpublish")
async def unpublish_content(entry_id: IdPath, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.content_service import ContentService, entry_view

    entry = await ContentService(session).unpublish(entry_id)
    await _content_audit(session, admin, "unpublish", entry, request)
    await session.commit()
    await session.refresh(entry)
    return entry_view(entry)


@router.get("/content/{entry_id}/revisions")
async def content_revisions(entry_id: IdPath, _admin: Admin, session: Session) -> list[dict]:
    from app.services.content_service import ContentService

    return await ContentService(session).revisions(entry_id)


@router.post("/content/{entry_id}/restore")
async def restore_content(entry_id: IdPath, body: RestoreBody, request: Request, admin: Admin, session: Session) -> dict:
    from app.services.content_service import ContentService, entry_view

    entry = await ContentService(session).restore(entry_id, body.version, admin.id)
    await _content_audit(session, admin, "restore", entry, request, restored_from=body.version)
    await session.commit()
    await session.refresh(entry)
    return entry_view(entry)


@router.delete("/content/{entry_id}", status_code=204)
async def delete_content(entry_id: IdPath, request: Request, admin: Admin, session: Session) -> None:
    from app.services.content_service import ContentService

    service = ContentService(session)
    entry = await service._get(entry_id)
    await _content_audit(session, admin, "delete", entry, request)
    await service.delete(entry_id)
    await session.commit()


# ----- audit ---------------------------------------------------------------------


@router.get("/audit", response_model=list[AuditLogResponse])
async def search_audit(
    _admin: Admin, session: Session,
    action: str | None = Query(default=None, min_length=1, max_length=64),
    actor_user_id: int | None = Query(default=None, ge=1, le=POSTGRES_INTEGER_MAX),
    resource_type: str | None = Query(default=None, min_length=1, max_length=64),
    resource_id: str | None = Query(default=None, min_length=1, max_length=64),
    outcome: Literal["success", "failure", "denied"] | None = None,
    request_id: str | None = Query(default=None, min_length=1, max_length=64),
    since_hours: int | None = Query(default=None, ge=1, le=24 * 365),
    before_id: int | None = Query(default=None, ge=1),
    limit: int = Query(default=100, ge=1, le=500),
) -> list[AuditLogResponse]:
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours) if since_hours else None
    entries = await SuperAdminService(session).search_audit(
        action=action, actor_user_id=actor_user_id, resource_type=resource_type, resource_id=resource_id,
        outcome=outcome, request_id=request_id, since=since, before_id=before_id, limit=limit,
    )
    return [AuditLogResponse.model_validate(e) for e in entries]


# ----- contact inbox ---------------------------------------------------------------


@router.get("/contact-messages", response_model=list[ContactMessageResponse])
async def list_contact(
    _admin: Admin, session: Session,
    status: Literal["new", "handled", "spam"] | None = None,
    limit: int = Query(default=100, ge=1, le=200),
) -> list[ContactMessageResponse]:
    rows = await SuperAdminService(session).list_contact(status=status, limit=limit)
    return [ContactMessageResponse.model_validate(r) for r in rows]


@router.post("/contact-messages/{message_id}/status", response_model=ContactMessageResponse)
async def set_contact_status(
    message_id: IdPath, body: ContactStatusBody, request: Request, admin: Admin, session: Session
) -> ContactMessageResponse:
    message = await SuperAdminService(session).set_contact_status(admin, message_id, body.status, request)
    response = ContactMessageResponse.model_validate(message)
    await session.commit()
    return response
