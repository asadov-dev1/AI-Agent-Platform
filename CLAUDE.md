# AI-Agent-Platform — MASTER PROJECT SPECIFICATION

## 1. PROJECT MISSION

Build a production-grade, secure, scalable, modular AI agent platform.
The goal is not an MVP, prototype, or demo. The goal is a reliable
commercial-grade product that can compete with established AI platforms.

Claude Code must treat this document as the primary project constitution.
Preserve existing project continuity. Do not restart or redesign the
project without evidence and explicit approval.

## 2. NON-NEGOTIABLE ENGINEERING PRINCIPLES

- Production-grade implementation from the beginning.
- Security-first architecture.
- Backend-first development.
- Quality and correctness over speed.
- Inspect before modifying anything.
- Confirm a real problem before changing working code.
- Never perform blind rewrites.
- Never introduce temporary shortcuts or fake implementations.
- Never duplicate existing functionality.
- Keep modules small and responsibility-based.
- Maintain clear API, service, repository, and infrastructure boundaries.
- Use exact file paths and commands in reports.
- Work in verifiable checkpoints.
- Preserve existing working functionality.
- Do not claim completion without test evidence.
- Do not silently weaken security to make tests pass.
- Do not hide, skip, or misrepresent failures.

## 3. FIRST ACTION — READ-ONLY PROJECT AUDIT

Before changing any file:

1. Inspect the repository structure.
2. Read existing documentation and configuration.
3. Inspect backend and frontend architecture.
4. Inspect database models and migration history.
5. Inspect authentication and authorization.
6. Inspect API routes and service boundaries.
7. Inspect background jobs and event handling.
8. Inspect Docker and deployment configuration.
9. Inspect existing tests and CI workflows.
10. Identify incomplete, duplicated, unsafe, or inconsistent functionality.

Do not modify files during the initial audit.

Produce an audit report containing:
- Existing architecture.
- Implemented features.
- Incomplete features.
- Confirmed defects.
- Security risks.
- Technical debt.
- Missing tests.
- Dependency and configuration risks.
- Recommended implementation sequence.

Clearly distinguish verified facts from assumptions.

## 4. EXISTING PROJECT CONTINUITY

The project has historically used:

### Backend
- Python
- FastAPI
- Async SQLAlchemy 2.x
- PostgreSQL 16
- Alembic
- Redis
- Celery
- Pydantic
- JWT authentication
- Argon2id password hashing

### AI infrastructure
- OpenRouter integration
- Centralized LLMClient
- Model routing
- Agent orchestration
- Tool execution
- Usage and request tracking

### Frontend
- React
- TypeScript
- Modern component-based architecture
- Authenticated application interface

### Existing agent categories
- General agent
- Research agent
- Writer agent
- Coder agent
- Database agent

These are historical baseline details, not permission to assume
that every implementation is currently correct or complete.
Verify the current repository before relying on them.

Historical migration head: 0243361a036e.
Verify the actual current migration state before making assumptions.

Previously identified frontend hydration issue:
src/components/layout/app-shell.tsx, around line 47.
Verify whether it still exists before changing anything.

## 5. PRODUCT VISION

Develop a unified AI agent platform with:

- Conversational AI interface.
- Multiple specialized agents.
- Agent orchestration.
- Tool and function execution.
- Multi-step task handling.
- File upload and processing.
- Document understanding.
- Conversation history.
- User workspaces.
- Task and execution tracking.
- Model selection and routing.
- Secure user authentication.
- Usage limits and quotas.
- Monitoring and audit logs.
- Reliable error handling.
- Extensible integration architecture.

Do not implement features as disconnected demos.
Every feature must integrate with the overall architecture.

## 6. AGENT ARCHITECTURE

Design a clear agent lifecycle:

1. Receive user request.
2. Authenticate and authorize the user.
3. Validate input and permissions.
4. Analyze task requirements.
5. Select an appropriate agent.
6. Select an allowed model.
7. Plan execution.
8. Execute permitted tools.
9. Validate tool results.
10. Handle failures and retries safely.
11. Produce the final response.
12. Persist relevant execution information.
13. Emit appropriate events.
14. Record usage and audit information.

