"""Static extraction of symbols, imports and call references.

Python is parsed with ``ast`` (exact). JavaScript/TypeScript use
conservative line-based patterns: good enough to locate definitions and
imports, but references are name-based and therefore *approximate* --
callers found for a common name may include unrelated functions of the
same name. The API and tools say so.
"""
import ast
import re
from dataclasses import dataclass, field

MAX_REFS_PER_FILE = 4000
_MAX_LINE_CHARS = 1000


@dataclass
class Symbol:
    name: str
    qualname: str
    kind: str  # class | function | method
    line: int
    end_line: int
    signature: str = ""
    doc: str = ""


@dataclass
class Import:
    module: str  # python: dotted ("." prefixed when relative); js: the specifier
    names: list[str]
    line: int


@dataclass
class Ref:
    name: str
    line: int
    container: str  # qualname of the enclosing symbol, "" at module level


@dataclass
class Parsed:
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[Import] = field(default_factory=list)
    refs: list[Ref] = field(default_factory=list)
    syntax_error: str | None = None


def _py_signature(node: ast.AST) -> str:
    if isinstance(node, ast.ClassDef):
        bases = ", ".join(ast.unparse(b) for b in node.bases)
        return f"class {node.name}({bases})" if bases else f"class {node.name}"
    prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
    args = ast.unparse(node.args)  # type: ignore[attr-defined]
    ret = f" -> {ast.unparse(node.returns)}" if getattr(node, "returns", None) else ""
    return f"{prefix} {node.name}({args}){ret}"[:300]  # type: ignore[attr-defined]


def parse_python(source: str) -> Parsed:
    parsed = Parsed()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError) as exc:
        parsed.syntax_error = f"{type(exc).__name__}: {exc}"[:200]
        return parsed

    def walk(node: ast.AST, scope: list[str], in_class: bool) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                qual = ".".join([*scope, child.name])
                kind = "class" if isinstance(child, ast.ClassDef) else "method" if in_class else "function"
                doc = (ast.get_docstring(child) or "").strip().split("\n")[0][:200]
                parsed.symbols.append(
                    Symbol(child.name, qual, kind, child.lineno, child.end_lineno or child.lineno,
                           _py_signature(child), doc)
                )
                walk(child, [*scope, child.name], isinstance(child, ast.ClassDef))
            else:
                if isinstance(child, ast.Import):
                    for alias in child.names:
                        parsed.imports.append(Import(alias.name, [], child.lineno))
                elif isinstance(child, ast.ImportFrom):
                    module = "." * child.level + (child.module or "")
                    parsed.imports.append(Import(module, [a.name for a in child.names], child.lineno))
                elif isinstance(child, ast.Call) and len(parsed.refs) < MAX_REFS_PER_FILE:
                    func = child.func
                    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else None
                    if name:
                        parsed.refs.append(Ref(name, child.lineno, ".".join(scope)))
                walk(child, scope, in_class and not isinstance(child, ast.Lambda))

    walk(tree, [], False)
    return parsed


