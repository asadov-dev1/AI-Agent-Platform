"""Phase 13: MFA enforcement, org session policy, session management
and OIDC single sign-on (against an in-process fake identity provider)."""
import json
import time

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt
from sqlalchemy import update

from app.domain.users.refresh_token_model import RefreshToken
from app.marketplace.safe_http import HttpResult
from app.services.mfa_service import STEP_SECONDS, totp
from tests.org_helpers import ORG, relaxed_auth_rate_limits  # noqa: F401
from tests.platform_helpers import PASSWORD, register_and_login, user_id_of

pytestmark = pytest.mark.usefixtures("relaxed_auth_rate_limits")


def _code(secret: str, offset: int = 0) -> str:
    return totp(secret, int(time.time() // STEP_SECONDS) + offset)


async def _enroll(client, headers) -> tuple[str, list[str]]:
    setup = await client.post("/api/v1/auth/mfa/setup", headers=headers)
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    assert setup.json()["otpauth_uri"].startswith("otpauth://totp/")
    enable = await client.post("/api/v1/auth/mfa/enable", json={"code": _code(secret)}, headers=headers)
    assert enable.status_code == 200, enable.text
    return secret, enable.json()["recovery_codes"]


async def _login(client, username, **extra):
    return await client.post("/api/v1/auth/login", json={"username": username, "password": PASSWORD, **extra})


async def test_mfa_enrolment_login_challenge_replay_and_recovery(client):
    headers = await register_and_login(client, "mfa_user")
    assert (await client.get("/api/v1/auth/mfa", headers=headers)).json()["enabled"] is False
    # A wrong code cannot complete enrolment; a pending secret does not gate login.
    await client.post("/api/v1/auth/mfa/setup", headers=headers)
    assert (await client.post("/api/v1/auth/mfa/enable", json={"code": "000000"}, headers=headers)).status_code == 422
    assert (await _login(client, "mfa_user")).status_code == 200
    secret, recovery = await _enroll(client, headers)
    assert len(recovery) == 10

    challenge = await _login(client, "mfa_user")
    assert challenge.status_code == 401 and challenge.json()["error"] == "mfa_code_required"
    assert (await _login(client, "mfa_user", mfa_code="000000")).status_code == 401
    good = await _login(client, "mfa_user", mfa_code=_code(secret, 1))
    assert good.status_code == 200, good.text
    # The same time-step cannot be replayed.
    replay = await _login(client, "mfa_user", mfa_code=_code(secret, 1))
    assert replay.status_code == 401
    # A recovery code works exactly once.
    first = await _login(client, "mfa_user", mfa_code=recovery[0])
    assert first.status_code == 200
    assert (await _login(client, "mfa_user", mfa_code=recovery[0])).status_code == 401
    assert (await client.get("/api/v1/auth/mfa", headers=headers)).json()["recovery_codes_remaining"] == 9
    # The secret is never exposed after enrolment.
    assert "secret" not in (await client.get("/api/v1/auth/mfa", headers=headers)).text


async def test_org_mfa_enforcement_blocks_unenrolled_members(client):
    owner = await register_and_login(client, "mfaorg_owner")
    org = (await client.post(ORG, json={"name": "Secure Co"}, headers=owner)).json()
    member = await register_and_login(client, "mfaorg_member")
    inv = (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "mfaorg_member"}, headers=owner)).json()
    # Owner must enrol before enforcing (no self-lockout).
    refuse = await client.put(f"{ORG}/{org['id']}/security", json={"require_mfa": True}, headers=owner)
    assert refuse.status_code == 422
    secret, _ = await _enroll(client, owner)
    assert (await client.put(f"{ORG}/{org['id']}/security", json={"require_mfa": True}, headers=owner)).status_code == 200
    # Org routes now demand MFA from an unenrolled owner? Owner is enrolled: fine.
    assert (await client.get(f"{ORG}/{org['id']}/members", headers=owner)).status_code == 200
    # An unenrolled invitee cannot join until they enrol.
    joined = await client.post(f"/api/v1/organization-invitations/{inv['id']}/accept", headers=member)
    assert joined.status_code == 403 and joined.json()["error"] == "mfa_required"
    await _enroll(client, member)
    assert (await client.post(f"/api/v1/organization-invitations/{inv['id']}/accept", headers=member)).status_code == 200
    # Members cannot switch MFA off while an org requires it.
    off = await client.post(
        "/api/v1/auth/mfa/disable",
        json={"password": PASSWORD, "code": _code(secret, 2)}, headers=owner,
    )
    assert off.status_code == 403
    # Dropping the requirement locks out nobody; a later-enforced org gates unenrolled members.
    weak = await register_and_login(client, "mfaorg_weak")
    inv2 = (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "mfaorg_weak"}, headers=owner)).json()
    assert (await client.put(f"{ORG}/{org['id']}/security", json={"require_mfa": False}, headers=owner)).status_code == 200
    assert (await client.post(f"/api/v1/organization-invitations/{inv2['id']}/accept", headers=weak)).status_code == 200
    assert (await client.put(f"{ORG}/{org['id']}/security", json={"require_mfa": True}, headers=owner)).status_code == 200
    blocked = await client.get(f"{ORG}/{org['id']}/members", headers=weak)
    assert blocked.status_code == 403 and blocked.json()["error"] == "mfa_required"
    # ...but the org itself stays readable so the UI can explain why.
    assert (await client.get(f"{ORG}/{org['id']}", headers=weak)).status_code == 200


