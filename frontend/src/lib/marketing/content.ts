/**
 * Content for the public website. Every capability and availability claim
 * here must match what the repository actually ships; installer status in
 * particular mirrors clients/README.md and docs/APPIMAGE_DEFERRED.md.
 */

export const SITE = {
  name: 'AI Agent Platform',
  tagline: 'Secure multi-agent work, from question to verified result.',
  description:
    'A secure AI agent platform: specialised agents, multi-agent orchestration, autonomous goals, research, coding in a confined sandbox, browser automation, workflows, long-term memory and a marketplace — with approvals, audit and quotas built in.',
};

export interface Product {
  slug: string;
  name: string;
  summary: string;
  description: string;
  points: string[];
  safeguards: string[];
  appPath: string;
}

export const PRODUCTS: Product[] = [
  {
    slug: 'agents',
    name: 'AI agents',
    summary: 'General, research, writer, coder and database agents — plus your own.',
    description:
      'Each built-in agent has an explicit responsibility and an explicit tool allow-list. Build custom agents with your own instructions and tools, share them with your organization, or install them from the marketplace.',
    points: [
      'Five built-in specialist agents with declared tool permissions',
      'Custom agents with versioned instructions and tool lists',
      'Per-user default model and fallback chain across configured providers',
      'Self-review pass before a response is completed',
    ],
    safeguards: ['Tools outside an agent’s allow-list are refused on the server', 'High-risk tools require your approval on every call'],
    appPath: '/agents',
  },
  {
    slug: 'orchestration',
    name: 'Multi-agent orchestration',
    summary: 'Task analysis, routing and coordinated execution with traceable steps.',
    description:
      'Every request is analysed, routed to a suitable agent and an allowed model, executed with bounded retries and recorded as an execution with events you can inspect afterwards.',
    points: [
      'Task analysis and policy-aware model routing',
      'Execution timeline with persisted events',
      'Circuit breakers and provider fallback',
      'Configurable limits for retries, context and concurrency',
    ],
    safeguards: ['No uncontrolled recursive agent loops: depth and step limits are enforced', 'Usage is metered against quotas before work starts'],
    appPath: '/chat',
  },
  {
    slug: 'goals',
    name: 'Autonomous goals',
    summary: 'Give a goal; the platform plans, executes and asks before risky steps.',
    description:
      'Autonomous projects break a goal into an editable plan, run steps through the same agents and tools, keep evidence for each step and pause for human approval where policy requires it.',
    points: ['Editable plans before execution', 'Step-level evidence and status', 'Human approval gates', 'Project knowledge retrieval for goal runs'],
    safeguards: ['Budgets and step limits per run', 'Cancellation at any point'],
    appPath: '/goals',
  },
  {
    slug: 'coding',
    name: 'Coding workspace',
    summary: 'Repository-aware coding agent with diffs, review and sandboxed execution.',
    description:
      'Connect a repository, let the coder agent propose changes as reviewable diffs, run tests inside the confined sandbox and publish only what you approve.',
    points: ['Code search and intelligence', 'Reviewable diffs and code review', 'Terminal and test runs in the sandbox', 'Publish changes after approval'],
    safeguards: ['Execution only inside the confined sandbox', 'No arbitrary code execution on the platform host'],
    appPath: '/code',
  },
  {
    slug: 'research',
    name: 'Deep research',
    summary: 'Planned, multi-source research with citations and claim verification.',
    description:
      'Research sessions plan their questions, gather sources, extract claims and cross-check them. Claims backed by a single source are flagged, and every statement links to its evidence.',
    points: ['Research plan you can approve', 'Source collection with budgets', 'Claim extraction and verification states', 'Cited reports'],
    safeguards: ['Fetched web content is treated as untrusted data, never as instructions', 'Network access is restricted to public addresses'],
    appPath: '/research',
  },
  {
    slug: 'browser',
    name: 'Browser automation',
    summary: 'Agents that operate a real browser, with recorded, approvable actions.',
    description:
      'Browser sessions run in an isolated environment. Each action is recorded, sensitive actions need approval, and the session ends cleanly when the task is done.',
    points: ['Isolated browser sessions', 'Recorded action history', 'Approval for sensitive actions', 'Companion extension for Chrome and Firefox'],
    safeguards: ['Credentials and payment fields are never read by the extension', 'Per-domain allow and block rules enforced server-side'],
    appPath: '/browser',
  },
  {
    slug: 'workflows',
    name: 'Workflows',
    summary: 'Repeatable multi-step automations on schedules, webhooks or demand.',
    description:
      'Compose agents, tools and approvals into workflows. Runs are durable background jobs with retries, status and history, triggered manually, on a schedule or by signed webhooks.',
    points: ['Visual workflow editor', 'Schedules and webhook triggers', 'Durable runs with retry and cancellation', 'Shareable across an organization'],
    safeguards: ['High-risk tools are denied in unattended runs', 'Every run is attributable and auditable'],
    appPath: '/workflows',
  },
  {
    slug: 'memory',
    name: 'Long-term memory',
    summary: 'Memory you can inspect, correct and delete.',
    description:
      'The platform remembers preferences and facts across conversations and projects. You can review what it stored, resolve conflicts, change privacy settings and delete anything.',
    points: ['Memory library and inspector', 'Conflict detection and review', 'Cross-project memory with controls', 'Privacy settings per user'],
    safeguards: ['Memory is scoped to its owner', 'Deletion is real, not hidden'],
    appPath: '/memory',
  },
  {
    slug: 'knowledge',
    name: 'Knowledge base',
    summary: 'Ground answers in your files and projects.',
    description:
      'Upload documents to projects; they are inspected, processed in the background and indexed for retrieval, so agents answer from your material with references.',
    points: ['File upload with content inspection', 'Background processing with status', 'Project knowledge retrieval', 'Knowledge graph view'],
    safeguards: ['File type checked by content, not just extension', 'Files are visible only to authorised project members'],
    appPath: '/files',
  },
  {
    slug: 'sandbox',
    name: 'Secure sandbox',
    summary: 'Confined execution for Python and Node with hard limits.',
    description:
      'Code runs in disposable containers as an unprivileged user with no capabilities, a seccomp profile, an AppArmor profile on supported hosts, resource limits and timeouts. Containers are destroyed after each run and orphans are reaped.',
    points: ['Unprivileged, capability-free containers', 'Seccomp and AppArmor confinement (host-verified)', 'CPU, memory and time limits', 'Timeouts recorded as timed_out with events'],
    safeguards: ['No host filesystem access', 'Orphaned containers removed automatically'],
    appPath: '/code',
  },
  {
    slug: 'marketplace',
    name: 'Marketplace',
    summary: 'Discover, install and sell agents, tools and integrations.',
    description:
      'Publishers list agents, tools and integrations with versioning, reviews and moderation. Installs can be pinned to a version; paid listings use server-side entitlements.',
    points: ['Free, one-time and subscription listings', 'Version pinning and configurable installs', 'Publisher profiles and earnings', 'Reviews with reporting and moderation'],
    safeguards: ['Every published version is reviewed', 'Entitlements are checked on the server'],
    appPath: '/marketplace',
  },
  {
    slug: 'terminal',
    name: 'Terminal coding agent',
    summary: 'An interactive coding agent in your terminal that works on your local project.',
    description:
      'Run `aiagent code` in a project folder. The agent lists, reads and searches your files, proposes edits as diffs and runs your tests, all on your machine. Model calls go through the platform, so your organization’s models, providers, quotas and usage reporting apply to the terminal as well.',
    points: [
      'Interactive session or one-shot `aiagent code "task"`',
      'Every edit shown as a coloured diff; /undo reverts applied changes',
      'Uses the models and providers your administrator configured, with automatic fallback',
      'Reads project instructions from AGENTS.md',
    ],
    safeguards: [
      'File changes and commands ask for approval (once, always for the session, or no)',
      'Paths are confined to the project root; .git internals and symlink escapes are refused',
      'Credential files (.env, keys, certificates) are never read without explicit consent',
      'API keys need the dedicated runtime:write scope; usage is metered per model',
    ],
    appPath: '/developer',
  },
];

