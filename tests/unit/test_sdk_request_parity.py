"""Requests, responses, pagination and error handling of the SDKs versus the API.

Every SDK method (Python sync, Python async, TypeScript) is invoked with the
smallest and the fullest argument set. Each request that leaves the SDK is
recorded at the HTTP boundary and checked against the OpenAPI operation it
claims to call: path, query parameters (names, types, bounds, required),
headers (``Idempotency-Key`` pattern) and JSON/multipart bodies (unknown or
missing properties, types, nullability, bounds). The three SDKs must also send
byte-identical requests for the same case. Replies are schema-valid samples fed
back through each SDK. Finally, real error responses produced by the
application's own exception handlers are mapped by every SDK and compared.
"""
from __future__ import annotations

import asyncio
import inspect
import io
import json
import re
import shutil
import subprocess
import sys
from urllib.parse import parse_qsl

import httpx
import pytest

from tests.unit import sdk_contract_support as sc

sys.path.insert(0, str(sc.PY_SDK))
from aiagent_platform import AsyncClient, Client  # noqa: E402
from aiagent_platform import errors as py_errors  # noqa: E402

KEY = "idem_key_0123456789"
BASE = "http://sdk.test"
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}

# Mirrors CASES in sdks/typescript/test/contract-recorder.mjs (same names, same arguments).
CASES = {
    "me": lambda c: c.me(),
    "catalog.models": lambda c: c.catalog.models(),
    "catalog.tools": lambda c: c.catalog.tools(),
    "agents.list": lambda c: c.agents.list(),
    "conversations.create.min": lambda c: c.conversations.create(),
    "conversations.create.max": lambda c: c.conversations.create("T", project_id=7),
    "conversations.list.min": lambda c: c.conversations.list(),
    "conversations.list.max": lambda c: c.conversations.list(before_id=9, limit=20, project_id=7),
    "conversations.messages.min": lambda c: c.conversations.messages(3, after_id=0, limit=50),
    "conversations.messages.max": lambda c: c.conversations.messages(3, after_id=4, limit=10),
    "conversations.send.min": lambda c: c.conversations.send(3, "hi"),
    "conversations.send.max": lambda c: c.conversations.send(
        3, "hi", model="m/x", agent_id="general", file_ids=[5, 6], idempotency_key=KEY),
    "conversations.stream": lambda c: c.conversations.stream(3, cursor="1:2"),
    "executions.list.min": lambda c: c.executions.list(),
    "executions.list.max": lambda c: c.executions.list(conversation_id=3, before_id=9, limit=20),
    "executions.get": lambda c: c.executions.get(4),
    "executions.events.min": lambda c: c.executions.events(4),
    "executions.events.max": lambda c: c.executions.events(4, after_sequence=2, limit=50),
    "executions.cancel": lambda c: c.executions.cancel(4),
    "workflows.list.min": lambda c: c.workflows.list(),
    "workflows.list.max": lambda c: c.workflows.list(before_id=9, limit=20),
    "workflows.get": lambda c: c.workflows.get(2),
    "workflows.run.min": lambda c: c.workflows.run(2),
    "workflows.run.max": lambda c: c.workflows.run(2, "go", idempotency_key=KEY),
    "workflows.get_run": lambda c: c.workflows.get_run(8),
    "workflows.list_runs.min": lambda c: c.workflows.list_runs(),
    "workflows.list_runs.max": lambda c: c.workflows.list_runs(workflow_id=2, trigger="goal", before_id=9, limit=20),
    "workflows.cancel_run": lambda c: c.workflows.cancel_run(8),
    "workflows.run_goal.min": lambda c: c.workflows.run_goal("write a summary of the report"),
    "workflows.run_goal.max": lambda c: c.workflows.run_goal(
        "write a summary of the report", project_id=3,
        budget={"max_tokens": 5000, "max_duration_seconds": 60, "max_revisions": 1, "max_cost_usd": 1.5},
        require_plan_approval=True, critic_model="m/critic", verify_output=False, idempotency_key=KEY),
    "goals.list.min": lambda c: c.goals.list(),
    "goals.list.max": lambda c: c.goals.list(before_id=9, limit=20),
    "goals.get": lambda c: c.goals.get(6),
    "goals.create.min": lambda c: c.goals.create("Ship it"),
    "goals.create.max": lambda c: c.goals.create(
        "Ship it", description="d", run_prompt="do the thing now", importance=4,
        deadline_at="2027-01-01T00:00:00Z", interval_minutes=60, milestones=[{"title": "m1", "done": False}]),
    "goals.action.pause": lambda c: c.goals.action(6, "pause"),
    "goals.action.resume": lambda c: c.goals.action(6, "resume"),
    "goals.action.cancel": lambda c: c.goals.action(6, "cancel"),
    "files.list.min": lambda c: c.files.list(3),
    "files.list.max": lambda c: c.files.list(3, before_id=9, limit=20),
    "files.upload.min": lambda c: c.files.upload(3, io.BytesIO(b"hi"), filename="a.txt"),
    "files.upload.max": lambda c: c.files.upload(
        3, io.BytesIO(b"hi"), filename="a.txt", content_type="text/plain", idempotency_key=KEY),
    "files.get": lambda c: c.files.get(5),
    "files.text": lambda c: c.files.text(5),
    "files.download": lambda c: c.files.download(5),
    "files.delete": lambda c: c.files.delete(5),
    "usage.summary": lambda c: c.usage.summary(),
    "usage.quota": lambda c: c.usage.quota(),
}