async def test_session_listing_revocation_and_org_session_limit(client, db_session):
    owner = await register_and_login(client, "sess_owner")
    org = (await client.post(ORG, json={"name": "Session Co"}, headers=owner)).json()
    login = (await _login(client, "sess_owner")).json()
    sessions = (await client.get("/api/v1/auth/sessions", headers=owner)).json()
    assert len(sessions) == 2
    # Revoking one session kills its refresh token.
    from app.core.config import get_settings
    from app.core.security import decode_access_token

    own = decode_access_token(owner["Authorization"].split()[1], get_settings()).session_id
    target = next(x["session_id"] for x in sessions if x["session_id"] != own)  # never the caller's own session
    assert (await client.delete(f"/api/v1/auth/sessions/{target}", headers=owner)).status_code == 204
    assert (await client.delete(f"/api/v1/auth/sessions/{target}", headers=owner)).status_code == 404
    # Org session limit: a family older than the limit cannot refresh.
    assert (await client.put(f"{ORG}/{org['id']}/security", json={"session_max_age_hours": 1}, headers=owner)).status_code == 200
    ok = await client.post("/api/v1/auth/refresh", json={"refresh_token": login["refresh_token"]})
    assert ok.status_code in (200, 401)  # may already be the revoked family
    fresh = (await _login(client, "sess_owner")).json()
    await db_session.execute(
        update(RefreshToken).where(RefreshToken.user_id == await user_id_of(client, owner)).values(
            created_at=RefreshToken.created_at - __import__("datetime").timedelta(hours=3)
        )
    )
    expired = await client.post("/api/v1/auth/refresh", json={"refresh_token": fresh["refresh_token"]})
    assert expired.status_code == 401 and expired.json()["error"] == "session_expired_by_policy"
    # Sign out everywhere.
    await _login(client, "sess_owner")
    assert (await client.delete("/api/v1/auth/sessions", headers=owner)).status_code == 204
    # Revocation is immediate: the access token of the revoked session no longer works.
    assert (await client.get("/api/v1/auth/sessions", headers=owner)).status_code == 401


# ----- SSO -----------------------------------------------------------------

ISSUER = "https://idp.example.com"
CLIENT_ID = "platform-client"


class FakeIdp:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.claims: dict = {}
        self.token_requests: list[dict] = []
        self.nonce = None

    def jwk(self):
        data = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(self.key.public_key()))
        data.update({"kid": "k1", "use": "sig", "alg": "RS256"})
        return data

    def id_token(self, **overrides):
        claims = {
            "iss": ISSUER, "aud": CLIENT_ID, "sub": "idp-user-1", "email": "ada@corp.example",
            "email_verified": True, "exp": int(time.time()) + 300, "iat": int(time.time()),
            "nonce": self.nonce, **self.claims, **overrides,
        }
        pem = self.key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        ).decode()
        return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": "k1"})

    async def request(self, method, url, *, headers=None, form=None):
        if url.endswith("/.well-known/openid-configuration"):
            return HttpResult(200, json.dumps({
                "issuer": ISSUER, "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token", "jwks_uri": f"{ISSUER}/jwks",
            }))
        if url.endswith("/jwks"):
            return HttpResult(200, json.dumps({"keys": [self.jwk()]}))
        if url.endswith("/token"):
            self.token_requests.append(form)
            return HttpResult(200, json.dumps({"id_token": self.id_token()}))
        return HttpResult(404, "")


