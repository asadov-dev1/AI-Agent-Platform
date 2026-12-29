"""``aiagent`` command line interface.

Day-to-day commands use the stored API key. Commands that manage keys and
webhooks need an interactive login and prompt for your password (or read
AIAGENT_USERNAME / AIAGENT_PASSWORD); the password is never stored.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import sys
from typing import Any, Callable

from . import config
from .client import Client
from .errors import AIAgentError, APIError
from .management import ManagementClient

_ALL_DEFAULT_SCOPES = None  # resolved from the server's scope list


def _out(args: argparse.Namespace, data: Any, columns: list[str] | None = None) -> None:
    if hasattr(data, "__dataclass_fields__"):
        data = data.__dict__
    elif isinstance(data, list):
        data = [d.__dict__ if hasattr(d, "__dataclass_fields__") else d for d in data]
    if args.json or columns is None or not isinstance(data, list):
        print(json.dumps(data, indent=2, default=str))
        return
    if not data:
        print("(none)")
        return
    rows = [[str(row.get(c, ""))[:60] for c in columns] for row in data]
    widths = [max(len(c), *(len(r[i]) for r in rows)) for i, c in enumerate(columns)]
    print("  ".join(c.upper().ljust(w) for c, w in zip(columns, widths)))
    for r in rows:
        print("  ".join(v.ljust(w) for v, w in zip(r, widths)))


def _client(args: argparse.Namespace) -> Client:
    key, url = config.resolve()
    if args.base_url:
        url = args.base_url
    if not key:
        raise SystemExit("Not logged in. Run `aiagent login` or set AIAGENT_API_KEY.")
    return Client(key, base_url=url)


def _management(args: argparse.Namespace) -> ManagementClient:
    _, url = config.resolve()
    if args.base_url:
        url = args.base_url
    username = os.environ.get("AIAGENT_USERNAME") or input("Username: ")
    password = os.environ.get("AIAGENT_PASSWORD") or getpass.getpass("Password: ")
    mgmt = ManagementClient(url)
    mgmt.login(username, password)
    return mgmt


# --- commands ---------------------------------------------------------------------------------
def cmd_login(args: argparse.Namespace) -> None:
    _, url = config.resolve()
    url = args.base_url or url
    username = args.username or os.environ.get("AIAGENT_USERNAME") or input("Username: ")
    password = os.environ.get("AIAGENT_PASSWORD") or getpass.getpass("Password: ")
    with ManagementClient(url) as mgmt:
        mgmt.login(username, password)
        try:
            scopes = args.scopes or [s["scope"] for s in mgmt.scopes()]
            created = mgmt.create_key(args.name, scopes, expires_in_days=args.expires_in_days)
        finally:
            mgmt.logout()
    config.save({"api_key": created["key"], "base_url": url, "key_id": created["id"],
                 "key_prefix": created["key_prefix"]})
    print(f"Logged in. Created API key {created['key_prefix']}… ({len(created['scopes'])} scopes), "
          f"stored in {config.config_path()}")


def cmd_logout(args: argparse.Namespace) -> None:
    cfg = config.load()
    removed = config.clear()
    print("Removed local credentials." if removed else "No local credentials.")
    if cfg.get("key_id"):
        print(f"The key (id {cfg['key_id']}) is still valid until revoked: `aiagent keys revoke {cfg['key_id']}`.")


def cmd_whoami(args: argparse.Namespace) -> None:
    with _client(args) as c:
        _out(args, c.me())


def cmd_keys(args: argparse.Namespace) -> None:
    with _management(args) as m:
        try:
            if args.action == "list":
                _out(args, m.list_keys(), ["id", "name", "key_prefix", "status", "rate_limit_per_minute", "last_used_at"])
            elif args.action == "scopes":
                _out(args, m.scopes(), ["scope", "description"])
            elif args.action == "create":
                if not args.name or not args.scopes:
                    raise SystemExit("keys create needs --name and --scopes")
                created = m.create_key(args.name, args.scopes, expires_in_days=args.expires_in_days,
                                       rate_limit_per_minute=args.rate_limit)
                _out(args, created)
                print("\nCopy the key now; it cannot be shown again.", file=sys.stderr)
            elif args.action == "rotate":
                rotated = m.rotate_key(args.id, grace_hours=args.grace_hours)
                _out(args, rotated)
                print("\nCopy the new key now; it cannot be shown again.", file=sys.stderr)
            elif args.action == "revoke":
                m.revoke_key(args.id)
                print(f"Revoked key {args.id}.")
            elif args.action == "usage":
                _out(args, m.key_usage(args.id)["days"], ["date", "requests", "denied", "rate_limited"])
        finally:
            m.logout()


def cmd_webhooks(args: argparse.Namespace) -> None:
    with _management(args) as m:
        try:
            if args.action == "list":
                _out(args, m.list_webhooks(), ["id", "url", "is_active", "event_types", "consecutive_failures"])
            elif args.action == "events":
                _out(args, m.webhook_events(), ["type", "description"])
            elif args.action == "create":
                if not args.url or not args.events:
                    raise SystemExit("webhooks create needs --url and --events")
                _out(args, m.create_webhook(args.url, args.events, args.description or ""))
                print("\nCopy the signing secret now; it cannot be shown again.", file=sys.stderr)
            elif args.action == "delete":
                m.delete_webhook(args.id)
                print(f"Deleted webhook {args.id}.")
            elif args.action == "test":
                _out(args, m.test_webhook(args.id))
            elif args.action == "rotate-secret":
                _out(args, m.rotate_webhook_secret(args.id))
            elif args.action == "deliveries":
                _out(args, m.deliveries(args.id, status=args.status), ["id", "event_type", "status", "attempts", "last_status_code", "created_at"])
            elif args.action == "redeliver":
                _out(args, m.redeliver(args.id, args.delivery_id))
        finally:
            m.logout()


def cmd_agents(args: argparse.Namespace) -> None:
    with _client(args) as c:
        _out(args, c.agents.list(), ["agent_id", "display_name", "source", "description"])


def cmd_code(args: argparse.Namespace) -> None:
    import hashlib

    from .code_app import run

    key, url = config.resolve()
    if args.base_url:
        url = args.base_url
    if not key:
        raise SystemExit("Not logged in. Run `aiagent login` or set AIAGENT_API_KEY.")
    # Sessions are stored per account: the key id when known, otherwise a
    # hash of the key (the key itself is never written to session files).
    cfg = config.load()
    account = str(cfg["key_id"]) if cfg.get("key_id") and cfg.get("api_key") == key else \
        "k" + hashlib.sha256(key.encode()).hexdigest()[:16]
    # Model calls with tools can take minutes; the agent loop itself is local.
    with Client(key, base_url=url, timeout=330.0) as c:
        raise SystemExit(run(args, c, account=account))


def cmd_models(args: argparse.Namespace) -> None:
    with _client(args) as c:
        _out(args, c.catalog.models())


def cmd_conversations(args: argparse.Namespace) -> None:
    with _client(args) as c:
        if args.action == "list":
            _out(args, c.conversations.list(limit=args.limit), ["id", "title", "created_at"])
        elif args.action == "create":
            _out(args, c.conversations.create(args.title, project_id=args.project_id))
        elif args.action == "messages":
            _out(args, c.conversations.messages(args.id, limit=args.limit), ["id", "role", "status", "content"])
        elif args.action == "send":
            _chat(c, args.id, args.content, args)


def _chat(c: Client, conversation_id: int, content: str, args: argparse.Namespace) -> None:
    kw = {"model": getattr(args, "model", None), "agent_id": getattr(args, "agent", None),
          "idempotency_key": getattr(args, "idempotency_key", None)}
    if getattr(args, "stream", False):
        for event in c.conversations.chat_stream(conversation_id, content, **kw):
            if event.event == "message_update" and event.data.get("status") in ("completed", "failed"):
                print(event.data.get("content") or event.data.get("error") or "")
            elif not args.json:
                print(f"[{event.event}]", file=sys.stderr)
        return
    reply = c.conversations.chat(conversation_id, content, timeout=args.timeout, **kw)
    if args.json:
        _out(args, reply)
    else:
        print(reply.content if reply.status == "completed" else f"[{reply.status}]")
    if reply.status != "completed":
        raise SystemExit(1)


def cmd_ask(args: argparse.Namespace) -> None:
    """One-shot: new conversation, send, print the reply."""
    with _client(args) as c:
        conv = c.conversations.create(args.title or args.prompt[:60])
        _chat(c, conv.id, args.prompt, args)


def cmd_workflows(args: argparse.Namespace) -> None:
    with _client(args) as c:
        if args.action == "list":
            _out(args, c.workflows.list(), ["id", "name", "is_enabled", "next_run_at"])
        elif args.action == "run":
            run = c.workflows.run(args.id, args.input or "", idempotency_key=args.idempotency_key)
            if args.wait:
                run = c.workflows.wait_for_run(run.id, timeout=args.timeout)
            _out(args, run)
        elif args.action == "run-goal":
            if not args.goal:
                raise SystemExit("workflows run-goal needs --goal")
            run = c.workflows.run_goal(args.goal, project_id=args.project_id, idempotency_key=args.idempotency_key)
            if args.wait:
                run = c.workflows.wait_for_run(run.id, timeout=args.timeout)
            _out(args, run)
        elif args.action == "runs":
            _out(args, c.workflows.list_runs(), ["id", "workflow_id", "status", "goal"])
        elif args.action == "run-status":
            _out(args, c.workflows.get_run(args.id))
        elif args.action == "cancel-run":
            _out(args, c.workflows.cancel_run(args.id))


def cmd_goals(args: argparse.Namespace) -> None:
    with _client(args) as c:
        if args.action == "list":
            _out(args, c.goals.list(), ["id", "title", "status", "progress", "importance"])
        elif args.action == "create":
            _out(args, c.goals.create(args.title, description=args.description or "", run_prompt=args.run_prompt,
                                      importance=args.importance, interval_minutes=args.interval_minutes))
        elif args.action == "get":
            _out(args, c.goals.get(args.id))
        else:
            _out(args, c.goals.action(args.id, args.action))


def cmd_files(args: argparse.Namespace) -> None:
    with _client(args) as c:
        if args.action == "list":
            _out(args, c.files.list(args.project_id), ["id", "filename", "status", "size_bytes"])
        elif args.action == "upload":
            _out(args, c.files.upload(args.project_id, args.path, idempotency_key=args.idempotency_key))
        elif args.action == "get":
            _out(args, c.files.get(args.id))
        elif args.action == "text":
            print(c.files.text(args.id)["text"])
        elif args.action == "download":
            data = c.files.download(args.id)
            if args.output:
                with open(args.output, "wb") as fh:
                    fh.write(data)
                print(f"Wrote {len(data)} bytes to {args.output}")
            else:
                sys.stdout.buffer.write(data)
        elif args.action == "delete":
            c.files.delete(args.id)
            print(f"Deleted file {args.id}.")


def cmd_tasks(args: argparse.Namespace) -> None:
    """Agent task executions."""
    with _client(args) as c:
        if args.action == "list":
            _out(args, c.executions.list(conversation_id=args.conversation_id, limit=args.limit),
                 ["id", "conversation_id", "status", "selected_agent_id", "created_at"])
        elif args.action == "get":
            _out(args, c.executions.get(args.id))
        elif args.action == "events":
            _out(args, c.executions.events(args.id), ["sequence", "event_type", "created_at"])
        elif args.action == "cancel":
            _out(args, c.executions.cancel(args.id))


def cmd_usage(args: argparse.Namespace) -> None:
    with _client(args) as c:
        _out(args, c.usage.quota() if args.quota else c.usage.summary())


def cmd_mcp(args: argparse.Namespace) -> None:
    from .mcp_server import serve

    key, url = config.resolve()
    if args.base_url:
        url = args.base_url
    if not key:
        raise SystemExit("Not logged in. Run `aiagent login` or set AIAGENT_API_KEY.")
    serve(Client(key, base_url=url))


def cmd_update(args: argparse.Namespace) -> None:
    """Check for, install or roll back a CLI update."""
    from . import code_update

    if args.rollback is not None:
        raise SystemExit(code_update.rollback(args.rollback or None))
    if args.check:
        print(code_update.status(args.source))
        return
    source = args.source or config.load().get("update_source")
    if not source:
        raise SystemExit("No update source. Use: aiagent update --source <path | git URL | package name>")
    if not args.yes:
        latest = code_update.source_version(source)
        prompt = f"Update {code_update.__version__} to {latest or 'the source version'} from {source}?"
        answer = input(prompt + " [y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("Cancelled.")
            return
    raise SystemExit(code_update.upgrade(source))


# --- parser -----------------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="aiagent", description=__doc__)
    p.add_argument("--base-url", help="API base URL (default: stored login or AIAGENT_BASE_URL)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="command", required=True)

    def add(name: str, fn: Callable, help_: str):
        sp = sub.add_parser(name, help=help_)
        sp.set_defaults(fn=fn)
        return sp

    sp = add("login", cmd_login, "sign in once and store a new API key")
    sp.add_argument("--username")
    sp.add_argument("--name", default="aiagent-cli")
    sp.add_argument("--scopes", nargs="+", help="default: every available scope")
    sp.add_argument("--expires-in-days", type=int)
    add("logout", cmd_logout, "forget the stored key")
    add("whoami", cmd_whoami, "show the key's owner and scopes")

    sp = add("keys", cmd_keys, "manage API keys (asks for your password)")
    sp.add_argument("action", choices=["list", "scopes", "create", "rotate", "revoke", "usage"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("--name")
    sp.add_argument("--scopes", nargs="+")
    sp.add_argument("--expires-in-days", type=int)
    sp.add_argument("--rate-limit", type=int)
    sp.add_argument("--grace-hours", type=int)

    sp = add("webhooks", cmd_webhooks, "manage webhooks (asks for your password)")
    sp.add_argument("action", choices=["list", "events", "create", "delete", "test", "rotate-secret", "deliveries", "redeliver"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("delivery_id", nargs="?", type=int)
    sp.add_argument("--url")
    sp.add_argument("--events", nargs="+")
    sp.add_argument("--description")
    sp.add_argument("--status", choices=["pending", "succeeded", "failed"])

    add("agents", cmd_agents, "list agents")
    add("models", cmd_models, "list models")

    sp = add("conversations", cmd_conversations, "conversations and messages")
    sp.add_argument("action", choices=["list", "create", "messages", "send"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("content", nargs="?")
    sp.add_argument("--title")
    sp.add_argument("--project-id", type=int)
    sp.add_argument("--limit", type=int, default=50)
    sp.add_argument("--model")
    sp.add_argument("--agent")
    sp.add_argument("--stream", action="store_true")
    sp.add_argument("--timeout", type=float, default=300.0)
    sp.add_argument("--idempotency-key", help="retry-safe send: reusing the key returns the first reply")

    sp = add("ask", cmd_ask, "one-shot prompt in a new conversation")
    sp.add_argument("prompt")
    sp.add_argument("--title")
    sp.add_argument("--model")
    sp.add_argument("--agent")
    sp.add_argument("--stream", action="store_true")
    sp.add_argument("--timeout", type=float, default=300.0)

    sp = add("workflows", cmd_workflows, "workflows and runs")
    sp.add_argument("action", choices=["list", "run", "run-goal", "runs", "run-status", "cancel-run"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("--input")
    sp.add_argument("--goal", help="goal text for run-goal")
    sp.add_argument("--project-id", type=int)
    sp.add_argument("--idempotency-key", help="retry-safe start: reusing the key returns the first run")
    sp.add_argument("--wait", action="store_true")
    sp.add_argument("--timeout", type=float, default=900.0)

    sp = add("goals", cmd_goals, "goals")
    sp.add_argument("action", choices=["list", "get", "create", "pause", "resume", "cancel"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("--title")
    sp.add_argument("--description")
    sp.add_argument("--run-prompt")
    sp.add_argument("--importance", type=int, default=3)
    sp.add_argument("--interval-minutes", type=int)

    sp = add("files", cmd_files, "project files")
    sp.add_argument("action", choices=["list", "upload", "get", "text", "download", "delete"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("--project-id", type=int)
    sp.add_argument("--path")
    sp.add_argument("--output")
    sp.add_argument("--idempotency-key")

    sp = add("tasks", cmd_tasks, "agent task executions")
    sp.add_argument("action", choices=["list", "get", "events", "cancel"])
    sp.add_argument("id", nargs="?", type=int)
    sp.add_argument("--conversation-id", type=int)
    sp.add_argument("--limit", type=int, default=50)

    sp = add("usage", cmd_usage, "usage summary or quota")
    sp.add_argument("--quota", action="store_true")

    sp = add("code", cmd_code, "coding agent in this folder (full-screen; local tools, you approve each change)")
    sp.add_argument("prompt", nargs="?", help="run one task and exit (scripting mode); '-' reads it from stdin")
    sp.add_argument("-p", "--print", dest="print_prompt", metavar="PROMPT", help="same as the positional prompt")
    sp.add_argument("--dir", help="project root (default: current directory)")
    sp.add_argument("--model", help="model id (default: your platform default)")
    sp.add_argument("--auto-edit", action="store_true", help="apply file changes without asking (still shown)")
    sp.add_argument("--allow-commands", action="store_true", help="run commands without asking (destructive ones still ask)")
    sp.add_argument("-c", "--continue", dest="cont", action="store_true", help="resume the latest session of this project")
    sp.add_argument("-r", "--resume", metavar="ID", help="resume a saved session (id or unique prefix)")
    sp.add_argument("--no-tui", action="store_true", help="line-oriented interface instead of full-screen")
    sp.add_argument("--no-stream", action="store_true", help="wait for complete answers instead of streaming")
    sp.add_argument("--no-save", action="store_true", help="do not store this session on disk")
    sp.add_argument("--memory", action="store_true", help="let the agent search your platform memory")
    sp.add_argument("--output", choices=["text", "json"], default="text", help="scripting output: text, or JSON lines of events")
    sp.add_argument("--theme", choices=["dark", "light", "mono", "contrast"], help="full-screen colour theme")
    sp.set_defaults(sessions_action=None, session_id=None, title=None)
    sp = add("code-sessions", cmd_code, "list, show, rename or delete saved `aiagent code` sessions of a project")
    sp.add_argument("sessions_action", choices=["list", "show", "rename", "delete"])
    sp.add_argument("session_id", nargs="?")
    sp.add_argument("--title")
    sp.add_argument("--dir", help="project root (default: current directory)")
    sp.set_defaults(prompt=None, print_prompt=None, model=None, auto_edit=False, allow_commands=False, cont=False,
                    resume=None, no_tui=True, no_stream=False, no_save=False, memory=False, output="text", theme=None)
    sp = add("mcp", cmd_mcp, "run the MCP server over stdio")
    sp.add_argument("action", choices=["serve"])

    sp = add("update", cmd_update, "check, install or roll back an update of this CLI")
    sp.add_argument("--source", help="local sdks/python path, git URL or package index name")
    sp.add_argument("--check", action="store_true", help="only report installed and available versions")
    sp.add_argument("-y", "--yes", action="store_true", help="upgrade without asking for confirmation")
    sp.add_argument("--rollback", nargs="?", const="", default=None, metavar="SNAPSHOT",
                    help="restore the latest (or a named) snapshot")
    return p


_NEEDS_ID = {
    "keys": {"rotate", "revoke", "usage"}, "webhooks": {"delete", "test", "rotate-secret", "deliveries", "redeliver"},
    "conversations": {"messages", "send"}, "workflows": {"run", "run-status", "cancel-run"},
    "goals": {"get", "pause", "resume", "cancel"}, "files": {"get", "text", "download", "delete"},
    "tasks": {"get", "events", "cancel"},
}


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    action = getattr(args, "action", None)
    if action in _NEEDS_ID.get(args.command, ()) and getattr(args, "id", None) is None:
        parser.error(f"{args.command} {action} needs an id")
    if args.command == "files" and action in ("list", "upload") and not args.project_id:
        parser.error("files list/upload need --project-id")
    if args.command == "files" and action == "upload" and not args.path:
        parser.error("files upload needs --path")
    if args.command == "goals" and action == "create" and not args.title:
        parser.error("goals create needs --title")
    if args.command == "conversations" and action == "send" and not args.content:
        parser.error("conversations send needs content")
    if args.command == "webhooks" and action == "redeliver" and args.delivery_id is None:
        parser.error("webhooks redeliver needs a delivery id")
    if args.command == "code" and args.print_prompt:
        args.prompt = args.print_prompt
    try:
        args.fn(args)
    except APIError as exc:
        print(f"error: {exc.message} (HTTP {exc.status}, {exc.code})", file=sys.stderr)
        return 1
    except AIAgentError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