# Declared by the API but intentionally not exposed by the SDK: the conversation stream resumes with
# the single opaque `cursor`, which supersedes the lower-level execution_id/sequence pair.
UNEXPOSED_PARAMS = {
    ("GET", "/api/v1/conversations/{}/messages/stream", "execution_id"),
    ("GET", "/api/v1/conversations/{}/messages/stream", "sequence"),
}


# --------------------------------------------------------------------------- recording
def _record(request: httpx.Request) -> dict:
    ctype = request.headers.get("content-type", "")
    body, form = None, None
    if request.content and "json" in ctype:
        body = json.loads(request.content)
    elif "multipart/form-data" in ctype:
        form = [
            [m.group(1), m.group(2), m.group(3)]
            for m in re.finditer(
                rb'name="([^"]+)"; filename="([^"]*)"\r\nContent-Type: ([^\r\n]*)', request.content)
        ]
        form = [[a.decode(), b.decode(), c.decode()] for a, b, c in form]
    return {
        "method": request.method,
        "path": request.url.path,
        "query": dict(parse_qsl(request.url.query.decode())),
        "idempotency_key": request.headers.get("idempotency-key"),
        "json": body,
        "form": form,
    }


def _reply(rec: dict) -> httpx.Response:
    """A schema-valid reply for the operation the request belongs to."""
    if rec["path"].endswith("/messages/stream"):
        return httpx.Response(200, text="event: stream_ready\ndata: {}\n\n", headers={"content-type": "text/event-stream"})
    if rec["path"].endswith("/content"):  # binary download: FastAPI documents no schema for it
        return httpx.Response(200, content=b"\x01\x02\x03", headers={"content-type": "application/octet-stream"})
    template, op = sc.match_operation(rec["method"], rec["path"])
    status = next(k for k in op["responses"] if k.startswith("2"))
    content = op["responses"][status].get("content", {})
    if "application/json" not in content:
        return httpx.Response(int(status), content=b"" if status == "204" else b"\x01\x02\x03")
    return httpx.Response(int(status), json=sc.sample(content["application/json"]["schema"]))


async def _drive(result):
    if inspect.isawaitable(result):
        return await result
    if hasattr(result, "__aiter__"):
        return [e async for e in result]
    if inspect.isgenerator(result):
        return list(result)
    return result


