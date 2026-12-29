# Terminal coding agent (`aiagent code`)

A coding agent for the terminal, shipped in the Python SDK (`sdks/python`): a full-screen interface, a
line interface and a scripting mode, all on the platform's models.

## Install, update, sign in

Requires Python 3.10+ on Linux, macOS or Windows.

```
pipx install ./sdks/python          # or: pip install --user ./sdks/python
aiagent update --source ./sdks/python        # snapshot, install and verify a local/git/index source
aiagent update --check                        # compare with the remembered source version
aiagent update --rollback                     # restore the most recent snapshot
aiagent --base-url https://your-host login   # stores a key with every scope, incl. runtime:read/write
```

`aiagent update` remembers `--source` in the CLI config, snapshots the installed package files to the
config directory before upgrading, verifies the new version in a fresh process, and restores the snapshot
automatically if installation or verification fails. `--rollback [snapshot]` restores a previous snapshot;
keys, sessions, project indexes and project knowledge are never touched by an update.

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
between lines of a multi-line prompt); PgUp/PgDn scroll; Tab completes slash commands and `@file` paths;
Ctrl+P opens the command palette; Esc or Ctrl-C cancels the running step (a running command's process tree is
killed); Ctrl-D or Ctrl-C twice quits. `!command` runs a program attached to your terminal (editors, REPLs,
prompts) and returns to the session. `@path` in a prompt attaches that file. Approvals appear as a panel: `y`
once, `a` always for this session, `n` no. Themes: `--theme` or `/theme dark|light|mono|contrast`.

Slash commands (`/help` lists them all): sessions `/new /sessions /resume /rename /delete`; context
`/compact /context /plan /checkpoints /rewind`; platform `/model /models /status /usage /memory`; files
`/diff /history /undo /remember`; git `/git /commit /branch /conflicts /review`; shell `/run /bg /cd /pwd /env`;
extensions `/tools /mcp /lsp /skills /commands /trust /reload /init /permissions /theme`. Custom commands from
`.aiagent/commands/<name>.md` (or `.claude/commands`, or the user config dir) become `/<name> [args]`
(`$ARGUMENTS`, `$1`…); they also work in scripting mode (`aiagent code -p "/fix 12"`).

## Commands and the shell

