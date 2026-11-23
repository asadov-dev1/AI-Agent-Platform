"""OpenID Connect single sign-on per organization (authorization code
flow with PKCE).

Security properties:
* Outbound calls (discovery, token endpoint, JWKS) go through the
  hardened connector HTTP client: https only, default port, public
  addresses only, no redirects.
* ``state`` is a Fernet token (authenticated encryption) carrying the
  org, nonce, PKCE verifier, redirect URI and an expiry; it is bound to
  the callback's redirect URI and cannot be forged or read by the client.
* The ID token is verified as RS256 only (never HMAC/none), against the
  IdP's published key, with issuer, audience, expiry and nonce checks.
* The client secret is sealed under its own HKDF purpose and never
  returned by any API.
* New users are provisioned just-in-time (never granting platform roles)
  with the organization's default role; an email-domain allowlist
  requires a *verified* email claim.
* Multi-factor authentication is the identity provider's responsibility
  for SSO sign-ins; an SSO identity satisfies the organization's MFA
  requirement (see OrganizationService._mfa_ok).
"""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode, urlsplit

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.core.exceptions import AuthenticationError, NotFoundError, ValidationAppError
from app.core.security import hash_password_async
from app.marketplace import secret_box
from app.marketplace.safe_http import ConnectorHttpError, request as http_request
from app.repositories.organization_repository import (
    OrganizationMemberRepository, OrganizationRepository, SsoRepository,
)
from app.repositories.user_repository import UserRepository
from app.services.audit_service import FAILURE, AuditService

SECRET_PURPOSE = "sso-client-secret"
STATE_PURPOSE = "sso-state"
STATE_TTL_SECONDS = 600
ALLOWED_ALG = "RS256"


