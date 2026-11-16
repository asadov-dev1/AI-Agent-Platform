"""Browser-extension pairing and connection management.

Credential model: the extension never holds a password or a session. A
user approves a short code inside the signed-in platform UI; the extension
then redeems its secret device code ONCE for a scoped, rate-limited,
expiring API key (the existing ``api_keys`` machinery: hashed at rest,
revocable, audited). The key can reach only the endpoints in
``app/core/api_scopes.py`` -- never pairing, connection management or key
management -- so a leaked key cannot widen its own permissions.
"""
import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.audit.models import AuditLog
from app.domain.developer.models import ApiKey
from app.domain.extension.models import ExtensionConnection, ExtensionPairing
from app.extension.domains import MAX_RULES, RULES, normalize_domain
from app.schemas.developer import ApiKeyCreateRequest
from app.services.api_key_service import ApiKeyService
from app.services.audit_service import DENIED, AuditService, client_ip

ACTIONS = ("summarize", "explain", "ask", "research", "save_memory", "send_project")
DEFAULT_ACTIONS = ("summarize", "explain", "ask", "research", "save_memory", "send_project")
# The only API-key scopes an extension is ever issued.
EXTENSION_SCOPES = (
    "extension:read", "extension:write", "conversations:read", "conversations:write", "executions:read",
)
PAIRING_TTL_SECONDS = 600
POLL_INTERVAL_SECONDS = 3
KEY_LIFETIME_DAYS = 90
MAX_PENDING_PER_IP = 10
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O/1/I/L


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_user_code(code: str) -> str:
    return "".join(c for c in code.upper() if c.isalnum())[:8]


def _new_user_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def validate_permissions(actions: list[str] | None, page_content: bool | None) -> dict:
    chosen = list(DEFAULT_ACTIONS) if actions is None else sorted(set(actions))
    unknown = sorted(set(chosen) - set(ACTIONS))
    if unknown:
        raise ValidationAppError(f"Unknown extension actions: {', '.join(unknown)}")
    return {"actions": chosen, "page_content": bool(page_content)}


def key_status_of(connection: ExtensionConnection, key: ApiKey | None) -> str:
    if connection.revoked_at is not None or key is None or key.revoked_at is not None:
        return "revoked"
    if key.expires_at is not None and key.expires_at <= datetime.now(timezone.utc):
        return "key_expired"
    return "active"


