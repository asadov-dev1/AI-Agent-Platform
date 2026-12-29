# aiagent-platform (Python SDK, CLI, MCP server)

```bash
pip install ./sdks/python            # from this repository
export AIAGENT_API_KEY=aap_...       # create one in the developer portal or with `aiagent login`
export AIAGENT_BASE_URL=https://your-host
```

```python
from aiagent_platform import Client

with Client() as client:
    conv = client.conversations.create("Hello")
    reply = client.conversations.chat(conv.id, "Summarise the open goals")   # send + wait
    print(reply.content)
    for event in client.conversations.chat_stream(conv.id, "And the risks?"): # live SSE
        print(event.event, event.data)
```

Async (same resources and retry rules, `httpx.AsyncClient` underneath):

```python
from aiagent_platform import AsyncClient

async with AsyncClient() as client:
    conv = await client.conversations.create("Hello")
    reply = await client.conversations.chat(conv.id, "Summarise the open goals")
    async for event in client.conversations.stream(conv.id):
        print(event.event, event.data)
```

Errors are typed (`AuthenticationError`, `PermissionDeniedError`, `RateLimitError`, ...);
429s are retried after `Retry-After`, idempotent requests are retried on 502/503/504.
Key and webhook management needs an interactive login: use `ManagementClient`.

Verify webhooks against the RAW body: `construct_event(secret, headers["X-Webhook-Signature"], body)`;
de-duplicate on `X-Webhook-Id`.

CLI: `aiagent login`, `aiagent whoami`, `aiagent keys ...`, `aiagent agents`, `aiagent ask "..."`,
`aiagent conversations ...`, `aiagent workflows run ID --wait`, `aiagent workflows run-goal --goal "..."`, `aiagent goals ...`,
`aiagent files upload --project-id N --path FILE`, `aiagent tasks ...`, `aiagent webhooks ...`.
Add `--json` for machine-readable output; `--idempotency-key` makes `conversations send`, `workflows run` and `run-goal` retry-safe. Only the API key is stored (`~/.config/aiagent/config.json`, mode 0600).

MCP: `aiagent mcp serve` (stdio). Example client config:
`{"mcpServers": {"aiagent": {"command": "aiagent", "args": ["mcp", "serve"], "env": {"AIAGENT_API_KEY": "aap_..."}}}}`.
MCP tools include `run_goal` (accepts `idempotency_key`) and `cancel_workflow_run`. Only tools the key's scopes allow are advertised, and the platform enforces them again on every call.

Tests: `python -m pytest sdks/python/tests`.

## Terminal coding agent

`aiagent code` opens a full-screen coding agent in the current project (streaming answers, diffs and
approvals, sessions you can resume, undo, git inspection, test/build commands). `aiagent code -p "task"`
runs one task for scripts. It keeps an incremental local project index and per-project knowledge outside
the repository, detects focused checks (`run_checks`: syntax/tests/lint/types) and records real outcomes,
supports language-server tools (diagnostics, definitions, references, hover, symbols, rename) when a server
is installed, offers reviewable patch proposals (`propose_patch` / `apply_proposal`), and loads project
instructions plus recalled project facts into each task. Update the CLI explicitly with
`aiagent update --source <path | git URL | package name>`; `--check` reports versions and `--rollback`
restores the snapshot taken before an update. Install, keys, commands and the safety model:
`docs/TERMINAL_AGENT.md`.
