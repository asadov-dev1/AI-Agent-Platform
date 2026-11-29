# Organizations (Phase 13)

## Model
* `organizations` own **workspaces** (`workspaces.organization_id`); projects, conversations and files stay under the existing workspace/project tables. `organization_id IS NULL` = personal workspace, behaviour unchanged.
* Roles (`app/core/org_permissions.py`): `owner > admin > developer > member > viewer`. Routes ask for an `OrgPermission`, never a role name. Exactly one owner (`organizations.owner_id`).
* Org membership is **materialised** into `workspace_members` / `project_members` for `visibility='organization'` workspaces, so every existing membership query keeps working. `viewer` maps to project role `viewer`.

## Tenant isolation (defence in depth)
1. Repository predicate `org_visible()` (`app/repositories/org_scope.py`) gates workspace, project, project-member, file and conversation queries on *live membership of an active organization*. A stale membership row, a removed member, a suspended or deleted organization all lose access immediately.
2. Adding someone to an org workspace/project through the legacy member routes requires them to be an org member.
3. Removing a member deletes their workspace/project memberships and shares in the org and reassigns org-owned workspaces/projects to the owner.
4. Chat in an org project (`OrganizationPolicyService.ensure_can_chat`): membership, write permission, MFA requirement, agent allowlist, team quota. Marketplace tool runs check the integration allowlist. The agent allowlist is enforced again at execution time (`agent_policy_for_project`, read once per attempt): the chat worker fails an execution whose agent is no longer permitted and runs only permitted orchestration specialists; workflow and goal runs fail when a step agent is not permitted, and skip redelegation / verification remediation when the fallback agent is not permitted. The goal planner is offered only permitted agents.
5. Shared agents/workflows/goals/knowledge go through `organization_shares`; shared agents are runnable (never exposing the system prompt), workflows are *copied* into the caller's account.

## Enterprise authentication
* **MFA**: TOTP (RFC 6238) + 10 single-use recovery codes; secret Fernet-sealed (HKDF purpose `mfa-totp-secret`); time-step replay protection. Login returns `401 mfa_code_required`; resubmit with `mfa_code`. `organizations.require_mfa` blocks unenrolled members from org data (`403 mfa_required`).
* **SSO**: OIDC authorization-code + PKCE per organization (`/api/v1/sso/{slug}/start`, `/callback`), RS256 only, issuer/audience/nonce/expiry checked, outbound calls via the hardened connector HTTP client. JIT provisioning with the org's default role; optional verified-email domain allowlist. An SSO identity satisfies the org MFA requirement (MFA is enforced at the IdP).
* **Sessions**: list/revoke refresh-token families (`/api/v1/auth/sessions`); access tokens carry a `sid` claim and revoking a session (or all, a device, or a replayed family) blacklists it in Redis (`app/cache/token_revocation.py`) so its access tokens stop at once; `organizations.session_max_age_hours` bounds a refresh family from its first token.

## Known limitations
* Invitations address existing accounts by username (no email delivery exists in the platform).
* SAML is not implemented (OIDC only). SSO was verified against an in-process fake identity provider, not a live IdP.
* Email delivery of invitations is not implemented (invitations are in-app only).
* The purge removes org-owned data only; a Redis flush would re-open the (<= `jwt_expire_minutes`) window in which a revoked session's access token still works, because the session-revocation list is ephemeral (refresh tokens remain revoked in PostgreSQL).
* Conversation/message content owned by a removed member stays with that member's account but is unreachable while the conversation sits in an org project; personal memories and knowledge-graph rows they derived are not retroactively purged.

## Deletion lifecycle

`POST /organizations/{id}/delete` (owner, slug + password) sets `status='deleted'` and `deleted_at`; access ends immediately and SSO config, identities, invitations and shares are removed at once. After `ORG_PURGE_RETENTION_DAYS` (default 30) the beat task `purge_deleted_organizations` (`app/services/organization_purge_service.py`) removes org workspaces/projects (with file blobs, batch by batch), policy entries, quota and memberships, then sets `purged_at`. Every step is idempotent and committed separately, so an interrupted purge resumes on the next sweep. The organization row (tombstone) and its audit trail are retained (`audit_logs.organization_id` is RESTRICT); a final `org.purged` entry is written. Member-owned data (personal workspaces, conversations, memories, goals, knowledge) is never touched.