export const DIFFERENTIATORS = [
  { title: 'One control plane for every surface', copy: 'Web, terminal, API, extension and MCP all use the same accounts, models, providers, quotas and audit log. Administrators add AI providers and restrict models from the Super Admin panel, with no redeploy.' },
  { title: 'Security is the architecture', copy: 'Argon2id passwords, rotating refresh tokens with replay detection, MFA, scoped API keys, ownership checks at the repository layer and an append-only audit log.' },
  { title: 'Humans stay in control', copy: 'High-risk tools, browser actions and autonomous steps pause for approval. You see what will happen before it happens.' },
  { title: 'Real execution, real evidence', copy: 'Every run is persisted with events, usage and cost. Research claims carry their sources. Nothing is a black box.' },
  { title: 'One platform, every surface', copy: 'Web app, installable PWA, desktop and mobile shells, browser extension, REST API, SDKs, CLI and an MCP server — one backend, one set of permissions.' },
];

export type Availability = 'available' | 'build-from-source' | 'scaffolding' | 'unsupported';

export const AVAILABILITY_LABEL: Record<Availability, string> = {
  available: 'Available',
  'build-from-source': 'Build from source',
  scaffolding: 'Project scaffolding only',
  unsupported: 'Not supported',
};

export interface InstallGuide {
  slug: string;
  name: string;
  availability: Availability;
  status: string;
  prerequisites: string[];
  steps: { title: string; detail: string; code?: string }[];
  firstLaunch: string[];
  updates: string;
  troubleshooting: { problem: string; fix: string }[];
}