Requirements:

- Agents must have explicit responsibilities.
- Agent communication must use defined contracts.
- Tool permissions must be explicit.
- Tool execution must be validated.
- Avoid uncontrolled recursive agent loops.
- Enforce configurable execution limits.
- Handle timeouts and cancellation.
- Prevent unauthorized tool access.
- Avoid exposing internal secrets or sensitive data.
- Preserve traceability of execution steps.

## 7. SECURITY REQUIREMENTS

Security is a core architectural requirement.

### Authentication
- Secure password hashing with Argon2id.
- Secure JWT lifecycle.
- Token expiration and revocation.
- Refresh token rotation and replay protection.
- Safe logout behavior.
- Secure session handling.

### Authorization
- Enforce user ownership at service and repository boundaries.
- Prevent cross-user data access.
- Apply least privilege.
- Validate permissions for every sensitive operation.
- Do not trust frontend authorization.

### API security
- Strict request validation.
- Request size limits.
- Rate limiting.
- Safe error responses.
- Security headers.
- CORS restrictions.
- Protection against injection.
- Protection against insecure direct object references.
- Safe handling of uploaded files.

### Secrets
- Never commit credentials.
- Never print secrets in logs.
- Use environment-based secret configuration.
- Validate required configuration at startup.
- Do not expose secrets to frontend bundles.

### AI and tool security
- Treat user input and external tool output as untrusted.
- Defend against prompt injection.
- Apply tool-specific authorization.
- Validate tool arguments and results.
- Do not allow arbitrary code execution.
- Do not use eval for calculator or expression features.
- Apply timeouts and resource limits.
- Keep model access behind a controlled interface.

## 8. DATABASE AND DATA INTEGRITY

Use PostgreSQL as the production database.

Requirements:

- SQLAlchemy 2.x patterns.
- Async database access where appropriate.
- Alembic migrations.
- Explicit foreign keys.
- Correct indexes.
- Transaction boundaries.
- Referential integrity.
- Safe concurrent operations.
- Pagination for large datasets.
- Query performance monitoring.
- No SQLite substitution for production.
- No destructive migration without explicit approval.
- No silent schema changes.

Every migration must be reviewed for:
- Upgrade correctness.
- Downgrade behavior where applicable.
- Data preservation.
- Locking and operational impact.
- Index creation cost.
- Foreign key integrity.
- Compatibility with deployed application versions.

## 9. BACKGROUND TASKS AND EVENTS

Background execution must be reliable.

Requirements:

- Explicit task lifecycle states.
- Idempotent task handling where appropriate.
- Safe retry policies.
- Timeouts.
- Failure tracking.
- Cancellation behavior.
- Dead-letter or equivalent failure handling.
- No uncontrolled duplicate execution.
- Reliable event persistence where required.
- Clear ownership of task state.
- Observable execution progress.

Redis must not become an undocumented source of permanent data truth.
Define what is durable and what is ephemeral.

## 10. FRONTEND REQUIREMENTS

Build a professional, responsive, accessible interface.

Required areas:

- Authentication pages.
- Main chat interface.
- Conversation history.
- Agent selection.
- Model selection where permitted.
- File attachments.
- Execution status and progress.
- Settings.
- User profile.
- Error and empty states.

Requirements:

- TypeScript strictness.
- Reusable components.
- Clear state ownership.
- Consistent design system.
- Responsive layouts.
- Accessible controls.
- Loading and error states.
- No fake buttons.
- No dead navigation.
- No fabricated backend data.
- No frontend-only security enforcement.
- Correct server/client rendering behavior.
- Verify hydration after changes.

## 11. CROSS-PLATFORM STRATEGY

The product architecture should support:

- Web application.
- Windows desktop.
- Linux desktop.
- macOS desktop.
- Android application.
- iOS application.

Do not create separate business logic implementations for each platform.

