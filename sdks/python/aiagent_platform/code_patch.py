"""Apply unified diffs (``git diff`` / ``diff -u`` format) to text.

Hunks are located by their context and removed lines, not only by the
line numbers in the header, so a patch still applies when the file moved
a little (fuzzy offset search). Whitespace at line ends is tolerated as a
second pass. A hunk that cannot be located fails the whole file: nothing
is half-applied.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class PatchError(Exception):
    pass


@dataclass
class FilePatch:
    old_path: str | None  # None = new file
    new_path: str | None  # None = deleted file
    hunks: list[list[str]] = field(default_factory=list)
    starts: list[int] = field(default_factory=list)


def _path(p: str) -> str | None:
    p = p.split("\t")[0].strip()
    if p == "/dev/null":
        return None
    if p.startswith(("a/", "b/")):
        p = p[2:]
    return p


def parse(patch: str) -> list[FilePatch]:
    files: list[FilePatch] = []
    lines = patch.replace("\r\n", "\n").split("\n")
    i = 0
    cur: FilePatch | None = None
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- ") and i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
            cur = FilePatch(_path(line[4:]), _path(lines[i + 1][4:]))
            files.append(cur)
            i += 2
            continue
        m = HUNK.match(line)
        if m and cur is not None:
            old_len = int(m.group(2) or 1)
            new_len = int(m.group(4) or 1)
            body: list[str] = []
            i += 1
            o = n = 0
            while i < len(lines) and (o < old_len or n < new_len):
                h = lines[i]
                if h.startswith("\\"):
                    i += 1
                    continue
                tag = h[:1] if h else " "
                if tag == " ":
                    o += 1; n += 1
                elif tag == "-":
                    o += 1
                elif tag == "+":
                    n += 1
                else:
                    break
                body.append(h if h else " ")
                i += 1
            cur.hunks.append(body)
            cur.starts.append(int(m.group(1)))
            continue
        i += 1
    if not files:
        raise PatchError("No file headers (--- a/x / +++ b/x) found in the patch")
    return files


def _find(src: list[str], old: list[str], hint: int, loose: bool) -> int:
    norm = (lambda s: s.rstrip()) if loose else (lambda s: s)
    target = [norm(x) for x in old]
    n = len(target)
    if n == 0:
        return min(max(hint, 0), len(src))
    order = sorted(range(0, len(src) - n + 1), key=lambda k: abs(k - hint))
    for k in order:
        if all(norm(src[k + j]) == target[j] for j in range(n)):
            return k
    return -1


def apply_file(text: str | None, fp: FilePatch) -> str | None:
    if fp.new_path is None:
        return None
    src = text.split("\n") if text else []
    trailing = bool(text) and text.endswith("\n")
    if trailing:
        src = src[:-1]
    offset = 0
    for body, start in zip(fp.hunks, fp.starts):
        old = [h[1:] for h in body if h[:1] in (" ", "-")]
        new = [h[1:] for h in body if h[:1] in (" ", "+")]
        hint = max(0, start - 1 + offset)
        pos = _find(src, old, hint, loose=False)
        if pos < 0:
            pos = _find(src, old, hint, loose=True)
        if pos < 0:
            raise PatchError(f"{fp.new_path}: hunk at line {start} does not match the file; read it again")
        src[pos:pos + len(old)] = new
        offset += len(new) - len(old)
    result = "\n".join(src)
    return result + "\n" if (trailing or text is None) and result else result
