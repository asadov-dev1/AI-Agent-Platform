"""Regression tests for ``scripts/restore.sh`` failure handling.

Every test runs the real script against a DISPOSABLE PostgreSQL server: its own
container from the stack's pgvector image, on its own ``--internal`` network,
data on tmpfs, no published port. The stack's postgres is never contacted.

Faults are injected from outside the script, so it carries no test hooks:
  * ``DB_EXEC`` is a wrapper around ``docker exec -i <container>`` that can fail
    (``FAULT_FAIL_ON``) or stall (``FAULT_SLOW_ON``) when its command line
    contains a given SQL / program fragment;
  * ``BACKUP_PYTHON`` is a wrapper that can stall decryption (``FAULT_SLOW_PY``);
  * corrupt inputs (bad checksum, truncated dump, hostile archives).

The invariants checked after every failure: the target database / directory was
not created, no staging database or staging directory is left behind, and a rerun
succeeds.
"""
from __future__ import annotations

import hashlib
import io
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
import uuid
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts" / "restore.sh"
IMAGE = os.environ.get("DRILL_PG_IMAGE", "ai-agent-platform-postgres:16-pgvector")
STAGE_PREFIX = "aiagent_restore_stage_"


def _docker(*args: str, timeout: int = 60, check: bool = True, input: bytes | None = None):
    return subprocess.run(["docker", *args], capture_output=True, timeout=timeout, check=check, input=input)


def _have_prereqs() -> str | None:
    if shutil.which("docker") is None:
        return "docker CLI not available"
    try:
        if _docker("image", "inspect", IMAGE, check=False).returncode != 0:
            return f"image {IMAGE} not present (never pulled by tests)"
    except Exception as exc:  # pragma: no cover - environment
        return f"docker unusable: {exc}"
    return None


_skip = _have_prereqs()
pytestmark = pytest.mark.skipif(_skip is not None, reason=_skip or "")


@pytest.fixture(scope="module")
def pg():
    ident = f"aiagent-restore-test-{uuid.uuid4().hex[:8]}"
    _docker("network", "create", "--internal", "--label", "purpose=restore-test", f"{ident}-net")
    try:
        _docker("run", "-d", "--name", ident, "--network", f"{ident}-net", "--label", "purpose=restore-test",
                "-e", "POSTGRES_USER=aiagent", "-e", "POSTGRES_PASSWORD=restore-test-only", "-e", "POSTGRES_DB=postgres",
                "--tmpfs", "/var/lib/postgresql/data:rw,size=512m", IMAGE)
        deadline = time.time() + 90
        while time.time() < deadline:
            r = _docker("exec", ident, "psql", "-U", "aiagent", "-d", "postgres", "-Atc", "select 1", check=False)
            if r.returncode == 0 and r.stdout.strip() == b"1":
                # the image restarts once after init; require two good probes
                time.sleep(1.5)
                if _docker("exec", ident, "psql", "-U", "aiagent", "-d", "postgres", "-Atc", "select 1",
                           check=False).returncode == 0:
                    break
            time.sleep(1)
        else:
            pytest.fail("disposable postgres did not become ready")
        assert _docker("port", ident, check=False).stdout.strip() == b"", "drill server must not publish ports"
        yield ident
    finally:
        _docker("rm", "-f", ident, check=False)
        _docker("network", "rm", f"{ident}-net", check=False)


def q(pg: str, sql: str, db: str = "postgres") -> str:
    r = _docker("exec", "-i", pg, "psql", "-U", "aiagent", "-d", db, "-Atq", "-v", "ON_ERROR_STOP=1",
                input=sql.encode())
    return r.stdout.decode().strip()


def databases(pg: str) -> set[str]:
    return set(q(pg, "select datname from pg_database").split())


def stages(pg: str) -> set[str]:
    return {d for d in databases(pg) if d.startswith(STAGE_PREFIX)}