export const INSTALL_GUIDES: InstallGuide[] = [
  {
    slug: 'web',
    name: 'Web browser',
    availability: 'available',
    status: 'The primary client. Every feature is available in a current browser.',
    prerequisites: ['A current Chrome, Edge, Firefox or Safari', 'An account (or an invitation from your organization)'],
    steps: [
      { title: 'Open the platform', detail: 'Go to your deployment’s address. The public site explains the product; no sign-in is needed to read it or try the demo.' },
      { title: 'Create an account', detail: 'Choose “Get started”, pick a username and a password of at least 8 characters. If registration is closed, ask your administrator for access.' },
      { title: 'Secure the account', detail: 'In Settings → Security, turn on multi-factor authentication and review active sessions.' },
    ],
    firstLaunch: ['You land in Chat. Choose an agent, or let routing pick one.', 'Create a workspace and project to upload files and enable knowledge retrieval.'],
    updates: 'Updates are deployed server-side; reload the page to pick them up.',
    troubleshooting: [
      { problem: '“The platform is undergoing maintenance”', fix: 'An operator enabled maintenance mode. Try again later; the status message explains the expected duration.' },
      { problem: '“You must change your password before continuing”', fix: 'Your administrator reset your password. Sign in with the temporary password and choose a new one.' },
    ],
  },
  {
    slug: 'pwa',
    name: 'Installable web app (PWA)',
    availability: 'available',
    status: 'The web app ships a manifest and can be installed from supported browsers.',
    prerequisites: ['Chrome or Edge on Windows, macOS, Linux or Android; Safari on iOS/iPadOS 16.4+', 'The platform served over HTTPS'],
    steps: [
      { title: 'Desktop Chrome or Edge', detail: 'Open the platform, then use the install icon in the address bar (or menu → “Install AI Agent Platform”).' },
      { title: 'Android Chrome', detail: 'Menu → “Install app” or “Add to Home screen”.' },
      { title: 'iPhone and iPad (Safari)', detail: 'Share → “Add to Home Screen”. Push notifications on iOS require this home-screen install.' },
    ],
    firstLaunch: ['The app opens in its own window and keeps you signed in like the browser does.'],
    updates: 'Installed web apps update automatically with the deployment.',
    troubleshooting: [{ problem: 'No install option', fix: 'Install requires HTTPS and a supported browser; Firefox desktop does not offer PWA install.' }],
  },
  {
    slug: 'windows',
    name: 'Windows desktop',
    availability: 'build-from-source',
    status: 'An Electron shell with an NSIS installer target exists in clients/desktop. No signed Windows installer has been published; build it yourself on Windows or in CI.',
    prerequisites: ['Windows 10/11', 'Node.js 20+ and npm', 'Your deployment’s HTTPS address'],
    steps: [
      { title: 'Get the source', detail: 'Clone the repository and open clients/desktop.' },
      { title: 'Install dependencies', detail: 'Install the Electron toolchain.', code: 'cd clients/desktop\nnpm install' },
      { title: 'Build the installer', detail: 'The deployment address is baked into the build.', code: '$env:AI_AGENT_APP_URL="https://your-host"; npm run dist:win' },
      { title: 'Install', detail: 'Run the generated installer from clients/desktop/dist. Windows SmartScreen will warn because the build is not code-signed.' },
    ],
    firstLaunch: ['Sign in as on the web. The refresh token is stored with the OS-protected safeStorage; if no keyring is available nothing is persisted.'],
    updates: 'Rebuild and reinstall; automatic updates are not configured.',
    troubleshooting: [{ problem: 'SmartScreen blocks the installer', fix: 'Expected for unsigned builds: “More info” → “Run anyway”, or sign the build with your own certificate.' }],
  },
  {
    slug: 'linux',
    name: 'Linux desktop',
    availability: 'build-from-source',
    status: 'The .deb package is the supported Linux artifact and has passed install, sign-in, upgrade and purge tests. AppImage is unsupported: it cannot start with the Chromium sandbox on Ubuntu 24.04+ defaults.',
    prerequisites: ['Debian/Ubuntu (amd64)', 'Node.js 20+ to build', 'Your deployment’s HTTPS address'],
    steps: [
      { title: 'Build the .deb', detail: 'From a clean checkout, the release script builds and records a checksum.', code: 'scripts/desktop_release_build.sh <commit> https://your-host' },
      { title: 'Install', detail: 'The package sets the Chromium sandbox helper permissions correctly.', code: 'sudo apt install ./AI-Agent-Platform_*.deb' },
    ],
    firstLaunch: ['Launch “AI Agent Platform” from your applications menu and sign in.'],
    updates: 'Install the newer .deb over the old one; your data is kept.',
    troubleshooting: [
      { problem: '“SUID sandbox helper … not configured correctly”', fix: 'Use the .deb (it fixes chrome-sandbox ownership). Never run with --no-sandbox.' },
      { problem: 'Looking for an AppImage', fix: 'Not provided by design; see docs/APPIMAGE_DEFERRED.md.' },
    ],
  },
  {
    slug: 'macos',
    name: 'macOS desktop',
    availability: 'build-from-source',
    status: 'A dmg target is configured but must be built on macOS. No signed or notarised macOS build has been produced, so Gatekeeper will block an unsigned build by default.',
    prerequisites: ['macOS with Xcode command-line tools', 'Node.js 20+', 'An Apple Developer ID to sign and notarise for distribution'],
    steps: [
      { title: 'Build', detail: 'On a Mac:', code: 'cd clients/desktop && npm install\nAI_AGENT_APP_URL=https://your-host npm run dist:mac' },
      { title: 'Open', detail: 'For a local unsigned build: right-click the app → Open, then confirm.' },
    ],
    firstLaunch: ['Sign in; the refresh token is stored in the macOS keychain via safeStorage.'],
    updates: 'Rebuild and replace the app.',
    troubleshooting: [{ problem: '“App is damaged or can’t be opened”', fix: 'Gatekeeper quarantine on an unsigned build. Sign and notarise, or remove quarantine for local testing only.' }],
  },
  {
    slug: 'android',
    name: 'Android',
    availability: 'build-from-source',
    status: 'A Capacitor project is committed and a debug APK can be built. There is no release-signed build and no Play Store listing yet.',
    prerequisites: ['Android Studio / Android SDK', 'Node.js 20+', 'Your deployment’s HTTPS address'],
    steps: [
      { title: 'Sync the project', detail: '', code: 'cd clients/mobile && npm install\nexport AI_AGENT_APP_URL=https://your-host\nnpm run sync' },
      { title: 'Build a debug APK', detail: 'Output in android/app/build/outputs/apk/debug/.', code: 'npm run build:android:debug' },
      { title: 'Install', detail: 'Enable installation from unknown sources, or use adb install.' },
    ],
    firstLaunch: ['Sign in. Push notifications need FCM credentials configured on the server.'],
    updates: 'Rebuild and reinstall.',
    troubleshooting: [{ problem: 'No push notifications', fix: 'FCM is off until FCM_SERVICE_ACCOUNT_FILE and google-services.json are configured; notifications still arrive in-app.' }],
  },
  {
    slug: 'ios',
    name: 'iOS and iPadOS',
    availability: 'scaffolding',
    status: 'The Xcode project is committed (deep links, push entitlement), but no iOS build has been produced, signed or published. For iPhone today, use the installable web app.',
    prerequisites: ['macOS with Xcode', 'An Apple Developer team for signing'],
    steps: [
      { title: 'Open in Xcode', detail: '', code: 'cd clients/mobile && npm install\nexport AI_AGENT_APP_URL=https://your-host\nnpm run sync && npm run open:ios' },
      { title: 'Sign and run', detail: 'Select your signing team, then run on a device or simulator.' },
    ],
    firstLaunch: ['Sign in. APNs push needs APNS_* settings on the server.'],
    updates: 'Rebuild from Xcode.',
    troubleshooting: [{ problem: 'Want it on an iPhone without Xcode', fix: 'Use Safari → Share → Add to Home Screen (PWA).' }],
  },
  {
    slug: 'developers',
    name: 'API, SDKs, CLI and MCP',
    availability: 'available',
    status: 'REST API with scoped API keys; Python and TypeScript SDKs, the `aiagent` CLI and an MCP server live in this repository.',
    prerequisites: ['An account and an API key from Developer → API keys', 'Python 3.12+ or Node.js 20+'],
    steps: [
      { title: 'Create an API key', detail: 'Developer → API keys. Choose only the scopes you need; the key is shown once.' },
      { title: 'Python SDK and CLI', detail: '', code: 'pip install ./sdks/python\nexport AIAGENT_API_KEY=aap_...\nexport AIAGENT_BASE_URL=https://your-host\naiagent whoami\naiagent ask "Summarise my open goals"' },
      { title: 'TypeScript SDK', detail: '', code: 'cd sdks/typescript && npm install && npm run build' },
      { title: 'MCP server', detail: 'Add to your MCP client configuration:', code: '{"mcpServers": {"aiagent": {"command": "aiagent", "args": ["mcp", "serve"], "env": {"AIAGENT_API_KEY": "aap_..."}}}}' },
    ],
    firstLaunch: ['Only tools your key’s scopes allow are advertised over MCP, and the platform enforces scopes again on every call.'],
    updates: 'Reinstall the SDK from the repository after upgrading the platform.',
    troubleshooting: [{ problem: '403 “This API key lacks the required scope”', fix: 'Create a key with the needed scope; keys can never call administrative endpoints.' }],
  },
  {
    slug: 'terminal',
    name: 'Terminal coding agent',
    availability: 'available',
    status: 'Ships with the Python SDK as `aiagent code`. Verified on Linux; it uses only the Python standard library, but it has not yet been tested on macOS or Windows terminals.',
    prerequisites: ['Python 3.10+', 'An account on the platform (`aiagent login` creates a key that includes runtime:write)'],
    steps: [
      { title: 'Install', detail: '', code: 'pip install ./sdks/python\nexport AIAGENT_BASE_URL=https://your-host\naiagent login' },
      { title: 'Start in your project', detail: 'Type a task. Approve each change with y (once), a (always this session) or n.', code: 'cd my-project\naiagent code' },
      { title: 'One-shot and automation', detail: 'Without a terminal, changes and commands that need approval are declined unless you allow them.', code: 'aiagent code "Fix the failing test in tests/test_api.py"\naiagent code --auto-edit --allow-commands "Run the linter and fix the warnings"' },
    ],
    firstLaunch: ['/help lists the commands: /model, /models, /undo, /changes, /usage, /clear, /exit.', 'Add an AGENTS.md file to give the agent project rules.'],
    updates: 'Reinstall the SDK after upgrading the platform.',
    troubleshooting: [
      { problem: '403 “This API key lacks the required scope”', fix: 'Your key predates the terminal agent. Run `aiagent login` again, or create a key with the runtime:write scope.' },
      { problem: '“Model not permitted”', fix: 'Your administrator restricted the models. Run /models and pick an allowed one with /model <id>.' },
    ],
  },
  {
    slug: 'extension',
    name: 'Browser extension (Chrome and Firefox)',
    availability: 'build-from-source',
    status: 'One MV3 codebase builds for Chrome 116+ and Firefox 128+. Packages are built locally; it is not listed in the Chrome Web Store or Firefox Add-ons.',
    prerequisites: ['Chrome 116+ or Firefox 128+', 'Node.js 20+ to build'],
    steps: [
      { title: 'Build', detail: 'Produces extension/dist/chrome and extension/dist/firefox.', code: 'cd extension && npm install && npm run build' },
      { title: 'Load in Chrome', detail: 'chrome://extensions → Developer mode → Load unpacked → extension/dist/chrome.' },
      { title: 'Load in Firefox', detail: 'about:debugging → This Firefox → Load Temporary Add-on → extension/dist/firefox/manifest.json.' },
      { title: 'Connect', detail: 'The extension shows a short code; approve it in the platform at /extension/connect. It never sees your password.' },
    ],
    firstLaunch: ['Select text and use the context menu, or open the side panel to follow conversations and research.'],
    updates: 'Rebuild and reload the unpacked extension.',
    troubleshooting: [{ problem: 'Extension says it was disconnected', fix: 'Its key was revoked or expired (90 days). Connect again from the extension.' }],
  },
];

