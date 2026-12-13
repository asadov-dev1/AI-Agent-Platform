"""Entry point, slash commands, the line REPL and the scripting mode of
``aiagent code``. The full-screen interface lives in ``code_tui``; both
use the same ``Commands`` so every command behaves identically."""
from __future__ import annotations

import json
import os
import signal
import sys
from pathlib import Path
from typing import Any, Callable

from .code_sessions import SessionStore, format_sessions
from .coding_agent import Approvals, Cancelled, CodingAgent, Style, color_diff, is_destructive

HELP = """Conversation
  /new                  start a new session          /clear   same as /new
  /sessions             list this project's sessions /resume <id>  reopen one
  /rename <title>       rename this session          /delete <id>  delete a saved session
  /compact              summarize history to free context   /context  context size
Model and platform
  /model [id]           show or switch the model     /models  allowed models
  /status               providers, models, quota     /usage   tokens this session + quota
  /memory on|off        let the agent search your platform memory
Changes and project
  /diff                 git diff of the working tree /git [args]  read-only git (status, log…)
  /history              changes made this session    /undo    revert the last change (/undo! forces)
  /run <command>        run a command yourself (asks if destructive)
  /permissions [edits|commands auto|ask | reset]     /init    create AGENTS.md instructions
  /help  /exit
Keys: Enter send · Alt+Enter or Ctrl+J or "\\" at line end = newline · PgUp/PgDn scroll ·
Ctrl+C / Esc cancel the running step · Ctrl+D quit · Approvals: y once, a always (session), n no."""


