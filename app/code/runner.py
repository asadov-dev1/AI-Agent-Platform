"""Approved execution profiles for the sandbox.

There is no free-form shell. A caller picks one of a few named profiles
and parameters; this module turns them into the interpreter code the
existing sandbox runs (``python -c`` / ``node -e``, offline, read-only
source mount, non-root, AppArmor/seccomp-confined). Parameters are
validated and embedded as JSON, never concatenated into code.
"""
import json
import re
from dataclasses import dataclass

from app.code.paths import UnsafePathError, normalize_relative
from app.core.sandbox_runtime import SANDBOX_SRC_MOUNT

PROFILES = ("python_unittest", "python_compile", "python_script", "node_script", "node_syntax")
_PATTERN_RE = re.compile(r"^[A-Za-z0-9_*?.\[\]-]{1,60}$")
_MAX_ARGS = 10


class RunProfileError(ValueError):
    pass


@dataclass(frozen=True)
class RunSpec:
    runtime: str
    command: str
    description: str


def _relative(path: str | None, default: str = ".") -> str:
    if path in (None, "", "."):
        return default
    try:
        return normalize_relative(path)
    except UnsafePathError as exc:
        raise RunProfileError(f"Invalid path: {path!r}") from exc


def _args(args: list[str] | None) -> list[str]:
    args = args or []
    if len(args) > _MAX_ARGS or any((not isinstance(a, str)) or len(a) > 200 or "\x00" in a for a in args):
        raise RunProfileError("Too many or invalid arguments")
    return args


def build_run_spec(profile: str, params: dict) -> RunSpec:
    src = SANDBOX_SRC_MOUNT
    if profile == "python_unittest":
        start = _relative(params.get("path"))
        pattern = params.get("pattern") or "test*.py"
        if not _PATTERN_RE.match(pattern):
            raise RunProfileError("Invalid test file pattern")
        payload = json.dumps({"src": src, "start": start, "pattern": pattern})
        code = (
            "import json, sys, unittest\n"
            "sys.dont_write_bytecode = True\n"
            f"p = json.loads({payload!r})\n"
            "sys.path.insert(0, p['src'])\n"
            "import os\n"
            "start = p['src'] if p['start'] == '.' else p['src'] + '/' + p['start']\n"
            "# A test directory that is a package keeps its dotted names; a plain one is its own top level.\n"
            "top = p['src'] if start == p['src'] or os.path.exists(start + '/__init__.py') else start\n"
            "suite = unittest.defaultTestLoader.discover(start, pattern=p['pattern'], top_level_dir=top)\n"
            "res = unittest.TextTestRunner(verbosity=2, stream=sys.stdout).run(suite)\n"
            "sys.exit(0 if res.wasSuccessful() and res.testsRun > 0 else 1)\n"
        )
        return RunSpec("python", code, f"python unittest discover {start} ({pattern})")
    if profile == "python_compile":
        code = (
            "import os, sys\n"
            f"root = {src!r}\n"
            "bad = 0; n = 0\n"
            "for d, ds, fs in os.walk(root):\n"
            "    ds[:] = [x for x in ds if x not in ('node_modules', '.git', '__pycache__')]\n"
            "    for f in fs:\n"
            "        if f.endswith('.py'):\n"
            "            n += 1; path = os.path.join(d, f)\n"
            "            try: compile(open(path, encoding='utf-8').read(), path, 'exec')\n"
            "            except Exception as e: bad += 1; print('FAIL', os.path.relpath(path, root), e)\n"
            "print(n, 'python files checked,', bad, 'failed')\n"
            "sys.exit(1 if bad else 0)\n"
        )
        return RunSpec("python", code, "python syntax check of every .py file")
    if profile in ("python_script", "node_script"):
        path = _relative(params.get("path"), default="")
        if not path:
            raise RunProfileError("A script path is required")
        args = _args(params.get("args"))
        payload = json.dumps({"src": src, "path": path, "args": args})
        if profile == "python_script":
            code = (
                "import json, runpy, sys\n"
                "sys.dont_write_bytecode = True\n"
                f"p = json.loads({payload!r})\n"
                "sys.path.insert(0, p['src'])\n"
                "sys.argv = [p['path']] + p['args']\n"
                "runpy.run_path(p['src'] + '/' + p['path'], run_name='__main__')\n"
            )
            return RunSpec("python", code, f"python {path}")
        code = (
            f"const p = JSON.parse({json.dumps(payload)});\n"
            "process.argv = [process.argv[0], p.src + '/' + p.path, ...p.args];\n"
            "require(p.src + '/' + p.path);\n"
        )
        return RunSpec("node", code, f"node {path}")
    if profile == "node_syntax":
        path = _relative(params.get("path"), default="")
        if not path:
            raise RunProfileError("A script path is required")
        payload = json.dumps({"src": src, "path": path})
        code = (
            "const fs = require('fs'), vm = require('vm');\n"
            f"const p = JSON.parse({json.dumps(payload)});\n"
            "const text = fs.readFileSync(p.src + '/' + p.path, 'utf8');\n"
            "if (/^\\s*(import|export)\\s/m.test(text)) { console.log('ES module syntax: not checked'); process.exit(0); }\n"
            "try { new vm.Script(text, { filename: p.path }); console.log('syntax ok'); }\n"
            "catch (e) { console.log('FAIL', e.message); process.exit(1); }\n"
        )
        return RunSpec("node", code, f"node syntax check {path}")
    raise RunProfileError(f"Unknown run profile: {profile}")
