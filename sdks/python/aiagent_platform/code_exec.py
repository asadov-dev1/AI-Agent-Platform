"""Command execution for ``aiagent code``.

Commands run through the user's real shell (``$SHELL``/``/bin/sh`` on
Linux and macOS; ``cmd`` or PowerShell on Windows), so pipes, redirection,
globbing, ``&&``, environment variables and arguments behave exactly as in
a terminal. There is no allowlist of programs: the safety boundary is the
user's approval (see ``coding_agent.DESTRUCTIVE``), not a sandbox. A command
runs with the user's own permissions.

* Output is streamed line by line to a callback while it is collected.
* The working directory persists between commands (``cd`` works) and is
  kept inside the project root.
* Session environment variables (``/env`` or the tool's ``env``) are added;
  the CLI's credentials and secret-looking variables are removed.
* Long-running commands can run in the background and be polled or killed.
* Timeout or cancel kills the whole process tree.
* Interactive programs are run attached to the terminal by the UI
  (``attach``); their output is then not captured.
"""
from __future__ import annotations

import collections
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

MAX_OUTPUT_CHARS = 20_000
CWD_MARK = "__AIAGENT_CWD__"
SECRET_ENV = re.compile(r"(AIAGENT_API_KEY|AIAGENT_PASSWORD|.*_TOKEN|.*_SECRET.*|.*PASSWORD.*|.*API_KEY.*)$", re.IGNORECASE)
IS_WINDOWS = os.name == "nt"


def child_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not SECRET_ENV.match(k)}
    env.update(extra or {})
    env.setdefault("PAGER", "cat")
    env.setdefault("GIT_PAGER", "cat")
    env["AIAGENT_CODE"] = "1"
    return env


def shell_argv(command: str, shell: str | None = None) -> list[str]:
    if IS_WINDOWS:
        choice = (shell or os.environ.get("AIAGENT_SHELL") or "cmd").lower()
        if "pwsh" in choice or "powershell" in choice:
            exe = shutil.which("pwsh") or shutil.which("powershell") or "powershell"
            return [exe, "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command]
        return [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/s", "/c", command]
    exe = shell or os.environ.get("AIAGENT_SHELL") or os.environ.get("SHELL") or "/bin/sh"
    if not Path(exe).exists():
        exe = "/bin/sh"
    return [exe, "-c", command]


def _popen_kwargs() -> dict:
    if IS_WINDOWS:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)}
    return {"start_new_session": True}


def kill_tree(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, check=False)
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(2)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except OSError:
            pass


@dataclass
class Background:
    id: int
    command: str
    proc: subprocess.Popen
    started: float = field(default_factory=time.time)
    buffer: collections.deque = field(default_factory=lambda: collections.deque(maxlen=4000))
    unread: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    @property
    def status(self) -> str:
        code = self.proc.poll()
        return "running" if code is None else f"exited with code {code}"