class Commands:
    def __init__(self, agent: CodingAgent, client: Any, store: SessionStore | None, *,
                 confirm: Callable[[str], bool]):
        self.agent, self.client, self.store = agent, client, store
        self.confirm = confirm  # yes/no question to the user (destructive /run, /delete)

    def save(self) -> None:
        if self.store is not None and len(self.agent.messages) > 1:
            self.store.save(self.agent.session_id, self.agent.snapshot())

    def handle(self, line: str) -> str | None:
        """Runs a slash command; returns text to show. ``None`` = exit."""
        a = self.agent
        cmd, _, arg = line.strip().partition(" ")
        arg = arg.strip()
        try:
            if cmd in ("/exit", "/quit", "/q"):
                return None
            if cmd == "/help":
                return HELP
            if cmd in ("/new", "/clear"):
                self.save()
                a.reset(); a.ws.changes = []; a.title = None; a.tokens = {k: 0 for k in a.tokens}
                import uuid
                a.session_id = uuid.uuid4().hex[:16]
                return f"New session {a.session_id[:12]}. Files already changed stay changed."
            if cmd == "/sessions":
                return format_sessions(self.store.list(), a.session_id) if self.store else "Sessions are disabled."
            if cmd == "/resume":
                if not self.store:
                    return "Sessions are disabled."
                target = arg or self.store.latest()
                if not target:
                    return "No saved sessions."
                self.save()
                data = self.store.load(target)
                warnings = a.restore(data, data["id"])
                msg = f"Resumed {data['id'][:12]} — {a.title or '(untitled)'} ({sum(1 for m in a.messages if m['role'] == 'user')} messages, {len(a.ws.changes)} changes)"
                return msg + "".join(f"\n  ! {w}" for w in warnings)
            if cmd == "/rename":
                if not arg:
                    return "Usage: /rename <title>"
                a.title = arg[:120]; self.save()
                return f"Renamed to: {a.title}"
            if cmd == "/delete":
                if not self.store or not arg:
                    return "Usage: /delete <session id>"
                path = self.store.resolve_id(arg)
                if path.stem == a.session_id:
                    return "That is the current session; use /new first."
                if not self.confirm(f"Delete saved session {path.stem[:12]}?"):
                    return "Kept."
                return f"Deleted session {self.store.delete(path.stem)[:12]}."
            if cmd == "/compact":
                a.compact()
                return f"Compacted. Context is now ~{a.context_chars() // 4} tokens."
            if cmd == "/context":
                n = a.context_chars()
                return (f"{len(a.messages)} messages, {n:,} characters (~{n // 4:,} tokens). "
                        f"Auto-compact at ~{1_000_000 // 4:,} tokens. Tools: {', '.join(t['function']['name'] for t in a.tools())}.\n"
                        f"Project instructions: {', '.join(p for p in ('AGENTS.md', 'CLAUDE.md', '.aiagent/instructions.md') if (a.ws.root / p).is_file()) or 'none'}")
            if cmd == "/model":
                if arg:
                    a.model = None if arg in ("default", "auto") else arg
                    return f"Model: {a.model or 'platform default'}"
                return f"Model: {a.model or 'platform default'}" + (f" (last answer from {a.served_model})" if a.served_model else "")
            if cmd == "/models":
                st = self._status()
                if st:
                    return "\n".join(f"{'*' if m['model_id'] == (a.model or st['default_model']) else ' '} {m['model_id']:<48} "
                                     f"{m.get('provider') or '':<14} {'available' if m.get('available') else 'unavailable'}"
                                     for m in st["models"]) or "No models are allowed."
                models = self.client.catalog.models()
                return "\n".join(m.get("model_id", str(m)) if isinstance(m, dict) else str(m) for m in models)
            if cmd == "/status":
                st = self._status()
                if not st:
                    return "Status needs the runtime:read scope; run `aiagent login` again to get a key with it."
                prov = "\n".join(f"  {p['name']:<24} {'configured' if p['configured'] else 'not configured':<15} {p['state']}"
                                 for p in st["providers"] if p["configured"]) or "  (none configured)"
                q = st["quota"]
                return (f"Server: {self.client.base_url}\nDefault model: {st['default_model']}\n"
                        f"Fallback: {', '.join(st['fallback_models']) or '(platform chain)'}\nProviders:\n{prov}\n"
                        f"Quota: {q['monthly_tokens_used']:,}/{q['monthly_token_limit'] or '∞'} tokens this month, "
                        f"{q['daily_messages_used']}/{q['daily_message_limit'] or '∞'} messages today")
            if cmd == "/usage":
                t = a.tokens
                text = f"This session: {t['total_tokens']:,} tokens ({t['input_tokens']:,} in, {t['output_tokens']:,} out)"
                try:
                    q = self.client.usage.quota()
                    text += f"\nAccount quota: {json.dumps(q, default=str)}"
                except Exception as exc:  # noqa: BLE001
                    text += f"\n(account quota unavailable: {getattr(exc, 'message', exc)})"
                return text
            if cmd == "/memory":
                if arg in ("on", "off"):
                    a.memory = arg == "on"
                return f"Platform memory search: {'on' if a.memory else 'off'} (needs the memory:write scope)"
            if cmd == "/diff":
                return a.ws.git(["diff", "--stat"]) + "\n\n" + a.ws.git(["diff"])
            if cmd == "/git":
                return a.ws.git(arg.split() or ["status"])
            if cmd == "/history":
                return a.ws.history()
            if cmd in ("/undo", "/undo!"):
                result = a.ws.undo(force=cmd == "/undo!")
                self.save()
                return result
            if cmd == "/run":
                if not arg:
                    return "Usage: /run <command>"
                if is_destructive(arg) and not self.confirm(f"'{arg}' can destroy data. Run it?"):
                    return "Not run."
                a.cancel.clear()
                result = a.ws.run(arg, 600)
                # The agent sees what you ran on its next turn.
                a.messages.append({"role": "user", "content": f"(I ran `{arg}` myself. Output:)\n{result[:8000]}"})
                a.messages.append({"role": "assistant", "content": "Noted."})
                self.save()
                return result
            if cmd == "/permissions":
                ap = a.approvals
                parts = arg.split()
                if parts == ["reset"]:
                    ap.always.clear(); ap.auto_edit = ap.allow_commands = False
                elif len(parts) == 2 and parts[0] in ("edits", "commands") and parts[1] in ("auto", "ask"):
                    on = parts[1] == "auto"
                    kind = "edit" if parts[0] == "edits" else "command"
                    if parts[0] == "edits":
                        ap.auto_edit = on
                    else:
                        ap.allow_commands = on
                    ap.always.discard(kind)
                elif parts:
                    return "Usage: /permissions [edits|commands auto|ask] | reset"
                return ap.describe()
            if cmd == "/init":
                target = a.ws.root / "AGENTS.md"
                if target.exists():
                    return "AGENTS.md already exists; it is loaded into every session."
                return "__TURN__:Inspect this repository and create AGENTS.md at the root: a concise guide for coding agents " \
                       "with the project's purpose, layout, how to build, test and lint (exact commands), and code conventions."
            return f"Unknown command {cmd}. /help lists commands."
        except KeyError as exc:
            return str(exc).strip("'\"")
        except Exception as exc:  # noqa: BLE001 - commands never end the session
            return f"error: {getattr(exc, 'message', exc)}"

    def _status(self) -> dict | None:
        try:
            return self.client.request("GET", "/api/v1/agent-runtime/status")
        except Exception:  # noqa: BLE001
            return None