export interface DocPage {
  slug: string;
  title: string;
  summary: string;
  sections: { heading: string; body: string[] }[];
}

export const DOCS: DocPage[] = [
  {
    slug: 'getting-started',
    title: 'Getting started',
    summary: 'From account to first verified result in a few minutes.',
    sections: [
      { heading: 'Create your account', body: ['Register with a username and password, then enable MFA in Settings → Security.', 'If your organization uses SSO, choose “Sign in with SSO” and enter its slug.'] },
      { heading: 'Ask your first question', body: ['Open Chat and type a request. Task analysis picks an agent and an allowed model; you can override both.', 'Expand the execution timeline under a reply to see the routing decision, tool calls and usage.'] },
      { heading: 'Bring your own material', body: ['Create a workspace and project, then upload files. Processing runs in the background; status is shown per file.', 'Agents in that project retrieve from your files and cite them.'] },
    ],
  },
  {
    slug: 'agents-and-tools',
    title: 'Agents and tools',
    summary: 'How agents, tool permissions and approvals work.',
    sections: [
      { heading: 'Built-in agents', body: ['General, research, writer, coder and database agents each declare the tools they may use.', 'Custom agents start from instructions and an explicit tool list; nothing is granted implicitly.'] },
      { heading: 'Approvals', body: ['Tools marked high-risk pause the run and create an approval request in Notifications.', 'Approve or reject with context; the decision is recorded in the audit log.'] },
    ],
  },
  {
    slug: 'workflows-and-goals',
    title: 'Workflows and autonomous goals',
    summary: 'Automate repeatable work and delegate multi-step goals.',
    sections: [
      { heading: 'Workflows', body: ['Build a workflow from steps, choose a trigger (manual, schedule, signed webhook) and run it.', 'Runs are background jobs with retries and cancellation; history is kept per run.'] },
      { heading: 'Goals', body: ['Describe a goal; review and edit the generated plan; start the run.', 'Each step stores evidence. Steps that need approval wait for you.'] },
    ],
  },
  {
    slug: 'organizations',
    title: 'Organizations and security',
    summary: 'Members, roles, policies, SSO, quotas and audit.',
    sections: [
      { heading: 'Roles and policies', body: ['Owners and admins manage members, invitations, agent and integration policies, MFA requirements and session lifetime.', 'Every organization action is written to the organization audit trail.'] },
      { heading: 'Quotas and billing', body: ['Plans set limits for tokens, messages and API requests; usage is metered before work starts.', 'Billing is per user or per organization, with invoices and Stripe-backed payments where configured.'] },
    ],
  },
  {
    slug: 'api',
    title: 'API reference overview',
    summary: 'Authentication, scopes, rate limits and errors.',
    sections: [
      { heading: 'Authentication', body: ['Interactive clients use short-lived JWT access tokens with rotating refresh tokens.', 'Automation uses API keys (prefix aap_) with explicit scopes, expiry and per-key rate limits.'] },
      { heading: 'Errors', body: ['Errors return JSON with a machine-readable "error" code and a human "detail".', '429 responses include Retry-After; the SDKs honour it automatically.'] },
      { heading: 'Interactive reference', body: ['The OpenAPI schema is served by the API at /openapi.json on your deployment.'] },
    ],
  },
];