def _run_python(kind: str) -> tuple[dict[str, dict], dict[str, object]]:
    recs: dict[str, dict] = {}
    returned: dict[str, object] = {}

    async def go():
        for name, case in CASES.items():
            seen: list[dict] = []

            def handler(request: httpx.Request, seen=seen):
                rec = _record(request)
                seen.append(rec)
                return _reply(rec)

            transport = httpx.MockTransport(handler)
            if kind == "async":
                client = AsyncClient("k_test", base_url=BASE, max_retries=0, transport=transport)
                try:
                    returned[name] = await _drive(case(client))
                finally:
                    await client.aclose()
            else:
                client = Client("k_test", base_url=BASE, max_retries=0, transport=transport)
                try:
                    returned[name] = await _drive(case(client))
                finally:
                    client.close()
            assert len(seen) == 1, f"{name}: expected 1 request, saw {len(seen)}"
            recs[name] = seen[0]

    asyncio.run(go())
    return recs, returned


@pytest.fixture(scope="module")
def py_sync():
    return _run_python("sync")


@pytest.fixture(scope="module")
def py_async():
    return _run_python("async")


def _node_ready() -> bool:
    return bool(shutil.which("node")) and (sc.TS_SDK / "dist" / "index.js").exists()


NEEDS_TS = pytest.mark.skipif(not _node_ready(), reason="needs node and the built TypeScript SDK (cd sdks/typescript && npm ci && npm run build)")