BLOBS = {
    "ab/cd/" + "ab" + "cd" + "0" * 28: b"hello restore\n",
    "01/23/" + "0123" + "f" * 28: os.urandom(4096),
}


@pytest.fixture(scope="module")
def backup_set(pg, tmp_path_factory):
    """A plain (unencrypted) set: source DB dumped with pg_dump -Fc, plus a files tarball."""
    out = tmp_path_factory.mktemp("set")
    src = "restore_src"
    q(pg, f"CREATE DATABASE {src}")
    rows = ",".join(f"('{k}',{len(v)},'{hashlib.sha256(v).hexdigest()}')" for k, v in BLOBS.items())
    q(pg, f"""
      create table alembic_version (version_num varchar(32) primary key);
      insert into alembic_version values ('testrev0001');
      create table users (id serial primary key, email text not null unique);
      insert into users (email) select 'u'||g||'@example.invalid' from generate_series(1,200) g;
      create table project_files (id serial primary key, storage_key varchar(255) unique not null,
                                  size_bytes int not null, sha256 varchar(64) not null);
      insert into project_files (storage_key,size_bytes,sha256) values {rows};
      create table big (id serial primary key, user_id int references users(id), pad text);
      insert into big (user_id,pad) select 1+(g%200), repeat('x',200) from generate_series(1,20000) g;
    """, db=src)
    base = out / "aiagent_20260101T000000Z"
    dump = _docker("exec", pg, "pg_dump", "-U", "aiagent", "-d", src, "-Fc").stdout
    Path(f"{base}.dump").write_bytes(dump)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for key, data in BLOBS.items():
            ti = tarfile.TarInfo(f"./{key}"); ti.size = len(data); ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))
    Path(f"{base}.files.tar.gz").write_bytes(buf.getvalue())
    for suffix in (".dump", ".files.tar.gz"):
        _write_sha(Path(f"{base}{suffix}"))
    return base


def _write_sha(p: Path) -> None:
    Path(f"{p}.sha256").write_text(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.name}\n")