def describe_error(exc: BaseException) -> str:
    from .errors import APIError, AuthenticationError, ConnectionFailed, PermissionDeniedError, QuotaExceededError

    if isinstance(exc, AuthenticationError):
        return "Authentication failed: the API key is invalid, expired or revoked. Run `aiagent login`."
    if isinstance(exc, PermissionDeniedError):
        return f"Permission denied: {exc.message}. The key needs the runtime:write scope (`aiagent login` creates one)."
    if isinstance(exc, QuotaExceededError):
        return f"Quota exceeded: {exc.message}"
    if isinstance(exc, APIError):
        return f"{exc.message} (HTTP {exc.status}, {exc.code})"
    if isinstance(exc, ConnectionFailed):
        return f"Cannot reach the platform: {exc}. Check the connection or --base-url."
    return str(exc) or type(exc).__name__


# --- line REPL ------------------------------------------------------------------------------------
def repl(agent: CodingAgent, commands: Commands) -> int:
    s = agent.s
    try:
        import readline  # noqa: F401  (line editing and history where available)
    except ImportError:
        pass
    agent.out(s.bold("aiagent code") + s.dim(f" · {agent.ws.root} · model: {agent.model or 'platform default'} · session {agent.session_id[:12]}"))
    agent.out(s.dim("Type a task, or /help. End a line with \\ for more lines. File changes and commands ask for approval."))
    while True:
        try:
            line = input(s.cyan("› "))
            while line.endswith("\\"):
                line = line[:-1] + "\n" + input(s.cyan("… "))
            line = line.strip()
        except EOFError:
            agent.out("")
            commands.save()
            return 0
        except KeyboardInterrupt:
            agent.out("")
            continue
        if not line:
            continue
        if line.startswith("/"):
            result = commands.handle(line)
            if result is None:
                commands.save()
                return 0
            if result.startswith("__TURN__:"):
                line = result[len("__TURN__:"):]
            else:
                agent.out(color_diff(result, s) if line.startswith("/diff") else result)
                continue
        try:
            reply = agent.turn(line)
            if not agent.stream or getattr(agent.client, "post_sse", None) is None:
                agent.out(reply)
        except (KeyboardInterrupt, Cancelled):
            agent.out(s.yellow("\nCancelled. Files already changed stay changed (/undo reverts them)."))
        except Exception as exc:  # noqa: BLE001 - keep the session alive on API errors
            agent.out(s.red(f"error: {describe_error(exc)}"))
        agent.out(s.dim(f"[{agent.tokens['total_tokens']:,} tokens · {len(agent.ws.changes)} change(s) · session {agent.session_id[:12]}]"))


