"""Integration connectors: credentials, OAuth 2.0 authorisation-code
flow and health checks for ``integration`` installs.

Secret isolation: credentials are encrypted at rest (marketplace
secret box), bound to one install of one user, never returned by any
endpoint (only a hint), never visible to the publisher, and only
decrypted here to build the Authorization header of an outbound call the
PLATFORM makes through its hardened HTTP client. Package content never
receives them.
"""
import base64
import hashlib
import hmac
import json
import secrets
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import ConflictError, NotFoundError, ValidationAppError
from app.domain.marketplace.models import (
    Install,
    InstallStatus,
    IntegrationCredential,
    Listing,
    Version,
)
from app.core.logging import get_logger
from app.database.session import new_worker_session_context
from app.marketplace import safe_http
from app.marketplace.secret_box import SecretBoxError, hint, seal, unseal
from app.services.marketplace_install_service import MarketplaceInstallService

logger = get_logger(__name__)
_STATE_TTL_SECONDS = 600
_TOKEN_REFRESH_MARGIN = timedelta(seconds=60)


def _state_key(settings: Settings) -> bytes:
    return hashlib.sha256(b"marketplace-oauth-state/v1" + settings.app_secret_key.encode()).digest()


def make_state(settings: Settings, *, install_id: int, user_id: int, redirect_uri: str) -> str:
    payload = json.dumps({
        "i": install_id, "u": user_id, "n": secrets.token_urlsafe(8),
        "r": hashlib.sha256(redirect_uri.encode()).hexdigest()[:16],
        "e": int((datetime.now(timezone.utc) + timedelta(seconds=_STATE_TTL_SECONDS)).timestamp()),
    }, separators=(",", ":")).encode()
    body = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    sig = hmac.new(_state_key(settings), body.encode(), hashlib.sha256).hexdigest()
    return f"{body}.{sig}"


def read_state(settings: Settings, state: str) -> dict:
    try:
        body, sig = state.rsplit(".", 1)
        expected = hmac.new(_state_key(settings), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected):
            raise ValueError
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        if data["e"] < datetime.now(timezone.utc).timestamp():
            raise ValueError
        return data
    except (ValueError, KeyError, TypeError) as exc:
        raise ValidationAppError("Invalid or expired OAuth state") from exc



class IntegrationOutcomeUnknown(ConflictError):
    """A write was sent but no answer arrived: the service may have applied it."""

