"""Path, file-kind and secret-file rules for repository workspaces.

Every path that reaches the filesystem (from the API or from a model's
tool call) goes through ``resolve_in_root``: it must be relative, free of
``..``/NUL/backslash tricks, must not touch ``.git``, and its fully
resolved location must stay inside the workspace root (so a symlink in a
hostile repository cannot lead outside it).
"""
import fnmatch
import os
from pathlib import Path, PurePosixPath

MAX_PATH_CHARS = 400

LANGUAGES = {
    ".py": "python", ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "typescript", ".go": "go",
    ".java": "java", ".rb": "ruby", ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp",
    ".cs": "csharp", ".php": "php", ".sh": "shell", ".sql": "sql", ".md": "markdown",
    ".json": "json", ".yml": "yaml", ".yaml": "yaml", ".toml": "toml", ".html": "html",
    ".css": "css",
}

# Directories that are never indexed or listed as project source.
IGNORED_DIRS = frozenset({
    ".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build", ".next",
    ".mypy_cache", ".pytest_cache", "target", ".idea", ".tox", "coverage",
})

# Files that very likely hold credentials: never read into a model's
# context, indexed, or written by an agent.
SECRET_FILE_PATTERNS = (
    ".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "id_rsa", "id_rsa.*", "id_ed25519",
    "id_ed25519.*", "*.keystore", ".netrc", ".npmrc", ".pypirc", "credentials", "credentials.json",
    "secrets.*", "*.secret", "*.tfstate", "*.tfvars",
)
_ENV_EXAMPLE_SUFFIXES = (".example", ".sample", ".template")

# Changes to these deserve explicit attention in review and need an
# acknowledgement before commit/publish.
SENSITIVE_PATH_PATTERNS = (
    ".github/*", ".gitlab-ci.yml", ".gitlab/*", "Dockerfile*", "docker-compose*", "*/Dockerfile*",
    "*.sh", "Makefile", "package.json", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
    "requirements*.txt", "pyproject.toml", "poetry.lock", "Pipfile*", "go.mod", "go.sum",
    "*migrations/*", "alembic.ini", "*auth*", "*security*", "*permission*", "*secret*",
    "*.tf", "deploy/*", "k8s/*", ".env*",
)


class UnsafePathError(ValueError):
    pass


def normalize_relative(path: str) -> str:
    """Validates and normalises a repository-relative POSIX path."""
    if not isinstance(path, str) or not path or len(path) > MAX_PATH_CHARS:
        raise UnsafePathError("invalid path")
    if "\x00" in path or "\\" in path or path.startswith(("/", "~")):
        raise UnsafePathError("invalid path")
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise UnsafePathError("invalid path")
    if parts[0] == ".git" or ".git" in parts:
        raise UnsafePathError("the .git directory is not accessible")
    return "/".join(parts)


def resolve_in_root(root: Path, relative: str, *, must_exist: bool = False) -> Path:
    rel = normalize_relative(relative)
    root_real = Path(os.path.realpath(root))
    candidate = Path(os.path.realpath(root_real / rel))
    if candidate != root_real and root_real not in candidate.parents:
        raise UnsafePathError("path escapes the workspace")
    # No symlink components at all, even ones that stay inside the root: a
    # link into .git (or onto another file) would sidestep the rules above.
    probe = root_real
    for part in rel.split("/"):
        probe = probe / part
        if probe.is_symlink():
            raise UnsafePathError("symbolic links are not accessible")
    if must_exist and not candidate.exists():
        raise FileNotFoundError(rel)
    return candidate


def language_of(path: str) -> str | None:
    return LANGUAGES.get(PurePosixPath(path).suffix.lower())


def is_secret_file(path: str) -> bool:
    name = PurePosixPath(path).name
    if name.lower().endswith(_ENV_EXAMPLE_SUFFIXES):
        return False
    return any(fnmatch.fnmatch(name.lower(), pattern) for pattern in SECRET_FILE_PATTERNS)


def is_sensitive_path(path: str) -> bool:
    lowered = path.lower()
    return any(fnmatch.fnmatch(lowered, pattern.lower()) for pattern in SENSITIVE_PATH_PATTERNS)


def is_ignored(path: str) -> bool:
    parts = PurePosixPath(path).parts
    # A worktree's ``.git`` is a FILE ("gitdir: <absolute host path>"): never
    # repository content, and it must not reach a sandbox snapshot or the index.
    return any(part in IGNORED_DIRS for part in parts[:-1]) or (bool(parts) and parts[-1] == ".git")


def looks_binary(data: bytes) -> bool:
    return b"\x00" in data[:4096]
