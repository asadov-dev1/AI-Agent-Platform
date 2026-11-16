from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.users.refresh_token_model import RefreshToken


class RefreshTokenRepository:
    def __init__(self, session: AsyncSession):
        self._session = session

    async def create(
        self,
        user_id: int,
        token_hash: str,
        token_family_id: str,
        expires_at: datetime,
        device_id: int | None = None,
    ) -> RefreshToken:
        token = RefreshToken(
            user_id=user_id,
            token_hash=token_hash,
            token_family_id=token_family_id,
            expires_at=expires_at,
            device_id=device_id,
        )
        self._session.add(token)
        await self._session.flush()
        return token

    async def get_by_hash(self, token_hash: str) -> RefreshToken | None:
        result = await self._session.execute(
            select(RefreshToken).where(RefreshToken.token_hash == token_hash)
        )
        return result.scalar_one_or_none()

    async def claim_for_rotation(self, token_id: int) -> bool:
        """Atomically marks a token as rotated; True only for the ONE caller
        that wins.

        A read-then-update (check rotated_at, then set it) lets two
        concurrent refreshes of the same token both pass the check and each
        mint a new token pair. The conditional UPDATE makes the database the
        arbiter: a second concurrent UPDATE waits on the row lock, re-checks
        the WHERE clause once the first commits, and matches no row.
        """
        result = await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.id == token_id,
                RefreshToken.rotated_at.is_(None),
                RefreshToken.revoked_at.is_(None),
            )
            .values(rotated_at=datetime.now(timezone.utc))
        )
        return result.rowcount == 1

    async def revoke_family(self, token_family_id: str) -> None:
        """Revokes every token in a family -- used when an
        already-rotated (single-use) token is presented again, which
        signals the token was stolen and used by an attacker after the
        legitimate client already rotated past it."""
        await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.token_family_id == token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )

    async def revoke_for_device(self, user_id: int, device_id: int) -> int:
        """Ends every refresh session bound to ``device_id`` (owner-scoped)."""
        result = await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id,
                RefreshToken.device_id == device_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        return result.rowcount

    async def family_started_at(self, token_family_id: str) -> datetime | None:
        """Creation time of the family's first token = when the user logged in."""
        return (await self._session.execute(
            select(func.min(RefreshToken.created_at)).where(RefreshToken.token_family_id == token_family_id)
        )).scalar_one()

    async def list_sessions(self, user_id: int) -> list[dict]:
        """One row per live (unrevoked, unexpired) session family."""
        now = datetime.now(timezone.utc)
        rows = await self._session.execute(
            select(
                RefreshToken.token_family_id,
                func.min(RefreshToken.created_at),
                func.max(RefreshToken.created_at),
                func.max(RefreshToken.device_id),
            )
            .where(
                RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None),
                RefreshToken.expires_at > now,
            )
            .group_by(RefreshToken.token_family_id)
            .order_by(func.max(RefreshToken.created_at).desc())
        )
        return [
            {"session_id": f, "started_at": a, "last_active_at": b, "device_id": d} for f, a, b, d in rows.all()
        ]

    async def revoke_session(self, user_id: int, token_family_id: str) -> int:
        result = await self._session.execute(
            update(RefreshToken)
            .where(
                RefreshToken.user_id == user_id, RefreshToken.token_family_id == token_family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=datetime.now(timezone.utc))
        )
        return result.rowcount

    async def revoke_all_for_user(self, user_id: int, except_family: str | None = None) -> int:
        statement = update(RefreshToken).where(
            RefreshToken.user_id == user_id, RefreshToken.revoked_at.is_(None)
        )
        if except_family is not None:
            statement = statement.where(RefreshToken.token_family_id != except_family)
        return (await self._session.execute(statement.values(revoked_at=datetime.now(timezone.utc)))).rowcount
