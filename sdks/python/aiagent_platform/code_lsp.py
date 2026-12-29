"""Language Server Protocol client for ``aiagent code``.

Starts real language servers (stdio, ``Content-Length`` framed JSON-RPC)
on demand, one per language, and offers diagnostics, definitions,
references, document/workspace symbols, hover and rename.

Servers are found on PATH; the defaults below can be replaced or extended
with ``"lsp"`` in ``code.json``::

    "lsp": {"python": {"command": ["pylsp"], "extensions": [".py"]},
            "rust": {"disabled": true}}

A missing server is not an error: the tool says which binary to install
and the regex tools (find_symbol / find_references) keep working.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname

from .code_exec import _popen_kwargs, child_env, kill_tree

DEFAULT_SERVERS: dict[str, dict[str, Any]] = {
    "python": {"extensions": [".py", ".pyi"], "candidates": [["pyright-langserver", "--stdio"], ["basedpyright-langserver", "--stdio"],
                                                              ["pylsp"], ["jedi-language-server"]], "id": "python"},
    "typescript": {"extensions": [".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs"],
                   "candidates": [["typescript-language-server", "--stdio"]], "id": "typescript"},
    "go": {"extensions": [".go"], "candidates": [["gopls"]], "id": "go"},
    "rust": {"extensions": [".rs"], "candidates": [["rust-analyzer"]], "id": "rust"},
    "c": {"extensions": [".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh"], "candidates": [["clangd"]], "id": "cpp"},
    "java": {"extensions": [".java"], "candidates": [["jdtls"]], "id": "java"},
    "csharp": {"extensions": [".cs"], "candidates": [["csharp-ls"], ["OmniSharp", "-lsp"]], "id": "csharp"},
    "ruby": {"extensions": [".rb"], "candidates": [["ruby-lsp"], ["solargraph", "stdio"]], "id": "ruby"},
    "php": {"extensions": [".php"], "candidates": [["intelephense", "--stdio"], ["phpactor", "language-server"]], "id": "php"},
    "lua": {"extensions": [".lua"], "candidates": [["lua-language-server"]], "id": "lua"},
    "bash": {"extensions": [".sh", ".bash"], "candidates": [["bash-language-server", "start"]], "id": "shellscript"},
}
SEVERITY = {1: "error", 2: "warning", 3: "info", 4: "hint"}
SYMBOL_KIND = {1: "file", 2: "module", 3: "namespace", 4: "package", 5: "class", 6: "method", 7: "property", 8: "field",
               9: "constructor", 10: "enum", 11: "interface", 12: "function", 13: "variable", 14: "constant", 22: "enum member",
               23: "struct", 24: "event", 25: "operator", 26: "type parameter"}


class LspError(Exception):
    pass


def path_to_uri(path: Path) -> str:
    return path.resolve().as_uri()


def uri_to_path(uri: str) -> Path:
    parsed = urlparse(uri)
    return Path(url2pathname(unquote(parsed.path)) if os.name == "nt" else unquote(parsed.path))


class LspServer:
    def __init__(self, name: str, argv: list[str], language_id: str, root: Path):
        self.name, self.argv, self.language_id, self.root = name, argv, language_id, root
        self.proc: subprocess.Popen | None = None
        self._id = 0
        self._pending: dict[int, dict] = {}
        self._events: dict[int, threading.Event] = {}
        self._lock = threading.Lock()
        self.diagnostics: dict[str, list[dict]] = {}
        self._diag_event = threading.Condition()
        self.versions: dict[str, int] = {}
        self.capabilities: dict = {}
        self.error: str | None = None

    # -- transport ------------------------------------------------------------------------
    def start(self) -> None:
        self.proc = subprocess.Popen(self.argv, cwd=self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, env=child_env(), **_popen_kwargs())
        threading.Thread(target=self._reader, daemon=True).start()
        result = self.request("initialize", {
            "processId": os.getpid(), "rootUri": path_to_uri(self.root), "rootPath": str(self.root),
            "workspaceFolders": [{"uri": path_to_uri(self.root), "name": self.root.name}],
            "capabilities": {
                "textDocument": {"synchronization": {"didSave": True}, "publishDiagnostics": {"relatedInformation": False},
                                 "definition": {}, "references": {}, "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                                 "hover": {"contentFormat": ["plaintext", "markdown"]}, "rename": {"prepareSupport": False}},
                "workspace": {"symbol": {}, "workspaceEdit": {"documentChanges": True}, "configuration": False,
                              "workspaceFolders": True}},
        }, timeout=60)
        self.capabilities = result.get("capabilities", {})
        self.notify("initialized", {})

    def _send(self, msg: dict) -> None:
        assert self.proc and self.proc.stdin
        data = json.dumps(msg).encode("utf-8")
        self.proc.stdin.write(f"Content-Length: {len(data)}\r\n\r\n".encode() + data)
        self.proc.stdin.flush()

    def _reader(self) -> None:
        assert self.proc and self.proc.stdout
        out = self.proc.stdout
        while True:
            headers = {}
            while True:
                line = out.readline()
                if not line:
                    self._fail_all("language server exited")
                    return
                line = line.strip()
                if not line:
                    break
                k, _, v = line.decode("ascii", "replace").partition(":")
                headers[k.lower()] = v.strip()
            try:
                body = out.read(int(headers.get("content-length", "0")))
                msg = json.loads(body)
            except (ValueError, OSError):
                continue  # malformed frame: skip it, keep the session
            self._dispatch(msg)

    def _dispatch(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            with self._lock:
                ev = self._events.get(msg["id"])
                if ev:
                    self._pending[msg["id"]] = msg
                    ev.set()
            return
        method = msg.get("method")
        if method == "textDocument/publishDiagnostics":
            p = msg.get("params", {})
            with self._diag_event:
                self.diagnostics[p.get("uri", "")] = p.get("diagnostics", [])
                self._diag_event.notify_all()
        elif "id" in msg and method:  # server -> client request: answer politely
            result: Any = None
            if method == "workspace/configuration":
                result = [None for _ in msg.get("params", {}).get("items", [])]
            elif method == "workspace/workspaceFolders":
                result = [{"uri": path_to_uri(self.root), "name": self.root.name}]
            try:
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            except OSError:
                pass

    def _fail_all(self, reason: str) -> None:
        self.error = reason
        with self._lock:
            for rid, ev in self._events.items():
                self._pending.setdefault(rid, {"error": {"message": reason}})
                ev.set()

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def request(self, method: str, params: dict, timeout: float = 30) -> Any:
        if not self.alive():
            raise LspError(f"{self.name} language server is not running ({self.error or 'stopped'})")
        with self._lock:
            self._id += 1
            rid = self._id
            ev = threading.Event()
            self._events[rid] = ev
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            if not ev.wait(timeout):
                raise LspError(f"{self.name}: {method} timed out after {timeout:.0f}s")
            msg = self._pending.pop(rid)
        finally:
            with self._lock:
                self._events.pop(rid, None)
        if "error" in msg:
            raise LspError(f"{self.name}: {msg['error'].get('message', msg['error'])}")
        return msg.get("result")

    def notify(self, method: str, params: dict) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    # -- documents ------------------------------------------------------------------------
    def sync(self, path: Path) -> str:
        uri = path_to_uri(path)
        text = path.read_text("utf-8", errors="replace")
        if uri in self.versions:
            self.versions[uri] += 1
            self.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": self.versions[uri]},
                                                   "contentChanges": [{"text": text}]})
        else:
            self.versions[uri] = 1
            self.notify("textDocument/didOpen", {"textDocument": {"uri": uri, "languageId": self.language_id,
                                                                  "version": 1, "text": text}})
        return uri

    def wait_diagnostics(self, uri: str, timeout: float) -> list[dict]:
        end = time.monotonic() + timeout
        with self._diag_event:
            self.diagnostics.pop(uri, None)
        # re-sync so a fresh publish follows the pop
        self.sync(uri_to_path(uri))
        with self._diag_event:
            while uri not in self.diagnostics:
                left = end - time.monotonic()
                if left <= 0:
                    return []
                self._diag_event.wait(left)
            # servers often publish twice (fast syntax pass, then semantic): settle briefly
            settle = min(1.0, max(0.0, end - time.monotonic()))
            self._diag_event.wait(settle)
            return self.diagnostics.get(uri, [])

    def stop(self) -> None:
        if self.alive():
            try:
                self.request("shutdown", {}, timeout=3)
                self.notify("exit", {})
                self.proc.wait(2)  # type: ignore[union-attr]
            except (LspError, OSError, subprocess.TimeoutExpired):
                pass
        if self.proc:
            kill_tree(self.proc)


class LspManager:
    def __init__(self, root: Path, config: dict | None = None):
        self.root = root
        self.specs: dict[str, dict] = {k: dict(v) for k, v in DEFAULT_SERVERS.items()}
        for name, spec in (config or {}).items():
            if isinstance(spec, dict):
                self.specs[name] = {**self.specs.get(name, {"id": name}), **spec}
        self.servers: dict[str, LspServer] = {}
        self.failed: dict[str, str] = {}
        self._lock = threading.Lock()

    def language_for(self, path: Path) -> str | None:
        ext = path.suffix.lower()
        for name, spec in self.specs.items():
            if not spec.get("disabled") and ext in spec.get("extensions", []):
                return name
        return None

    def _argv(self, spec: dict) -> list[str] | None:
        if spec.get("command"):
            cmd = spec["command"]
            argv = cmd if isinstance(cmd, list) else str(cmd).split()
            return argv if shutil.which(argv[0]) else None
        for cand in spec.get("candidates", []):
            exe = shutil.which(cand[0])
            if exe:
                return [exe, *cand[1:]]
        return None

    def server_for(self, path: Path) -> LspServer:
        lang = self.language_for(path)
        if lang is None:
            raise LspError(f"No language server is configured for {path.suffix or path.name} files")
        with self._lock:
            srv = self.servers.get(lang)
            if srv is not None and srv.alive():
                return srv
            if srv is not None:  # crashed: one restart, then report
                if self.failed.get(lang) == "restarted":
                    raise LspError(f"The {lang} language server keeps exiting ({srv.error}); /lsp restart {lang} to retry")
                self.failed[lang] = "restarted"
            spec = self.specs[lang]
            argv = self._argv(spec)
            if argv is None:
                names = [c[0] for c in spec.get("candidates", [])] or [str(spec.get("command"))]
                raise LspError(f"No {lang} language server found on PATH (install one of: {', '.join(names)}); "
                               "falling back to find_symbol/find_references is possible")
            srv = LspServer(lang, argv, spec.get("id", lang), self.root)
            try:
                srv.start()
            except Exception as exc:  # noqa: BLE001
                srv.stop()
                raise LspError(f"Could not start the {lang} language server ({argv[0]}): {exc}") from None
            self.servers[lang] = srv
            return srv

    def status(self) -> str:
        lines = []
        for name, spec in self.specs.items():
            if spec.get("disabled"):
                lines.append(f"{name:<11} disabled")
                continue
            srv = self.servers.get(name)
            argv = self._argv(spec)
            state = "running" if srv and srv.alive() else f"stopped ({srv.error})" if srv else "available" if argv else "not installed"
            lines.append(f"{name:<11} {state:<22} {' '.join(argv) if argv else ''}")
        return "\n".join(lines)

    def restart(self, lang: str) -> str:
        if lang not in self.specs:
            return f"Unknown language {lang!r}. Known: {', '.join(sorted(self.specs))}."
        srv = self.servers.pop(lang, None)
        if srv:
            srv.stop()
        self.failed.pop(lang, None)
        return f"{lang}: will start again on next use."

    def stop(self) -> None:
        for srv in self.servers.values():
            srv.stop()
        self.servers.clear()

    # -- high-level operations (positions are 1-based for humans and models) --------------------
    @staticmethod
    def _position(path: Path, line: int, column: int | None, symbol: str | None) -> dict:
        lines = path.read_text("utf-8", errors="replace").splitlines()
        if not 1 <= line <= max(1, len(lines)):
            raise LspError(f"Line {line} is outside the file ({len(lines)} lines)")
        text = lines[line - 1] if lines else ""
        if symbol:
            col = text.find(symbol)
            if col < 0:
                raise LspError(f"'{symbol}' does not occur on line {line}: {text.strip()[:120]}")
        else:
            col = max(0, (column or 1) - 1)
        # LSP columns are UTF-16 code units
        return {"line": line - 1, "character": len(text[:col].encode("utf-16-le")) // 2}

    def _loc(self, loc: dict) -> str:
        uri = loc.get("uri") or loc.get("targetUri", "")
        rng = loc.get("range") or loc.get("targetSelectionRange") or loc.get("targetRange") or {}
        path = uri_to_path(uri)
        try:
            rel = path.resolve().relative_to(self.root).as_posix()
            text = path.read_text("utf-8", errors="replace").splitlines()[rng.get("start", {}).get("line", 0)].strip()
        except (ValueError, OSError, IndexError):
            rel, text = str(path), ""
        start = rng.get("start", {})
        return f"{rel}:{start.get('line', 0) + 1}:{start.get('character', 0) + 1}: {text[:160]}"

    def diagnostics(self, path: Path, timeout: float = 8) -> list[dict]:
        srv = self.server_for(path)
        uri = srv.sync(path)
        return srv.wait_diagnostics(uri, timeout)

    def format_diagnostics(self, path: Path, diags: list[dict], min_severity: int = 4) -> str:
        rel = path.resolve().relative_to(self.root).as_posix()
        rows = [f"{rel}:{d['range']['start']['line'] + 1}:{d['range']['start']['character'] + 1}: "
                f"{SEVERITY.get(d.get('severity', 1), 'error')}: {d.get('message', '').strip()}"
                + (f" [{d.get('source')}{' ' + str(d['code']) if d.get('code') else ''}]" if d.get("source") else "")
                for d in diags if d.get("severity", 1) <= min_severity]
        return "\n".join(rows[:200])

    def definition(self, path: Path, line: int, column: int | None, symbol: str | None) -> str:
        srv = self.server_for(path)
        uri = srv.sync(path)
        res = srv.request("textDocument/definition", {"textDocument": {"uri": uri}, "position": self._position(path, line, column, symbol)})
        locs = res if isinstance(res, list) else [res] if res else []
        return "\n".join(self._loc(l) for l in locs) or "No definition found."

    def references(self, path: Path, line: int, column: int | None, symbol: str | None) -> str:
        srv = self.server_for(path)
        uri = srv.sync(path)
        res = srv.request("textDocument/references", {"textDocument": {"uri": uri}, "context": {"includeDeclaration": True},
                                                       "position": self._position(path, line, column, symbol)}, timeout=60)
        rows = [self._loc(l) for l in res or []]
        return "\n".join(rows[:300]) + (f"\n…({len(rows) - 300} more)" if len(rows) > 300 else "") if rows else "No references found."

    def hover(self, path: Path, line: int, column: int | None, symbol: str | None) -> str:
        srv = self.server_for(path)
        uri = srv.sync(path)
        res = srv.request("textDocument/hover", {"textDocument": {"uri": uri}, "position": self._position(path, line, column, symbol)})
        if not res:
            return "No information."
        c = res.get("contents")
        if isinstance(c, dict):
            return c.get("value", "")[:8000]
        if isinstance(c, list):
            return "\n".join(x.get("value", "") if isinstance(x, dict) else str(x) for x in c)[:8000]
        return str(c)[:8000]

    def document_symbols(self, path: Path) -> str:
        srv = self.server_for(path)
        uri = srv.sync(path)
        res = srv.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}) or []
        out: list[str] = []

        def walk(items: list, depth: int) -> None:
            for s in items:
                rng = s.get("selectionRange") or s.get("range") or s.get("location", {}).get("range", {})
                out.append(f"{'  ' * depth}{SYMBOL_KIND.get(s.get('kind'), 'symbol')} {s.get('name')}  (line {rng.get('start', {}).get('line', 0) + 1})")
                walk(s.get("children") or [], depth + 1)

        walk(res, 0)
        return "\n".join(out[:500]) or "No symbols."

    def workspace_symbols(self, query: str, any_file: Path) -> str:
        srv = self.server_for(any_file)
        srv.sync(any_file)
        res = srv.request("workspace/symbol", {"query": query}, timeout=60) or []
        rows = [f"{SYMBOL_KIND.get(s.get('kind'), 'symbol')} {s.get('name')}  {self._loc(s.get('location', {}))}" for s in res[:200]]
        return "\n".join(rows) or "No symbols found."

    def rename_edits(self, path: Path, line: int, column: int | None, symbol: str | None, new_name: str) -> dict[Path, list[dict]]:
        """The rename as {file: [TextEdit]}; the caller previews and applies."""
        srv = self.server_for(path)
        uri = srv.sync(path)
        res = srv.request("textDocument/rename", {"textDocument": {"uri": uri}, "newName": new_name,
                                                   "position": self._position(path, line, column, symbol)}, timeout=60)
        if not res:
            raise LspError("The language server returned no edits (is the position on a renameable symbol?)")
        edits: dict[Path, list[dict]] = {}
        for change in res.get("documentChanges") or []:
            if "textDocument" not in change:
                raise LspError("The rename would create, rename or delete files; do it manually")
            edits.setdefault(uri_to_path(change["textDocument"]["uri"]), []).extend(change.get("edits", []))
        for u, e in (res.get("changes") or {}).items():
            edits.setdefault(uri_to_path(u), []).extend(e)
        return edits


def apply_text_edits(text: str, edits: list[dict]) -> str:
    """Applies LSP TextEdits (UTF-16 positions) to text, last edit first."""
    lines = text.split("\n")

    def offset(pos: dict) -> int:
        line = min(pos["line"], len(lines) - 1) if lines else 0
        before = sum(len(l) + 1 for l in lines[:line])
        units = pos["character"]
        s = lines[line] if lines else ""
        col = 0
        count = 0
        while col < len(s) and count < units:
            count += 2 if ord(s[col]) > 0xFFFF else 1
            col += 1
        return before + col

    spans = sorted(((offset(e["range"]["start"]), offset(e["range"]["end"]), e.get("newText", "")) for e in edits), reverse=True)
    for start, end, new in spans:
        text = text[:start] + new + text[end:]
    return text
