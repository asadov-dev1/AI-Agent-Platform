# Terminal coding agent (`aiagent code`)

A coding agent for the terminal, shipped in the Python SDK (`sdks/python`): a full-screen interface, a
line interface and a scripting mode, all on the platform's models.

## Install, update, sign in

Requires Python 3.10+ on Linux, macOS or Windows.

```
pipx install ./sdks/python          # or: pip install --user ./sdks/python
pipx upgrade aiagent-platform       # update (or: pip install --upgrade ./sdks/python)
aiagent --base-url https://your-host login   # stores a key with every scope, incl. runtime:read/write
```

* The key is stored in `~/.config/aiagent/config.json` (mode 0600; `%USERPROFILE%\.config\aiagent` on
  Windows; override with `AIAGENT_CONFIG_DIR`). `AIAGENT_API_KEY` / `AIAGENT_BASE_URL` override it.
* Windows: `windows-curses` and `pyreadline3` are installed automatically. Use Windows Terminal or a recent
  PowerShell/cmd console; commands run through `cmd`.
* Keys created before this version lack `runtime:read`: everything works, but `/status` and the model
  availability in `/models` need a new `aiagent login`.

## Use

```
cd my-project
aiagent code                          # full-screen interface
aiagent code --continue               # reopen the latest session of this project
aiagent code --resume 3fa2            # reopen a session by id prefix
aiagent code --no-tui                 # line interface (also used when curses is unavailable)
aiagent code -p "Fix the failing test" --auto-edit      # scripting: one task, then exit
git diff | aiagent code --output json -                 # prompt from stdin, JSON-lines events
aiagent code-sessions list|show|rename|delete [id] [--title T]
```

Keys (full screen): Enter sends; Alt+Enter, Ctrl+J or a trailing `\` add a line; Up/Down history (or move
between lines of a multi-line prompt); PgUp/PgDn scroll; Tab completes slash commands; Esc or Ctrl-C cancels
the running step (a running command is killed); Ctrl-D or Ctrl-C twice quits. Approvals appear as a panel:
`y` once, `a` always for this session, `n` no.

Slash commands: `/new /sessions /resume /rename /delete /compact /context /model /models /status /usage
/memory on|off /diff /git /history /undo /undo! /run /permissions /init /help /exit`.

## Architecture

* **Local:** the agent loop and every tool run on the user's machine, inside one project folder
  (`sdks/python/aiagent_platform/coding_agent.py`). Tools: `list_files`, `find_files`, `read_file`, `search`,
  `outline` (definitions with line numbers), `write_file`, `edit_file` (one or several exact replacements),
  `delete_file`, `git` (read-only subcommands), `run_command`, and `memory_search` when enabled.
  Interfaces: `code_tui.py` (curses, agent on a worker thread), `code_app.py` (commands, line REPL,
  scripting), `code_sessions.py` (local session store).
* **Platform:** only model calls (`app/api/routes/agent_runtime.py`):
  * `POST /api/v1/agent-runtime/stream` — Server-Sent Events `segment`, `delta`, then `done` (the full
    response) or `error`. Validation, quota and the model allow-list fail as normal HTTP errors before
    streaming. Closing the connection cancels the provider call. Keep-alive comments every 15 s.
  * `POST /api/v1/agent-runtime/complete` — the same call without streaming (used by older clients and for
    `/compact`).
  * `GET /api/v1/agent-runtime/status` — default model, fallback chain, allowed models with availability,
    configured providers and their circuit state, quota (scope `runtime:read`).
  * Each call uses the Super Admin model allow-list and the providers configured there (any
    OpenAI-compatible provider, no code change), the user's default model and fallback chain, quota,
    per-model usage metering (`source.type = terminal_agent`, `source.id` = session id), a 60/min rate
    limit, and writes an audit entry `terminal_agent.model_call` (model, token count, tool-call count,
    fallbacks; no content). The response names the model that actually answered after any fallback.
* **Network recovery:** a failed connection or 502/503/504 is retried with backoff (up to 4 times) and can
  be cancelled; a failed call is not metered and has no local side effect, so repeating it is safe. An
  interrupted or failed turn rolls the conversation back to before the turn (files stay changed).

## Sessions

Stored in `<config dir>/sessions/<hash(base URL, key id)>/<hash(project root)>/<id>.json`, directories
0700 and files 0600, written atomically. Sessions of different accounts and different projects are
separate. A session holds the conversation, the model, token totals and every change with its before/after
text, so `/undo` works after a restart; on resume, files edited outside the session since are reported and
`/undo` refuses to overwrite them unless forced (`/undo!`). `--no-save` keeps nothing on disk. The system
prompt (project instructions, git status) is rebuilt on resume.

## Safety

* Every path resolves inside the project root. `..`, absolute paths, symlink escapes and `.git` are refused.
* Edits show a unified diff and ask (y / a / n). Commands show the exact command and ask. `--auto-edit`,
  `--allow-commands` and `/permissions` skip those prompts; actions are still shown.
* Destructive actions always ask, even in auto modes, and are refused without a terminal: `delete_file`,
  and commands matching `rm -r/-f`, `git reset --hard`, `git push`, `git clean`, `git checkout -- .`,
  `git restore`, `git rebase`, `sudo`, `kill`, `dd`, `mkfs`, `chmod -R`, `find -delete`, `curl | sh`, `DROP
  TABLE`, … (`DESTRUCTIVE` in `coding_agent.py`). This is a pattern list, not a sandbox: a command the
  patterns miss is treated as a normal command (asked unless commands are on auto).
* Credential-looking files (`.env*`, `*.pem`, `*.key`, `id_rsa*`, `*secret*`, `.npmrc`, `.netrc`, …) are
  never read or written without explicit approval, even in auto modes; `search` skips them.
* Commands run in the project root with the CLI's credentials and variables that look like secrets
  (`*_TOKEN`, `*API_KEY*`, `*PASSWORD*`, `*_SECRET*`) removed from their environment; stdin is closed;
  120 s default timeout (600 s max), output capped at 20,000 characters; the process group is killed on
  timeout or cancel.
* The `git` tool allows only read-only subcommands and refuses `--output`.
* Without a TTY, every action that needs approval is declined.
* Tool output is labelled to the model as untrusted data. At most 40 tool rounds per turn; the context is
  compacted automatically past ~250k tokens.

## Verification status

* `sdks/python/tests/test_coding_agent.py`: path confinement, approvals, destructive commands asking
  even in auto mode, multi-edit, delete + undo, read-only git, secrets, streaming with a reconnect, session
  save/resume/rename/delete and account isolation.
* `tests/api/test_agent_runtime.py`: scopes, allow-list, tool-call passthrough, usage, streaming
  (delta before done, metered) and validation before streaming, `/status`.
* Manually on Linux: the full-screen interface driven through a pseudo-terminal against a local fake
  streaming server (prompt → streamed answer → approval panel → file written → `/history` → Ctrl-D, terminal
  restored, session saved), and scripting mode in text and JSON.
* Not yet verified: a real multi-step session with a real provider model; macOS and Windows terminals;
  the deployed server (the new endpoints are not deployed until the API image is rebuilt).
