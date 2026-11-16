"""Deterministic security and quality analysis of a change set.

Runs on the unified diff and on the changed files' new content. It is the
floor of the review (always on, no model involved); the independent
reviewer agent adds judgement on top. Findings carry a stable ``rule`` id
so a user can see exactly what fired.
"""
import re
from dataclasses import dataclass, field

from app.code.parsing import parse_python
from app.code.paths import is_secret_file, is_sensitive_path, language_of

SEVERITIES = ("critical", "high", "medium", "low", "info")
BLOCKING = ("critical", "high")


@dataclass
class Finding:
    severity: str
    category: str  # security | quality | regression | conflict | sensitive
    rule: str
    message: str
    path: str | None = None
    line: int | None = None
    source: str = "static"

    def as_dict(self) -> dict:
        return {
            "severity": self.severity, "category": self.category, "rule": self.rule,
            "message": self.message[:500], "path": self.path, "line": self.line, "source": self.source,
        }


@dataclass
class FileDiff:
    path: str
    status: str = "M"
    added: list[tuple[int, str]] = field(default_factory=list)
    removed: int = 0


_SECRET_RULES = (
    ("secret.private_key", "critical", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA |PGP )?PRIVATE KEY-----")),
    ("secret.aws_access_key", "critical", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("secret.github_token", "critical", re.compile(r"\b(?:ghp|gho|ghs|ghu|github_pat)_[A-Za-z0-9_]{20,}\b")),
    ("secret.gitlab_token", "critical", re.compile(r"\bglpat-[A-Za-z0-9_-]{20,}\b")),
    ("secret.slack_token", "high", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b")),
    ("secret.api_key_sk", "high", re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b")),
    (
        "secret.assignment", "high",
        re.compile(
            r"""(?i)\b(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\b\s*[:=]\s*['"][^'"\s]{12,}['"]"""
        ),
    ),
)
_PLACEHOLDER = re.compile(r"(?i)(example|placeholder|changeme|your[_-]|xxxx|dummy|<.*>|\$\{|os\.environ|getenv|process\.env)")

_DANGEROUS = {
    "python": (
        ("code.eval_exec", "high", re.compile(r"(?<![\w.])(?:eval|exec)\s*\("), "eval/exec of dynamic code"),
        ("code.shell_true", "high", re.compile(r"shell\s*=\s*True"), "subprocess with shell=True"),
        ("code.os_system", "high", re.compile(r"\bos\.(?:system|popen)\s*\("), "os.system/os.popen shell execution"),
        ("code.pickle_load", "high", re.compile(r"\bpickle\.loads?\s*\("), "unsafe deserialization with pickle"),
        ("code.yaml_load", "medium", re.compile(r"\byaml\.load\s*\((?![^)]*SafeLoader)"), "yaml.load without SafeLoader"),
        ("code.verify_false", "high", re.compile(r"verify\s*=\s*False"), "TLS verification disabled"),
        ("code.sql_format", "high", re.compile(r"""(?i)\b(?:execute|text)\s*\(\s*f?['"][^'"]*(?:select|insert|update|delete)\b[^'"]*(?:\{|%s|\+)"""), "SQL built by string formatting"),
        ("code.md5_sha1", "low", re.compile(r"hashlib\.(?:md5|sha1)\s*\("), "weak hash function"),
    ),
    "javascript": (
        ("code.eval_exec", "high", re.compile(r"(?<![\w.])(?:eval|new Function)\s*\("), "eval of dynamic code"),
        ("code.inner_html", "medium", re.compile(r"\.(?:innerHTML|outerHTML)\s*=|dangerouslySetInnerHTML"), "raw HTML injection point"),
        ("code.child_process", "high", re.compile(r"child_process.*\b(?:exec|execSync)\s*\("), "shell command execution"),
        ("code.tls_off", "high", re.compile(r"rejectUnauthorized\s*:\s*false|NODE_TLS_REJECT_UNAUTHORIZED"), "TLS verification disabled"),
    ),
}
_DANGEROUS["typescript"] = _DANGEROUS["javascript"]
_TEST_PATH = re.compile(r"(^|/)(tests?|__tests__|spec)(/|$)|(^|/)test_[^/]+\.py$|\.(test|spec)\.[jt]sx?$|_test\.(py|go)$")
_MAX_LINE_CHARS = 2000  # bounds regex work on minified/generated lines
_HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def parse_diff(diff: str) -> list[FileDiff]:
    files: list[FileDiff] = []
    current: FileDiff | None = None
    line_no = 0
    for raw in diff.splitlines():
        if raw.startswith("diff --git "):
            m = re.match(r"^diff --git a/(.+) b/(.+)$", raw)
            current = FileDiff(path=m[2] if m else raw)
            files.append(current)
        elif current is None:
            continue
        elif raw.startswith("new file mode"):
            current.status = "A"
        elif raw.startswith("deleted file mode"):
            current.status = "D"
        elif raw.startswith("@@"):
            m = _HUNK.match(raw)
            line_no = int(m[1]) if m else 0
        elif raw.startswith("+") and not raw.startswith("+++"):
            current.added.append((line_no, raw[1:]))
            line_no += 1
        elif raw.startswith("-") and not raw.startswith("---"):
            current.removed += 1
        elif raw.startswith(" "):
            line_no += 1
    return files


def analyze_change(files: list[FileDiff], contents: dict[str, str] | None = None) -> list[Finding]:
    """``contents`` maps changed (non-deleted) paths to their new text."""
    findings: list[Finding] = []
    contents = contents or {}
    for fd in files:
        if is_secret_file(fd.path) and fd.status != "D":
            findings.append(Finding("high", "security", "secret.file", "A credentials-style file is part of the change", fd.path))
        elif is_sensitive_path(fd.path):
            findings.append(Finding("info", "sensitive", "path.sensitive",
                                    "Touches a sensitive path (CI, build, dependency, auth or migration file)", fd.path))
        language = language_of(fd.path)
        for line_no, text in fd.added:
            text = text[:_MAX_LINE_CHARS]
            for rule, severity, pattern in _SECRET_RULES:
                if pattern.search(text) and not _PLACEHOLDER.search(text):
                    findings.append(Finding(severity, "security", rule, "Possible hard-coded secret", fd.path, line_no))
                    break
            for rule, severity, pattern, message in _DANGEROUS.get(language or "", ()):
                if pattern.search(text):
                    findings.append(Finding(severity, "security", rule, message, fd.path, line_no))
        if language == "python" and fd.path in contents:
            error = parse_python(contents[fd.path]).syntax_error
            if error:
                findings.append(Finding("high", "quality", "python.syntax", f"Does not parse: {error}", fd.path))
        if _TEST_PATH.search(fd.path):
            if fd.status == "D":
                findings.append(Finding("high", "regression", "tests.deleted", "A test file was deleted", fd.path))
            elif fd.removed > 2 * max(1, len(fd.added)) and fd.removed >= 10:
                findings.append(Finding("medium", "regression", "tests.shrunk",
                                        f"Tests lost much coverage ({fd.removed} lines removed, {len(fd.added)} added)", fd.path))
        for line_no, text in fd.added:
            text = text[:_MAX_LINE_CHARS]
            if re.search(r"(?i)@pytest\.mark\.skip|@unittest\.skip|\b(?:it|test|describe)\.skip\(|\bxit\(|\.only\(", text) and _TEST_PATH.search(fd.path):
                findings.append(Finding("medium", "regression", "tests.skipped", "A test is skipped or focused", fd.path, line_no))
    if files and not any(_TEST_PATH.search(f.path) for f in files) and any(
        language_of(f.path) in ("python", "javascript", "typescript") and f.status != "D" for f in files
    ):
        findings.append(Finding("low", "quality", "tests.none", "Source changed without any test change"))
    return dedupe(findings)


def dedupe(findings: list[Finding]) -> list[Finding]:
    seen: set[tuple] = set()
    out = []
    for f in findings:
        key = (f.rule, f.path, f.line, f.message)
        if key not in seen:
            seen.add(key)
            out.append(f)
    order = {s: i for i, s in enumerate(SEVERITIES)}
    return sorted(out, key=lambda f: (order.get(f.severity, 9), f.path or "", f.line or 0))


def verdict_for(findings: list[dict]) -> str:
    """blocked: a critical/high finding; attention: medium or sensitive; clean otherwise."""
    severities = {f["severity"] for f in findings}
    if severities & set(BLOCKING):
        return "blocked"
    if "medium" in severities or any(f.get("category") == "sensitive" for f in findings):
        return "attention"
    return "clean"
