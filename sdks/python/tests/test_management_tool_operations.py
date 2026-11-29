"""ManagementClient: typed access to uncertain tool operations."""
import json

import httpx
import pytest

from aiagent_platform import ConflictError, ManagementClient, ToolOperation

OP = {
    "id": 7, "workflow_run_id": 3, "execution_id": None, "step_key": "s1", "tool_id": "integration_call",
    "status": "uncertain", "side_effect": "external", "provider_idempotent": False, "tries": 1,
    "summary": {"method": "POST"}, "error": "no answer", "resolution": None, "resolution_kind": None,
    "has_result": False, "reconcilable": True, "created_at": "2026-11-29T10:00:00Z", "started_at": None,
    "finished_at": None, "uncertain_at": "2026-11-29T10:00:05Z", "future_field": 1,
}


def _client(handler):
    client = ManagementClient("http://api.test", transport=httpx.MockTransport(handler))
    client._http.headers["Authorization"] = "Bearer t"
    return client


def test_list_get_resolve_reconcile_are_typed_and_send_the_idempotency_key():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path == "/api/v1/tool-operations":
            return httpx.Response(200, json=[OP])
        if path == "/api/v1/tool-operations/7":
            return httpx.Response(200, json={**OP, "reference": {"request_id": "k"}, "decisions": []})
        if path.endswith("/resolve"):
            body = json.loads(request.content)
            return httpx.Response(200, json={**OP, "status": "completed", "resolution_kind": "owner_confirmed",
                                             "reference": None, "decisions": [{
                                                 "id": 1, "actor": "owner", "outcome": "applied",
                                                 "verified": False, "episode": 1, "evidence": {},
                                                 "note": body.get("note"), "created_at": "x"}]})
        if path.endswith("/reconcile"):
            return httpx.Response(409, json={"error": "conflict", "message": "already resolved"})
        return httpx.Response(404)

    with _client(handler) as client:
        listed = client.list_tool_operations(status="uncertain")
        assert isinstance(listed[0], ToolOperation) and listed[0].reconcilable and listed[0].decisions == []
        assert seen[-1].url.params["status"] == "uncertain" and "workflow_run_id" not in seen[-1].url.params
        assert client.get_tool_operation(7).reference == {"request_id": "k"}
        done = client.resolve_tool_operation(7, "confirmed_applied", note="seen", idempotency_key="k" * 20)
        assert done.resolution_kind == "owner_confirmed" and done.decisions[0].verified is False
        assert done.decisions[0].note == "seen"
        assert seen[-1].headers["Idempotency-Key"] == "k" * 20
        assert json.loads(seen[-1].content) == {"outcome": "confirmed_applied", "note": "seen"}
        with pytest.raises(ConflictError):
            client.reconcile_tool_operation(7)
        assert "Idempotency-Key" not in seen[-1].headers