class ExtensionService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._audit = AuditService(session)

    # -- pairing (device authorization) ------------------------------------
    async def start_pairing(
        self, browser: str, device_name: str, version: str | None, request: Request | None
    ) -> tuple[str, str, ExtensionPairing]:
        now = datetime.now(timezone.utc)
        ip = client_ip(request)
        if ip is not None:
            pending = (await self._session.execute(
                select(ExtensionPairing.id).where(
                    ExtensionPairing.request_ip == ip, ExtensionPairing.status == "pending",
                    ExtensionPairing.expires_at > now,
                )
            )).scalars().all()
            if len(pending) >= MAX_PENDING_PER_IP:
                raise ConflictError("Too many pending pairing requests; wait for them to expire")
        device_code = secrets.token_urlsafe(32)
        user_code = _new_user_code()
        pairing = ExtensionPairing(
            device_code_hash=_digest(device_code), user_code_hash=_digest(normalize_user_code(user_code)),
            browser=browser, device_name=device_name.strip()[:80] or "Browser extension",
            extension_version=(version or None) and version[:32], request_ip=ip,
            expires_at=now + timedelta(seconds=PAIRING_TTL_SECONDS),
        )
        self._session.add(pairing)
        await self._session.flush()
        return device_code, user_code, pairing

    async def _pairing_by_user_code(self, user_code: str, *, lock: bool = False) -> ExtensionPairing:
        statement = select(ExtensionPairing).where(
            ExtensionPairing.user_code_hash == _digest(normalize_user_code(user_code))
        )
        if lock:
            statement = statement.with_for_update()
        pairing = (await self._session.execute(statement)).scalar_one_or_none()
        if pairing is None or pairing.expires_at <= datetime.now(timezone.utc):
            raise NotFoundError("Pairing code not found or expired")
        return pairing

    async def describe_pairing(self, user_code: str) -> ExtensionPairing:
        pairing = await self._pairing_by_user_code(user_code)
        if pairing.status != "pending":
            raise NotFoundError("Pairing code not found or expired")
        return pairing

    async def decide_pairing(
        self, user_id: int, user_code: str, approve: bool, actions: list[str] | None,
        page_content: bool | None, request: Request | None,
    ) -> ExtensionPairing:
        pairing = await self._pairing_by_user_code(user_code, lock=True)
        if pairing.status != "pending":
            raise ConflictError("This pairing request was already decided")
        pairing.user_id = user_id
        if approve:
            pairing.status = "approved"
            pairing.granted = validate_permissions(actions, page_content)
        else:
            pairing.status = "denied"
        await self._audit.record(
            "extension.pairing_approved" if approve else "extension.pairing_denied",
            actor_user_id=user_id, resource_type="extension_pairing", resource_id=pairing.id,
            details={"browser": pairing.browser, "device": pairing.device_name, "granted": pairing.granted},
            request=request,
        )
        return pairing

    async def redeem(self, device_code: str, request: Request | None) -> dict:
        """Polling endpoint. Returns {"status": ...} and, exactly once on
        approval, the new API key. The approved->redeemed flip is a single
        compare-and-set, so concurrent polls cannot both mint a key."""
        pairing = (await self._session.execute(
            select(ExtensionPairing).where(ExtensionPairing.device_code_hash == _digest(device_code))
        )).scalar_one_or_none()
        if pairing is None:
            raise NotFoundError("Unknown pairing")
        if pairing.status == "redeemed":
            return {"status": "expired"}
        if pairing.expires_at <= datetime.now(timezone.utc):
            return {"status": "expired"}
        if pairing.status in ("pending", "denied"):
            return {"status": pairing.status, "interval": POLL_INTERVAL_SECONDS}

        won = (await self._session.execute(
            update(ExtensionPairing)
            .where(ExtensionPairing.id == pairing.id, ExtensionPairing.status == "approved")
            .values(status="redeemed").returning(ExtensionPairing.id)
        )).scalar_one_or_none()
        if won is None:
            return {"status": "expired"}
        granted = pairing.granted or validate_permissions(None, False)
        key, plaintext = await ApiKeyService(self._session, self._settings).create(
            pairing.user_id,
            ApiKeyCreateRequest(
                name=f"Browser extension - {pairing.browser} ({pairing.device_name})"[:80],
                scopes=list(EXTENSION_SCOPES), expires_in_days=KEY_LIFETIME_DAYS,
            ),
            request,
        )
        connection = ExtensionConnection(
            user_id=pairing.user_id, api_key_id=key.id, browser=pairing.browser,
            device_name=pairing.device_name, extension_version=pairing.extension_version,
            permissions=granted, domain_rules={},
        )
        self._session.add(connection)
        await self._session.flush()
        await self._audit.record(
            "extension.connected", actor_user_id=pairing.user_id, resource_type="extension_connection",
            resource_id=connection.id, details={"browser": pairing.browser, "device": pairing.device_name,
                                                "permissions": granted, "key_prefix": key.key_prefix},
            request=request,
        )
        return {"status": "approved", "key": plaintext, "connection_id": connection.id,
                "expires_at": key.expires_at, "permissions": granted}

    # -- connections --------------------------------------------------------
    async def list_for_user(self, user_id: int) -> list[ExtensionConnection]:
        return list((await self._session.execute(
            select(ExtensionConnection).where(ExtensionConnection.user_id == user_id)
            .order_by(ExtensionConnection.id.desc()).limit(100)
        )).scalars().all())

    async def get_owned(self, connection_id: int, user_id: int, *, lock: bool = False) -> ExtensionConnection:
        statement = select(ExtensionConnection).where(
            ExtensionConnection.id == connection_id, ExtensionConnection.user_id == user_id
        )
        if lock:
            statement = statement.with_for_update()
        connection = (await self._session.execute(statement)).scalar_one_or_none()
        if connection is None:
            raise NotFoundError("Extension connection not found")
        return connection

    async def for_api_key(self, api_key_id: int | None) -> ExtensionConnection | None:
        if api_key_id is None:
            return None
        return (await self._session.execute(
            select(ExtensionConnection).where(
                ExtensionConnection.api_key_id == api_key_id, ExtensionConnection.revoked_at.is_(None)
            )
        )).scalar_one_or_none()

    async def update(
        self, connection_id: int, user_id: int, *, actions: list[str] | None, page_content: bool | None,
        domain_rules: dict[str, str] | None, request: Request | None,
    ) -> ExtensionConnection:
        connection = await self.get_owned(connection_id, user_id, lock=True)
        if connection.revoked_at is not None:
            raise ConflictError("This connection is revoked")
        current = connection.permissions or {}
        connection.permissions = validate_permissions(
            actions if actions is not None else current.get("actions"),
            page_content if page_content is not None else current.get("page_content"),
        )
        if domain_rules is not None:
            if len(domain_rules) > MAX_RULES:
                raise ValidationAppError(f"At most {MAX_RULES} domain rules are allowed")
            cleaned = {}
            for domain, rule in domain_rules.items():
                if rule not in RULES:
                    raise ValidationAppError("Domain rule must be 'allow' or 'block'")
                cleaned[normalize_domain(domain)] = rule
            connection.domain_rules = cleaned
        await self._audit.record(
            "extension.permissions_update", actor_user_id=user_id, resource_type="extension_connection",
            resource_id=connection.id,
            details={"permissions": connection.permissions, "domain_rules": connection.domain_rules},
            request=request,
        )
        return connection

    async def revoke(self, connection_id: int, user_id: int, request: Request | None) -> ExtensionConnection:
        connection = await self.get_owned(connection_id, user_id, lock=True)
        if connection.revoked_at is None:
            now = datetime.now(timezone.utc)
            connection.revoked_at = now
            if connection.api_key_id is not None:
                await self._session.execute(
                    update(ApiKey).where(ApiKey.id == connection.api_key_id, ApiKey.revoked_at.is_(None))
                    .values(revoked_at=now)
                )
            await self._audit.record(
                "extension.revoked", actor_user_id=user_id, resource_type="extension_connection",
                resource_id=connection.id, details={"browser": connection.browser, "device": connection.device_name},
                request=request,
            )
        return connection

    async def activity(
        self, connection_id: int, user_id: int, before_id: int | None, limit: int
    ) -> list[AuditLog]:
        await self.get_owned(connection_id, user_id)
        statement = select(AuditLog).where(
            AuditLog.actor_user_id == user_id, AuditLog.resource_type == "extension_connection",
            AuditLog.resource_id == str(connection_id),
        )
        if before_id is not None:
            statement = statement.where(AuditLog.id < before_id)
        return list((await self._session.execute(
            statement.order_by(AuditLog.id.desc()).limit(limit)
        )).scalars().all())

    async def record_denied(self, user_id: int, connection: ExtensionConnection, reason: str,
                            request: Request | None, **details) -> None:
        await self._audit.record(
            "extension.action_denied", actor_user_id=user_id, outcome=DENIED,
            resource_type="extension_connection", resource_id=connection.id,
            details={"reason": reason, **details}, request=request,
        )