Prefer:
- Shared backend APIs.
- Shared authentication contracts.
- Reusable domain models.
- Consistent API versioning.
- Platform-specific UI adapters.
- Secure local storage appropriate to each platform.

Do not begin all clients simultaneously.
First establish stable backend contracts and a reliable web application.
Then evaluate desktop and mobile implementation independently.

## 12. FILES AND DOCUMENT PROCESSING

Support a secure file-processing architecture.

Requirements:

- Validate file type and size.
- Do not trust extensions alone.
- Enforce upload limits.
- Isolate file processing.
- Prevent path traversal.
- Avoid unsafe deserialization.
- Control temporary file lifecycle.
- Enforce user ownership.
- Track processing status.
- Handle malformed files safely.
- Do not expose one user's files to another user.

## 13. OBSERVABILITY

Implement structured observability.

Include:
- Structured logs.
- Request IDs.
- Correlation IDs.
- Execution IDs where appropriate.
- Error tracking.
- Health checks.
- Metrics.
- Background task monitoring.
- Database monitoring.
- AI provider latency and failure tracking.

Never log passwords, tokens, API keys, or unnecessary private content.

Monitoring endpoints must not expose sensitive operational information
to unauthorized users.

## 14. TESTING AND QUALITY GATES

Tests are mandatory.

### Backend
- Unit tests.
- Service tests.
- Repository tests.
- API integration tests.
- Authentication tests.
- Authorization tests.
- Database integrity tests.
- Migration tests.
- Concurrency tests where relevant.
- Background task tests.
- Security regression tests.

### Frontend
- Component tests.
- State behavior tests.
- API integration tests.
- Authentication flow tests.
- Hydration tests.
- End-to-end tests.

### Quality gates
- Lint.
- Type checking.
- Build.
- Automated tests.
- Migration validation.
- Security checks.

Never report a test as passing unless it was actually executed.
Report exact commands, exit codes, and failures.
Do not hide skipped tests or ignored failures.

## 15. DOCKER AND INFRASTRUCTURE

Use reproducible infrastructure.

Requirements:
- Explicit container configuration.
- Health checks.
- Least privilege.
- Non-root containers where possible.
- Minimal capabilities.
- Read-only filesystems where practical.
- Resource limits.
- Private internal networks.
- Persistent storage only where required.
- Secure environment configuration.
- Clear deployment documentation.

PostgreSQL and Redis must remain private by default.
Do not expose database or Redis ports publicly without a documented need.

## 16. PROJECT ISOLATION AND PORT SAFETY

This rule is mandatory.

- Never stop another project's containers.
- Never kill another project's processes.
- Never reconfigure another project's ports.
- Never delete another project's data.
- Never modify shared services without approval.
- Inspect port conflicts before starting services.
- If a desired host port is occupied, select another available host port
  specifically for this project.
- Keep internal container ports unchanged where appropriate.
- Update all relevant service URLs and frontend/backend configuration.
- Document the effective host ports.
- Verify the final configuration.
- Do not use broad cleanup commands that can affect unrelated projects.

## 17. HOST SECURITY AND APPARMOR

Host-level changes require explicit user approval.

In particular:
- Do not reload or restart AppArmor automatically.
- Do not install or replace host security profiles automatically.
- Do not change host security services.
- Do not use sudo for host modifications without approval.
- Do not claim runtime confinement based only on unit tests.

### C4 status

C4 AppArmor sandbox confinement is COMPLETED to the documented scope
(closure recorded 2026-11-15, development host). The previous BLOCKED
status is withdrawn. Full evidence and limitations:
`C4_PRODUCTION_READINESS_REPORT.md` (section "C4 Closure").

Evidence the closure rests on:
- Host `docker-sandbox` profile installed and loaded in enforce mode.
- Live Python sandbox process labelled `docker-sandbox (enforce)` in both
  `/proc/<pid>/attr/current` and `/proc/<pid>/attr/apparmor/current`.
- Sandbox process UID/GID 1000:1000, all capability sets zero,
  NoNewPrivs=1, Seccomp=2.
