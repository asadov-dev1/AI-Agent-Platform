"""Full-screen terminal interface for ``aiagent code`` (curses).

The UI thread owns the screen and the keyboard. Each submitted prompt or
slash command runs on a worker thread; the agent reports progress through
events (queued to the UI thread) and asks approvals by posting a request
the UI answers. Ctrl-C/Esc cancels the running step (the agent checks a
cancel flag between stream chunks and tools, and kills a running command).
``curses.wrapper`` restores the terminal on every exit path, including
crashes. On Windows, curses comes from the ``windows-curses`` package.
"""
from __future__ import annotations

import curses
import queue
import textwrap
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from .code_app import Commands, describe_error
from .coding_agent import Cancelled, CodingAgent

THEMES = {
    # role -> (foreground, attribute)
    "dark": {"user": ("cyan", "bold"), "tool": ("magenta", ""), "add": ("green", ""), "del": ("red", ""),
             "hunk": ("cyan", ""), "warn": ("yellow", "bold"), "err": ("red", "bold"), "dim": ("default", "dim"),
             "prompt": ("cyan", "bold"), "bar": ("black/cyan", "bold")},
    "light": {"user": ("blue", "bold"), "tool": ("magenta", ""), "add": ("green", ""), "del": ("red", ""),
              "hunk": ("blue", ""), "warn": ("red", ""), "err": ("red", "bold"), "dim": ("default", "dim"),
              "prompt": ("blue", "bold"), "bar": ("white/blue", "bold")},
    "contrast": {"user": ("yellow", "bold"), "tool": ("cyan", "bold"), "add": ("green", "bold"), "del": ("red", "bold"),
                 "hunk": ("cyan", "bold"), "warn": ("yellow", "bold"), "err": ("red", "bold"), "dim": ("white", ""),
                 "prompt": ("yellow", "bold"), "bar": ("black/yellow", "bold")},
    "mono": {k: ("default", a) for k, a in (("user", "bold"), ("tool", ""), ("add", "bold"), ("del", "dim"), ("hunk", "underline"),
                                            ("warn", "bold"), ("err", "bold"), ("dim", "dim"), ("prompt", "bold"), ("bar", "reverse"))},
}

# colour roles -> pair numbers
USER, ASSIST, TOOL, ADD, DEL, HUNK, WARN, ERR, DIM, BAR, PROMPT = range(1, 12)
ROLE_PAIR = {"user": USER, "tool": TOOL, "add": ADD, "del": DEL, "hunk": HUNK, "warn": WARN, "err": ERR,
             "dim": DIM, "bar": BAR, "prompt": PROMPT}
ATTRS: dict[int, int] = {}


def A(pair: int) -> int:
    """Colour pair plus the theme's attribute for it."""
    return curses.color_pair(pair) | ATTRS.get(pair, 0)


@dataclass
class Entry:
    role: str
    text: str


@dataclass
class Pending:
    question: str
    answer: str | None = None
    done: threading.Event = field(default_factory=threading.Event)
    text: bool = False  # free-text answer instead of y/n/a


