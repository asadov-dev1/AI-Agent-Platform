"""Field-level parity between the SDK models and the current OpenAPI schema.

``test_sdk_openapi_contract.py`` proves the SDKs call operations that exist.
This module proves the *shapes* agree: every response model in the Python SDK
(dataclasses) and the TypeScript SDK (interfaces) is compared with the
component schema it represents for missing fields, extra fields, wrong types,
wrong nullability and enum drift. The Python side is checked by introspection
and by round-tripping server-shaped payloads; the TypeScript side by compiling
generated "expected" types against ``sdks/typescript/src/types.ts`` with the
real compiler. Nothing here regenerates or rewrites an SDK model.
"""
from __future__ import annotations

import dataclasses
import re
import shutil
import subprocess
import sys
import types as pytypes
import typing
from pathlib import Path

import pytest

from tests.unit import sdk_contract_support as sc

sys.path.insert(0, str(sc.PY_SDK))
from aiagent_platform import types as pytypes_mod  # noqa: E402

from app.domain.conversations.models import MessageStatus  # noqa: E402
from app.domain.workflows.models import RunStatus  # noqa: E402

# SDK model -> OpenAPI component schema it represents.
PY_MODELS = {
    "Me": "PublicMeResponse",
    "Conversation": "ConversationResponse",
    "Message": "MessageResponse",
    "Execution": "ExecutionResponse",
    "ExecutionEvent": "ExecutionEventResponse",
    "Agent": "AgentCatalogEntry",
    "Workflow": "WorkflowResponse",
    "WorkflowRun": "WorkflowRunResponse",
    "Goal": "GoalResponse",
    "File": "FileResponse",
}
TS_MODELS = {
    "Me": "PublicMeResponse",
    "Conversation": "ConversationResponse",
    "Message": "MessageResponse",
    "Execution": "ExecutionResponse",
    "ExecutionEvent": "ExecutionEventResponse",
    "Agent": "AgentCatalogEntry",
    "Workflow": "WorkflowResponse",
    "WorkflowRun": "WorkflowRunResponse",
    "Goal": "GoalResponse",
    "PlatformFile": "FileResponse",
    "FileText": "FileTextResponse",
    "ModelCatalogEntry": "ModelCatalogEntry",
    "ToolCatalogEntry": "ToolCatalogEntry",
    "UsageSummary": "UsageSummary",
    "Quota": "QuotaStatusResponse",
}
# The server declares these as plain strings; the TypeScript SDK narrows them to
# a union. That is an intentional ergonomic wrapper only while the union equals
# the server's own enum, which is what the compile-time check below enforces.
TS_ENUM_NARROWING = {
    "Message": {"status": [m.value for m in MessageStatus]},
    "WorkflowRun": {"status": [s.value for s in RunStatus]},
}
# Where the server leaves a property untyped (`items: {}`), the SDK may give the
# elements the shape the *request* schema documents for the same data. The
# narrowing is only accepted while the response schema stays untyped.
TS_ITEM_NARROWING = {"Goal": {"milestones": "Milestone"}}
# TypeScript request-body types -> request schema (assignable to it, and covering it).
TS_REQUESTS = {"GoalCreate": "GoalCreate"}


# --------------------------------------------------------------------------- Python SDK
def _py_canon(tp):
    origin = typing.get_origin(tp)
    if origin in (typing.Union, pytypes.UnionType):
        args = [a for a in typing.get_args(tp) if a is not type(None)]
        nullable = len(args) != len(typing.get_args(tp))
        return (_py_canon(args[0])[0] if len(args) == 1 else "any"), nullable
    if origin is list:
        (item,) = typing.get_args(tp)
        return ("list", _py_canon(item)[0]), False
    if origin is dict or tp is dict:
        return "dict", False
    if tp is typing.Any:
        return "any", False
    return {int: "int", float: "float", str: "str", bool: "bool"}[tp], False


def _compatible(py, schema) -> bool:
    if py == "any" or schema == "any":
        return True
    if py == schema:
        return True
    if isinstance(py, tuple) and isinstance(schema, tuple):
        return _compatible(py[1], schema[1])
    return {py, schema} == {"int", "float"} and py == "float"  # a float field may carry an integer


def _fields(cls):
    hints = typing.get_type_hints(cls)
    return {f.name: (f, hints[f.name]) for f in dataclasses.fields(cls)}


