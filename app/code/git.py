"""Hardened git access for repository workspaces.

Git is run as a subprocess without a shell, with a scrubbed environment
(no user/system config, no prompts, https only), hooks and fsmonitor
disabled (a cloned repository is untrusted input), a wall-clock timeout
and bounded output. Provider tokens travel only in the child's
environment as an Authorization header -- never in the remote URL, the
argument list, ``.git/config`` or a log line.
"""
import asyncio
import base64
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

PROTOCOLS = "https"  # module-level so tests can point it at a local bare repository
_MAX_OUTPUT_BYTES = 8 * 1024 * 1024
_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,119}$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_REPO_PATH_RE = re.compile(r"^/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+?(?:\.git)?/?$")
_SAFE_CONFIG = (
    "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false", "-c", "credential.helper=",
    "-c", "protocol.version=2", "-c", "core.quotepath=false", "-c", "advice.detachedHead=false",
    "-c", "safe.directory=*", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
    "-c", "gc.auto=0", "-c", "http.followRedirects=false", "-c", "diff.external=", "-c", "core.attributesFile=/dev/null",
)


class GitError(Exception):
    """A git failure with a message that is safe to show the user."""


@dataclass(frozen=True)
class RemoteRef:
    host: str
    path: str  # "owner/repo" or "group/sub/repo", no ".git"
    clone_url: str


def validate_remote_url(url: str, allowed_hosts: frozenset[str]) -> RemoteRef:
    parts = urlsplit(url.strip())
    if parts.scheme != "https":
        raise GitError("Only https:// repository URLs are supported")
    if parts.username or parts.password or parts.query or parts.fragment:
        raise GitError("The repository URL must not contain credentials, a query or a fragment")
    host = (parts.hostname or "").lower()
    if not host or host not in allowed_hosts:
        raise GitError(f"Git host not allowed: {host or '(none)'}")
    if parts.port not in (None, 443):
        raise GitError("Custom ports are not supported")
    if not _REPO_PATH_RE.match(parts.path) or ".." in parts.path:
        raise GitError("The repository URL path is not valid")
    path = parts.path.strip("/")
    path = path[:-4] if path.endswith(".git") else path
    return RemoteRef(host=host, path=path, clone_url=f"https://{host}/{path}.git")


def validate_branch_name(name: str) -> str:
    if (
        not _BRANCH_RE.match(name)
        or ".." in name
        or "//" in name
        or name.endswith(("/", ".", ".lock"))
        or "@{" in name
    ):
        raise GitError("Invalid branch name")
    return name


def validate_sha(value: str) -> str:
    if not _SHA_RE.match(value or ""):
        raise GitError("Invalid commit id")
    return value


def _auth_header(provider: str, token: str) -> str:
    user = "x-access-token" if provider == "github" else "oauth2"
    return "Authorization: Basic " + base64.b64encode(f"{user}:{token}".encode()).decode()


def _env(home: Path, auth: tuple[str, str] | None, extra: dict[str, str] | None) -> dict[str, str]:
    env = {
        "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
        "HOME": str(home),
        "LC_ALL": "C",
        "GIT_TERMINAL_PROMPT": "0",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_ALLOW_PROTOCOL": PROTOCOLS,
        "GIT_ASKPASS": "/bin/false",
        "GIT_OPTIONAL_LOCKS": "0",
    }
    if auth is not None:
        provider, token = auth
        env["GIT_CONFIG_COUNT"] = "1"
        env["GIT_CONFIG_KEY_0"] = "http.extraHeader"
        env["GIT_CONFIG_VALUE_0"] = _auth_header(provider, token)
    if extra:
        env.update(extra)
    return env


