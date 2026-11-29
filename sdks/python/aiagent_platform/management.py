"""Key and webhook management, and resolution of uncertain tool operations.

These operations deliberately require an interactive login, not an API
key: a leaked key must never be able to mint, widen or revoke keys. A
``ManagementClient`` therefore signs in with username and password and
holds a short-lived access token.
"""
from __future__ import annotations

from typing import Any, Literal

import httpx

from .client import USER_AGENT, _to_error
from .errors import ConnectionFailed
from .types import ToolOperation

ResolveOutcome = Literal["confirmed_applied", "confirmed_not_applied", "unresolved"]


class ManagementClient:
    def __init__(self, base_url: str, *, timeout: float = 30.0, transport: httpx.BaseTransport | None = None):
        self._http = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout, transport=transport,
                                  headers={"User-Agent": USER_AGENT})
        self._refresh: str | None = None

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "ManagementClient":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.close()

    def login(self, username: str, password: str) -> None:
        tokens = self._call("POST", "/api/v1/auth/login", json_body={"username": username, "password": password})
        self._http.headers["Authorization"] = f"Bearer {tokens['access_token']}"
        self._refresh = tokens.get("refresh_token")

    def logout(self) -> None:
        """Revokes the session token; never raises."""
        try:
            self._call("POST", "/api/v1/auth/logout")
        except Exception:  # noqa: BLE001 - best effort
            pass
        self._http.headers.pop("Authorization", None)

    def _call(self, method: str, path: str, *, json_body: Any = None, params: dict[str, Any] | None = None,
              headers: dict[str, str] | None = None) -> Any:
        try:
            response = self._http.request(
                method, path, json=json_body, params={k: v for k, v in (params or {}).items() if v is not None},
                headers=headers)
        except httpx.HTTPError as exc:
            raise ConnectionFailed(f"{type(exc).__name__}: {exc}") from exc
        if not response.is_success:
            raise _to_error(response)
        return None if response.status_code == 204 or not response.content else response.json()

    # -- API keys ---------------------------------------------------------------------------
    def scopes(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v1/developer/scopes")

    def list_keys(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v1/developer/keys")

    def create_key(self, name: str, scopes: list[str], *, expires_in_days: int | None = None,
                   rate_limit_per_minute: int | None = None) -> dict[str, Any]:
        """The returned dict contains the plaintext ``key`` -- shown only once."""
        body = {"name": name, "scopes": scopes, "expires_in_days": expires_in_days,
                "rate_limit_per_minute": rate_limit_per_minute}
        return self._call("POST", "/api/v1/developer/keys", json_body={k: v for k, v in body.items() if v is not None})

    def rotate_key(self, key_id: int, *, grace_hours: int | None = None) -> dict[str, Any]:
        body = {"grace_hours": grace_hours} if grace_hours is not None else None
        return self._call("POST", f"/api/v1/developer/keys/{key_id}/rotate", json_body=body)

    def revoke_key(self, key_id: int) -> None:
        self._call("DELETE", f"/api/v1/developer/keys/{key_id}")

    def key_usage(self, key_id: int) -> dict[str, Any]:
        return self._call("GET", f"/api/v1/developer/keys/{key_id}/usage")

    # -- webhooks ---------------------------------------------------------------------------
    def webhook_events(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v1/developer/webhook-events")

    def list_webhooks(self) -> list[dict[str, Any]]:
        return self._call("GET", "/api/v1/developer/webhooks")

    def create_webhook(self, url: str, event_types: list[str], description: str = "") -> dict[str, Any]:
        """The returned dict contains the signing ``secret`` -- shown only once."""
        return self._call("POST", "/api/v1/developer/webhooks",
                          json_body={"url": url, "event_types": event_types, "description": description})

    def update_webhook(self, webhook_id: int, **fields: Any) -> dict[str, Any]:
        return self._call("PATCH", f"/api/v1/developer/webhooks/{webhook_id}", json_body=fields)

    def rotate_webhook_secret(self, webhook_id: int) -> dict[str, Any]:
        return self._call("POST", f"/api/v1/developer/webhooks/{webhook_id}/rotate-secret")

    def delete_webhook(self, webhook_id: int) -> None:
        self._call("DELETE", f"/api/v1/developer/webhooks/{webhook_id}")

    def test_webhook(self, webhook_id: int) -> dict[str, Any]:
        return self._call("POST", f"/api/v1/developer/webhooks/{webhook_id}/test")

    def deliveries(self, webhook_id: int, *, status: str | None = None, before_id: int | None = None,
                   limit: int = 50) -> list[dict[str, Any]]:
        return self._call("GET", f"/api/v1/developer/webhooks/{webhook_id}/deliveries",
                          params={"status": status, "before_id": before_id, "limit": limit})

    def redeliver(self, webhook_id: int, delivery_id: int) -> dict[str, Any]:
        return self._call("POST", f"/api/v1/developer/webhooks/{webhook_id}/deliveries/{delivery_id}/redeliver")

    # -- uncertain tool operations ----------------------------------------------------------
    # Owner-only. A final decision is irreversible. Pass the same
    # ``idempotency_key`` (16-64 chars of [A-Za-z0-9_-]) when retrying a
    # decision: the retry gets the first answer instead of a conflict. The
    # platform does not guarantee exactly-once effects in external systems.
    def list_tool_operations(self, *, status: str | None = None, workflow_run_id: int | None = None,
                             execution_id: int | None = None, before_id: int | None = None,
                             limit: int = 30) -> list[ToolOperation]:
        rows = self._call("GET", "/api/v1/tool-operations", params={
            "status": status, "workflow_run_id": workflow_run_id, "execution_id": execution_id,
            "before_id": before_id, "limit": limit})
        return [ToolOperation.from_dict(r) for r in rows]

    def get_tool_operation(self, operation_id: int) -> ToolOperation:
        """With the decision history and the recorded reference."""
        return ToolOperation.from_dict(self._call("GET", f"/api/v1/tool-operations/{operation_id}"))

    def resolve_tool_operation(self, operation_id: int, outcome: ResolveOutcome, *, note: str | None = None,
                               idempotency_key: str | None = None) -> ToolOperation:
        """Records the owner's decision: ``confirmed_applied`` /
        ``confirmed_not_applied`` settle it (shown as owner-confirmed, never
        as verified); ``unresolved`` records that it is still unknown."""
        body: dict[str, Any] = {"outcome": outcome}
        if note is not None:
            body["note"] = note
        return ToolOperation.from_dict(self._call(
            "POST", f"/api/v1/tool-operations/{operation_id}/resolve", json_body=body,
            headers={"Idempotency-Key": idempotency_key} if idempotency_key else None))

    def reconcile_tool_operation(self, operation_id: int, *, idempotency_key: str | None = None) -> ToolOperation:
        """Asks the external system what happened (never re-executes the
        call). Settles it as verified when the outcome is established;
        otherwise records an unresolved check and it stays uncertain."""
        return ToolOperation.from_dict(self._call(
            "POST", f"/api/v1/tool-operations/{operation_id}/reconcile",
            headers={"Idempotency-Key": idempotency_key} if idempotency_key else None))