Commands run through the real shell (`$SHELL`, else `/bin/sh`; on Windows `cmd`, or PowerShell with
`"shell": "pwsh"` / `AIAGENT_SHELL`), so pipes, redirection, globbing, `&&`, variables and arguments work as
in a terminal. There is no allowlist of programs. The working directory persists between commands (`cd`
works; leaving the project resets it to the root; on Windows only a plain `cd dir` is tracked). Output streams
live into the interface; the model gets the exit code and up to 20,000 characters. Default timeout 120 s
(1800 s max); `background=true` (or the agent's choice) starts servers and watchers, managed with `/bg` or
the `process` tool; `stdin` feeds input; `interactive=true` hands the terminal to the program.

## Agent capabilities

* Planning: `update_plan` shows a live step list (`/plan`).
* Project map: each session builds an incremental local index of the project (source files, symbols,
  imports/dependencies, routes, tests and other roles) in the config directory. The system prompt gets a
  compact `project_map`, and each request gets the most relevant files and their direct neighbours. Secret-
  shaped files, build output and dependencies are not indexed.
* Project knowledge: `remember` saves durable facts (architecture, decisions, conventions, commands,
  successes, failures) per project in the config directory (0600), refuses anything that looks like a
  secret, and is recalled by relevance for later requests. It never writes into the repository.
  Separately, `.aiagent/memory.md` in the repository is loaded as untrusted project notes, and
  `/remember <fact>` appends a note to that file; `/undo` reverts the latter. Improvement-oriented requests
  also receive heuristic candidates (TODOs, swallowed exceptions, placeholders, duplicated/untested/large
  modules) with redacted evidence to inspect.
* Focused checks: `run_checks` detects the smallest real verification for the files changed in the turn or
  for explicit `files`/`kinds` (`syntax`, `tests`, `lint`, `types`) from the project itself: Python AST parse,
  covering pytest tests, ruff, mypy when configured, eslint/tsc, Node test script, `go test`/`go vet` and
  `cargo check`. It only uses tools the project has, runs from the directory whose config applies, shows each
  command and asks approval, and records real exit codes for the turn outcome; a change is never reported as
  verified unless the check exited 0. Edit results list detected checks for the changed files.
* Task-aware roles: runtime calls request the `coding` role, or `planning` when a planning role is
  requested; older platforms that reject the optional field continue without roles for the session.
* Subagents: `delegate` runs up to 4 read-only subagents in parallel (list/find/read/search/outline/symbols/
  git only; 15 rounds each; cancelled with the parent; tokens counted in the session).
* Code navigation: `find_symbol` (definitions) and `find_references` (whole-word) across the repository,
  `outline` per file. These are regex-based fallbacks: dynamic or generated code can be missed.
* Language servers: when a server is configured or installed on PATH (`pyright`/`basedpyright`/`pylsp`/
  `jedi-language-server`, `typescript-language-server`, `gopls`, `rust-analyzer`, `clangd`, `jdtls`,
  `csharp-ls`, `ruby-lsp`, `intelephense`, `lua-language-server`, `bash-language-server`), the agent can call
  `lsp_diagnostics`, `lsp_definition`, `lsp_references`, `lsp_hover`, `lsp_symbols`,
  `lsp_workspace_symbols` and `rename_symbol`. Servers start on demand, one per language, across the project.
  Rename previews the full diff and requires approval; credential-like files are refused. Configure or
  disable servers with `"lsp"` in `code.json`/`.aiagent/config.json`; `/lsp` shows status and
  `/lsp restart <language>` retries a crashed server. Without a server the tools report which binary is
  missing and the regex tools keep working.
* Editing: `edit_file` (exact replacements, several per call), `apply_patch` (unified diffs over many files;
  located by context with offset tolerance; every file is validated before any is written), `write_file`,
  `delete_file`. Edits are computed against the file's current content, so the user's own changes are kept;
  a stale replacement fails instead of overwriting.
* Reviewable proposals: `propose_patch` validates a unified diff and shows the full diff without changing
  files; `apply_proposal` asks for explicit approval, then applies it (recording changes for `/undo`), or
  discards it if declined. Pending proposals are saved with the session, re-shown on resume, and rolled
  back with a failed turn or `/rewind`.
* `ask_user` for decisions and `use_skill` for skills.
* Errors from tools, commands and hooks go back to the model, which retries differently; malformed tool
  arguments are reported to the model rather than crashing the turn. A command that fails twice unchanged
  gets an explicit warning in its output so the model changes approach instead of looping.

## Extensions

Configuration: `<config dir>/code.json` (user) merged with `<project>/.aiagent/config.json` (project).
Keys: `model`, `theme`, `shell`, `memory`, `permissions` (`edits`/`commands`: `ask`|`auto`), `mcpServers`,
`tools`, `hooks`. See the docstring of `sdks/python/aiagent_platform/code_ext.py` for an example.

* **Project trust:** `mcpServers`, `tools` and `hooks` in a project file start programs, so they are ignored
  until you review the file and run `/trust`. The trust is bound to the file's SHA-256: any change asks again.
* **MCP client:** stdio servers (JSON-RPC 2.0). Their tools appear as `mcp__<server>__<tool>`; each call asks
  for approval (`a` approves that server for the session). `/mcp` shows status. The CLI also still provides
  an MCP *server* for the platform API (`aiagent mcp serve`).
* **Custom tools:** `{"name", "description", "command", "parameters"}`; `{param}` placeholders are replaced
  with shell-quoted values; they run through the same approval as commands.
* **Hooks:** `PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, each `[{"matcher": regex, "command"}]`.
  The event is JSON on stdin. A `PreToolUse` hook exiting 2 blocks the tool (stderr is the reason given to the
  model); `PostToolUse` and `UserPromptSubmit` output is added to the context.
* **Skills:** `.aiagent/skills/<name>/SKILL.md` (also `.claude/skills` and the user config dir) with `name`
  and `description` frontmatter; listed in the system prompt and loaded with `use_skill`.
* **Project instructions:** `AGENTS.md`, `CLAUDE.md`, `.aiagent/instructions.md` (`/init` writes AGENTS.md).

## Git

The `git` tool runs read-only subcommands without approval (status, diff, log, show, blame, branch/tag
listing, stash list/show, config reads, remotes…). Everything that changes the repository goes through
`run_command` and approval. `push`, `reset --hard`, `clean`, `rebase`, `restore`, `checkout -- .`, `branch
-D`, `stash drop` always ask, even with `--allow-commands`. `/commit [msg]` refuses to stage credential-like
files; without a message the agent reviews the diff and writes one. `/branch name` creates and switches;
`/conflicts` finds conflicted files and asks the agent to resolve them (no commit); `/review` reviews
uncommitted changes without editing.

## Checkpoints

A checkpoint is recorded at the start of every prompt (`/checkpoints`). `/rewind n` reverts every file change
made after it (refusing files you changed since, unless `/rewind! n`) and truncates the conversation.
Checkpoints, the plan, the working directory and `/env` variables are saved with the session.

## Architecture

* **Local:** the agent loop and every tool run on the user's machine, inside one project folder
  (`sdks/python/aiagent_platform/coding_agent.py`). Tools: `list_files`, `find_files`, `read_file`, `search`,
  `outline`, `find_symbol`, `find_references`, `lsp_diagnostics`, `lsp_definition`, `lsp_references`,
  `lsp_hover`, `lsp_symbols`, `lsp_workspace_symbols`, `rename_symbol`, `run_checks`, `write_file`,
  `edit_file`, `delete_file`, `apply_patch`, `propose_patch`, `apply_proposal`, `git` (read-only
  subcommands), `run_command`, `process`, `update_plan`, `delegate`, `ask_user`, `remember`, `use_skill`,
  `memory_search` when enabled, and extension tools.
  The incremental index lives in `code_index.py`; project knowledge in `code_memory.py`; focused-check
  detection in `code_checks.py`; the LSP client in `code_lsp.py`; improvement candidates in `code_improve.py`;
  update/rollback in `code_update.py`. Interfaces: `code_tui.py` (curses, agent on a worker thread),
  `code_app.py` (commands, line REPL, scripting), `code_sessions.py` (local session store).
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
* **Approval is not isolation.** An approved command runs with your user's permissions and can reach
  anything you can. Path confinement applies to the file tools, not to what a command does. Use
  `--allow-commands` only in projects you trust, and a container or VM when you need real isolation.
* Commands run with the CLI's credentials and variables that look like secrets (`*_TOKEN`, `*API_KEY*`,
  `*PASSWORD*`, `*_SECRET*`) removed from their environment; the process tree is killed on timeout or cancel;
  background processes are stopped when the session ends.
* MCP servers, custom tools and hooks run as your user too; project-defined ones need `/trust`.
* Without a TTY, every action that needs approval is declined.
* Tool output is labelled to the model as untrusted data. At most 40 tool rounds per turn; the context is
  compacted automatically past ~250k tokens.

## Verification status

* `sdks/python/tests/test_coding_agent.py`: path confinement, approvals, destructive commands asking
  even in auto mode, multi-edit, delete + undo, read-only git, secrets, streaming with a reconnect, session
  save/resume/rename/delete and account isolation.
* `tests/api/test_agent_runtime.py`: scopes, allow-list, tool-call passthrough, usage, streaming
  (delta before done, metered) and validation before streaming, `/status`.
* `sdks/python/tests/test_coding_agent_ext.py`: real shell (pipes, redirection, env, cwd persistence, exit
  codes, stdin, timeout), background processes, patch application, symbol lookup, apply_patch + rewind,
  hooks blocking a tool, untrusted project config ignored until trusted, custom commands, skills, a real MCP
  stdio server round trip with approval, subagents being read-only.
* `sdks/python/tests/test_code_workflow.py`: incremental project index and secret exclusion, project
  knowledge scope/redaction, focused-check detection and execution, `remember`, proposal
  approve/decline/discard/rewind, session resume (including JSON events), task-aware role fallback, repeated
  failing-command warnings and outcome persistence, improvement-evidence redaction, `/lsp` status/restart,
  a real LSP stdio round trip (diagnostics, definition, hover, symbols, rename with approval) against a fake
  language server, and the `aiagent update` parser.
* Manually on Linux: the full-screen interface driven through a pseudo-terminal against a local fake
  streaming server (streamed answer, approval panel, plan, live command output, Ctrl+P palette, `@file`
  completion, `!` interactive command, `/plan`, Ctrl-D with the terminal restored), and scripting mode in
  text and JSON.
* Not yet verified: a real multi-step session with a real provider model; macOS and Windows terminals and
  shells (the Windows code paths — `cmd`/PowerShell, `taskkill`, `windows-curses` — have not been run); a
  real external language server binary (the protocol/client path is tested against a fake stdio server);
  the deployed server (the stream/status endpoints are not deployed until the API image is rebuilt).
* Not included: image input, a sandbox for commands, and a web or IDE client for this agent. Updates are
  explicit via `aiagent update` (which can snapshot, verify and roll back the installed package); there is
  no unattended background self-update.
