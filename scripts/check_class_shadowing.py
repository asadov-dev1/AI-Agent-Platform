"""Find class-body annotations that name a builtin shadowed earlier in the same class.

On Python <= 3.13 annotations of methods are evaluated when the class body runs,
so after ``def list(self): ...`` an annotation ``list[str]`` resolves to the
method and the import fails ("'function' object is not subscriptable").
Python 3.14 defers annotations (PEP 649), so a 3.14 test run cannot see this;
the runtime images use 3.12. Exit 1 if any are found.

    python scripts/check_class_shadowing.py [paths...]   (default: app)
"""
import ast
import builtins
import pathlib
import sys

BUILTINS = {n for n in dir(builtins) if isinstance(getattr(builtins, n), type)}


def annotation_names(fn):
    nodes = [a.annotation for a in (*fn.args.posonlyargs, *fn.args.args, *fn.args.kwonlyargs,
                                    fn.args.vararg, fn.args.kwarg) if a is not None and a.annotation]
    if fn.returns:
        nodes.append(fn.returns)
    for n in nodes:
        for sub in ast.walk(n):
            if isinstance(sub, ast.Name):
                yield sub


def scan(path):
    tree = ast.parse(path.read_text(), str(path))
    future = any(isinstance(n, ast.ImportFrom) and n.module == "__future__"
                 and any(a.name == "annotations" for a in n.names) for n in tree.body)
    if future:
        return []
    out = []
    for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
        defined = set()
        for stmt in cls.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                for name in annotation_names(stmt):
                    if name.id in defined:
                        out.append(f"{path}:{name.lineno}: {cls.name}.{stmt.name} annotation uses '{name.id}', shadowed by an earlier member")
                if stmt.name in BUILTINS:
                    defined.add(stmt.name)
            elif isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                for t in (stmt.targets if isinstance(stmt, ast.Assign) else [stmt.target]):
                    if isinstance(t, ast.Name) and t.id in BUILTINS:
                        defined.add(t.id)
    return out


paths = [pathlib.Path(p) for p in (sys.argv[1:] or ["app"])]
found = [f for p in paths for f in (p.rglob("*.py") if p.is_dir() else [p]) for f in scan(f)]
print("\n".join(found) or "no shadowed builtin annotations")
sys.exit(1 if found else 0)
