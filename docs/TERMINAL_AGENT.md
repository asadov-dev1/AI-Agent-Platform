# Terminal coding agent (`aiagent code`)

An interactive coding agent for the terminal, shipped in the Python SDK (`sdks/python`).

## Architecture

* **Local:** the agent loop and every tool run on the user's machine, in one project folder. The tools
  are `list_files`, `read_file`, `search`, `write_file`, `edit_file` and `run_command`
  (`sdks/python/aiagent_platform/coding_agent.py`, standard library only).
* **Platform:** only model calls, through `POST /api/v1/agent-runtime/complete`
  (`app/api/routes/agent_runtime.py`). They get authentication (session, or an API key with the new
  `runtime:write` scope), quota, the Super Admin model allow-list and providers, the user's default
  model and fallback chain, per-model usage metering (`source.type = terminal_agent`) and a rate limit of
  60 calls per minute. The server executes no tools and stores no message content; usage rows keep token
  counts only.

## Safety

* Every path resolves inside the project root. `..`, absolute paths, symlink escapes and `.git` are refused.
* `write_file` and `edit_file` show a unified diff and ask for approval (y / a = always this session / n).
  `run_command` shows the exact command and asks. `--auto-edit` and `--allow-commands` skip the prompts;
  the actions are still displayed.
* Credential-looking files (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*secret*`, `.npmrc`, `.netrc`, …) are
  never read without an explicit approval, even in auto modes. `search` skips them.
* Without a TTY, any action that needs approval is declined.
* Commands: 120 s default timeout (600 s maximum), stdin closed, output capped at 20,000 characters.
* `/undo` reverts applied changes one at a time. Ctrl-C cancels the current step and rolls the conversation
  back to the start of the turn.
* Tool output is labelled to the model as untrusted data (prompt-injection defence in the system prompt).
* At most 40 tool rounds per user turn.

## Usage

```
pip install ./sdks/python
export AIAGENT_BASE_URL=https://your-host
aiagent login                 # the key includes runtime:write
cd my-project && aiagent code
aiagent code "Fix the failing test"            # one shot
```

Slash commands: `/help /model [id] /models /undo /changes /usage /clear /exit`. If the project root has an
`AGENTS.md` (or `.aiagent/instructions.md`), it is added to the system prompt.

## Verification status

* Unit tests: `sdks/python/tests/test_coding_agent.py` cover path confinement, approvals, undo, secret
  consent, the non-interactive refusal and the tool-call round trip. Server side:
  `tests/api/test_agent_runtime.py` covers scopes, the allow-list, tool-call passthrough and usage.
* End to end: run on Linux against the isolated E2E stack. Its model is a stub without tool calls, so a
  real multi-step coding session with a real model has not been verified yet.
* macOS and Windows terminals have not been tested. On Windows, line editing needs `pyreadline3`, and
  commands run through `cmd`.

## Not included (compared with full-screen terminal agents)

No full-screen TUI, no token streaming in the terminal, no persistent sessions across restarts and no
LSP integration. The session is a line-oriented REPL with coloured output.