def clone_set(base: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    for f in base.parent.glob(base.name + ".*"):
        shutil.copy(f, dest / f.name)
    return dest / base.name


@pytest.fixture
def wrapper(pg, tmp_path):
    """DB_EXEC with fault injection (test-only)."""
    w = tmp_path / "db_exec.sh"
    w.write_text(f"""#!/usr/bin/env bash
buf=$(mktemp); trap 'rm -f "$buf"' EXIT
cat > "$buf"        # every caller in restore.sh pipes stdin
all="$*"
if [ -n "${{FAULT_FAIL_ON:-}}" ] && {{ [[ "$all" == *"$FAULT_FAIL_ON"* ]] || grep -qaF -- "$FAULT_FAIL_ON" "$buf"; }}; then
  echo "injected failure on $FAULT_FAIL_ON" >&2; exit 1
fi
if [ -n "${{FAULT_SLOW_ON:-}}" ] && [[ "$all" == *"$FAULT_SLOW_ON"* ]]; then
  half=$(( $(stat -c %s "$buf") / 2 ))
  {{ head -c "$half" "$buf"; sleep 60; tail -c +$((half + 1)) "$buf"; }} | docker exec -i {pg} "$@"; exit $?
fi
docker exec -i {pg} "$@" < "$buf"
""")
    w.chmod(0o700)
    return w


def run(mode: str, *args: str, env: dict | None = None, wrapper: Path | None = None, timeout: int = 120):
    e = {k: v for k, v in os.environ.items() if not k.startswith("FAULT_")}
    if wrapper is not None:
        e["DB_EXEC"] = str(wrapper)
    e["BACKUP_PYTHON"] = e.get("BACKUP_PYTHON", sys.executable)
    e.update(env or {})
    return subprocess.run(["bash", str(SCRIPT), mode, *args], capture_output=True, text=True, timeout=timeout, env=e)


def target_name() -> str:
    return f"restored_{uuid.uuid4().hex[:10]}"


def assert_clean(pg, target: str):
    assert target not in databases(pg), "target database must not exist after a failed restore"
    assert stages(pg) == set(), f"staging databases left behind: {stages(pg)}"


# --------------------------------------------------------------------------- database


def test_database_restore_success_is_atomic_and_marked(pg, backup_set, wrapper):
    t = target_name()
    r = run("database", str(backup_set), t, wrapper=wrapper)
    assert r.returncode == 0, r.stderr
    assert q(pg, "select count(*) from users", db=t) == "200"
    assert q(pg, "select count(*) from big", db=t) == "20000"
    assert q(pg, f"select shobj_description(oid,'pg_database') from pg_database where datname='{t}'").startswith(
        "aiagent-restore-complete:")
    assert stages(pg) == set()


def test_existing_target_is_refused_and_untouched(pg, backup_set, wrapper):
    t = target_name()
    q(pg, f"CREATE DATABASE {t}")
    q(pg, "create table keepme(x int); insert into keepme values (42)", db=t)
    r = run("database", str(backup_set), t, wrapper=wrapper)
    assert r.returncode != 0 and "already exists" in r.stderr
    assert q(pg, "select x from keepme", db=t) == "42"
    assert stages(pg) == set()


@pytest.mark.parametrize("damage", ["corrupt_sha", "missing_sha"])
def test_checksum_failure_creates_nothing(pg, backup_set, wrapper, tmp_path, damage):
    base = clone_set(backup_set, tmp_path / "s")
    sha = Path(f"{base}.dump.sha256")
    if damage == "missing_sha":
        sha.unlink()
    else:
        sha.write_text("0" * 64 + f"  {base.name}.dump\n")
    t = target_name()
    r = run("database", str(base), t, wrapper=wrapper)
    assert r.returncode != 0 and "checksum" in r.stderr
    assert_clean(pg, t)


def test_truncated_dump_fails_mid_restore_and_leaves_nothing(pg, backup_set, wrapper, tmp_path):
    base = clone_set(backup_set, tmp_path / "s")
    d = Path(f"{base}.dump")
    d.write_bytes(d.read_bytes()[: d.stat().st_size * 2 // 3])
    _write_sha(d)  # checksum consistent with the damaged file: pg_restore must catch it
    t = target_name()
    r = run("database", str(base), t, wrapper=wrapper)
    assert r.returncode != 0
    assert_clean(pg, t)
    # deterministic rerun with the good set
    assert run("database", str(backup_set), t, wrapper=wrapper).returncode == 0
    assert q(pg, "select count(*) from big", db=t) == "20000"


@pytest.mark.parametrize("stage", ["CREATE DATABASE", "COMMENT ON DATABASE aiagent_restore_stage_",
                                   "pg_restore", "RENAME TO"])
def test_failure_at_each_stage_cleans_up_and_rerun_succeeds(pg, backup_set, wrapper, stage):
    t = target_name()
    r = run("database", str(backup_set), t, wrapper=wrapper, env={"FAULT_FAIL_ON": stage})
    assert r.returncode != 0, r.stdout
    assert_clean(pg, t)
    r2 = run("database", str(backup_set), t, wrapper=wrapper)
    assert r2.returncode == 0, r2.stderr
    assert q(pg, "select count(*) from users", db=t) == "200"


@pytest.mark.parametrize("sig,rc", [(signal.SIGTERM, 143), (signal.SIGINT, 130)])
def test_signal_during_pg_restore_drops_stage_and_server_side_restore(pg, backup_set, wrapper, sig, rc):
    t = target_name()
    e = {k: v for k, v in os.environ.items() if not k.startswith("FAULT_")}
    e.update(DB_EXEC=str(wrapper), BACKUP_PYTHON=sys.executable, FAULT_SLOW_ON="pg_restore")
    p = subprocess.Popen(["bash", str(SCRIPT), "database", str(backup_set), t],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=e)
    deadline = time.time() + 30
    while time.time() < deadline and not stages(pg):
        time.sleep(0.2)
    assert stages(pg), "restore never reached the staging database"
    time.sleep(1.0)
    p.send_signal(sig)  # to the script only, not its process group
    out, err = p.communicate(timeout=30)
    assert p.returncode == rc, err
    assert "removed staging database" in err
    assert_clean(pg, t)
    assert q(pg, f"select count(*) from pg_stat_activity where datname like '{STAGE_PREFIX}%'") == "0"


def test_cleanup_never_drops_a_database_without_this_runs_marker(pg, backup_set, wrapper):
    """If the stage's marker is replaced mid-run, cleanup must refuse to drop it."""
    t = target_name()
    e = {k: v for k, v in os.environ.items() if not k.startswith("FAULT_")}
    e.update(DB_EXEC=str(wrapper), BACKUP_PYTHON=sys.executable, FAULT_SLOW_ON="pg_restore")
    p = subprocess.Popen(["bash", str(SCRIPT), "database", str(backup_set), t],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=e)
    deadline = time.time() + 30
    while time.time() < deadline:
        s = stages(pg)
        if s and q(pg, f"select shobj_description(oid,'pg_database') from pg_database where datname='{next(iter(s))}'"):
            break
        time.sleep(0.2)
    stage = next(iter(stages(pg)))
    q(pg, f"COMMENT ON DATABASE {stage} IS 'someone-else'")
    p.send_signal(signal.SIGTERM)
    _, err = p.communicate(timeout=30)
    assert "NOT dropped" in err
    assert stage in databases(pg)
    q(pg, f"DROP DATABASE {stage} WITH (FORCE)")


def test_stale_and_drop_stale(pg, wrapper):
    marked = STAGE_PREFIX + "aaaaaaaaaaaa"
    unmarked = STAGE_PREFIX + "bbbbbbbbbbbb"
    q(pg, f"CREATE DATABASE {marked}"); q(pg, f"COMMENT ON DATABASE {marked} IS 'aiagent-restore-stage:aaaaaaaaaaaa'")
    q(pg, f"CREATE DATABASE {unmarked}")
    other = target_name(); q(pg, f"CREATE DATABASE {other}")
    try:
        listing = run("stale", wrapper=wrapper)
        assert marked in listing.stdout and unmarked in listing.stdout and other not in listing.stdout
        assert run("drop-stale", unmarked, wrapper=wrapper).returncode != 0
        assert run("drop-stale", other, wrapper=wrapper).returncode != 0
        r = run("drop-stale", marked, wrapper=wrapper)
        assert r.returncode == 0, r.stderr
        assert marked not in databases(pg) and unmarked in databases(pg) and other in databases(pg)
    finally:
        q(pg, f"DROP DATABASE IF EXISTS {unmarked}")


def test_verify_mode_leaves_no_database(pg, backup_set, wrapper):
    before = databases(pg)
    r = run("verify", str(backup_set), wrapper=wrapper)
    assert r.returncode == 0, r.stderr
    assert "users=200" in r.stdout
    assert databases(pg) == before


# --------------------------------------------------------------------------- files


def test_files_restore_success_permissions_and_consistency(pg, backup_set, wrapper, tmp_path):
    t = target_name()
    assert run("database", str(backup_set), t, wrapper=wrapper).returncode == 0
    dest = tmp_path / "files"
    r = run("files", str(backup_set), str(dest), wrapper=wrapper)
    assert r.returncode == 0, r.stderr
    for key, data in BLOBS.items():
        f = dest / key
        assert f.read_bytes() == data
        assert (f.stat().st_mode & 0o777) == 0o600
        assert (f.parent.stat().st_mode & 0o777) == 0o700
    assert not list(tmp_path.glob(".restore_stage.*"))
    ok = run("check-files", t, str(dest), wrapper=wrapper)
    assert ok.returncode == 0 and "problems=0" in ok.stdout, ok.stdout + ok.stderr

    k1, k2 = list(BLOBS)
    (dest / k1).write_bytes(b"tampered" + BLOBS[k1][8:])          # same size, wrong content
    bad = run("check-files", t, str(dest), wrapper=wrapper)
    assert bad.returncode != 0 and f"CHECKSUM  {k1}" in bad.stdout
    (dest / k2).unlink()
    bad = run("check-files", t, str(dest), wrapper=wrapper)
    assert f"MISSING   {k2}" in bad.stdout
    (dest / k1).write_bytes(b"short")
    assert f"SIZE      {k1}" in run("check-files", t, str(dest), wrapper=wrapper).stdout
    (dest / "zz").mkdir(); (dest / "zz" / "orphan").write_bytes(b"x")
    assert "orphan_blobs=1" in run("check-files", t, str(dest), wrapper=wrapper).stdout


def test_files_checksum_failure_creates_nothing(backup_set, tmp_path):
    base = clone_set(backup_set, tmp_path / "s")
    Path(f"{base}.files.tar.gz.sha256").write_text("0" * 64 + f"  {base.name}.files.tar.gz\n")
    dest = tmp_path / "out" / "files"
    r = run("files", str(base), str(dest))
    assert r.returncode != 0 and "checksum" in r.stderr
    assert not dest.exists()


def test_corrupt_archive_leaves_no_target_or_stage(backup_set, tmp_path):
    base = clone_set(backup_set, tmp_path / "s")
    a = Path(f"{base}.files.tar.gz")
    a.write_bytes(a.read_bytes()[:-40])
    _write_sha(a)
    dest = tmp_path / "out" / "files"
    r = run("files", str(base), str(dest))
    assert r.returncode != 0
    assert not dest.exists()
    assert not list((tmp_path / "out").glob(".restore_stage.*"))


@pytest.mark.parametrize("hostile", ["symlink", "dotdot", "absolute", "hardlink"])
def test_hostile_archives_are_refused(backup_set, tmp_path, hostile):
    base = clone_set(backup_set, tmp_path / "s")
    a = Path(f"{base}.files.tar.gz")
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        if hostile == "symlink":
            ti = tarfile.TarInfo("./ab/link"); ti.type = tarfile.SYMTYPE; ti.linkname = "/etc"
            tf.addfile(ti)
        elif hostile == "hardlink":
            ti = tarfile.TarInfo("./ab/hl"); ti.type = tarfile.LNKTYPE; ti.linkname = "/etc/passwd"
            tf.addfile(ti)
        else:
            name = "../escape" if hostile == "dotdot" else "/tmp/escape-abs"
            ti = tarfile.TarInfo(name); ti.size = 1
            tf.addfile(ti, io.BytesIO(b"x"))
    a.write_bytes(buf.getvalue()); _write_sha(a)
    dest = tmp_path / "out" / "files"
    r = run("files", str(base), str(dest))
    assert r.returncode != 0 and "refusing" in r.stderr, r.stderr
    assert not dest.exists()
    assert not (tmp_path / "out" / "escape").exists()
    assert not list((tmp_path / "out").glob(".restore_stage.*"))


def test_non_empty_target_directory_is_refused(backup_set, tmp_path):
    dest = tmp_path / "files"; dest.mkdir(); (dest / "existing").write_text("keep")
    r = run("files", str(backup_set), str(dest))
    assert r.returncode != 0 and "not an empty directory" in r.stderr
    assert (dest / "existing").read_text() == "keep"


def test_files_into_existing_empty_directory(backup_set, tmp_path):
    dest = tmp_path / "files"; dest.mkdir()
    assert run("files", str(backup_set), str(dest)).returncode == 0
    assert sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file()) == sorted(BLOBS)


def test_encrypted_set_interrupted_during_extraction(backup_set, tmp_path):
    """Encrypted path + SIGTERM while the decryptor is streaming the archive."""
    key = tmp_path / "test.key"
    subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", "genkey", str(key)], cwd=REPO, check=True)
    enc_dir = tmp_path / "enc"; enc_dir.mkdir()
    base = enc_dir / backup_set.name
    for suffix in (".dump", ".files.tar.gz"):
        with open(f"{backup_set}{suffix}", "rb") as src, open(f"{base}{suffix}.enc", "wb") as dst:
            subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", "encrypt", "--key-file", str(key)],
                           cwd=REPO, stdin=src, stdout=dst, check=True)
        _write_sha(Path(f"{base}{suffix}.enc"))

    ok_dest = tmp_path / "ok" / "files"
    r = run("files", str(base), str(ok_dest), env={"BACKUP_KEY_FILE": str(key)})
    assert r.returncode == 0, r.stderr
    assert (ok_dest / next(iter(BLOBS))).read_bytes() == BLOBS[next(iter(BLOBS))]

    slow_py = tmp_path / "slowpy.sh"
    slow_py.write_text(f'#!/usr/bin/env bash\n'
                       f'if [ -n "${{SLOW_ARMED:-}}" ] && [ -f "{tmp_path}/arm" ]; then sleep 60; fi\n'
                       f'exec {sys.executable} "$@"\n')
    slow_py.chmod(0o700)
    dest = tmp_path / "int" / "files"
    e = {k: v for k, v in os.environ.items() if not k.startswith("FAULT_")}
    e.update(BACKUP_KEY_FILE=str(key), BACKUP_PYTHON=str(slow_py), SLOW_ARMED="1")
    # The listing passes run first; arm the stall once the staging directory exists.
    p = subprocess.Popen(["bash", str(SCRIPT), "files", str(base), str(dest)],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=e)
    deadline = time.time() + 30
    while time.time() < deadline and not list((tmp_path / "int").glob(".restore_stage.*/data")):
        if not (tmp_path / "arm").exists() and list((tmp_path / "int").glob(".restore_stage.*")):
            (tmp_path / "arm").touch()
        time.sleep(0.05)
    time.sleep(0.5)
    p.send_signal(signal.SIGTERM)
    _, err = p.communicate(timeout=30)
    assert p.returncode == 143, err
    assert not dest.exists()
    assert not list((tmp_path / "int").glob(".restore_stage.*"))


def test_manifest_key_id_selects_the_right_key(backup_set, tmp_path):
    """After rotation the manifest's key_id names the key; a different key is refused up front."""
    import json
    keys = []
    for name in ("old.key", "new.key"):
        k = tmp_path / name
        subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", "genkey", str(k)], cwd=REPO, check=True,
                       capture_output=True)
        keys.append(k)
    kid = subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", "keyid", "--key-file", str(keys[0])],
                         cwd=REPO, check=True, capture_output=True, text=True).stdout.strip()
    d = tmp_path / "enc"; d.mkdir(); base = d / backup_set.name
    for suffix in (".dump", ".files.tar.gz"):
        with open(f"{backup_set}{suffix}", "rb") as src, open(f"{base}{suffix}.enc", "wb") as dst:
            subprocess.run([sys.executable, "-m", "app.maintenance.backup_crypt", "encrypt", "--key-file", str(keys[0])],
                           cwd=REPO, stdin=src, stdout=dst, check=True)
        _write_sha(Path(f"{base}{suffix}.enc"))
    Path(f"{base}.manifest.json").write_text(json.dumps({"key_id": kid, "encrypted": True}))
    wrong = run("files", str(base), str(tmp_path / "w"), env={"BACKUP_KEY_FILE": str(keys[1])})
    assert wrong.returncode == 2 and f"encrypted with key id {kid}" in wrong.stderr, wrong.stderr
    assert not (tmp_path / "w").exists()
    right = run("files", str(base), str(tmp_path / "r"), env={"BACKUP_KEY_FILE": str(keys[0])})
    assert right.returncode == 0, right.stderr
