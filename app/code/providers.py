"""GitHub / GitLab REST access: token verification, repository listing,
permission lookup and pull/merge-request creation.

Only operator-allowed hosts (Settings.code_hosts) are contacted, over
https, with redirects disabled, short timeouts and bounded responses.
Tokens are sent only as an Authorization header to that host's API.
"""
from dataclasses import dataclass
from urllib.parse import quote

import httpx

from app.core.config import Settings

_TIMEOUT = 15.0


class ProviderError(Exception):
    """A provider failure with a message that is safe to show the user."""


@dataclass(frozen=True)
class RepoInfo:
    path: str
    clone_url: str
    default_branch: str
    private: bool
    can_push: bool


def _api_base(provider: str, host: str) -> str:
    return "https://api.github.com" if provider == "github" and host == "github.com" else (
        f"https://{host}/api/v3" if provider == "github" else f"https://{host}/api/v4"
    )


def _headers(provider: str, token: str) -> dict[str, str]:
    if provider == "github":
        return {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    return {"PRIVATE-TOKEN": token, "Accept": "application/json"}


async def _request(
    settings: Settings, method: str, host: str, token: str, path: str, *, params=None, json=None,
    transport: httpx.AsyncBaseTransport | None = None,
):
    provider = settings.code_hosts.get(host)
    if provider is None:
        raise ProviderError(f"Git host not allowed: {host}")
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, transport=transport) as client:
        try:
            response = await client.request(
                method, _api_base(provider, host) + path, headers=_headers(provider, token),
                params=params, json=json,
            )
        except httpx.HTTPError as exc:
            raise ProviderError(f"{host} is unreachable ({type(exc).__name__})") from exc
    if response.status_code in (401, 403):
        raise ProviderError(f"{host} rejected the token (HTTP {response.status_code}); check its scopes")
    if response.status_code == 404:
        raise ProviderError("Not found on the provider (or the token cannot see it)")
    if response.status_code == 422 or response.status_code == 409:
        raise ProviderError(f"{host} refused the request: {_message(response)}")
    if response.status_code >= 400:
        raise ProviderError(f"{host} returned HTTP {response.status_code}")
    if len(response.content) > 2_000_000:
        raise ProviderError("Provider response is too large")
    return response.json()


def _message(response: httpx.Response) -> str:
    try:
        data = response.json()
        msg = data.get("message") or data.get("error") or ""
        if isinstance(msg, (list, dict)):
            msg = str(msg)
        return str(msg)[:300] or f"HTTP {response.status_code}"
    except ValueError:
        return f"HTTP {response.status_code}"


async def verify_token(settings: Settings, host: str, token: str, transport=None) -> str:
    data = await _request(settings, "GET", host, token, "/user", transport=transport)
    login = data.get("login") or data.get("username")
    if not login:
        raise ProviderError("The provider did not identify the account")
    return str(login)[:100]


def _repo_info(provider: str, data: dict) -> RepoInfo:
    if provider == "github":
        return RepoInfo(
            path=data["full_name"], clone_url=data["clone_url"], default_branch=data.get("default_branch") or "main",
            private=bool(data.get("private")), can_push=bool((data.get("permissions") or {}).get("push")),
        )
    perms = data.get("permissions") or {}
    access = max(
        (perms.get("project_access") or {}).get("access_level", 0),
        (perms.get("group_access") or {}).get("access_level", 0),
    )
    return RepoInfo(
        path=data["path_with_namespace"], clone_url=data["http_url_to_repo"],
        default_branch=data.get("default_branch") or "main",
        private=data.get("visibility") != "public", can_push=access >= 30,
    )


async def list_repositories(settings: Settings, host: str, token: str, transport=None) -> list[RepoInfo]:
    provider = settings.code_hosts[host]
    if provider == "github":
        data = await _request(settings, "GET", host, token, "/user/repos",
                              params={"per_page": 50, "sort": "updated"}, transport=transport)
    else:
        data = await _request(settings, "GET", host, token, "/projects",
                              params={"membership": "true", "per_page": 50, "order_by": "last_activity_at"},
                              transport=transport)
    return [_repo_info(provider, item) for item in data if isinstance(item, dict)]


async def get_repository(settings: Settings, host: str, token: str, path: str, transport=None) -> RepoInfo:
    provider = settings.code_hosts[host]
    ref = f"/repos/{quote(path, safe='/')}" if provider == "github" else f"/projects/{quote(path, safe='')}"
    return _repo_info(provider, await _request(settings, "GET", host, token, ref, transport=transport))


async def create_pull_request(
    settings: Settings, host: str, token: str, path: str, *, head: str, base: str, title: str, body: str,
    draft: bool = True, transport=None,
) -> dict:
    """Returns {"url", "number"}. Opened as a draft where the provider supports it."""
    provider = settings.code_hosts[host]
    if provider == "github":
        data = await _request(
            settings, "POST", host, token, f"/repos/{quote(path, safe='/')}/pulls",
            json={"title": title, "head": head, "base": base, "body": body, "draft": draft}, transport=transport,
        )
        return {"url": data.get("html_url"), "number": data.get("number")}
    data = await _request(
        settings, "POST", host, token, f"/projects/{quote(path, safe='')}/merge_requests",
        json={"source_branch": head, "target_branch": base, "title": f"Draft: {title}" if draft else title, "description": body},
        transport=transport,
    )
    return {"url": data.get("web_url"), "number": data.get("iid")}