@pytest.mark.parametrize("model", PY_MODELS)
def test_python_model_has_exactly_the_schema_fields(model):
    props, _ = sc.model_props(PY_MODELS[model])
    have = set(_fields(getattr(pytypes_mod, model)))
    assert not (set(props) - have), f"{model}: schema fields the SDK silently drops: {sorted(set(props) - have)}"
    assert not (have - set(props)), f"{model}: SDK fields the API does not return: {sorted(have - set(props))}"


@pytest.mark.parametrize("model", PY_MODELS)
def test_python_model_types_and_nullability_match_the_schema(model):
    props, required = sc.model_props(PY_MODELS[model])
    problems = []
    for name, (f, hint) in _fields(getattr(pytypes_mod, model)).items():
        if name not in props:
            continue
        want_kind, want_null = sc.canon(props[name])
        got_kind, got_null = _py_canon(hint)
        if not _compatible(got_kind, want_kind):
            problems.append(f"{name}: SDK {got_kind}, schema {want_kind}")
        if got_null != want_null:
            problems.append(f"{name}: SDK nullable={got_null}, schema nullable={want_null}")
        has_default = f.default is not dataclasses.MISSING or f.default_factory is not dataclasses.MISSING
        if not has_default and name not in required:
            problems.append(f"{name}: SDK requires it but the schema marks it optional")
    assert not problems, f"{model}: " + "; ".join(problems)


@pytest.mark.parametrize("model", PY_MODELS)
def test_python_model_round_trips_server_payloads_without_loss(model):
    cls, schema = getattr(pytypes_mod, model), sc.SCHEMAS[PY_MODELS[model]]
    full = sc.sample(schema, full=True)
    sc.validate(full, schema)  # the generated payload is itself a valid server response
    assert dataclasses.asdict(cls.from_dict(full)) == full  # nothing dropped or altered
    nulls = {k: None for k, p in schema["properties"].items() if sc.canon(p)[1]}
    with_nulls = {**full, **nulls}
    assert dataclasses.asdict(cls.from_dict(with_nulls)) == with_nulls
    minimal = sc.sample(schema, full=False)
    cls.from_dict(minimal)  # a payload with only required fields must still parse
    cls.from_dict({**full, "a_field_added_in_a_newer_api": 1})  # tolerant reader


def test_python_message_done_covers_exactly_the_terminal_server_statuses():
    terminal = {m.value for m in MessageStatus} - {MessageStatus.pending.value}
    for status in (m.value for m in MessageStatus):
        msg = pytypes_mod.Message.from_dict({**sc.sample(sc.SCHEMAS["MessageResponse"]), "status": status})
        assert msg.done is (status in terminal), status


# --------------------------------------------------------------------------- TypeScript SDK
def _tsc() -> Path | None:
    p = sc.TS_SDK / "node_modules" / ".bin" / "tsc"
    return p if p.exists() and shutil.which("node") else None  # tsc is a node script


def _emit_checks() -> str:
    src = (sc.TS_SDK / "src" / "types").as_posix()
    names = sorted({*TS_MODELS, *TS_REQUESTS})
    lines = [
        f'import type {{ {", ".join(names)} }} from "{src}";',
        "type Assert<T extends true> = T;",
        "type Mutual<A, B> = [A] extends [B] ? ([B] extends [A] ? true : false) : false;",
        "type Never<T> = [T] extends [never] ? true : false;",
    ]
    for ts_name, schema_name in TS_MODELS.items():
        overrides = TS_ENUM_NARROWING.get(ts_name, {})
        narrowed = {}
        for key, item_schema in TS_ITEM_NARROWING.get(ts_name, {}).items():
            assert sc.SCHEMAS[schema_name]["properties"][key].get("items") == {}, (
                f"{ts_name}.{key}: the schema now types its items; drop the narrowing and compare directly")
            narrowed[key] = f"({sc.ts_object(item_schema, request=False)})[]"
        expected = sc.ts_object(schema_name, request=False, enum_overrides=overrides, type_overrides=narrowed)
        lines.append(f"type Expected_{ts_name} = {expected};")
        # Same field names, in both directions (reported as the offending keys).
        lines.append(f"type {ts_name}__missing_in_sdk = Assert<Never<Exclude<keyof Expected_{ts_name}, keyof {ts_name}>>>;")
        lines.append(f"type {ts_name}__extra_in_sdk = Assert<Never<Exclude<keyof {ts_name}, keyof Expected_{ts_name}>>>;")
        # Per-field type, nullability and optionality (optional != required).
        for key in sc.SCHEMAS[schema_name].get("properties", {}):
            lines.append(
                f'type {ts_name}__{key} = Assert<Mutual<{ts_name}["{key}"], Expected_{ts_name}["{key}"]>>;'
            )
    for ts_name, schema_name in TS_REQUESTS.items():
        expected = sc.ts_object(schema_name, request=True)
        lines.append(f"type Expected_{ts_name} = {expected};")
        lines.append(f"type {ts_name}__assignable = Assert<[{ts_name}] extends [Expected_{ts_name}] ? true : false>;")
        lines.append(f"type {ts_name}__missing_in_sdk = Assert<Never<Exclude<keyof Expected_{ts_name}, keyof {ts_name}>>>;")
        lines.append(f"type {ts_name}__extra_in_sdk = Assert<Never<Exclude<keyof {ts_name}, keyof Expected_{ts_name}>>>;")
    return "\n".join(lines) + "\n"