# --- scripting (non-interactive) -----------------------------------------------------------------
def run_once(agent: CodingAgent, prompt: str, fmt: str) -> int:
    if fmt == "json":
        def emit(kind: str, d: dict) -> None:
            sys.stdout.write(json.dumps({"event": kind, **d}, default=str) + "\n"); sys.stdout.flush()
        agent.emit_fn = emit
        agent.out = lambda _t: None
    elif not sys.stdout.isatty() and hasattr(agent.emit_fn, "stream"):
        agent.emit_fn.stream = False  # piped: print the final answer once, not the live stream
    signal.signal(signal.SIGINT, signal.default_int_handler)
    try:
        reply = agent.turn(prompt)
    except (KeyboardInterrupt, Cancelled):
        print("cancelled", file=sys.stderr)
        return 130
    except Exception as exc:  # noqa: BLE001
        if fmt == "json":
            print(json.dumps({"event": "error", "message": describe_error(exc)}))
        else:
            print(f"error: {describe_error(exc)}", file=sys.stderr)
        return 1
    if fmt == "json":
        print(json.dumps({"event": "result", "text": reply, "session_id": agent.session_id, "tokens": agent.tokens,
                          "changes": [agent.ws.rel(c.path) for c in agent.ws.changes]}))
    elif not agent.stream or getattr(agent.client, "post_sse", None) is None or not sys.stdout.isatty():
        print(reply)
    else:
        print()
    return 0


# --- entry ----------------------------------------------------------------------------------------
def run(args: Any, client: Any, *, account: str = "") -> int:
    root = Path(args.dir or os.getcwd()).resolve()
    if not root.is_dir():
        raise SystemExit(f"Not a directory: {root}")
    store = None if args.no_save else SessionStore(root, base_url=client.base_url, account=account)

    action = getattr(args, "sessions_action", None)
    if action:
        return sessions_command(store, args)

    prompt = args.prompt
    if prompt == "-" or (prompt is None and not sys.stdin.isatty()):
        prompt = sys.stdin.read()
    interactive_tty = sys.stdin.isatty() and sys.stdout.isatty()
    use_tui = prompt is None and interactive_tty and not args.no_tui and os.environ.get("TERM") != "dumb"
    color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    approvals = Approvals(auto_edit=args.auto_edit, allow_commands=args.allow_commands,
                          interactive=sys.stdin.isatty())
    agent = CodingAgent(client, root, model=args.model, approvals=approvals, color=color,
                        stream=not args.no_stream, memory=args.memory)

    if store is not None:
        agent.on_save = lambda: store.save(agent.session_id, agent.snapshot()) if len(agent.messages) > 1 else None
        target = args.resume or (store.latest() if args.cont else None)
        if args.resume is not None or args.cont:
            if not target:
                raise SystemExit("No saved session to resume in this project.")
            try:
                data = store.load(target)
            except (KeyError, ValueError) as exc:
                raise SystemExit(str(exc).strip("'\""))
            for w in agent.restore(data, data["id"]):
                print(f"warning: {w}", file=sys.stderr)

    def ask_yes(question: str) -> bool:
        return approvals.confirm("confirm", question, force_ask=True)

    commands = Commands(agent, client, store, confirm=ask_yes)
    if prompt is not None:
        return run_once(agent, prompt.strip(), args.output)
    if use_tui:
        try:
            from .code_tui import run_tui
        except ImportError as exc:  # curses missing (Windows without windows-curses)
            print(f"Full-screen mode unavailable ({exc}); using the line interface.", file=sys.stderr)
        else:
            return run_tui(agent, commands)
    return repl(agent, commands)


def sessions_command(store: SessionStore | None, args: Any) -> int:
    if store is None:
        raise SystemExit("Sessions are disabled (--no-save).")
    act, ident = args.sessions_action, args.session_id
    if act == "list":
        items = store.list()
        if args.json:
            print(json.dumps([i.__dict__ for i in items], indent=2))
        else:
            print(format_sessions(items))
    elif act == "delete":
        if not ident:
            raise SystemExit("aiagent code sessions delete <id>")
        print(f"Deleted {store.delete(store.resolve_id(ident).stem)}")
    elif act == "rename":
        if not ident or not args.title:
            raise SystemExit("aiagent code sessions rename <id> --title <title>")
        store.rename(ident, args.title)
        print("Renamed.")
    elif act == "show":
        data = store.load(ident or store.latest() or "")
        for m in data.get("messages", []):
            if m.get("role") in ("user", "assistant") and m.get("content"):
                print(f"[{m['role']}] {m['content']}\n")
    return 0


__all__ = ["run", "Commands", "repl", "run_once", "HELP", "Style"]
