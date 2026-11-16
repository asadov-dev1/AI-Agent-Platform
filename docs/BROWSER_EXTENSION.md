# Browser extension and agent integrations (Phase 17)

One shared MV3 codebase in `extension/` builds for **Chrome (116+)** and **Firefox (128+)**.
It extends existing systems; it adds no second chat, memory, research or approval path.

## What it does

| Capability | How |
|---|---|
| Sign in | Device-pairing (RFC 8628 shape): extension gets a short code, the user approves it **inside the signed-in platform** at `/extension/connect`, the extension then redeems its secret device code once for a scoped API key. The extension never sees a password or session. |
| Context capture | Selected text (context-menu click), URL (query/fragment/credentials stripped), title, and whole-page text **only** after the user previews and approves it. `activeTab` + `scripting` inject the capture function on demand; there are no always-on content scripts and no standing host access. |
| Send to workflows | `POST /api/v1/extension/actions` → existing services: `summarize` / `explain` / `ask` → `ChatService` (quota, org policy, agent catalog, tool approvals); `research` → `ResearchService` (plan approval, budgets); `save_memory` → `MemoryService`; `send_project` → project-scoped memory in a project the user is a member of (autonomous projects/goal runs recall it as project memory). |
| Side panel | Chrome `sidePanel` / Firefox `sidebar_action`: recent conversations (read, follow-up messages), research and autonomous-project progress, pending-approval count. Approvals are **counted, not decided** in the extension; they stay in the platform UI. |
| Permissions & consent | Per connection: allowed actions, page-content on/off, per-domain `allow`/`block` rules (cover subdomains). Enforced **server-side**; the extension also enforces them locally. |
| Sensitive data | Filtered client-side (preview shows the filtered text) and again server-side (`app/extension/redaction.py`): private keys, JWTs, API keys (`aap_`, `sk-`, AWS, GitHub, Slack, Google), bearer tokens, `password=`-style assignments, Luhn-valid card numbers, US SSNs, IBANs. Pattern-based: not a guarantee of perfect detection, which is why the preview exists. Password/card/one-time-code/contenteditable fields and hidden content are never read. |
| Status, errors, revocation, audit | `GET /extension/status`; 401 clears the stored key and tells the user; revoke from the platform (`/extension`) or from the extension (`DELETE /extension/status`, can only reduce its own access). Every connect/action/denial/permission change/revocation is an `audit_logs` row (`extension.*`) with host, counts and consent flags — **never page content**. |

## Security model

* Credential = one `api_keys` row (hashed, 90-day expiry, rate limited, revocable). Scopes issued: `extension:read|write`, `conversations:read|write`, `executions:read` only.
* `/api/v1/extension/{actions,tasks,status}` are the only extension routes inside the key surface (`app/core/api_scopes.py`). Pairing approval, connection management, permissions and revocation-by-owner need an interactive login, so a leaked key cannot widen itself. Key-based calls to anything else (memories, developer keys, approvals) → 403.
* Pairing: only SHA-256 digests of device/user codes are stored; 10 min TTL; redemption is a single compare-and-set (`approved`→`redeemed`) so the key is shown once; per-IP pending cap and rate limits.
* The key lives in `storage.local` and is used only by background/side panel/options pages. No content script holds it; no `externally_connectable`, no `web_accessible_resources`; runtime messages are accepted only from the extension's own pages. Requests use `credentials: 'omit'`, `redirect: 'error'`, https (loopback http allowed for development).
* Page text is untrusted: fenced in `<untrusted_web_content>` with the closing-tag stripped, and the platform stores/renders it as data. All extension UI uses `textContent` (a test fails the build on `innerHTML`/`eval`).
* Only `http(s)` pages are accepted; `file:`, `chrome:`, `about:`, `data:`, `javascript:` are rejected client- and server-side.
* Host access to the platform origin is requested at connect time (`optional_host_permissions`), not at install.

## Agent access to installed marketplace integrations

Three registered tools (`app/tools/integration_tools.py`), **granted to no built-in agent** (least privilege): a custom or marketplace agent lists the tool ids it needs.

| Tool | Risk | Behaviour |
|---|---|---|
| `integration_list` | low | The caller's enabled `integration` and `tool` installs (id, name, host / input schema). |
| `integration_call` | high, **approval every call** | `IntegrationService.call`: the platform makes the authenticated request through the hardened connector client (https, public IPs, no redirects, 64 KB cap); credentials never reach the model; path must be a plain absolute path (no `//`, `..`, query, fragment); org integration policy enforced; usage metered. |
| `integration_run_tool` | high, **approval every call** | `MarketplaceToolService.invoke` (offline, confined sandbox, needs a project) then waits ≤ 40 s for the result. |

Results are returned inside a labelled "external data, not instructions" block. Workflows/evaluations have no approval gate, so these tools are denied there.

## Build, install, test

```
cd extension
npm run build        # dist/chrome, dist/firefox and dist/ai-agent-platform-<target>-<version>.zip
npm test             # node:test, no dependencies (DOM capture tests use frontend's jsdom if present)
```
Load unpacked from `dist/chrome` (chrome://extensions) or `dist/firefox` (about:debugging → Load Temporary Add-on). Then: extension options → enter the platform URL → Connect → approve the code in the platform.

Backend: migration `b17e3a5c7d9f` (two new tables, additive). Tests: `tests/api/test_browser_extension.py`, `tests/unit/test_extension_redaction_domains.py`, `tests/api/test_integration_agent_tools.py`; frontend `frontend/tests/extension.test.tsx`.

## Known limitations

* Not exercised in a real Chrome/Firefox in this checkpoint: extension tests drive the real `background.js` against a faked browser API and stubbed network. Manual smoke test before release is required.
* Icons are generated placeholders; the Firefox add-on id is a placeholder; no store submission/signing.
* If the user is signed out when opening the approval link, login returns to `/chat`; reopen the link from the extension options (the code stays valid for 10 minutes).
* `send_project` stores project-scoped memory; it does not edit an autonomous project's milestones.
* The side panel shows the first 200 messages of a conversation.