def _explain(tsc_output: str, check_source: str) -> str:
    """tsc reports `Assert<false>` by position; name each failure by its type alias."""
    lines = check_source.splitlines()
    out = []
    for m in re.finditer(r"check\.ts\((\d+),\d+\): error (TS\d+): ([^\n]*)", tsc_output):
        line = lines[int(m.group(1)) - 1]
        alias = re.match(r"type (\w+)", line)
        out.append(f"{alias.group(1) if alias else line.strip()[:80]}: {m.group(2)} {m.group(3)[:110]}")
    return "\n".join(sorted(set(out))) or tsc_output


@pytest.mark.skipif(_tsc() is None, reason="needs node and the TypeScript SDK dependencies (cd sdks/typescript && npm ci)")
def test_typescript_types_match_the_schema(tmp_path):
    check = tmp_path / "check.ts"
    check.write_text(_emit_checks())
    (tmp_path / "tsconfig.json").write_text(
        '{"compilerOptions":{"strict":true,"noEmit":true,"skipLibCheck":true,"target":"ES2022",'
        '"module":"ESNext","moduleResolution":"Bundler","types":[]},"files":["check.ts"]}'
    )
    proc = subprocess.run([str(_tsc()), "-p", str(tmp_path / "tsconfig.json")], capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, "TypeScript SDK types drifted from the OpenAPI schema:\n" + _explain(proc.stdout + proc.stderr, check.read_text())


@pytest.mark.skipif(_tsc() is None, reason="needs node and the TypeScript SDK dependencies (cd sdks/typescript && npm ci)")
def test_typescript_parity_check_detects_drift(tmp_path):
    """The comparison itself must fail on a missing, extra, retyped, renulled and optional field."""
    src = (sc.TS_SDK / "src" / "types.ts").read_text()
    broken = (
        src.replace("  expires_at: string | null;\n", "", 1)  # missing
        .replace("  username: string;\n", "  username: string;\n  invented: string;\n", 1)  # extra
        .replace("  key_id: number;\n", "  key_id: string;\n", 1)  # wrong type
        .replace("  title: string | null;\n  project_id: number | null;", "  title: string;\n  project_id?: number | null;", 1)  # null + optional
    )
    assert broken != src
    (tmp_path / "types.ts").write_text(broken)
    check = _emit_checks().replace((sc.TS_SDK / "src" / "types").as_posix(), "./types")
    (tmp_path / "check.ts").write_text(check)
    (tmp_path / "tsconfig.json").write_text(
        '{"compilerOptions":{"strict":true,"noEmit":true,"skipLibCheck":true,"target":"ES2022",'
        '"module":"ESNext","moduleResolution":"Bundler","types":[]},"files":["check.ts"]}'
    )
    out = _explain(subprocess.run([str(_tsc()), "-p", str(tmp_path / "tsconfig.json")], capture_output=True, text=True, timeout=120).stdout, check)
    for needle in ("Me__missing_in_sdk", "Me__extra_in_sdk", "Me__key_id", "Conversation__title", "Conversation__project_id"):
        assert needle in out, f"{needle} not reported:\n{out}"
