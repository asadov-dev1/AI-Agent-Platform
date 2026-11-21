"""Git-provider connections (GitHub / GitLab personal access tokens).

The token is verified against the provider, stored encrypted, used only
server-side to clone, push and open pull requests, and never returned by
any API. Deleting a connection removes our copy; the user should also
revoke the token at the provider.
"""
import builtins  # a class below defines a method named `list`
from datetime import datetime, timezone

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.code import providers
from app.code.crypto import TokenCryptoError, decrypt_token, encrypt_token, token_hint
from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.code.models import GitConnection
from app.repositories.code_repository import CodeRepository
from app.services.audit_service import AuditService


class CodeConnectionService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = CodeRepository(session)

    async def connect(self, user_id: int, host: str, token: str, request: Request | None = None) -> GitConnection:
        host = host.strip().lower()
        provider = self._settings.code_hosts.get(host)
        if provider is None:
            raise ValidationAppError(f"Git host not allowed: {host}")
        if await self._repo.count_connections(user_id) >= self._settings.code_max_connections_per_user:
            raise ConflictError("Connection limit reached; remove one first")
        try:
            login = await providers.verify_token(self._settings, host, token.strip())
        except providers.ProviderError as exc:
            raise ValidationAppError(str(exc)) from exc
        existing = await self._repo.find_connection(user_id, host, login)
        ciphertext = encrypt_token(self._settings, token.strip())
        if existing is not None:  # re-connecting replaces the stored token
            existing.token_ciphertext, existing.token_hint = ciphertext, token_hint(token.strip())
            connection = existing
        else:
            connection = await self._repo.add_connection(
                owner_id=user_id, provider=provider, host=host, account_login=login,
                token_ciphertext=ciphertext, token_hint=token_hint(token.strip()),
            )
        await self._session.flush()
        await AuditService(self._session).record(
            "code.connection.create", actor_user_id=user_id, resource_type="code_connection",
            resource_id=connection.id, details={"host": host, "account": login}, request=request,
        )
        return connection

    async def get(self, connection_id: int, user_id: int) -> GitConnection:
        connection = await self._repo.get_connection(connection_id, user_id)
        if connection is None:
            raise NotFoundError("Connection not found")
        return connection

    async def list(self, user_id: int) -> list[GitConnection]:
        return await self._repo.list_connections(user_id)

    async def delete(self, connection_id: int, user_id: int, request: Request | None = None) -> None:
        connection = await self.get(connection_id, user_id)
        await self._repo.delete(connection)
        await AuditService(self._session).record(
            "code.connection.delete", actor_user_id=user_id, resource_type="code_connection",
            resource_id=connection_id, details={"host": connection.host}, request=request,
        )

    def token_of(self, connection: GitConnection) -> str:
        try:
            return decrypt_token(self._settings, connection.token_ciphertext)
        except TokenCryptoError as exc:
            raise ConflictError(str(exc)) from exc

    async def use_token(self, connection: GitConnection) -> str:
        connection.last_used_at = datetime.now(timezone.utc)
        return self.token_of(connection)

    async def repositories(self, connection_id: int, user_id: int) -> builtins.list[providers.RepoInfo]:
        connection = await self.get(connection_id, user_id)
        try:
            return await providers.list_repositories(self._settings, connection.host, await self.use_token(connection))
        except providers.ProviderError as exc:
            raise ConflictError(str(exc)) from exc