def _pkce_challenge(verifier: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def _valid_redirect(uri: str) -> bool:
    parts = urlsplit(uri)
    if parts.fragment or not parts.hostname:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1"))


class SsoService:
    def __init__(self, session: AsyncSession, settings: Settings | None = None):
        self._session = session
        self._settings = settings or get_settings()
        self._repo = SsoRepository(session)
        self._orgs = OrganizationRepository(session)
        self._members = OrganizationMemberRepository(session)
        self._users = UserRepository(session)
        self._audit = AuditService(session)

    # ----- administration -------------------------------------------------

    @staticmethod
    def view(config) -> dict:
        return {
            "issuer": config.issuer, "client_id": config.client_id, "client_secret_set": True,
            "allowed_email_domains": config.allowed_email_domains, "default_role": config.default_role,
            "enabled": config.enabled,
        }

    async def get(self, org_id: int) -> dict | None:
        config = await self._repo.get_config(org_id)
        return self.view(config) if config else None

    async def configure(self, org_id: int, actor_id: int, payload: dict, request=None) -> dict:
        issuer = payload["issuer"].rstrip("/")
        if not issuer.startswith("https://"):
            raise ValidationAppError("The issuer must be an https URL")
        existing = await self._repo.get_config(org_id)
        secret = payload.get("client_secret")
        if secret is None and existing is None:
            raise ValidationAppError("A client secret is required")
        domains = sorted({d.strip().lower().lstrip("@") for d in payload.get("allowed_email_domains", []) if d.strip()})
        if payload.get("enabled"):
            await self._discover(issuer)  # fail fast on an unreachable / wrong issuer
        values = {
            "issuer": issuer, "client_id": payload["client_id"], "allowed_email_domains": domains,
            "default_role": payload.get("default_role", "member"), "enabled": bool(payload.get("enabled")),
            "client_secret_encrypted": (
                secret_box.seal(self._settings, {"s": secret}, SECRET_PURPOSE) if secret is not None
                else existing.client_secret_encrypted
            ),
        }
        config = await self._repo.upsert_config(org_id, **values)
        await self._audit.record(
            "org.sso_configured", actor_user_id=actor_id, organization_id=org_id,
            resource_type="organization", resource_id=org_id,
            details={"issuer": issuer, "enabled": config.enabled, "domains": domains}, request=request,
        )
        return self.view(config)

    async def remove(self, org_id: int, actor_id: int, request=None) -> None:
        await self._repo.delete_config(org_id)
        await self._audit.record(
            "org.sso_removed", actor_user_id=actor_id, organization_id=org_id,
            resource_type="organization", resource_id=org_id, request=request,
        )

    # ----- OIDC -----------------------------------------------------------

    async def _get_json(self, url: str) -> dict:
        try:
            result = await http_request("GET", url, headers={"Accept": "application/json"})
        except ConnectorHttpError as exc:
            raise ValidationAppError(f"Identity provider request failed: {exc}") from exc
        if result.status != 200:
            raise ValidationAppError("Identity provider returned an unexpected response")
        try:
            return json.loads(result.body)
        except ValueError as exc:
            raise ValidationAppError("Identity provider returned invalid JSON") from exc

    async def _discover(self, issuer: str) -> dict:
        doc = await self._get_json(f"{issuer}/.well-known/openid-configuration")
        if doc.get("issuer", "").rstrip("/") != issuer:
            raise ValidationAppError("The identity provider's issuer does not match the configured issuer")
        for key in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
            if not str(doc.get(key, "")).startswith("https://"):
                raise ValidationAppError(f"Identity provider metadata is missing a valid {key}")
        return doc

    async def _enabled_config(self, slug: str):
        org = await self._orgs.get_by_slug(slug)
        config = await self._repo.get_config(org.id) if org else None
        if org is None or org.status != "active" or config is None or not config.enabled:
            raise NotFoundError("Single sign-on is not available for this organization")
        return org, config

    async def start(self, slug: str, redirect_uri: str) -> dict:
        if not _valid_redirect(redirect_uri):
            raise ValidationAppError("redirect_uri must be an https URL (or http on localhost)")
        org, config = await self._enabled_config(slug)
        doc = await self._discover(config.issuer)
        verifier = secrets.token_urlsafe(48)
        nonce = secrets.token_urlsafe(24)
        state = secret_box.seal(
            self._settings,
            {"org": org.id, "nonce": nonce, "v": verifier, "r": redirect_uri, "exp": int(time.time()) + STATE_TTL_SECONDS},
            STATE_PURPOSE,
        )
        query = urlencode({
            "response_type": "code", "client_id": config.client_id, "redirect_uri": redirect_uri,
            "scope": "openid email profile", "state": state, "nonce": nonce,
            "code_challenge": _pkce_challenge(verifier), "code_challenge_method": "S256",
        })
        return {"authorization_url": f"{doc['authorization_endpoint']}?{query}", "state": state}

    async def complete(self, code: str, state: str, redirect_uri: str, request=None) -> int:
        """Validates the callback and returns the platform user id to sign in."""
        try:
            data = secret_box.unseal(self._settings, state, STATE_PURPOSE)
        except secret_box.SecretBoxError as exc:
            raise AuthenticationError("Invalid or tampered sign-in state") from exc
        if data.get("exp", 0) < time.time() or data.get("r") != redirect_uri:
            raise AuthenticationError("Sign-in state expired or does not match")
        org = await self._orgs.get(data["org"])
        config = await self._repo.get_config(data["org"])
        if org is None or org.status != "active" or config is None or not config.enabled:
            raise AuthenticationError("Single sign-on is not available for this organization")
        try:
            claims = await self._exchange(config, code, data)
            user_id = await self._resolve_user(org, config, claims)
        except AuthenticationError:
            await self._audit.record(
                "org.sso_login", outcome=FAILURE, organization_id=org.id, request=request,
            )
            await self._session.commit()
            raise
        await self._audit.record(
            "org.sso_login", actor_user_id=user_id, organization_id=org.id, request=request,
        )
        return user_id

    async def _exchange(self, config, code: str, state: dict) -> dict:
        doc = await self._discover(config.issuer)
        client_secret = secret_box.unseal(self._settings, config.client_secret_encrypted, SECRET_PURPOSE)["s"]
        try:
            response = await http_request(
                "POST", doc["token_endpoint"], headers={"Accept": "application/json"},
                form={
                    "grant_type": "authorization_code", "code": code, "redirect_uri": state["r"],
                    "client_id": config.client_id, "client_secret": client_secret, "code_verifier": state["v"],
                },
            )
            token_body = json.loads(response.body)
        except (ConnectorHttpError, ValueError) as exc:
            raise AuthenticationError("Single sign-on failed") from exc
        id_token = token_body.get("id_token") if response.status == 200 else None
        if not id_token:
            raise AuthenticationError("Single sign-on failed")
        jwks = await self._get_json(doc["jwks_uri"])
        try:
            header = jwt.get_unverified_header(id_token)
            if header.get("alg") != ALLOWED_ALG:
                raise AuthenticationError("Unsupported ID token algorithm")
            keys = [k for k in jwks.get("keys", []) if k.get("kid") == header.get("kid") and k.get("kty") == "RSA"]
            if not keys:
                raise AuthenticationError("ID token signing key not found")
            signing_key = jwt.PyJWK(keys[0], algorithm=ALLOWED_ALG)
            claims = jwt.decode(
                id_token, signing_key, algorithms=[ALLOWED_ALG], audience=config.client_id, issuer=config.issuer,
                options={"require": ["iss", "aud", "sub", "exp", "iat"]},
            )
        except jwt.PyJWTError as exc:
            raise AuthenticationError("ID token verification failed") from exc
        if not secrets.compare_digest(str(claims.get("nonce", "")), state["nonce"]):
            raise AuthenticationError("ID token nonce mismatch")
        if not claims.get("sub"):
            raise AuthenticationError("ID token has no subject")
        return claims

    async def _resolve_user(self, org, config, claims: dict) -> int:
        subject = str(claims["sub"])[:255]
        email = (claims.get("email") or "").strip().lower() or None
        if config.allowed_email_domains:
            domain = email.rsplit("@", 1)[-1] if email and "@" in email else None
            if domain not in config.allowed_email_domains or claims.get("email_verified") is not True:
                raise AuthenticationError("Your email domain is not permitted for this organization")
        identity = await self._repo.get_identity(org.id, subject)
        if identity is not None:
            user = await self._users.get_by_id(identity.user_id)
            if user is None or not user.is_active:
                raise AuthenticationError("Account is inactive or does not exist")
            if await self._members.get(org.id, user.id) is None:
                # Removed from the org since the last sign-in: SSO does not re-admit.
                raise AuthenticationError("You are no longer a member of this organization")
            return user.id
        digest = hashlib.sha256(f"{org.id}:{subject}".encode()).hexdigest()[:14]
        user = await self._users.create(f"sso-{org.slug[:30]}-{digest}", await hash_password_async(secrets.token_urlsafe(48)))
        await self._repo.add_identity(org.id, user.id, subject, email)
        await self._members.add(org.id, user.id, config.default_role)
        from app.services.organization_service import OrganizationService

        await OrganizationService(self._session)._resync_member(org.id, user.id, config.default_role)
        await self._audit.record(
            "org.sso_provisioned", actor_user_id=user.id, organization_id=org.id,
            resource_type="user", resource_id=user.id, details={"role": config.default_role},
        )
        return user.id