async def run_git(
    args: list[str],
    cwd: Path,
    *,
    home: Path,
    auth: tuple[str, str] | None = None,
    timeout: float = 60.0,
    extra_env: dict[str, str] | None = None,
    stdin: bytes | None = None,
    check: bool = True,
) -> tuple[int, str]:
    """Runs git; returns (exit code, stdout). With ``check`` a non-zero
    exit raises GitError carrying scrubbed stderr."""
    home.mkdir(parents=True, exist_ok=True)
    proc = await asyncio.create_subprocess_exec(
        "git", *_SAFE_CONFIG, *args,
        cwd=str(cwd),
        env=_env(home, auth, extra_env),
        stdin=asyncio.subprocess.PIPE if stdin is not None else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(stdin), timeout)
    except asyncio.TimeoutError:
        _kill(proc)
        raise GitError("Git operation timed out") from None
    except asyncio.CancelledError:
        _kill(proc)
        raise
    if len(out) > _MAX_OUTPUT_BYTES:
        raise GitError("Git output is too large")
    text = out.decode("utf-8", "replace")
    if check and proc.returncode != 0:
        raise GitError(_scrub(err.decode("utf-8", "replace"), auth))
    return proc.returncode or 0, text


def _kill(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, 9)
    except (ProcessLookupError, PermissionError):
        pass


def _scrub(message: str, auth: tuple[str, str] | None) -> str:
    if auth is not None:
        message = message.replace(auth[1], "***")
    message = re.sub(r"(?i)authorization:[^\n]*", "authorization: ***", message)
    lines = [line for line in message.strip().splitlines() if line.strip()]
    return " ".join(lines)[:400] or "git failed"


class Git:
    """Operations on one repository directory."""

    def __init__(self, cwd: Path, home: Path, timeout: float = 60.0):
        self.cwd = cwd
        self.home = home
        self.timeout = timeout

    async def _run(self, *args: str, **kwargs) -> str:
        _, out = await run_git(list(args), self.cwd, home=self.home, timeout=self.timeout, **kwargs)
        return out

    async def head(self) -> str:
        return (await self._run("rev-parse", "HEAD")).strip()

    async def current_branch(self) -> str:
        return (await self._run("rev-parse", "--abbrev-ref", "HEAD")).strip()

    async def resolve(self, rev: str) -> str:
        return (await self._run("rev-parse", "--verify", "--end-of-options", f"{rev}^{{commit}}")).strip()

    async def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        code, _ = await run_git(
            ["merge-base", "--is-ancestor", ancestor, descendant], self.cwd,
            home=self.home, timeout=self.timeout, check=False,
        )
        return code == 0

    async def is_dirty(self) -> bool:
        return bool((await self._run("status", "--porcelain", "--untracked-files=all")).strip())

    async def stage_all(self) -> None:
        await self._run("add", "-A", "--", ".")

    async def changed_files(self, base: str) -> list[tuple[str, str]]:
        """(status letter, path) of everything differing from ``base``,
        including untracked files (staged first)."""
        await self.stage_all()
        out = await self._run("diff", "--cached", "--name-status", "--no-renames", "-z", base)
        items = out.split("\0")
        return [(items[i], items[i + 1]) for i in range(0, len(items) - 1, 2) if items[i]]

    async def diff(self, base: str, *, path: str | None = None, context: int = 3) -> str:
        await self.stage_all()
        args = ["diff", "--cached", "--no-color", "--no-ext-diff", "--no-renames", f"-U{context}", base]
        if path:
            args += ["--", path]
        return await self._run(*args)

    async def numstat(self, base: str) -> list[tuple[int, int, str]]:
        await self.stage_all()
        out = await self._run("diff", "--cached", "--numstat", "--no-renames", "-z", base)
        rows = []
        for entry in out.split("\0"):
            m = re.match(r"^(\d+|-)\t(\d+|-)\t(.+)$", entry)
            if m:
                rows.append((0 if m[1] == "-" else int(m[1]), 0 if m[2] == "-" else int(m[2]), m[3]))
        return rows

    async def commit(self, message: str, author_name: str, author_email: str) -> str:
        await self.stage_all()
        await self._run(
            "-c", f"user.name={author_name}", "-c", f"user.email={author_email}",
            "commit", "--no-verify", "--allow-empty-message", "-F", "-", stdin=message.encode(),
        )
        return await self.head()

    async def reset_hard(self, commit: str) -> None:
        await self._run("reset", "--hard", "--end-of-options", validate_sha(commit))

    async def clean(self) -> None:
        await self._run("clean", "-fd")

    async def show_file(self, rev: str, path: str) -> bytes | None:
        code, out = await run_git(
            ["show", "--end-of-options", f"{validate_sha(rev)}:{path}"], self.cwd,
            home=self.home, timeout=self.timeout, check=False,
        )
        return out.encode("utf-8", "surrogateescape") if code == 0 else None

    async def ls_tree(self, rev: str) -> list[str]:
        out = await self._run("ls-tree", "-r", "-z", "--name-only", "--end-of-options", validate_sha(rev))
        return [p for p in out.split("\0") if p]

    async def log(self, base: str, limit: int = 50) -> list[dict]:
        out = await self._run(
            "log", f"-{limit}", "--format=%H%x1f%an%x1f%aI%x1f%s%x1e", f"{validate_sha(base)}..HEAD"
        )
        rows = []
        for record in out.split("\x1e"):
            fields = record.strip().split("\x1f")
            if len(fields) == 4:
                rows.append({"sha": fields[0], "author": fields[1], "date": fields[2], "subject": fields[3]})
        return rows

    async def merge_conflicts(self, other: str) -> list[str] | None:
        """Files that would conflict merging ``other`` into HEAD, [] when
        clean, None when it cannot be determined."""
        code, out = await run_git(
            ["merge-tree", "--write-tree", "--name-only", "--no-messages", "HEAD", other], self.cwd,
            home=self.home, timeout=self.timeout, check=False,
        )
        if code == 0:
            return []
        if code == 1:
            lines = out.strip().splitlines()
            return lines[1:] if len(lines) > 1 else []
        return None