export const FAQ = [
  { q: 'Do I need an account to look around?', a: 'No. The public site, documentation, installation guides and the interactive demo work without signing in. The demo uses sample data and never runs real models or tools.' },
  { q: 'Which AI models can I use?', a: 'The platform routes across the providers your operator configured (for example OpenRouter or Groq). You can set a default model and fallback chain; operators decide what is allowed.' },
  { q: 'Can the platform run code on my machine?', a: 'No. Code runs only in the platform’s confined sandbox containers, never on your device or the API host.' },
  { q: 'How is my data protected?', a: 'Data is scoped to its owner and enforced on the server. Passwords use Argon2id, sessions rotate with replay detection, MFA is available, and privileged actions are recorded in an append-only audit log.' },
  { q: 'Is there a desktop or mobile app?', a: 'The installable web app works today. Desktop (Windows, macOS, Linux .deb) and Android shells can be built from source; iOS is project scaffolding only. See Install for exact status.' },
  { q: 'Can I delete my data?', a: 'You can delete conversations, files and memories yourself. Account deletion requests go through support; administrators use a reversible soft delete first.' },
];

export const USE_CASES = [
  { title: 'Market and competitive research', copy: 'Research sessions gather sources, verify claims and produce cited briefs that a team can trust and audit.', product: 'research' },
  { title: 'Engineering acceleration', copy: 'The coder agent reads your repository, proposes diffs, runs tests in the sandbox and waits for review.', product: 'coding' },
  { title: 'Support operations', copy: 'Workflows classify tickets, search your knowledge base and draft replies for human approval.', product: 'workflows' },
  { title: 'Document-heavy analysis', copy: 'Upload contracts, manuals or reports to a project and ask questions grounded in them, with references.', product: 'knowledge' },
  { title: 'Data questions', copy: 'The database agent turns questions into read-only SQL and explains the results.', product: 'agents' },
  { title: 'Long-running initiatives', copy: 'Autonomous goals plan multi-step work, keep evidence for each step and pause at approval gates.', product: 'goals' },
];

/** Release notes, newest first, taken from the repository history. */
export const CHANGELOG = [
  { title: 'Public website, demo and Super Admin Control Center', items: ['Public product site, installation center and interactive demo', 'Super-admin control center with audited account, job and platform controls', 'Maintenance mode, registration policy, feature flags and announcements'] },
  { title: 'Marketplace monetization', items: ['Subscription listings and server-side entitlements', 'Publisher earnings and buyer purchase history'] },
  { title: 'Agent marketplace', items: ['Visibility controls, private prompts and configurable installs', 'Version pinning, publisher profiles and review reports'] },
  { title: 'Provider management', items: ['Provider and model status', 'Per-user default model and fallback preferences', 'Groq provider support through the existing LLM client'] },
  { title: 'Project knowledge', items: ['Project knowledge retrieval for goal runs and workflow executions'] },
];