_JS_FUNC = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*(\([^)]*\))?")
_JS_CLASS = re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
_JS_ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::[^=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*(?::[^=]+)?=>")
_JS_METHOD = re.compile(r"^\s{2,}(?:(?:public|private|protected|static|async|get|set)\s+)*([A-Za-z_$][\w$]*)\s*\([^)]*\)\s*(?::\s*[^{]+)?\{")
_JS_INTERFACE = re.compile(r"^\s*(?:export\s+)?(?:interface|type|enum)\s+([A-Za-z_$][\w$]*)")
_JS_IMPORT = re.compile(r"""^\s*(?:import|export)\s+(?:[^'"]*?\s+from\s+)?['"]([^'"]+)['"]""")
_JS_REQUIRE = re.compile(r"""require\(\s*['"]([^'"]+)['"]\s*\)""")
_JS_CALL = re.compile(r"(?<![\w$.])([A-Za-z_$][\w$]*)\s*\(|\.([A-Za-z_$][\w$]*)\s*\(")
_JS_KEYWORDS = frozenset({
    "if", "for", "while", "switch", "catch", "function", "return", "typeof", "new", "await",
    "async", "import", "require", "super", "constructor", "else", "do", "case", "throw", "void",
})


def parse_javascript(source: str) -> Parsed:
    parsed = Parsed()
    lines = source.splitlines()
    open_class: tuple[str, int] | None = None  # (name, indent)
    for number, line in enumerate(lines, 1):
        line = line[:_MAX_LINE_CHARS]  # bounds regex work on minified bundles
        stripped = line.strip()
        if not stripped or stripped.startswith(("//", "*", "/*")):
            continue
        indent = len(line) - len(line.lstrip())
        if open_class and indent <= open_class[1] and not stripped.startswith("}"):
            open_class = None
        match = _JS_CLASS.match(line)
        if match:
            parsed.symbols.append(Symbol(match[1], match[1], "class", number, number, f"class {match[1]}"))
            open_class = (match[1], indent)
            continue
        is_def = False
        match = _JS_FUNC.match(line) or _JS_ARROW.match(line)
        if match:
            is_def = True
            parsed.symbols.append(
                Symbol(match[1], match[1], "function", number, number, stripped[:200])
            )
        elif _JS_INTERFACE.match(line):
            name = _JS_INTERFACE.match(line)[1]  # type: ignore[index]
            parsed.symbols.append(Symbol(name, name, "class", number, number, stripped[:200]))
        elif open_class:
            method = _JS_METHOD.match(line)
            if method and method[1] not in _JS_KEYWORDS:
                is_def = True
                parsed.symbols.append(
                    Symbol(method[1], f"{open_class[0]}.{method[1]}", "method", number, number, stripped[:200])
                )
        imp = _JS_IMPORT.match(line)
        if imp:
            parsed.imports.append(Import(imp[1], [], number))
        for req in _JS_REQUIRE.finditer(line):
            parsed.imports.append(Import(req[1], [], number))
        if not is_def and len(parsed.refs) < MAX_REFS_PER_FILE:
            for call in _JS_CALL.finditer(line):
                name = call[1] or call[2]
                if name and name not in _JS_KEYWORDS:
                    parsed.refs.append(Ref(name, number, ""))
    # End lines: a symbol runs until the next symbol at the same or lower nesting starts.
    ordered = sorted(parsed.symbols, key=lambda s: s.line)
    for index, sym in enumerate(ordered):
        sym.end_line = (ordered[index + 1].line - 1) if index + 1 < len(ordered) else max(len(lines), sym.line)
    return parsed


def parse_source(language: str | None, source: str) -> Parsed:
    if language == "python":
        return parse_python(source)
    if language in ("javascript", "typescript"):
        return parse_javascript(source)
    return Parsed()


def resolve_import(language: str | None, source_path: str, imp: Import, known: set[str]) -> str | None:
    """Maps an import to a file of the repository, or None (external)."""
    directory = source_path.rpartition("/")[0]
    if language == "python":
        module = imp.module
        level = len(module) - len(module.lstrip("."))
        dotted = module.lstrip(".")
        if level:
            base = directory.split("/") if directory else []
            base = base[: len(base) - (level - 1)] if level > 1 else base
            parts = base + (dotted.split(".") if dotted else [])
            candidates = _py_candidates(parts)
            # "from . import x" / "from .pkg import name": the names may be submodules.
            for name in imp.names:
                candidates += _py_candidates(parts + [name])
        else:
            parts = dotted.split(".")
            candidates = []
            # Try the module from the repo root and from the importing file's own tree
            # roots (src layouts).
            for prefix in ("", "src/"):
                candidates += _py_candidates((prefix.rstrip("/").split("/") if prefix else []) + parts)
        for cand in candidates:
            if cand in known:
                return cand
        return None
    if language in ("javascript", "typescript"):
        spec = imp.module
        if not spec.startswith("."):
            return None
        parts: list[str] = directory.split("/") if directory else []
        for seg in spec.split("/"):
            if seg == "..":
                if parts:
                    parts.pop()
            elif seg not in (".", ""):
                parts.append(seg)
        stem = "/".join(parts)
        exts = (".ts", ".tsx", ".js", ".jsx", ".mjs", ".cjs")
        for cand in [stem, *(stem + e for e in exts), *(f"{stem}/index{e}" for e in exts)]:
            if cand in known:
                return cand
    return None


def _py_candidates(parts: list[str]) -> list[str]:
    if not parts:
        return []
    stem = "/".join(parts)
    return [f"{stem}.py", f"{stem}/__init__.py"]


def chunk_lines(text: str, window: int = 40, overlap: int = 8, max_chunks: int = 400) -> list[tuple[int, int, str]]:
    """Overlapping line windows: (start_line, end_line, content)."""
    lines = text.splitlines()
    if not lines:
        return []
    out: list[tuple[int, int, str]] = []
    step = max(1, window - overlap)
    start = 0
    while start < len(lines) and len(out) < max_chunks:
        end = min(len(lines), start + window)
        content = "\n".join(lines[start:end]).strip()
        if content:
            out.append((start + 1, end, content))
        if end >= len(lines):
            break
        start += step
    return out