class Shell:
    def __init__(self, root: Path, cancel: threading.Event, shell: str | None = None):
        self.root = root
        self.cwd = root
        self.cancel = cancel
        self.shell = shell
        self.env: dict[str, str] = {}
        self.background: dict[int, Background] = {}
        self._bg_seq = 0

    # -- working directory -----------------------------------------------------------------
    def rel_cwd(self) -> str:
        return self.cwd.relative_to(self.root).as_posix() or "."

    def _set_cwd(self, path: str) -> str | None:
        try:
            new = Path(path).resolve()
        except OSError:
            return None
        if new != self.root and self.root not in new.parents:
            self.cwd = self.root
            return f"(working directory left the project; reset to {self.root})"
        self.cwd = new
        return None

    def _wrap(self, command: str) -> str:
        if IS_WINDOWS:
            return command
        # Report the final directory without changing the exit code.
        return f"{command}\n__aiagent_ec=$?; printf '\\n{CWD_MARK}%s\\n' \"$PWD\"; exit $__aiagent_ec"

    def _windows_cd(self, command: str) -> str | None:
        m = re.fullmatch(r"\s*cd(?:\s+/d)?\s+(.+?)\s*", command, re.IGNORECASE)
        if IS_WINDOWS and m:
            return str((self.cwd / m.group(1).strip('"')).resolve())
        return None

    # -- foreground ------------------------------------------------------------------------
    def run(self, command: str, timeout: int, on_output: Callable[[str], None] | None = None,
            stdin_text: str | None = None, env: dict[str, str] | None = None) -> str:
        target = self._windows_cd(command)
        if target is not None:
            note = self._set_cwd(target) if Path(target).is_dir() else "no such directory"
            return f"exit code {0 if note is None else 1}\n{note or ''}cwd: {self.rel_cwd()}".strip()
        proc = subprocess.Popen(
            shell_argv(self._wrap(command), self.shell), cwd=self.cwd, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
            env=child_env({**self.env, **(env or {})}), **_popen_kwargs())
        if stdin_text is not None and proc.stdin:
            def feed() -> None:
                try:
                    proc.stdin.write(stdin_text.encode("utf-8"))
                    proc.stdin.close()
                except OSError:
                    pass
            threading.Thread(target=feed, daemon=True).start()
        lines: list[str] = []
        size = [0]

        held = [0]  # blank lines are shown only once more output follows (the cwd marker adds one)

        def read() -> None:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                lines.append(line)
                size[0] += len(line)
                if on_output and not line.startswith(CWD_MARK):
                    if line == "":
                        held[0] += 1
                        continue
                    for _ in range(held[0]):
                        on_output("")
                    held[0] = 0
                    on_output(line)
                if size[0] > 5_000_000:  # keep memory bounded on runaway output
                    del lines[: len(lines) // 2]
                    size[0] = sum(len(x) for x in lines)

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        status = None
        while proc.poll() is None:
            if self.cancel.is_set():
                status = "cancelled by the user"
            elif time.monotonic() > deadline:
                status = f"timed out after {timeout}s; use background=true for long-running commands"
            if status:
                kill_tree(proc)
                break
            time.sleep(0.03)
        proc.wait()
        reader.join(3)
        note = None
        if lines and lines[-1].startswith(CWD_MARK):
            note = self._set_cwd(lines.pop()[len(CWD_MARK):])
        elif lines and len(lines) > 1 and lines[-1] == "" and lines[-2].startswith(CWD_MARK):
            note = self._set_cwd(lines[-2][len(CWD_MARK):]); del lines[-2:]
        while lines and lines[-1] == "":
            lines.pop()
        out = "\n".join(lines)
        if len(out) > MAX_OUTPUT_CHARS:
            out = f"…({len(out) - MAX_OUTPUT_CHARS} characters truncated)\n" + out[-MAX_OUTPUT_CHARS:]
        head = f"({status})" if status else f"exit code {proc.returncode}"
        cwd = f" · cwd {self.rel_cwd()}" if self.cwd != self.root else ""
        return f"{head}{cwd}\n{note + chr(10) if note else ''}{out}".rstrip()

    # -- background ------------------------------------------------------------------------
    def start_background(self, command: str, env: dict[str, str] | None = None) -> str:
        proc = subprocess.Popen(shell_argv(command, self.shell), cwd=self.cwd, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=child_env({**self.env, **(env or {})}), **_popen_kwargs())
        self._bg_seq += 1
        bg = Background(self._bg_seq, command, proc)
        self.background[bg.id] = bg

        def read() -> None:
            assert proc.stdout is not None
            for raw in iter(proc.stdout.readline, b""):
                with bg.lock:
                    bg.buffer.append(raw.decode("utf-8", errors="replace").rstrip("\r\n"))
                    bg.unread += 1

        threading.Thread(target=read, daemon=True).start()
        time.sleep(0.5)
        return f"Started background process {bg.id} (pid {proc.pid}): {command}\n{self.read_background(bg.id)}"

    def read_background(self, bg_id: int, tail: int = 200) -> str:
        bg = self.background.get(int(bg_id))
        if bg is None:
            raise KeyError(f"No background process {bg_id}")
        with bg.lock:
            n = min(bg.unread, len(bg.buffer))
            new = list(bg.buffer)[-n:] if n else []
            bg.unread = 0
        text = "\n".join(new[-tail:])
        if len(text) > MAX_OUTPUT_CHARS:
            text = text[-MAX_OUTPUT_CHARS:]
        return f"[{bg.id}] {bg.status}: {bg.command}\n{text or '(no new output)'}"

    def kill_background(self, bg_id: int) -> str:
        bg = self.background.get(int(bg_id))
        if bg is None:
            raise KeyError(f"No background process {bg_id}")
        kill_tree(bg.proc)
        return f"[{bg.id}] stopped: {bg.command}"

    def list_background(self) -> str:
        if not self.background:
            return "No background processes."
        return "\n".join(f"[{b.id}] {b.status:<22} pid {b.proc.pid:<7} {b.command}" for b in self.background.values())

    def shutdown(self) -> None:
        for bg in self.background.values():
            kill_tree(bg.proc)

    # -- attached (interactive) --------------------------------------------------------------
    def attach(self, command: str) -> int:
        """Runs a command connected to the real terminal (editors, REPLs,
        prompts). The caller must have released the screen."""
        try:
            return subprocess.call(shell_argv(command, self.shell), cwd=self.cwd,
                                   env=child_env(self.env))
        except KeyboardInterrupt:
            return 130


def platform_name() -> str:
    return {"win32": "Windows", "darwin": "macOS"}.get(sys.platform, "Linux" if sys.platform.startswith("linux") else sys.platform)