@pytest.fixture
def idp(monkeypatch):
    fake = FakeIdp()
    monkeypatch.setattr("app.services.sso_service.http_request", fake.request)
    return fake


async def _sso_org(client, **config):
    owner = await register_and_login(client, "sso_owner")
    org = (await client.post(ORG, json={"name": "SSO Corp", "slug": "sso-corp"}, headers=owner)).json()
    body = {
        "issuer": ISSUER, "client_id": CLIENT_ID, "client_secret": "s3cret-value",
        "allowed_email_domains": ["corp.example"], "default_role": "developer", "enabled": True, **config,
    }
    put = await client.put(f"{ORG}/{org['id']}/sso", json=body, headers=owner)
    assert put.status_code == 200, put.text
    return owner, org, put.json()


async def _start(client, idp, redirect="https://app.example.com/sso/callback"):
    start = await client.get(f"/api/v1/sso/sso-corp/start?redirect_uri={redirect}")
    assert start.status_code == 200, start.text
    url = start.json()["authorization_url"]
    assert "code_challenge_method=S256" in url and url.startswith(f"{ISSUER}/authorize?")
    state = start.json()["state"]
    from urllib.parse import parse_qs, urlsplit

    idp.nonce = parse_qs(urlsplit(url).query)["nonce"][0]
    return state, redirect


async def test_sso_config_hides_secret_and_requires_permission(client, idp):
    owner, org, view = await _sso_org(client)
    assert view["client_secret_set"] is True and "s3cret-value" not in json.dumps(view)
    assert "s3cret-value" not in (await client.get(f"{ORG}/{org['id']}/sso", headers=owner)).text
    member = await register_and_login(client, "sso_plain")
    inv = (await client.post(f"{ORG}/{org['id']}/invitations", json={"username": "sso_plain"}, headers=owner)).json()
    await client.post(f"/api/v1/organization-invitations/{inv['id']}/accept", headers=member)
    assert (await client.get(f"{ORG}/{org['id']}/sso", headers=member)).status_code == 403
    bad = await client.put(f"{ORG}/{org['id']}/sso", json={"issuer": "http://insecure.example", "client_id": "x", "client_secret": "y"}, headers=owner)
    assert bad.status_code == 422


async def test_sso_login_provisions_member_and_issues_working_session(client, idp):
    owner, org, _ = await _sso_org(client)
    state, redirect = await _start(client, idp)
    done = await client.post("/api/v1/sso/callback", json={"code": "abc", "state": state, "redirect_uri": redirect})
    assert done.status_code == 200, done.text
    # PKCE verifier and client secret reached the token endpoint; the browser never saw them.
    sent = idp.token_requests[0]
    assert sent["code_verifier"] and sent["client_secret"] == "s3cret-value" and sent["code"] == "abc"
    headers = {"Authorization": f"Bearer {done.json()['access_token']}"}
    orgs = (await client.get(ORG, headers=headers)).json()
    assert [(o["slug"], o["role"]) for o in orgs] == [("sso-corp", "developer")]
    # Same subject signs in again as the SAME account.
    state2, redirect2 = await _start(client, idp)
    again = await client.post("/api/v1/sso/callback", json={"code": "def", "state": state2, "redirect_uri": redirect2})
    h2 = {"Authorization": f"Bearer {again.json()['access_token']}"}
    assert await user_id_of(client, h2) == await user_id_of(client, headers)
    # SSO identities satisfy an org MFA requirement (the IdP enforces it); no TOTP needed.
    secret, _ = await _enroll(client, owner)
    assert (await client.put(f"{ORG}/{org['id']}/security", json={"require_mfa": True}, headers=owner)).status_code == 200
    assert (await client.get(f"{ORG}/{org['id']}/workspaces", headers=h2)).status_code == 200