async def clone(
    ref: RemoteRef, dest: Path, *, home: Path, auth: tuple[str, str] | None,
    branch: str | None, depth: int, timeout: float, clone_url: str | None = None,
) -> None:
    args = ["clone", "--no-tags", "--single-branch", "--no-recurse-submodules", f"--depth={depth}"]
    if branch:
        args += ["--branch", validate_branch_name(branch)]
    args += ["--", clone_url or ref.clone_url, str(dest)]
    await run_git(args, dest.parent, home=home, auth=auth, timeout=timeout)


async def worktree_add(repo: Git, path: Path, branch: str, start: str) -> None:
    await repo._run("worktree", "add", "-b", validate_branch_name(branch), "--end-of-options", str(path), validate_sha(start))


async def worktree_remove(repo: Git, path: Path) -> None:
    await run_git(["worktree", "remove", "--force", str(path)], repo.cwd, home=repo.home, timeout=repo.timeout, check=False)
    await run_git(["worktree", "prune"], repo.cwd, home=repo.home, timeout=repo.timeout, check=False)


async def push(repo: Git, remote_url: str, branch: str, *, auth: tuple[str, str], timeout: float) -> None:
    """Pushes HEAD to ``refs/heads/<branch>`` -- never forced."""
    await run_git(
        ["push", "--no-verify", "--", remote_url, f"HEAD:refs/heads/{validate_branch_name(branch)}"],
        repo.cwd, home=repo.home, auth=auth, timeout=timeout,
    )


async def fetch_default(repo: Git, remote_url: str, branch: str, *, auth: tuple[str, str] | None, timeout: float) -> str:
    await run_git(
        ["fetch", "--no-tags", "--depth=50", "--", remote_url, f"+refs/heads/{validate_branch_name(branch)}:refs/remotes/origin/{branch}"],
        repo.cwd, home=repo.home, auth=auth, timeout=timeout,
    )
    return (await repo._run("rev-parse", f"refs/remotes/origin/{branch}")).strip()


async def worktree_add_detached(repo: Git, path: Path, commit: str) -> None:
    await repo._run("worktree", "add", "--detach", "--end-of-options", str(path), validate_sha(commit))


async def delete_branch(repo: Git, branch: str) -> None:
    await run_git(["branch", "-D", "--", validate_branch_name(branch)], repo.cwd, home=repo.home,
                  timeout=repo.timeout, check=False)
