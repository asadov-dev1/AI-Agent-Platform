# Organizations (Phase 13)

## Model
* `organizations` own **workspaces** (`workspaces.organization_id`); projects, conversations and files stay under the existing workspace/project tables. `organization_id IS NULL` = personal workspace, behaviour unchanged.
* Roles (`app/core/org_permissions.py`): `owner > admin > developer > member > viewer`. Routes ask for an `OrgPermission`, never a role name. Exactly one owner (`organizations.owner_id`).
* Org membership is **materialised** into `workspace_members` / `project_members` for `visibility='organization'` workspaces, so every existing membership query keeps working. `viewer` maps to project role `viewer`.

## Tenant isolation (defence in depth)
1. Repository predicate `org_visible()` (`app/repositories/org_scope.py`) gates workspace, project, project-member, file and conversation queries on *live membership of an active organization*. A stale membership row, a removed member, a suspended or deleted organization all lose access immediately.
2. Adding someone to an org workspace/project through the legacy member routes requires them to be an org member.
3. Removing a member deletes their workspace/project memberships and shares in the org and reassigns org-owned workspaces/projects to the owner.
4. Chat in an org project (`OrganizationPolicyService.ensure_can_chat`): membership, write permission, MFA requirement, agent allowlist, team quota. Marketplace tool runs check the integration allowlist.
5. Shared agents/workflows/goals/knowledge go through `organization_shares`; shared agents are runnable (never exposing the system prompt), workflows are *copied* into the caller's account.

## Enterprise authentication
* **MFA**: TOTP (RFC 6238) + 10 single-use recovery codes; secret Fernet-sealed (HKDF purpose `mfa-totp-secret`); time-step replay protection. Login returns `401 mfa_code_required`; resubmit with `mfa_code`. `organizations.require_mfa` blocks unenrolled members from org data (`403 mfa_required`).
* **SSO**: OIDC authorization-code + PKCE per organization (`/api/v1/sso/{slug}/start`, `/callback`), RS256 only, issuer/audience/nonce/expiry checked, outbound calls via the hardened connector HTTP client. JIT provisioning with the org's default role; optional verified-email domain allowlist. An SSO identity satisfies the org MFA requirement (MFA is enforced at the IdP).
* **Sessions**: list/revoke refresh-token families (`/api/v1/auth/sessions`); `organizations.session_max_age_hours` bounds a refresh family from its first token.

## Known limitations
* Invitations address existing accounts by username (no email delivery exists in the platform).
* SAML is not implemented (OIDC only). SSO was verified against an in-process fake identity provider, not a live IdP.
* Revoking a session ends refresh; an access token already issued lives until its normal expiry.
* Organization deletion is a soft delete (`status='deleted'`); data is retained but unreachable. There is no purge job.
* Conversation/message content owned by a removed member stays with that member's account but is unreachable while the conversation sits in an org project; personal memories and knowledge-graph rows they derived are not retroactively purged.