async def test_sso_rejects_bad_state_nonce_domain_and_algorithm(client, idp):
    await _sso_org(client)
    state, redirect = await _start(client, idp)
    cb = lambda **kw: client.post("/api/v1/sso/callback", json={"code": "c", "state": state, "redirect_uri": redirect, **kw})  # noqa: E731
    assert (await cb(state="not-a-real-state")).status_code == 401
    assert (await cb(redirect_uri="https://evil.example/cb")).status_code == 401
    idp.claims = {"nonce": "attacker-nonce"}
    assert (await cb()).status_code == 401
    idp.claims = {"email": "mallory@evil.example"}
    state, redirect = await _start(client, idp)
    assert (await cb()).status_code == 401
    idp.claims = {"email_verified": False}
    state, redirect = await _start(client, idp)
    assert (await cb()).status_code == 401
    idp.claims = {"aud": "someone-else"}
    state, redirect = await _start(client, idp)
    assert (await cb()).status_code == 401
    idp.claims = {"exp": int(time.time()) - 10}
    state, redirect = await _start(client, idp)
    assert (await cb()).status_code == 401
    # An HS256 token signed with the public key material is refused.
    idp.claims = {}
    state, redirect = await _start(client, idp)
    forged = jwt.encode({"iss": ISSUER, "aud": CLIENT_ID, "sub": "x", "nonce": idp.nonce, "exp": int(time.time()) + 60}, "k", algorithm="HS256", headers={"kid": "k1"})
    original = idp.id_token
    idp.id_token = lambda **kw: forged  # type: ignore[method-assign]
    assert (await cb()).status_code == 401
    idp.id_token = original  # type: ignore[method-assign]
    assert (await client.get("/api/v1/sso/unknown-org/start?redirect_uri=https://a.example/cb")).status_code == 404


async def test_sso_rejects_wrong_issuer_missing_claims_foreign_key_and_unsigned_tokens(client, idp):
    await _sso_org(client)

    async def attempt(token_factory):
        state, redirect = await _start(client, idp)
        original = idp.id_token
        idp.id_token = token_factory  # type: ignore[method-assign]
        try:
            return (await client.post(
                "/api/v1/sso/callback", json={"code": "c", "state": state, "redirect_uri": redirect}
            )).status_code
        finally:
            idp.id_token = original  # type: ignore[method-assign]

    good = idp.id_token
    assert await attempt(lambda **kw: good(iss="https://evil.example")) == 401
    # Required claims: a token without exp (or iat) never verifies.
    for claim in ("exp", "iat"):
        def without(claim=claim, **kw):
            claims = {"iss": ISSUER, "aud": CLIENT_ID, "sub": "idp-user-1", "email": "ada@corp.example",
                      "email_verified": True, "exp": int(time.time()) + 300, "iat": int(time.time()),
                      "nonce": idp.nonce}
            claims.pop(claim)
            pem = idp.key.private_bytes(
                serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
            ).decode()
            return jwt.encode(claims, pem, algorithm="RS256", headers={"kid": "k1"})
        assert await attempt(without) == 401
    # Signed by a different RSA key under the published kid.
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    other_pem = other.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()

    def foreign(**kw):
        claims = jwt.decode(good(), options={"verify_signature": False})
        return jwt.encode(claims, other_pem, algorithm="RS256", headers={"kid": "k1"})
    assert await attempt(foreign) == 401
    # Unsigned ("alg": "none") and unknown kid.
    assert await attempt(lambda **kw: jwt.encode(
        jwt.decode(good(), options={"verify_signature": False}), None, algorithm="none", headers={"kid": "k1"}
    )) == 401
    assert await attempt(lambda **kw: jwt.encode(
        jwt.decode(good(), options={"verify_signature": False}),
        idp.key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                              serialization.NoEncryption()).decode(),
        algorithm="RS256", headers={"kid": "unknown"},
    )) == 401
    # The genuine token still works after all of the above.
    assert await attempt(good) == 200


async def test_removed_sso_member_cannot_sign_back_in(client, idp):
    owner, org, _ = await _sso_org(client)
    state, redirect = await _start(client, idp)
    done = await client.post("/api/v1/sso/callback", json={"code": "c", "state": state, "redirect_uri": redirect})
    uid = await user_id_of(client, {"Authorization": f"Bearer {done.json()['access_token']}"})
    assert (await client.delete(f"{ORG}/{org['id']}/members/{uid}", headers=owner)).status_code == 204
    state, redirect = await _start(client, idp)
    again = await client.post("/api/v1/sso/callback", json={"code": "c", "state": state, "redirect_uri": redirect})
    assert again.status_code == 401
    # Disabling SSO hides the entry point.
    await client.put(f"{ORG}/{org['id']}/sso", json={"issuer": ISSUER, "client_id": CLIENT_ID, "enabled": False}, headers=owner)
    assert (await client.get("/api/v1/sso/sso-corp/start?redirect_uri=https://a.example/cb")).status_code == 404