- Docker's seccomp JSON matches the repository profile.
- Isolated Celery timeout: 3-second execution timeout, container destroyed
  33 ms after kill, failed state recorded 3.20 s from publish, no cleanup
  failure logs and no AppArmor DENIED events during the test.
- Normal Python and Node execution passed (earlier runs).
- Cleanup verified: no leftover containers, workspaces, or processes.
- Seven platform containers stayed healthy; unrelated tunnel containers
  were not touched.

Limitations — do not claim beyond these:
- Direct process-level confinement inspection (`/proc/<pid>/attr`) covered
  Python (2026-11-15) and Node (2026-11-21, worker path, see next item).
- Node: verified through the real worker execution path on 2026-11-21
  (`scripts/c4_worker_verify.sh`, HEAD candidate image, disposable stack). Host-side
  `/proc/<pid>/attr/{current,apparmor/current}` of a worker-launched Node process
  read `docker-sandbox (enforce)`, with uid 1000, all capability sets 0,
  NoNewPrivs 1 and Seccomp 2. See `C4_PRODUCTION_READINESS_REPORT.md`, "C4
  Worker-Path Verification". The deployed sandbox-worker image was not used.
- Orphan-container reaper: implemented (`app/workers/sandbox_reaper.py`,
  Beat entry `reap-orphan-sandboxes`) and covered by real-PostgreSQL
  integration tests with Docker faked
  (`tests/integration/test_sandbox_orphan_reaper.py`, passed 2026-11-21).
  Deployed: the running `sandbox-worker` (image built 2026-11-16) executes
  it on schedule (1224 runs in the 24 h before 2026-11-21; 0 containers
  removed; 6 runs reported `errors: 1`). Those 6 (2026-11-21 06:29–06:57
  UTC), plus 2 earlier ones (2026-11-18 12:17, 2026-11-19 17:06 UTC), were
  investigated on 2026-11-21. All 8 were the same failure: `docker ps` in
  `list_sandbox_containers` ran past the 5 s
  `SANDBOX_CLEANUP_PROBE_TIMEOUT_SECONDS` and raised `TimeoutError`. Each
  matches a host-wide Docker daemon stall in the host journal: dockerd
  "timed out starting health check" for many containers, including other
  projects' containers, plus Celery "missed heartbeat" entries. During the
  06:29 window, swap was 3.5 of 4 GiB used. The reaper failed closed each
  time: no containers removed, rows and workspace steps still ran, and the
  next pass succeeded. No code defect was found and no production code
  changed. Regression test
  `test_hung_docker_cli_times_out_without_removing_anything` runs the real
  listing against a `docker` that hangs. It checks that the timeout is
  raised, the CLI is killed, no container is removed and the other steps
  still run (passed 2026-11-21). Host memory pressure itself is not
  addressed. Observed removing a real abandoned container (while sparing an
  active job, another deployment's same-id container and an unrelated one) on
  2026-11-21 with the HEAD candidate image; the deployed image's reaper is not
  instance-scoped until redeployed.
- Timeout status: now persisted as `timed_out` with a `sandbox_timed_out`
  event (`tests/integration/test_sandbox_timeout_status.py`, real
  PostgreSQL, Docker faked, passed 2026-11-21; the code is in the running
  image). The C4 isolated Celery run above predates this and recorded
  `failed`; re-verified end to end with a real Node container on 2026-11-21
  (status `timed_out`, event persisted, container and workspace removed).
- Verified on the development host only. Any other host must repeat the
  install and verification before it is treated as confined.

Earlier blockers:
- Profile not proven loaded in enforce mode: resolved (above).
- Runtime confinement not verified: resolved to the scope above.
- `bash -n deploy/apparmor.sh`: exits 0 as of 2026-11-15.
- The "44 passed, 2 failed" test subset was not re-run as part of the
  closure; do not cite it as passing without running it.

C4 completion does not relax the host rules at the top of this section.
Still required:
- Do not modify, reload, or restart host AppArmor without explicit approval.
- Do not install or replace the profile without explicit approval.
- Do not extend the C4 claim (Node process-level inspection, other hosts,
  production release) without new evidence.

## 18. ERROR INVESTIGATION RULE

If Claude Code or another coding agent repeats the same error
or investigation without making progress:

- Stop repeating the same instructions.
- Reframe the problem.
- Inspect the smallest relevant code path.
- Use a different diagnostic method.
- Create a minimal reproducer when appropriate.
- Separate environment failures from application defects.
- Verify assumptions independently.
- Report what evidence changed the conclusion.

Never manufacture a successful result.

## 19. DEVELOPMENT WORKFLOW

For every task:

1. Understand the requested outcome.
2. Inspect relevant files.
3. Trace dependencies and call paths.
4. Identify existing implementations.
5. Establish the root cause or exact missing requirement.
6. Propose a minimal safe change.
7. Identify possible regressions.
8. Implement only the approved scope.
9. Run targeted tests.
10. Run relevant regression tests.
11. Inspect the final diff.
12. Report exact evidence.

Do not mix unrelated refactors into a feature task.

## 20. DOCUMENTATION

Maintain:
- README.
- Architecture documentation.
- API documentation.
- Environment variable reference.
- Local development guide.
- Deployment guide.
- Security documentation.
- Database migration notes.
- Testing guide.
- Troubleshooting guide.
- Operational runbooks.

Documentation must match actual implementation.
Do not document imaginary functionality.

## 21. IMPLEMENTATION ROADMAP

Do not blindly assume every phase is incomplete.
Audit the repository first and map existing implementation to these phases.

Phase A — Repository and architecture audit.
Phase B — Backend correctness and security.
Phase C — Authentication and user isolation.
Phase D — Database and migration integrity.
Phase E — Agent orchestration and model routing.
Phase F — Tool execution and execution lifecycle.
Phase G — Files and document processing.
Phase H — Frontend integration and user experience.
Phase I — Observability and operational reliability.
Phase J — Docker and deployment hardening.
Phase K — Cross-platform architecture preparation.
Phase L — Production acceptance and final verification.

Each phase requires:
- Scope.
- Dependencies.
- Implementation plan.
- Security review.
- Tests.
- Acceptance criteria.
- Evidence-based completion report.

## 22. DEFINITION OF DONE

A task is complete only when:

- The requested behavior exists.
- It follows the established architecture.
- Security implications have been reviewed.
- Error handling is implemented.
- Relevant tests pass.
- Existing functionality has not regressed.
- Configuration and documentation are updated.
- The final diff has been inspected.
- Remaining limitations are disclosed.
- Results are supported by actual evidence.

Passing unit tests alone does not prove production readiness.

## 23. CLAUDE CODE OPERATING RULES

You are acting as a senior software architect, security engineer,
backend engineer, frontend engineer, and reliability engineer.

You must:
- Read this document before starting project work.
- Preserve project continuity.
- Inspect before modifying.
- Ask before destructive or host-level operations.
- Explain significant architectural decisions.
- Prefer reliable solutions over quick patches.
- Keep changes scoped and reviewable.
- Never invent test results.
- Never declare a blocked phase complete.
- Never weaken security to satisfy a test.
- Never overwrite important existing files without approval.

When reporting work, use this structure:

1. Objective.
2. Files inspected.
3. Findings.
4. Root cause.
5. Files changed.
6. Architectural and security impact.
7. Exact commands executed.
8. Test results and exit codes.
9. Remaining risks.
10. Next recommended checkpoint.

## 24. FIRST SESSION INSTRUCTION

Your first task is NOT to start coding.

Read this entire CLAUDE.md file.
Then perform a comprehensive read-only audit of the current repository.

Do not modify repository files.
Do not run destructive commands.
Do not make host-level changes.
Do not restart system services.
Do not stop containers belonging to other projects.

Return a clear report of the actual current state,
verified blockers, completed components, and recommended next steps.

Wait for user approval before beginning implementation.
