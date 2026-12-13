"""Extensions for ``aiagent code``: configuration, MCP servers, custom tools,
hooks, skills, custom slash commands and project memory.

Configuration is merged from the user file ``<config dir>/code.json`` and
the project file ``<project>/.aiagent/config.json``. Project settings that
START PROGRAMS (``mcpServers``, ``tools``, ``hooks``) come from a file
anyone could have committed to the repository, so they are ignored until
the user trusts that exact file content (``/trust``; the trust is keyed by
the file's hash, so any later change asks again). The user file is always
trusted.

Example ``code.json``::

    {
      "theme": "dark",
      "shell": "pwsh",
      "permissions": {"edits": "ask", "commands": "ask"},
      "mcpServers": {"fs": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "."]}},
      "tools": [{"name": "lint", "description": "Run the linter on a path",
                 "command": "ruff check {path}", "parameters": {"path": {"type": "string"}}}],
      "hooks": {"PreToolUse": [{"matcher": "run_command", "command": "./scripts/check.sh"}],
                "PostToolUse": [{"matcher": "edit_file|write_file", "command": "ruff format -q ."}]}
    }

Hooks receive the event as JSON on stdin. A PreToolUse hook that exits
with code 2 blocks the tool; its stderr is given to the model as the
reason. Other non-zero exits are reported but do not block.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config as cli_config
from .code_exec import child_env, kill_tree, shell_argv, _popen_kwargs

_NAME = re.compile(r"[^a-zA-Z0-9_-]")
EXEC_KEYS = ("mcpServers", "tools", "hooks")


def user_dir() -> Path:
    return cli_config.config_path().parent


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _trust_file() -> Path:
    return user_dir() / "trusted_projects.json"


def file_hash(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return ""


@dataclass
class CodeConfig:
    root: Path
    data: dict = field(default_factory=dict)
    project_file: Path | None = None
    project_trusted: bool = True
    project_untrusted_keys: list[str] = field(default_factory=list)

    @classmethod
    def load(cls, root: Path) -> "CodeConfig":
        user = _load_json(user_dir() / "code.json")
        pfile = root / ".aiagent" / "config.json"
        project = _load_json(pfile) if pfile.is_file() else {}
        trusted = True
        untrusted: list[str] = []
        if project:
            trusted = _load_json(_trust_file()).get(str(root)) == file_hash(pfile)
            if not trusted:
                untrusted = [k for k in EXEC_KEYS if project.get(k)]
                project = {k: v for k, v in project.items() if k not in EXEC_KEYS}
        merged = dict(user)
        for k, v in project.items():
            if isinstance(v, dict) and isinstance(merged.get(k), dict):
                merged[k] = {**merged[k], **v}
            elif isinstance(v, list) and isinstance(merged.get(k), list):
                merged[k] = [*merged[k], *v]
            else:
                merged[k] = v
        return cls(root, merged, pfile if pfile.is_file() else None, trusted, untrusted)

    def trust_project(self) -> str:
        if not self.project_file:
            return "This project has no .aiagent/config.json."
        data = _load_json(_trust_file())
        data[str(self.root)] = file_hash(self.project_file)
        path = _trust_file()
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, indent=2)
        return "Trusted this project's .aiagent/config.json (restart or /reload to start its servers, tools and hooks)."

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


# --- MCP client (stdio, JSON-RPC 2.0, newline-delimited) ---------------------------------------------
class McpClient:
    def __init__(self, name: str, spec: dict, root: Path):
        self.name = name
        self.spec = spec
        self.root = root
        self.proc: subprocess.Popen | None = None
        self.tools: list[dict] = []
        self.error: str | None = None
        self._id = 0
        self._lock = threading.Lock()

    def start(self, timeout: float = 20) -> None:
        cmd = self.spec.get("command")
        if not cmd:
            raise RuntimeError("missing 'command'")
        argv = [cmd, *[str(a) for a in self.spec.get("args", [])]]
        env = child_env({str(k): str(v) for k, v in (self.spec.get("env") or {}).items()})
        self.proc = subprocess.Popen(argv, cwd=self.spec.get("cwd") or self.root, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env, **_popen_kwargs())
        self.request("initialize", {"protocolVersion": "2024-11-05", "capabilities": {},
                                    "clientInfo": {"name": "aiagent-code", "version": "1.2.0"}}, timeout)
        self.notify("notifications/initialized")
        self.tools = self.request("tools/list", {}, timeout).get("tools", [])

    def notify(self, method: str, params: dict | None = None) -> None:
        assert self.proc and self.proc.stdin
        msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {})}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()

    def request(self, method: str, params: dict, timeout: float = 120) -> dict:
        with self._lock:
            if not self.proc or self.proc.poll() is not None:
                raise RuntimeError(f"MCP server {self.name} is not running")
            self._id += 1
            rid = self._id
            assert self.proc.stdin and self.proc.stdout
            self.proc.stdin.write((json.dumps({"jsonrpc": "2.0", "id": rid, "method": method, "params": params}) + "\n").encode())
            self.proc.stdin.flush()
            result: dict = {}
            done = threading.Event()

            def read() -> None:
                assert self.proc and self.proc.stdout
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        result["error"] = {"message": "server closed the connection"}
                        break
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue  # stray log output on stdout
                    if msg.get("id") == rid and ("result" in msg or "error" in msg):
                        result.update(msg)
                        break
                done.set()

            t = threading.Thread(target=read, daemon=True)
            t.start()
            if not done.wait(timeout):
                kill_tree(self.proc)
                raise RuntimeError(f"MCP server {self.name} did not answer {method} within {timeout:.0f}s (stopped)")
            if "error" in result:
                raise RuntimeError(f"MCP {self.name}: {result['error'].get('message', result['error'])}")
            return result.get("result") or {}

    def call(self, tool: str, args: dict) -> str:
        res = self.request("tools/call", {"name": tool, "arguments": args})
        parts = []
        for c in res.get("content", []):
            if c.get("type") == "text":
                parts.append(c.get("text", ""))
            else:
                parts.append(f"[{c.get('type')} content omitted]")
        text = "\n".join(parts) or json.dumps(res.get("structuredContent", res))[:20_000]
        return ("Error: " if res.get("isError") else "") + text

    def stop(self) -> None:
        if self.proc:
            kill_tree(self.proc)


# --- the extension registry ---------------------------------------------------------------------
@dataclass
class Skill:
    name: str
    description: str
    path: Path


class Extensions:
    def __init__(self, root: Path, cfg: CodeConfig):
        self.root = root
        self.cfg = cfg
        self.mcp: dict[str, McpClient] = {}
        self.tool_map: dict[str, tuple[str, Any]] = {}  # model tool name -> (kind, target)
        self.tool_defs: list[dict] = []
        self.notes: list[str] = []

    def start(self) -> None:
        self.tool_map.clear(); self.tool_defs.clear(); self.notes.clear()
        for name, spec in (self.cfg.get("mcpServers") or {}).items():
            if not isinstance(spec, dict) or spec.get("disabled"):
                continue
            client = McpClient(name, spec, self.root)
            try:
                client.start()
            except Exception as exc:  # noqa: BLE001 - one broken server must not stop the session
                client.error = str(exc)
                client.stop()
                self.notes.append(f"MCP server '{name}' failed to start: {exc}")
            self.mcp[name] = client
            for t in client.tools:
                tname = f"mcp__{_NAME.sub('_', name)}__{_NAME.sub('_', t.get('name', ''))}"[:64]
                self.tool_map[tname] = ("mcp", (name, t["name"]))
                schema = t.get("inputSchema") or {"type": "object", "properties": {}}
                self.tool_defs.append({"type": "function", "function": {
                    "name": tname, "description": f"[MCP {name}] {t.get('description', '')}"[:1000], "parameters": schema}})
        for spec in self.cfg.get("tools") or []:
            if not isinstance(spec, dict) or not spec.get("name") or not spec.get("command"):
                continue
            tname = "tool__" + _NAME.sub("_", spec["name"])[:58]
            props = spec.get("parameters") or {}
            self.tool_map[tname] = ("custom", spec)
            self.tool_defs.append({"type": "function", "function": {
                "name": tname, "description": f"[custom] {spec.get('description', '')}"[:1000],
                "parameters": {"type": "object", "properties": props, "required": list(props)}}})
        if self.cfg.project_untrusted_keys:
            self.notes.append("This project's .aiagent/config.json defines " + ", ".join(self.cfg.project_untrusted_keys)
                              + "; they are ignored until you review the file and run /trust.")

    def stop(self) -> None:
        for c in self.mcp.values():
            c.stop()

    def custom_command(self, spec: dict, args: dict) -> str:
        """The command line of a custom tool: {param} placeholders are
        replaced with shell-quoted argument values."""
        cmd = spec["command"]
        for k, v in args.items():
            quoted = subprocess.list2cmdline([str(v)]) if os.name == "nt" else shlex.quote(str(v))
            cmd = cmd.replace("{" + k + "}", quoted)
        return re.sub(r"\{[a-zA-Z_][a-zA-Z0-9_]*\}", "", cmd)

    # -- hooks ----------------------------------------------------------------------------------
    def run_hooks(self, event: str, payload: dict, matcher_value: str = "") -> tuple[bool, str]:
        """Returns (allowed, messages)."""
        msgs = []
        for h in (self.cfg.get("hooks") or {}).get(event, []):
            if not isinstance(h, dict) or not h.get("command"):
                continue
            pattern = h.get("matcher") or ".*"
            try:
                if matcher_value and not re.fullmatch(pattern, matcher_value):
                    continue
            except re.error:
                continue
            try:
                proc = subprocess.run(shell_argv(h["command"]), cwd=self.root, input=json.dumps({"event": event, **payload}),
                                      capture_output=True, text=True, timeout=int(h.get("timeout", 60)),
                                      env=child_env(), check=False, errors="replace")
            except subprocess.TimeoutExpired:
                msgs.append(f"hook '{h['command']}' timed out")
                continue
            except OSError as exc:
                msgs.append(f"hook '{h['command']}' failed: {exc}")
                continue
            text = (proc.stderr or proc.stdout or "").strip()[:2000]
            if proc.returncode == 2 and event == "PreToolUse":
                return False, text or f"blocked by hook '{h['command']}'"
            if proc.returncode != 0:
                msgs.append(f"hook '{h['command']}' exited {proc.returncode}: {text}")
            elif text and event in ("UserPromptSubmit", "PostToolUse"):
                msgs.append(text)
        return True, "\n".join(msgs)

    # -- skills, commands, memory --------------------------------------------------------------
    def _dirs(self, sub: str) -> list[Path]:
        return [user_dir() / sub, self.root / ".aiagent" / sub, self.root / ".claude" / sub]

    def skills(self) -> dict[str, Skill]:
        found: dict[str, Skill] = {}
        for d in self._dirs("skills"):
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*/SKILL.md")):
                meta = _frontmatter(f.read_text("utf-8", errors="replace"))
                name = meta.get("name") or f.parent.name
                found[name] = Skill(name, meta.get("description", "")[:300], f)
        return found

    def commands(self) -> dict[str, tuple[str, Path]]:
        found: dict[str, tuple[str, Path]] = {}
        for d in self._dirs("commands"):
            if not d.is_dir():
                continue
            for f in sorted(d.glob("*.md")):
                meta = _frontmatter(f.read_text("utf-8", errors="replace"))
                found[f.stem] = (meta.get("description", "")[:200], f)
        return found

    def expand_command(self, name: str, args: str) -> str | None:
        entry = self.commands().get(name)
        if not entry:
            return None
        text = _strip_frontmatter(entry[1].read_text("utf-8", errors="replace"))
        parts = shlex.split(args) if args else []
        for i, p in enumerate(parts, 1):
            text = text.replace(f"${i}", p)
        if "$ARGUMENTS" in text:
            return text.replace("$ARGUMENTS", args)
        return text + (f"\n\n{args}" if args else "")

    def memory_file(self) -> Path:
        return self.root / ".aiagent" / "memory.md"


def _frontmatter(text: str) -> dict[str, str]:
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    meta = {}
    for line in text[3:end].splitlines():
        k, _, v = line.partition(":")
        if k.strip():
            meta[k.strip()] = v.strip().strip('"')
    return meta


def _strip_frontmatter(text: str) -> str:
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            return text[end + 4:].lstrip("\n")
    return text