class TUI:
    def __init__(self, scr: Any, agent: CodingAgent, commands: Commands):
        self.scr, self.agent, self.commands = scr, agent, commands
        self.entries: list[Entry] = []
        self.events: queue.Queue = queue.Queue()
        self.buf = ""
        self.cur = 0
        self.history: list[str] = []
        self.hist_i = 0
        self.scroll = 0  # lines up from the bottom
        self.busy = False
        self.state = "ready"
        self.pending: Pending | None = None
        self.worker: threading.Thread | None = None
        self.streaming: Entry | None = None
        self.quit_armed = 0.0
        self.running = True
        self.dirty = True
        self._wrap_cache: tuple[int, int, list[tuple[str, int]]] | None = None
        agent.emit_fn = lambda kind, d: self.events.put(("event", kind, d))
        agent.out = lambda text: self.events.put(("event", "info", {"message": text}))
        agent.approvals.ask = self._ask
        agent.approvals.interactive = True
        agent.attach = self._attach_from_worker
        agent.ask_text = self._ask_text
        self.palette: list[str] | None = None  # command palette entries when open
        self.palette_i = 0
        self.palette_filter = ""
        self.output_entry: Entry | None = None
        self.plan_entry: Entry | None = None
        self.theme = "dark"
        commands.theme_changed = lambda name: self.events.put(("theme", name))

    # -- worker side -----------------------------------------------------------------------
    def _ask(self, question: str) -> str:
        p = Pending(question.strip())
        self.events.put(("ask", p))
        while not p.done.wait(0.1):
            if self.agent.cancel.is_set():
                return "n"
        return p.answer or "n"

    def _ask_text(self, question: str) -> str:
        p = Pending(question.strip(), text=True)
        self.events.put(("ask", p))
        while not p.done.wait(0.1):
            if self.agent.cancel.is_set():
                return ""
        return p.answer or ""

    def _attach_from_worker(self, command: str) -> int:
        box: dict = {}
        done = threading.Event()
        self.events.put(("attach", command, box, done))
        while not done.wait(0.1):
            if self.agent.cancel.is_set():
                return 130
        return box.get("code", 1)

    def attach_now(self, command: str) -> int:
        """UI thread only: give the terminal to a program, then take it back."""
        curses.def_prog_mode()
        curses.endwin()
        print(f"\n$ {command}   (aiagent code: the program has the terminal; it returns here when it exits)\n", flush=True)
        code = self.agent.ws.shell.attach(command)
        try:
            input(f"\n[exit code {code}] press Enter to return to aiagent code…")
        except (EOFError, KeyboardInterrupt):
            pass
        curses.reset_prog_mode()
        self.scr.clear()
        self.dirty = True
        return code

    def _work(self, text: str) -> None:
        try:
            if text.startswith("/"):
                result = self.commands.handle(text)
                if result is None:
                    self.events.put(("quit",))
                    return
                if not result.startswith("__TURN__:"):
                    self.events.put(("event", "result", {"text": result, "diff": text.startswith("/diff")}))
                    return
                text = result[len("__TURN__:"):]
            self.agent.turn(text)
        except Cancelled:
            self.events.put(("event", "warning", {"message": "Cancelled. Files already changed stay changed (/undo reverts them)."}))
        except Exception as exc:  # noqa: BLE001 - the session survives API and network errors
            self.events.put(("event", "error", {"message": describe_error(exc)}))
        finally:
            self.events.put(("idle",))

    # -- event handling (UI thread) -----------------------------------------------------------
    def add(self, role: str, text: str) -> None:
        self.entries.append(Entry(role, text))
        self._wrap_cache = None
        self.dirty = True

    def on_event(self, kind: str, d: dict) -> None:
        if kind == "text_delta":
            if self.streaming is None:
                self.streaming = Entry("assistant", "")
                self.entries.append(self.streaming)
            self.streaming.text += d["text"]
            self.state = "responding"
        elif kind == "text_reset":
            if self.streaming is not None:
                self.streaming.text = ""
            self.add("warn", "model failed over; retrying with the next model")
        elif kind == "text_end":
            if self.streaming is None and d.get("text"):
                self.add("assistant", d["text"])
            self.streaming = None
        elif kind == "tool":
            self.streaming = None
            self.add("tool", f"› {d['label']}")
            self.state = f"tool: {d['name']}"
        elif kind == "output":
            if self.output_entry is None:
                self.output_entry = Entry("output", "")
                self.entries.append(self.output_entry)
            lines = (self.output_entry.text + "\n" + d["line"]).lstrip("\n").split("\n")
            self.output_entry.text = "\n".join(lines[-40:])  # live tail; the model gets the full output
        elif kind == "tool_done":
            self.output_entry = None
            self.add("dim", f"  {d.get('summary', '')}")
        elif kind == "plan":
            text = "Plan\n" + "\n".join(f"{'✔' if st['status'] == 'done' else '▶' if st['status'] == 'in_progress' else '○'} {st['step']}"
                                        for st in d["steps"])
            if self.plan_entry is not None and self.plan_entry in self.entries:
                self.entries.remove(self.plan_entry)
            self.plan_entry = Entry("plan", text)
            self.entries.append(self.plan_entry)
            self.streaming = None
        elif kind == "subagent":
            self.add("dim", f"⇉ sub {d['index']}: {d['message']}")
        elif kind == "tool_error":
            self.add("error", f"✗ {d['message']}")
        elif kind == "diff":
            self.streaming = None
            self.add("tool", f"✎ {d['action']} {d['path']}")
            self.add("diff", d["diff"] or "(no textual difference)")
        elif kind == "changed":
            self.add("dim", f"applied change #{d['id']} to {d['path']}")
        elif kind == "proposal":
            self.streaming = None
            self.add("tool", "proposal: " + ", ".join(d.get("files") or []))
            self.add("diff", d.get("diff") or "(no textual difference)")
        elif kind == "proposal_cleared":
            self.add("dim", "proposal discarded")
        elif kind == "checks":
            for c in d.get("checks") or []:
                self.add("dim", f"✓ {c['name']} ({c['kind']}): {c['command']}")
        elif kind == "memory":
            self.add("dim", f"saved project knowledge [{d.get('memory_kind')}] {d.get('text', '')[:160]}")
        elif kind == "command":
            self.streaming = None
            self.output_entry = None
            where = f"  (in {d['cwd']})" if d.get("cwd") not in (None, ".") else ""
            mode = f"  [{d['mode']}]" if d.get("mode") else ""
            self.add("tool", f"$ {d['command']}{where}{mode}" + ("   [destructive]" if d.get("destructive") else ""))
        elif kind == "running":
            self.state = "running command"
        elif kind == "usage":
            pass
        elif kind == "result":
            self.add("diff" if d.get("diff") else "result", d["text"])
        elif kind in ("info", "warning", "error"):
            self.add({"info": "dim", "warning": "warn", "error": "error"}[kind], d["message"])
        self._wrap_cache = None
        self.dirty = True

    def drain(self) -> None:
        while True:
            try:
                item = self.events.get_nowait()
            except queue.Empty:
                return
            if item[0] == "event":
                self.on_event(item[1], item[2])
            elif item[0] == "ask":
                self.pending = item[1]
                self.state = "waiting for approval"
                self.scroll = 0
                curses.beep()
            elif item[0] == "attach":
                _, command, box, done = item
                box["code"] = self.attach_now(command)
                done.set()
            elif item[0] == "theme":
                self.theme = item[1]
                _init_colors(self.theme)
                self.scr.clear()
            elif item[0] == "idle":
                self.busy, self.state, self.streaming = False, "ready", None
                self.output_entry = None
            elif item[0] == "quit":
                self.running = False
            self.dirty = True

    # -- input -------------------------------------------------------------------------------
    def submit(self) -> None:
        text = self.buf.strip()
        if not text:
            return
        if self.busy:
            self.add("warn", "Still working — wait, or press Esc / Ctrl-C to cancel.")
            return
        self.history.append(text)
        self.hist_i = len(self.history)
        self.buf, self.cur, self.scroll = "", 0, 0
        if text in ("/exit", "/quit", "/q"):
            self.running = False
            return
        if text.startswith("!"):
            command = text[1:].strip()
            self.add("tool", f"$ {command}  [your terminal]")
            code = self.attach_now(command)
            self.add("dim", f"  exit code {code}")
            self.agent.messages.append({"role": "user", "content": f"(I ran `{command}` in my terminal; exit code {code}.)"})
            self.agent.messages.append({"role": "assistant", "content": "Noted."})
            return
        self.add("user", text)
        self.busy, self.state = True, "thinking"
        self.worker = threading.Thread(target=self._work, args=(text,), daemon=True)
        self.worker.start()

    def cancel(self) -> None:
        if self.busy:
            self.agent.cancel.set()
            if self.pending:
                self.answer("n")
            self.state = "cancelling"
            self.dirty = True

    def answer(self, a: str) -> None:
        p, self.pending = self.pending, None
        if p:
            p.answer = a
            self.add("dim", f"{p.question.splitlines()[-1][:80]} → {({'y': 'yes', 'a': 'always', 'n': 'no'}[a])}")
            p.done.set()
            self.state = "working"

    def insert(self, s: str) -> None:
        self.buf = self.buf[:self.cur] + s + self.buf[self.cur:]
        self.cur += len(s)

    def key(self, k: Any) -> None:
        self.dirty = True
        if self.palette is not None:
            self._palette_key(k)
            return
        if self.pending is not None and self.pending.text:
            if k == "\r" or k == curses.KEY_ENTER:
                p, self.pending = self.pending, None
                p.answer = self.buf
                self.add("user", self.buf or "(no answer)")
                self.buf, self.cur = "", 0
                p.done.set()
                self.state = "working"
                return
            if k in ("\x03", "\x1b"):
                p, self.pending = self.pending, None
                p.answer = ""
                p.done.set()
                return
            # otherwise fall through to normal editing
        elif self.pending is not None:
            if isinstance(k, str) and k.lower() in ("y", "n", "a"):
                if k.lower() == "a" and "[a]lways" not in self.pending.question:
                    return
                self.answer(k.lower())
            elif k in ("\x03", "\x1b"):
                self.answer("n")
            elif k == curses.KEY_RESIZE:
                self._resize()
            elif k in (curses.KEY_PPAGE, curses.KEY_NPAGE):
                self._page(k)
            return
        if k == curses.KEY_RESIZE:
            self._resize()
        elif k == "\x03":  # Ctrl-C
            if self.busy:
                self.cancel()
            elif self.buf:
                self.buf, self.cur = "", 0
            elif time.monotonic() - self.quit_armed < 2:
                self.running = False
            else:
                self.quit_armed = time.monotonic()
                self.add("dim", "Press Ctrl-C again (or Ctrl-D) to quit.")
        elif k == "\x04":  # Ctrl-D
            if not self.buf:
                self.running = False
            elif self.cur < len(self.buf):
                self.buf = self.buf[:self.cur] + self.buf[self.cur + 1:]
        elif k == "\x1b":
            self.scr.nodelay(True)
            nxt = self.scr.getch()
            self.scr.nodelay(False)
            if nxt in (10, 13):  # Alt+Enter
                self.insert("\n")
            elif nxt == -1:
                self.cancel()
        elif k == "\r" or k == curses.KEY_ENTER:
            if self.buf[:self.cur].endswith("\\"):
                self.buf = self.buf[:self.cur - 1] + "\n" + self.buf[self.cur:]
            else:
                self.submit()
        elif k == "\n":  # Ctrl-J
            self.insert("\n")
        elif k in (curses.KEY_BACKSPACE, "\x7f", "\b", "\x08"):
            if self.cur:
                self.buf = self.buf[:self.cur - 1] + self.buf[self.cur:]
                self.cur -= 1
        elif k == curses.KEY_DC:
            self.buf = self.buf[:self.cur] + self.buf[self.cur + 1:]
        elif k == curses.KEY_LEFT:
            self.cur = max(0, self.cur - 1)
        elif k == curses.KEY_RIGHT:
            self.cur = min(len(self.buf), self.cur + 1)
        elif k in (curses.KEY_HOME, "\x01"):
            self.cur = self.buf.rfind("\n", 0, self.cur) + 1
        elif k in (curses.KEY_END, "\x05"):
            end = self.buf.find("\n", self.cur)
            self.cur = len(self.buf) if end < 0 else end
        elif k == "\x15":  # Ctrl-U
            self.buf, self.cur = self.buf[self.cur:], 0
        elif k == "\x17":  # Ctrl-W
            left = self.buf[:self.cur].rstrip()
            cut = max(left.rfind(" "), left.rfind("\n")) + 1
            self.buf, self.cur = self.buf[:cut] + self.buf[self.cur:], cut
        elif k == "\x0c":  # Ctrl-L
            self.scr.clear()
        elif k == "\x10":  # Ctrl-P: command palette
            self.palette, self.palette_i, self.palette_filter = self.commands.names(), 0, ""
        elif k == curses.KEY_UP:
            if "\n" in self.buf:
                self._line_move(-1)
            elif self.history and self.hist_i > 0:
                self.hist_i -= 1
                self.buf = self.history[self.hist_i]; self.cur = len(self.buf)
        elif k == curses.KEY_DOWN:
            if "\n" in self.buf:
                self._line_move(1)
            elif self.hist_i < len(self.history):
                self.hist_i += 1
                self.buf = self.history[self.hist_i] if self.hist_i < len(self.history) else ""
                self.cur = len(self.buf)
        elif k in (curses.KEY_PPAGE, curses.KEY_NPAGE):
            self._page(k)
        elif k == "\t":
            self._complete()
        elif isinstance(k, str) and (k.isprintable() or k == " "):
            self.insert(k)

    def _complete(self) -> None:
        left = self.buf[:self.cur]
        if left.startswith("/") and " " not in left:
            options = [c for c in self.commands.names() if c.startswith(left)]
            token, replace_from = left, 0
        else:
            m = __import__("re").search(r"@([\w./\\-]*)$", left)
            if not m:
                return
            token, replace_from = m.group(1), m.start(1)
            base = self.agent.ws.root
            options = []
            for p in self.agent.ws.walk(base, limit=20000):
                rel = self.agent.ws.rel(p)
                if rel.startswith(token) or (token and p.name.startswith(token)):
                    options.append(rel)
                if len(options) > 200:
                    break
        if not options:
            return
        common = options[0]
        for o in options[1:]:
            while not o.startswith(common):
                common = common[:-1]
        choice = options[0] + " " if len(options) == 1 else common
        if len(options) > 1 and len(common) <= len(token):
            self.add("dim", "  ".join(options[:40]) + (" …" if len(options) > 40 else ""))
            return
        self.buf = self.buf[:replace_from] + choice + self.buf[self.cur:]
        self.cur = replace_from + len(choice)

    def _palette_items(self) -> list[str]:
        f = self.palette_filter.lower()
        return [c for c in (self.palette or []) if f in c.lower()]

    def _palette_key(self, k: Any) -> None:
        items = self._palette_items()
        if k in ("\x1b", "\x03", "\x10"):
            self.palette = None
        elif k == curses.KEY_UP:
            self.palette_i = max(0, self.palette_i - 1)
        elif k == curses.KEY_DOWN:
            self.palette_i = min(len(items) - 1, self.palette_i + 1)
        elif k == "\r" or k == curses.KEY_ENTER:
            if items:
                self.buf = items[min(self.palette_i, len(items) - 1)] + " "
                self.cur = len(self.buf)
            self.palette = None
        elif k in (curses.KEY_BACKSPACE, "\x7f", "\b"):
            self.palette_filter = self.palette_filter[:-1]; self.palette_i = 0
        elif isinstance(k, str) and k.isprintable():
            self.palette_filter += k; self.palette_i = 0
        elif k == curses.KEY_RESIZE:
            self._resize()

    def _line_move(self, step: int) -> None:
        start = self.buf.rfind("\n", 0, self.cur) + 1
        col = self.cur - start
        if step < 0:
            if start == 0:
                return
            prev = self.buf.rfind("\n", 0, start - 1) + 1
            self.cur = min(prev + col, start - 1)
        else:
            nxt = self.buf.find("\n", self.cur)
            if nxt < 0:
                return
            end = self.buf.find("\n", nxt + 1)
            self.cur = min(nxt + 1 + col, len(self.buf) if end < 0 else end)

    def _page(self, k: int) -> None:
        h = max(1, self.scr.getmaxyx()[0] - 6)
        self.scroll = self.scroll + h if k == curses.KEY_PPAGE else max(0, self.scroll - h)

    def _resize(self) -> None:
        curses.update_lines_cols()
        self._wrap_cache = None
        self.scr.clear()

    # -- drawing -----------------------------------------------------------------------------
    def _lines(self, width: int) -> list[tuple[str, int]]:
        key = (width, len(self.entries) + (len(self.streaming.text) if self.streaming else 0))
        if self._wrap_cache and self._wrap_cache[:2] == key:
            return self._wrap_cache[2]
        out: list[tuple[str, int]] = []
        for e in self.entries:
            prefix = {"user": "› ", "assistant": "", "result": "", "output": "  │ ", "diff": "  ", "plan": "  "}.get(e.role, "  ")
            for raw in (e.text or "").splitlines() or [""]:
                attr = self._attr(e.role, raw)
                chunks = textwrap.wrap(raw.expandtabs(4), max(10, width - len(prefix) - 1), replace_whitespace=False,
                                       drop_whitespace=False, break_long_words=True) or [""]
                for i, c in enumerate(chunks):
                    out.append(((prefix if i == 0 or e.role != "user" else "  ") + c, attr))
            if e.role in ("assistant", "result", "user", "plan"):
                out.append(("", 0))
        self._wrap_cache = (*key, out)
        return out

    def _attr(self, role: str, line: str) -> int:
        if role == "user":
            return A(USER)
        if role == "diff":
            if line.startswith("+") and not line.startswith("+++"):
                return A(ADD)
            if line.startswith("-") and not line.startswith("---"):
                return A(DEL)
            if line.startswith("@@"):
                return A(HUNK)
            return A(DIM)
        if role == "plan":
            return A(PROMPT)
        return {"tool": A(TOOL), "output": A(DIM), "dim": A(DIM), "warn": A(WARN), "error": A(ERR)}.get(role, 0)

    def _put(self, y: int, x: int, text: str, attr: int = 0) -> None:
        h, w = self.scr.getmaxyx()
        if 0 <= y < h and x < w:
            try:
                self.scr.addnstr(y, x, text, max(0, w - x - (1 if y == h - 1 else 0)), attr)
            except curses.error:
                pass

    def draw(self) -> None:
        scr = self.scr
        h, w = scr.getmaxyx()
        scr.erase()
        if h < 8 or w < 30:
            self._put(0, 0, "Terminal too small")
            scr.refresh()
            return
        a = self.agent
        # status bar
        spin = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"[int(time.monotonic() * 10) % 10] if self.busy else "●"
        left = f" aiagent code │ {a.ws.root.name} │ {a.model or a.served_model or 'default model'} │ {a.title or 'new session'}"
        right = f"{spin} {self.state} │ {a.tokens['total_tokens']:,} tok │ {len(a.ws.changes)} chg "
        bar = left[: max(0, w - len(right) - 1)].ljust(w - len(right)) + right
        self._put(0, 0, bar[:w], A(BAR))

        # input area
        width = w - 3
        in_lines: list[str] = []
        cursor_yx = (0, 0)
        pos = 0
        for li, line in enumerate(self.buf.split("\n")):
            parts = [line[i:i + width] for i in range(0, len(line), width)] or [""]
            for pi, part in enumerate(parts):
                seg_start = pos + pi * width
                if seg_start <= self.cur <= seg_start + len(part) and (self.cur < seg_start + width or pi == len(parts) - 1):
                    cursor_yx = (len(in_lines), self.cur - seg_start)
                in_lines.append(part)
            pos += len(line) + 1
        max_in = min(8, max(1, h // 3))
        first = max(0, cursor_yx[0] - max_in + 1)
        shown = in_lines[first:first + max_in]
        if self.pending:
            q = self.pending.question.splitlines()
            panel = [l.strip()[: w - 3] for l in q][-6:]
            box_h = len(panel) + 2
        else:
            panel, box_h = [], 0
        input_top = h - len(shown) - 1
        if self.pending and self.pending.text:
            help_line = "Type your answer · Enter send · Esc skip"
        elif self.pending:
            help_line = "y yes · n no · a always this session · Esc/Ctrl-C no"
        else:
            help_line = (f"cwd {a.ws.shell.rel_cwd()} · " if a.ws.shell.cwd != a.ws.root else "") + \
                "Enter send · Alt+Enter newline · Tab complete · Ctrl+P palette · Esc cancel · !cmd shell · /help"
        self._put(h - 1, 0, help_line[: w - 1], A(DIM))
        for i, part in enumerate(shown):
            self._put(input_top + i, 0, ("› " if i + first == 0 else "  "), A(PROMPT))
            self._put(input_top + i, 2, part)
        self._put(input_top - 1, 0, "─" * (w - 1), A(DIM))

        # approval panel
        top = input_top - 1 - box_h
        if self.pending:
            title = " Question " if self.pending.text else " Approval needed "
            self._put(top, 0, title.center(w - 1, "━"), A(WARN))
            for i, l in enumerate(panel):
                self._put(top + 1 + i, 1, l, A(WARN))
            self._put(top + box_h - 1, 0, "━" * (w - 1), A(WARN))

        # transcript
        area = top - 1
        lines = self._lines(w)
        self.scroll = min(self.scroll, max(0, len(lines) - area))
        end = len(lines) - self.scroll
        view = lines[max(0, end - area):end]
        for i, (text, attr) in enumerate(view):
            self._put(1 + i, 0, text, attr)
        if self.scroll:
            self._put(1, w - 18, f" ↑ {self.scroll} lines up ", A(BAR))
        if not self.entries:
            intro = ["aiagent code — a coding agent in your terminal, on your platform's models.",
                     f"Project: {a.ws.root}",
                     "Describe a task. File changes and commands are shown and need your approval.",
                     "/help lists commands; /sessions and /resume reopen earlier work."]
            for i, t in enumerate(intro):
                self._put(2 + i, 2, t, A(DIM) if i else curses.A_BOLD)

        if self.palette is not None:
            items = self._palette_items()
            ph = min(len(items) + 3, h - 4)
            pw = min(60, w - 4)
            y0, x0 = 2, (w - pw) // 2
            self._put(y0, x0, f" Commands: {self.palette_filter}_ ".ljust(pw, "─"), A(BAR))
            start = max(0, self.palette_i - (ph - 4))
            for i, item in enumerate(items[start:start + ph - 3]):
                sel = start + i == self.palette_i
                self._put(y0 + 1 + i, x0, f" {item} ".ljust(pw), curses.A_REVERSE if sel else A(PROMPT))
            self._put(y0 + min(len(items), ph - 3) + 1, x0, " ↑↓ choose · Enter insert · Esc close ".ljust(pw, "─"), A(DIM))
        if self.pending and not self.pending.text or self.palette is not None:
            curses.curs_set(0)
        else:
            try:
                curses.curs_set(1)
            except curses.error:
                pass
            scr.move(min(h - 2, input_top + cursor_yx[0] - first), min(w - 1, 2 + cursor_yx[1]))
        scr.refresh()
        self.dirty = False

    def loop(self) -> None:
        self.scr.timeout(80)
        last_spin = 0.0
        while self.running:
            self.drain()
            if self.dirty or (self.busy and time.monotonic() - last_spin > 0.1):
                self.draw()
                last_spin = time.monotonic()
            try:
                k = self.scr.get_wch()
            except curses.error:
                continue
            except KeyboardInterrupt:
                k = "\x03"
            self.key(k)
        if self.busy:
            self.agent.cancel.set()
            if self.pending:
                self.answer("n")
            if self.worker:
                self.worker.join(5)


_COLORS = {"default": -1, "black": 0, "red": 1, "green": 2, "yellow": 3, "blue": 4, "magenta": 5, "cyan": 6, "white": 7}
_ATTR = {"": 0, "bold": "A_BOLD", "dim": "A_DIM", "underline": "A_UNDERLINE", "reverse": "A_REVERSE"}


def _init_colors(theme: str = "dark") -> None:
    spec = THEMES.get(theme, THEMES["dark"])
    has = curses.has_colors()
    if has:
        try:
            curses.start_color()
        except curses.error:
            has = False
    bg = -1
    if has:
        try:
            curses.use_default_colors()
        except curses.error:
            bg = curses.COLOR_BLACK
    for role, (color, attr) in spec.items():
        pair = ROLE_PAIR[role]
        ATTRS[pair] = getattr(curses, _ATTR[attr]) if _ATTR[attr] else 0
        if not has:
            continue
        fg_name, _, bg_name = color.partition("/")
        fg, pbg = _COLORS.get(fg_name, -1), _COLORS.get(bg_name, bg) if bg_name else bg
        if fg == -1 and pbg != -1 and bg == curses.COLOR_BLACK:
            fg = curses.COLOR_WHITE
        try:
            curses.init_pair(pair, fg if fg != -1 or bg == -1 else curses.COLOR_WHITE, pbg)
        except curses.error:
            pass
    if not has:
        ATTRS[BAR] = curses.A_REVERSE


def run_tui(agent: CodingAgent, commands: Commands, theme: str = "dark") -> int:
    import os

    os.environ.setdefault("ESCDELAY", "25")  # Esc responds immediately

    def main(scr: Any) -> None:
        curses.raw()  # Ctrl-C reaches us as a key, not SIGINT
        curses.nonl()  # Enter = "\r", Ctrl-J = "\n"
        scr.keypad(True)
        _init_colors(theme)
        ui = TUI(scr, agent, commands)
        ui.theme = theme
        if agent.ext is not None:
            for note in agent.ext.notes:
                ui.add("warn", note)
        if len(agent.messages) > 1:
            ui.add("dim", f"Resumed session {agent.session_id[:12]}: {agent.title or ''}")
            for m in agent.messages[1:]:
                if m.get("role") == "user" and m.get("content"):
                    ui.add("user", m["content"])
                elif m.get("role") == "assistant" and m.get("content"):
                    ui.add("assistant", m["content"])
        ui.loop()

    try:
        curses.wrapper(main)
    finally:
        commands.save()
    t = agent.tokens["total_tokens"]
    print(f"Session {agent.session_id[:12]} saved · {t:,} tokens · {len(agent.ws.changes)} change(s). "
          f"Resume with: aiagent code --resume {agent.session_id[:12]}")
    return 0