class IntegrationService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()

    async def _context(self, install_id: int, user_id: int) -> tuple[Install, Listing, dict]:
        install = await MarketplaceInstallService(self._session).get_owned(install_id, user_id, for_update=True)
        listing = (await self._session.execute(select(Listing).where(Listing.id == install.listing_id))).scalar_one()
        if listing.kind != "integration":
            raise NotFoundError("Install not found")
        version = (await self._session.execute(select(Version).where(Version.id == install.version_id))).scalar_one()
        return install, listing, version.content

    @staticmethod
    def _require_enabled(install: Install) -> None:
        if install.status != InstallStatus.enabled.value:
            raise ConflictError("This integration is not enabled")

    async def _credential(self, install_id: int) -> IntegrationCredential | None:
        return (await self._session.execute(
            select(IntegrationCredential).where(IntegrationCredential.install_id == install_id).with_for_update()
        )).scalar_one_or_none()

    async def _store(self, install: Install, auth_type: str, blob: dict, shown: str, expires_at: datetime | None) -> None:
        credential = await self._credential(install.id)
        sealed = seal(self._settings, blob)
        if credential is None:
            self._session.add(IntegrationCredential(
                install_id=install.id, auth_type=auth_type, ciphertext=sealed, hint=hint(shown), expires_at=expires_at,
            ))
        else:
            credential.auth_type, credential.ciphertext = auth_type, sealed
            credential.hint, credential.expires_at = hint(shown), expires_at
        await self._session.flush()

    # --- credentials -------------------------------------------------------

    async def set_credentials(self, install_id: int, user_id: int, *, api_key: str | None,
                              client_id: str | None, client_secret: str | None) -> dict:
        install, _, content = await self._context(install_id, user_id)
        self._require_enabled(install)
        auth_type = content["auth"]["type"]
        if auth_type == "api_key":
            if not api_key or client_id or client_secret:
                raise ValidationAppError("This integration needs exactly an api_key")
            await self._store(install, "api_key", {"api_key": api_key}, api_key, None)
        elif auth_type == "oauth2":
            if not (client_id and client_secret) or api_key:
                raise ValidationAppError("This integration needs a client_id and client_secret")
            # A new client invalidates any previous authorisation.
            await self._store(install, "oauth2", {"client_id": client_id, "client_secret": client_secret},
                              client_secret, None)
        else:
            raise ConflictError("This integration needs no credentials")
        install.health_status = None
        await self._session.flush()
        return await self.status(install_id, user_id)

    async def delete_credentials(self, install_id: int, user_id: int) -> None:
        install, _, _ = await self._context(install_id, user_id)
        credential = await self._credential(install.id)
        if credential is None:
            raise NotFoundError("No credentials stored")
        await self._session.delete(credential)
        install.health_status = None
        await self._session.flush()

    async def status(self, install_id: int, user_id: int) -> dict:
        install, _, content = await self._context(install_id, user_id)
        credential = await self._credential(install.id)
        auth_type = content["auth"]["type"]
        connected = auth_type == "none" or (
            credential is not None and (auth_type == "api_key" or "access_token" in self._open(credential))
        )
        return {
            "install_id": install.id, "auth_type": auth_type, "connected": connected,
            "hint": credential.hint if credential else None,
            "expires_at": credential.expires_at if credential else None,
            "health_status": install.health_status, "health_checked_at": install.health_checked_at,
            "health_detail": install.health_detail,
        }

    def _open(self, credential: IntegrationCredential) -> dict:
        try:
            return unseal(self._settings, credential.ciphertext)
        except SecretBoxError as exc:
            raise ConflictError(str(exc)) from exc

    # --- OAuth 2.0 authorisation code --------------------------------------

    async def oauth_start(self, install_id: int, user_id: int, redirect_uri: str) -> str:
        install, _, content = await self._context(install_id, user_id)
        self._require_enabled(install)
        if content["auth"]["type"] != "oauth2":
            raise ConflictError("This integration does not use OAuth")
        credential = await self._credential(install.id)
        if credential is None:
            raise ConflictError("Set the OAuth client_id and client_secret first")
        client_id = self._open(credential)["client_id"]
        oauth = content["auth"]["oauth"]
        state = make_state(self._settings, install_id=install.id, user_id=user_id, redirect_uri=redirect_uri)
        query = urlencode({
            "response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
            "scope": " ".join(oauth["scopes"]), "state": state,
        })
        separator = "&" if "?" in oauth["authorize_url"] else "?"
        return f"{oauth['authorize_url']}{separator}{query}"

    async def oauth_callback(self, install_id: int, user_id: int, *, code: str, state: str, redirect_uri: str) -> dict:
        install, _, content = await self._context(install_id, user_id)
        data = read_state(self._settings, state)
        if data["i"] != install_id or data["u"] != user_id or data["r"] != hashlib.sha256(redirect_uri.encode()).hexdigest()[:16]:
            raise ValidationAppError("OAuth state does not match this request")
        self._require_enabled(install)
        credential = await self._credential(install.id)
        if credential is None or content["auth"]["type"] != "oauth2":
            raise ConflictError("OAuth client credentials are not configured")
        blob = self._open(credential)
        token = await self._token_request(content, {
            "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
            "client_id": blob["client_id"], "client_secret": blob["client_secret"],
        })
        await self._save_token(install, blob, token)
        return await self.status(install_id, user_id)

    async def _token_request(self, content: dict, form: dict) -> dict:
        try:
            result = await safe_http.request(
                "POST", content["auth"]["oauth"]["token_url"], form=form,
                headers={"Accept": "application/json"},
            )
        except safe_http.ConnectorHttpError as exc:
            raise ConflictError(f"Token endpoint unreachable: {exc}") from exc
        try:
            token = json.loads(result.body)
        except ValueError:
            token = {}
        if result.status != 200 or not isinstance(token, dict) or not token.get("access_token"):
            # Provider error bodies can echo secrets; report status only.
            raise ConflictError(f"The provider rejected the authorisation (status {result.status})")
        return token

    async def _save_token(self, install: Install, blob: dict, token: dict) -> None:
        expires_at = None
        if isinstance(token.get("expires_in"), (int, float)) and token["expires_in"] > 0:
            expires_at = datetime.now(timezone.utc) + timedelta(seconds=int(token["expires_in"]))
        blob = {**blob, "access_token": str(token["access_token"])}
        if token.get("refresh_token"):
            blob["refresh_token"] = str(token["refresh_token"])
        await self._store(install, "oauth2", blob, blob["access_token"], expires_at)

    # --- health -------------------------------------------------------------

    async def _auth_headers(self, install: Install, content: dict) -> dict[str, str]:
        auth = content["auth"]
        if auth["type"] == "none":
            return {}
        credential = await self._credential(install.id)
        if credential is None:
            raise ConflictError("No credentials configured")
        blob = self._open(credential)
        if auth["type"] == "api_key":
            return {auth["header"]: f"{auth['prefix']}{blob['api_key']}"}
        if "access_token" not in blob:
            raise ConflictError("Authorise the integration first")
        now = datetime.now(timezone.utc)
        if credential.expires_at and credential.expires_at - now < _TOKEN_REFRESH_MARGIN:
            if not blob.get("refresh_token"):
                raise ConflictError("The access token expired; authorise again")
            token = await self._token_request(content, {
                "grant_type": "refresh_token", "refresh_token": blob["refresh_token"],
                "client_id": blob["client_id"], "client_secret": blob["client_secret"],
            })
            await self._save_token(install, blob, token)
            blob = self._open(await self._credential(install.id))
        return {auth["header"]: f"{auth['prefix']}{blob['access_token']}"}

    async def _probe(self, install: Install, content: dict) -> None:
        check = content["health_check"]
        status, detail = "unhealthy", ""
        try:
            headers = await self._auth_headers(install, content)
            result = await safe_http.request("GET", content["base_url"].rstrip("/") + check["path"], headers=headers)
            if result.status in check["expected_status"]:
                status = "healthy"
            else:
                detail = f"Unexpected status {result.status}"
        except safe_http.ConnectorHttpError as exc:
            detail = str(exc)[:200]
        except (ConflictError, ValidationAppError) as exc:
            detail = exc.message[:200]
        install.health_status = status
        install.health_detail = detail or None
        install.health_checked_at = datetime.now(timezone.utc)
        await self._session.flush()

    async def call(
        self, install_id: int, user_id: int, method: str, path: str, *,
        query: dict | None = None, body: object | None = None, project_id: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        """One authenticated request to an installed integration, made BY
        THE PLATFORM through the hardened connector client. Credentials are
        decrypted only here and never leave: the caller (an agent tool) gets
        status and a size-capped body. Callers are responsible for obtaining
        the user's approval (the ``integration_call`` tool does, via the
        executor's approval gate); this method enforces everything else:
        ownership, enabled state, organization policy, a relative path that
        cannot escape the integration's base URL."""
        method = method.upper()
        if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
            raise ValidationAppError("Unsupported HTTP method")
        if (not path.startswith("/") or path.startswith("//") or ".." in path.split("/")
                or any(c in path for c in "?#\\ \r\n\t") or len(path) > 300):
            raise ValidationAppError("path must be a plain absolute path such as /v1/items (no query or fragment)")
        install, listing, content = await self._context(install_id, user_id)
        self._require_enabled(install)
        from app.services.organization_policy_service import OrganizationPolicyService

        await OrganizationPolicyService(self._session).ensure_integration_allowed(
            user_id, project_id, f"marketplace:{listing.slug}"
        )
        url = content["base_url"].rstrip("/") + path
        if query:
            clean = {str(k)[:60]: str(v)[:300] for k, v in list(query.items())[:20]}
            url += "?" + urlencode(clean)
        headers = await self._auth_headers(install, content)
        key_header = content.get("idempotency_header") or content.get("request_id_header")
        if idempotency_key and method != "GET" and key_header:
            headers = {**headers, key_header: idempotency_key}
        try:
            result = await safe_http.request(method, url, headers=headers, json_body=body)
        except safe_http.ConnectorHttpError as exc:
            if exc.sent and method != "GET":
                raise IntegrationOutcomeUnknown(str(exc)[:200]) from exc
            raise ConflictError(str(exc)[:200]) from exc
        await MarketplaceInstallService(self._session, self._settings).record_usage(
            listing, install.version_id, user_id, "integration_call"
        )
        return {"status": result.status, "body": result.body, "integration": listing.name}

    async def idempotency_header(self, install_id: int, user_id: int) -> str | None:
        """The header the user's installed integration deduplicates writes
        by, as its manifest declares (None: no provider idempotency)."""
        _install, _listing, content = await self._context(install_id, user_id)
        return content.get("idempotency_header") or None

    async def request_tracking(self, install_id: int, user_id: int) -> tuple[bool, bool]:
        """(sends a per-operation key on writes, offers a provider-native
        operation lookup), as the installed version's manifest declares."""
        _install, _listing, content = await self._context(install_id, user_id)
        sends = bool(content.get("idempotency_header") or content.get("request_id_header"))
        return sends, sends and bool(content.get("operation_lookup_path"))

    async def lookup_operation(self, install_id: int, user_id: int, key: str,
                               project_id: int | None = None) -> dict | None:
        """Asks the service whether the write sent with ``key`` was applied,
        through its declared ``operation_lookup_path``. Returns
        {"status", "body", "integration"}; None when the manifest declares no
        lookup. Read-only: never re-sends the write."""
        install, listing, content = await self._context(install_id, user_id)
        lookup = content.get("operation_lookup_path")
        if not lookup:
            return None
        self._require_enabled(install)
        from app.services.organization_policy_service import OrganizationPolicyService

        await OrganizationPolicyService(self._session).ensure_integration_allowed(
            user_id, project_id, f"marketplace:{listing.slug}"
        )
        if not key or any(not (c.isalnum() or c in "-_") for c in key) or len(key) > 128:
            raise ValidationAppError("Invalid operation key")
        url = content["base_url"].rstrip("/") + lookup.replace("{key}", key)
        headers = await self._auth_headers(install, content)
        try:
            result = await safe_http.request("GET", url, headers=headers)
        except safe_http.ConnectorHttpError as exc:
            raise ConflictError(str(exc)[:200]) from exc
        return {"status": result.status, "body": result.body, "integration": listing.name}

    async def health_check(self, install_id: int, user_id: int) -> dict:
        install, _, content = await self._context(install_id, user_id)
        self._require_enabled(install)
        await self._auth_headers(install, content)  # surfaces "no credentials" to the caller
        await self._probe(install, content)
        return await self.status(install_id, user_id)


async def run_due_health_checks(interval_seconds: int, batch: int = 50) -> int:
    """Scheduled sweep: probes enabled integration installs never checked
    or last checked more than ``interval_seconds`` ago. Each install is
    probed in its own transaction so one failure cannot affect another;
    installs missing credentials are recorded unhealthy, not skipped."""
    cutoff = datetime.now(timezone.utc) - timedelta(seconds=interval_seconds)
    async with new_worker_session_context() as session:
        ids = list((await session.execute(
            select(Install.id).join(Listing, Listing.id == Install.listing_id)
            .where(Listing.kind == "integration", Install.status == InstallStatus.enabled.value,
                   (Install.health_checked_at.is_(None)) | (Install.health_checked_at < cutoff))
            .order_by(Install.health_checked_at.asc().nullsfirst()).limit(batch)
        )).scalars())
    done = 0
    for install_id in ids:
        try:
            async with new_worker_session_context() as session:
                install = (await session.execute(
                    select(Install).where(Install.id == install_id).with_for_update(skip_locked=True)
                )).scalar_one_or_none()
                if install is None or install.status != InstallStatus.enabled.value:
                    continue
                version = (await session.execute(select(Version).where(Version.id == install.version_id))).scalar_one()
                await IntegrationService(session)._probe(install, version.content)
                await session.commit()
                done += 1
        except Exception:  # noqa: BLE001 - one bad install must not stop the sweep
            logger.warning("integration_health_sweep_failed", exc_info=True)
    return done
