"""Audit trail for security-relevant actions.

``record`` adds a row to the CALLER's transaction, so an audited change
and its audit entry commit (or roll back) together. For events that must
survive a failed request -- a denied permission check, a failed login --
the caller commits explicitly before raising.

Details are passed through the same sanitizer as execution event
payloads: credential-shaped keys/values are redacted and size is
bounded, so an audit row can never become a place where secrets leak.
"""
from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.event_payload_sanitizer import sanitize_event_payload
from app.core.logging import get_logger, request_id_var
from app.domain.audit.models import AuditLog
from app.repositories.audit_repository import AuditLogRepository

logger = get_logger(__name__)

SUCCESS = "success"
FAILURE = "failure"
DENIED = "denied"


def client_ip(request: Request | None) -> str | None:
    if request is None or request.client is None:
        return None
    return request.client.host[:64]


class AuditService:
    def __init__(self, session: AsyncSession):
        self._repo = AuditLogRepository(session)

    async def record(
        self,
        action: str,
        *,
        actor_user_id: int | None = None,
        organization_id: int | None = None,
        outcome: str = SUCCESS,
        resource_type: str | None = None,
        resource_id: int | str | None = None,
        details: dict | None = None,
        request: Request | None = None,
    ) -> AuditLog:
        request_id = request_id_var.get()
        entry = await self._repo.add(
            actor_user_id=actor_user_id,
            organization_id=organization_id,
            action=action[:64],
            resource_type=resource_type,
            resource_id=None if resource_id is None else str(resource_id)[:64],
            outcome=outcome,
            request_id=None if request_id in (None, "-") else str(request_id)[:64],
            ip_address=client_ip(request),
            details=sanitize_event_payload("audit", details or {}),
        )
        if outcome != SUCCESS:
            from app.core.metrics import SECURITY_EVENTS

            SECURITY_EVENTS.labels(action[:64]).inc()
        logger.info(
            "audit_event",
            extra={
                "audit_action": action,
                "audit_outcome": outcome,
                "actor_user_id": actor_user_id,
                "organization_id": organization_id,
                "resource_type": resource_type,
                "resource_id": entry.resource_id,
            },
        )
        return entry