@pytest.fixture(scope="module")
def ts_calls():
    if not _node_ready():
        pytest.skip("needs node and the built TypeScript SDK")
    proc = subprocess.run(["node", "test/contract-recorder.mjs", "calls"], cwd=sc.TS_SDK, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


# --------------------------------------------------------------------------- request validation
def check_request(name: str, rec: dict) -> None:
    where = f"{name}: {rec['method']} {rec['path']}"
    matched = sc.match_operation(rec["method"], rec["path"])
    assert matched, f"{where} is not an operation of the public OpenAPI document"
    template, op = matched

    for param in (p for p in op.get("parameters", []) if p["in"] == "path"):
        pass  # path parameters are covered by the template match; their values are checked below
    segs = dict(zip(re.findall(r"\{(\w+)\}", template), re.match(re.sub(r"\{\w+\}", "([^/]+)", template), rec["path"]).groups()))
    for param in (p for p in op.get("parameters", []) if p["in"] == "path"):
        raw = segs[param["name"]]
        schema = param["schema"]
        value = int(raw) if schema.get("type") == "integer" else raw
        try:
            sc.validate(value, schema)
        except sc.Invalid as exc:
            raise AssertionError(f"{where}: path parameter {param['name']}: {exc}") from exc

    declared = sc.query_params(op)
    unknown = sorted(set(rec["query"]) - set(declared))
    assert not unknown, f"{where}: query parameters the API does not declare: {unknown}"
    for pname, param in declared.items():
        if param.get("required"):
            assert pname in rec["query"], f"{where}: required query parameter {pname} not sent"
    for pname, raw in rec["query"].items():
        schema, _ = sc.split_nullable(declared[pname]["schema"])
        kind = sc.deref(schema).get("type")
        value = int(raw) if kind == "integer" else (raw.lower() == "true" if kind == "boolean" else raw)
        try:
            sc.validate(value, declared[pname]["schema"])
        except sc.Invalid as exc:
            raise AssertionError(f"{where}: query parameter {pname}: {exc}") from exc

    if rec["idempotency_key"] is not None:
        header = next((p for p in op.get("parameters", []) if p["in"] == "header" and p["name"].lower() == "idempotency-key"), None)
        assert header, f"{where}: sends Idempotency-Key but the operation does not accept it"
        sc.validate(rec["idempotency_key"], header["schema"], "Idempotency-Key")

    json_schema = sc.request_body_schema(op, "application/json")
    form_schema = sc.request_body_schema(op, "multipart/form-data")
    if rec["json"] is not None:
        assert json_schema, f"{where}: sends a JSON body but the operation takes none"
        try:
            sc.validate(rec["json"], json_schema)
        except sc.Invalid as exc:
            raise AssertionError(f"{where}: request body: {exc}") from exc
    elif json_schema and op["requestBody"].get("required"):
        raise AssertionError(f"{where}: the operation requires a JSON body and none was sent")
    if rec["form"] is not None:
        assert form_schema, f"{where}: sends multipart but the operation takes none"
        fields = {f[0] for f in rec["form"]}
        want = sc.deref(form_schema)
        assert fields == set(want["properties"]), f"{where}: multipart fields {sorted(fields)} != {sorted(want['properties'])}"
    elif form_schema:
        raise AssertionError(f"{where}: the operation requires multipart and none was sent")


@pytest.mark.parametrize("variant", ["py_sync", "py_async"])
def test_python_requests_are_valid_against_openapi(variant, request):
    recs, _ = request.getfixturevalue(variant)
    assert set(recs) == set(CASES)
    for name, rec in recs.items():
        check_request(name, rec)


@NEEDS_TS
def test_typescript_requests_are_valid_against_openapi(ts_calls):
    assert set(ts_calls) == set(CASES), set(ts_calls) ^ set(CASES)
    for name, rec in ts_calls.items():
        check_request(name, rec)


def _effective(rec: dict) -> dict:
    """The request as the server will interpret it: omitted body properties take the schema default.
    (An SDK may send a default explicitly or leave it out; both must mean the same thing.)"""
    if rec["json"] is None:
        return rec
    _, op = sc.match_operation(rec["method"], rec["path"])
    schema = sc.deref(sc.request_body_schema(op, "application/json"))
    body = {k: p["default"] for k, p in schema.get("properties", {}).items() if "default" in p}
    return {**rec, "json": {**body, **rec["json"]}}


@NEEDS_TS
def test_all_three_sdks_send_equivalent_requests(py_sync, py_async, ts_calls):
    for name in CASES:
        assert py_sync[0][name] == py_async[0][name], f"{name}: Python sync and async differ"
        py, ts = _effective(py_sync[0][name]), _effective(ts_calls[name])
        assert py == ts, f"{name}: Python and TypeScript differ\n{py}\n{ts}"


# --------------------------------------------------------------------------- coverage
def test_every_sdk_operation_is_exercised_by_a_case(py_sync):
    from tests.unit.test_sdk_openapi_contract import API_KEY_SOURCES, _calls

    exercised = set()
    for rec in py_sync[0].values():
        template, _ = sc.match_operation(rec["method"], rec["path"])
        exercised.add((rec["method"], sc.norm(template)))
    sdk_ops = set().union(*(_calls(p) for p in API_KEY_SOURCES))
    assert not sorted(sdk_ops - exercised), f"SDK operations without a contract case (add one): {sorted(sdk_ops - exercised)}"


def test_sdk_exposes_every_declared_query_parameter_and_body_property(py_sync):
    """No silently unreachable API option: each declared query parameter, optional
    body property and accepted header of an SDK-used operation is sent by some case."""
    used: dict[tuple[str, str], dict] = {}
    for rec in py_sync[0].values():
        template, op = sc.match_operation(rec["method"], rec["path"])
        entry = used.setdefault((rec["method"], sc.norm(template)), {"op": op, "query": set(), "body": set(), "idem": False})
        entry["query"] |= set(rec["query"])
        entry["body"] |= set((rec["json"] or {}))
        entry["idem"] |= rec["idempotency_key"] is not None
    gaps = []
    for (method, template), e in used.items():
        for pname in sc.query_params(e["op"]):
            if pname not in e["query"] and (method, template, pname) not in UNEXPOSED_PARAMS:
                gaps.append(f"{method} {template}: query parameter {pname}")
        schema = sc.request_body_schema(e["op"], "application/json")
        if schema:
            for prop in sc.deref(schema).get("properties", {}):
                if prop not in e["body"]:
                    gaps.append(f"{method} {template}: body property {prop}")
        if any(p["in"] == "header" and p["name"].lower() == "idempotency-key" for p in e["op"].get("parameters", [])) and not e["idem"]:
            gaps.append(f"{method} {template}: Idempotency-Key")
    assert not gaps, "API options the SDK cannot send:\n  " + "\n  ".join(sorted(gaps))


def test_list_operations_expose_keyset_pagination_and_stay_within_server_limits(py_sync):
    paginated = []
    for name, rec in py_sync[0].items():
        template, op = sc.match_operation(rec["method"], rec["path"])
        declared = sc.query_params(op)
        if rec["method"] == "GET" and "limit" in declared:
            paginated.append(name)
            cursor = [p for p in ("before_id", "after_id", "after_sequence") if p in declared]
            assert cursor, f"{name}: paged operation without a cursor parameter"
            if name.endswith(".max"):
                assert "limit" in rec["query"] and any(c in rec["query"] for c in cursor), name
            limit = int(rec["query"].get("limit", declared["limit"]["schema"].get("default", 1)))
            assert declared["limit"]["schema"]["minimum"] <= limit <= declared["limit"]["schema"]["maximum"], name
    assert len(paginated) >= 12, paginated  # conversations, messages, executions, events, workflows, runs, goals, files


# --------------------------------------------------------------------------- responses
def test_python_methods_parse_schema_valid_replies(py_sync, py_async):
    from aiagent_platform import types as t

    typed = {
        "me": t.Me, "agents.list": t.Agent, "conversations.create.min": t.Conversation,
        "conversations.list.min": t.Conversation, "conversations.messages.min": t.Message,
        "conversations.send.min": t.Message, "executions.get": t.Execution, "executions.list.min": t.Execution,
        "executions.events.min": t.ExecutionEvent, "workflows.list.min": t.Workflow, "workflows.get": t.Workflow,
        "workflows.get_run": t.WorkflowRun, "workflows.list_runs.min": t.WorkflowRun, "workflows.cancel_run": t.WorkflowRun,
        "workflows.run.min": t.WorkflowRun, "workflows.run_goal.min": t.WorkflowRun, "goals.list.min": t.Goal,
        "goals.get": t.Goal, "goals.create.min": t.Goal, "goals.action.pause": t.Goal, "files.list.min": t.File,
        "files.upload.min": t.File, "files.get": t.File,
    }
    for variant in (py_sync, py_async):
        for name, cls in typed.items():
            value = variant[1][name]
            for item in value if isinstance(value, list) else [value]:
                assert isinstance(item, cls), f"{name}: {type(item)}"
    # Fields the SDK used to drop must now reach the caller.
    run = py_sync[1]["workflows.get_run"]
    assert run.output and run.step_results and run.cost_usd and run.started_at
    assert py_sync[1]["goals.get"].milestones
    # Untyped passthroughs return the server payload unchanged.
    assert set(py_sync[1]["usage.quota"]) == set(sc.SCHEMAS["QuotaStatusResponse"]["properties"])
    assert set(py_sync[1]["files.text"]) == set(sc.SCHEMAS["FileTextResponse"]["properties"])
    assert set(py_sync[1]["usage.summary"]) == set(sc.SCHEMAS["UsageSummary"]["properties"])
    assert py_sync[1]["files.download"] == b"\x01\x02\x03" and py_sync[1]["files.delete"] is None


# --------------------------------------------------------------------------- errors
def _server_error_cases() -> list[dict]:
    """Real responses from the application's own handlers, plus the FastAPI/proxy shapes."""
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient

    from app.api.middleware.error_handling import register_exception_handlers
    from app.core import exceptions as ex

    def subclasses(cls):
        for sub in cls.__subclasses__():
            yield sub
            yield from subclasses(sub)

    classes = {ex.AppError, *subclasses(ex.AppError)}
    api = FastAPI()
    register_exception_handlers(api)
    makers = {}
    for cls in sorted(classes, key=lambda c: c.__name__):
        try:
            makers[cls.__name__] = cls("something went wrong") if cls is not ex.RateLimitExceededError else cls("slow down", retry_after_seconds=7)
        except TypeError:
            try:
                makers[cls.__name__] = cls()
            except TypeError:
                continue  # needs bespoke constructor args; its status code is its class attribute, covered by siblings

    def route(exc):
        async def handler():
            raise exc
        return handler

    for name, exc in makers.items():
        api.add_api_route(f"/err/{name}", route(exc))

    @api.get("/http404")
    async def http404():
        raise HTTPException(404, "Not Found")

    @api.get("/validation/{n}")
    async def validation(n: int):
        return {}

    cases = []
    with TestClient(api, raise_server_exceptions=False) as client:
        for name in makers:
            r = client.get(f"/err/{name}")
            cases.append({"label": name, "status": r.status_code, "body": r.text, "headers": {**dict(r.headers), "x-request-id": "req-1"}})
        for label, r in (("http404", client.get("/http404")), ("fastapi-422", client.get("/validation/abc"))):
            cases.append({"label": label, "status": r.status_code, "body": r.text, "headers": {**dict(r.headers), "x-request-id": "req-1"}})
    cases += [
        {"label": "proxy-502-html", "status": 502, "body": "<html>Bad Gateway</html>", "headers": {"content-type": "text/html"}},
        {"label": "empty-503", "status": 503, "body": "", "headers": {"retry-after": "3"}},
        {"label": "quota-429", "status": 429, "body": json.dumps({"error": "quota_exceeded", "message": "monthly quota"}), "headers": {"retry-after": "60"}},
        {"label": "gone-410", "status": 410, "body": "{}", "headers": {}},
        {"label": "payload-413", "status": 413, "body": json.dumps({"error": "payload_too_large", "message": "too big"}), "headers": {}},
    ]
    return cases


def _expected_class(status: int, code: str) -> str:
    if status == 401:
        return "AuthenticationError"
    if status == 403:
        return "PermissionDeniedError"
    if status == 404:
        return "NotFoundError"
    if status == 409:
        return "ConflictError"
    if status in (400, 413, 422):
        return "ValidationError"
    if status == 429:
        return "QuotaExceededError" if "quota" in code.lower() else "RateLimitError"
    if status >= 500:
        return "ServerError"
    return "APIError"


def _python_error(case: dict) -> dict:
    transport = httpx.MockTransport(lambda r: httpx.Response(case["status"], content=case["body"].encode(), headers=case["headers"]))
    client = Client("k", base_url=BASE, max_retries=0, transport=transport)
    try:
        client.me()
    except py_errors.APIError as exc:
        return {"name": type(exc).__name__, "status": exc.status, "code": exc.code, "message": str(exc),
                "retryAfter": exc.retry_after, "requestId": exc.request_id}
    raise AssertionError("no error raised")


def test_error_envelope_fields_match_between_server_and_python_sdk():
    cases = _server_error_cases()
    assert len(cases) >= 12
    for case in cases:
        got = _python_error(case)
        envelope = {}
        try:
            parsed = json.loads(case["body"])
            envelope = parsed if isinstance(parsed, dict) else {}
        except ValueError:
            pass
        code = str(envelope.get("error") or "http_error")
        assert got["status"] == case["status"], case["label"]
        assert got["code"] == code, case["label"]
        assert got["name"] == _expected_class(case["status"], code), f"{case['label']}: {got['name']}"
        assert got["requestId"] == case["headers"].get("x-request-id"), case["label"]
        retry = case["headers"].get("retry-after")
        assert got["retryAfter"] == (float(retry) if retry else None), case["label"]
        if "message" in envelope:
            assert got["message"].endswith(str(envelope["message"])), case["label"]


@NEEDS_TS
def test_typescript_maps_every_error_exactly_like_python():
    cases = _server_error_cases()
    proc = subprocess.run(["node", "test/contract-recorder.mjs", "errors"], cwd=sc.TS_SDK, input=json.dumps(
        [{"status": c["status"], "body": c["body"], "headers": c["headers"]} for c in cases]),
        capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    for case, ts in zip(cases, json.loads(proc.stdout)):
        py = _python_error(case)
        assert ts == py, f"{case['label']}:\n  python     {py}\n  typescript {ts}"


def test_every_error_status_the_api_declares_for_sdk_operations_is_handled_explicitly():
    explicit = {400, 401, 403, 404, 409, 413, 422, 429}
    declared = set()
    for rec_path, item in sc.PUBLIC["paths"].items():
        for method, op in item.items():
            if method.upper() in HTTP_METHODS:
                declared |= {int(s) for s in op["responses"] if s.isdigit() and int(s) >= 400}
    assert declared <= explicit, f"statuses the SDK maps only generically: {sorted(declared - explicit)}"
    # The declared 422 body is FastAPI's `detail` list; the SDK turns it into a message.
    assert "HTTPValidationError" in sc.SCHEMAS
