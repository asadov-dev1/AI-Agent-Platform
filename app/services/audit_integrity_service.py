"""Audit-log tamper evidence.

``audit_logs`` is append-only by application design, but a database
administrator (or an attacker with DB access) can still edit or delete rows.
Sealing makes that detectable: a periodic job folds every NEW audit row into
a seal whose hash covers the previous seal, and authenticates it with an HMAC
keyed from APP_SECRET_KEY (so the database alone cannot forge a valid chain).

Seals cover only rows older than ``SEAL_LAG`` so in-flight transactions that
will still commit lower ids cannot slip in behind a seal. Verification
recomputes every seal from the live rows and reports the first mismatch:
modified row, deleted row, inserted row inside a sealed range, or a
rewritten/removed seal.

Honest limits: rows newer than the last seal are not yet protected; an
attacker who ALSO holds APP_SECRET_KEY can re-seal. Ship audit logs to
write-once storage for stronger guarantees (documented in docs/OPERATIONS.md).
"""
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.domain.audit.models import AuditLog
from app.domain.ops.models import AuditSeal

logger = get_logger(__name__)
SEAL_LAG = timedelta(minutes=2)
SEAL_BATCH = 5000
GENESIS = "0" * 64
_ADVISORY_LOCK = 0x41554454  # 'AUDT': one sealer at a time


def canonical(row: AuditLog) -> bytes:
    return json.dumps(
        [row.id, row.actor_user_id, row.organization_id, row.action, row.resource_type, row.resource_id,
         row.outcome, row.request_id, row.ip_address, row.details, row.created_at.astimezone(timezone.utc).isoformat()],
        sort_keys=True, separators=(",", ":"), default=str,
    ).encode()


def _key(secret: str) -> bytes:
    # Domain-separated from the JWT use of the same secret.
    return hashlib.sha256(b"audit-seal-v1:" + secret.encode()).digest()


def _chain(prev: str, rows: list[AuditLog]) -> str:
    digest = hashlib.sha256()
    digest.update(prev.encode())
    for row in rows:
        digest.update(hashlib.sha256(canonical(row)).digest())
    return digest.hexdigest()


def _mac(settings: Settings, first: int, last: int, count: int, chain_hash: str, secret: str | None = None) -> str:
    key = _key(secret if secret is not None else settings.app_secret_key)
    return hmac.new(key, f"{first}:{last}:{count}:{chain_hash}".encode(), hashlib.sha256).hexdigest()


def _mac_valid(settings: Settings, seal: "AuditSeal") -> bool:
    """Accepts a MAC made with the current key or any rotation-window key."""
    return any(
        hmac.compare_digest(seal.mac, _mac(settings, seal.first_audit_id, seal.last_audit_id, seal.row_count, seal.chain_hash, k))
        for k in settings.secret_key_ring()
    )


@dataclass
class VerifyResult:
    ok: bool
    seals_checked: int
    rows_checked: int
    problem: str | None = None
    at_seal_id: int | None = None

    def as_dict(self) -> dict:
        return {"ok": self.ok, "seals_checked": self.seals_checked, "rows_checked": self.rows_checked,
                "problem": self.problem, "at_seal_id": self.at_seal_id}


class AuditIntegrityService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    async def _last_seal(self) -> AuditSeal | None:
        return (await self._session.execute(select(AuditSeal).order_by(AuditSeal.id.desc()).limit(1))).scalar_one_or_none()

    async def seal_pending(self, now: datetime | None = None) -> int:
        """Seals new rows (oldest first, bounded). Returns rows sealed."""
        from sqlalchemy import text

        got = (await self._session.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK})).scalar_one()
        if not got:
            return 0
        cutoff = (now or datetime.now(timezone.utc)) - SEAL_LAG
        last = await self._last_seal()
        after = last.last_audit_id if last else 0
        rows = list((await self._session.execute(
            select(AuditLog).where(AuditLog.id > after, AuditLog.created_at <= cutoff)
            .order_by(AuditLog.id).limit(SEAL_BATCH))).scalars())
        if not rows:
            return 0
        chain = _chain(last.chain_hash if last else GENESIS, rows)
        self._session.add(AuditSeal(
            first_audit_id=rows[0].id, last_audit_id=rows[-1].id, row_count=len(rows), chain_hash=chain,
            mac=_mac(self._settings, rows[0].id, rows[-1].id, len(rows), chain)))
        await self._session.flush()
        return len(rows)

    async def verify(self) -> VerifyResult:
        seals = list((await self._session.execute(select(AuditSeal).order_by(AuditSeal.id))).scalars())
        prev, prev_last, rows_checked = GENESIS, 0, 0
        for index, seal in enumerate(seals):
            if not _mac_valid(self._settings, seal):
                return VerifyResult(False, index, rows_checked, "seal authentication failed", seal.id)
            if seal.first_audit_id <= prev_last:
                return VerifyResult(False, index, rows_checked, "seal ranges overlap or are out of order", seal.id)
            rows = list((await self._session.execute(
                select(AuditLog).where(AuditLog.id >= seal.first_audit_id, AuditLog.id <= seal.last_audit_id)
                .order_by(AuditLog.id))).scalars())
            if len(rows) != seal.row_count:
                return VerifyResult(False, index, rows_checked, "audit rows were deleted or inserted inside a sealed range", seal.id)
            if not hmac.compare_digest(_chain(prev, rows), seal.chain_hash):
                return VerifyResult(False, index, rows_checked, "audit row content was modified", seal.id)
            prev, prev_last, rows_checked = seal.chain_hash, seal.last_audit_id, rows_checked + len(rows)
        return VerifyResult(True, len(seals), rows_checked)

    async def stats(self) -> dict:
        count, newest = (await self._session.execute(select(func.count(AuditSeal.id), func.max(AuditSeal.last_audit_id)))).one()
        unsealed = (await self._session.execute(
            select(func.count(AuditLog.id)).where(AuditLog.id > (newest or 0)))).scalar_one()
        return {"seals": int(count), "last_sealed_audit_id": newest, "unsealed_rows": int(unsealed)}
