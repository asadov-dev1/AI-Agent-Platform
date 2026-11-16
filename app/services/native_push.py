"""Native push delivery: FCM (Android) and APNs (iOS).

Credentials come only from settings (file paths / ids), are read lazily,
and are never logged. Each sender returns one of ``OK``, ``INVALID_TOKEN``
(the device token is permanently dead: the caller clears it) or ``FAILED``
(transient/config problem: keep the token). The HTTP client is injectable
so the wire format is testable without credentials or network.
"""
import asyncio
import json
import time
from pathlib import Path

import httpx
from jose import jwt

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)

OK, INVALID_TOKEN, FAILED = "ok", "invalid_token", "failed"

_FCM_SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
_TIMEOUT = httpx.Timeout(10.0)
_token_lock = asyncio.Lock()
_fcm_cache: dict[str, tuple[str, float]] = {}
_apns_cache: dict[str, tuple[str, float]] = {}


def fcm_enabled(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return bool(s.fcm_service_account_file)


def apns_enabled(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return bool(s.apns_key_file and s.apns_key_id and s.apns_team_id and s.apns_topic)


def _read(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


async def _fcm_access_token(client: httpx.AsyncClient, account: dict) -> str:
    key = account["client_email"]
    async with _token_lock:
        cached = _fcm_cache.get(key)
        if cached and cached[1] > time.time() + 60:
            return cached[0]
        now = int(time.time())
        assertion = jwt.encode(
            {
                "iss": account["client_email"], "scope": _FCM_SCOPE,
                "aud": account["token_uri"], "iat": now, "exp": now + 3600,
            },
            account["private_key"], algorithm="RS256",
        )
        response = await client.post(
            account["token_uri"],
            data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": assertion},
        )
        response.raise_for_status()
        body = response.json()
        _fcm_cache[key] = (body["access_token"], time.time() + int(body.get("expires_in", 3600)))
        return body["access_token"]


async def send_fcm(
    token: str, title: str, body: str, url: str, *, client: httpx.AsyncClient | None = None
) -> str:
    s = get_settings()
    if not fcm_enabled(s):
        return FAILED
    owns = client is None
    client = client or httpx.AsyncClient(timeout=_TIMEOUT)
    try:
        account = json.loads(await asyncio.to_thread(_read, s.fcm_service_account_file))
        access = await _fcm_access_token(client, account)
        response = await client.post(
            f"https://fcm.googleapis.com/v1/projects/{account['project_id']}/messages:send",
            headers={"Authorization": f"Bearer {access}"},
            json={"message": {
                "token": token,
                "notification": {"title": title, "body": body},
                "data": {"url": url},
                "android": {"priority": "HIGH"},
            }},
        )
        if response.status_code == 200:
            return OK
        # UNREGISTERED (404) / INVALID_ARGUMENT on the token (400): permanently dead.
        if response.status_code in (400, 404):
            return INVALID_TOKEN
        logger.warning("fcm_send_failed", extra={"status": response.status_code})
        return FAILED
    except (OSError, ValueError, KeyError, httpx.HTTPError):
        logger.warning("fcm_send_error", exc_info=True)
        return FAILED
    finally:
        if owns:
            await client.aclose()


async def _apns_jwt(s: Settings) -> str:
    async with _token_lock:
        cached = _apns_cache.get(s.apns_key_id or "")
        if cached and cached[1] > time.time():
            return cached[0]
        key = await asyncio.to_thread(_read, s.apns_key_file)
        token = jwt.encode(
            {"iss": s.apns_team_id, "iat": int(time.time())}, key,
            algorithm="ES256", headers={"kid": s.apns_key_id},
        )
        # Apple rejects provider tokens older than 1h and throttles refreshes below 20 min.
        _apns_cache[s.apns_key_id or ""] = (token, time.time() + 45 * 60)
        return token


async def send_apns(
    token: str, title: str, body: str, url: str, *, client: httpx.AsyncClient | None = None
) -> str:
    s = get_settings()
    if not apns_enabled(s):
        return FAILED
    host = "api.sandbox.push.apple.com" if s.apns_use_sandbox else "api.push.apple.com"
    owns = client is None
    client = client or httpx.AsyncClient(http2=True, timeout=_TIMEOUT)  # APNs is HTTP/2 only
    try:
        provider_token = await _apns_jwt(s)
        response = await client.post(
            f"https://{host}/3/device/{token}",
            headers={
                "authorization": f"bearer {provider_token}",
                "apns-topic": s.apns_topic,
                "apns-push-type": "alert",
                "apns-priority": "10",
            },
            json={"aps": {"alert": {"title": title, "body": body}, "sound": "default"}, "url": url},
        )
        if response.status_code == 200:
            return OK
        reason = ""
        try:
            reason = response.json().get("reason", "")
        except ValueError:
            pass
        if response.status_code == 410 or reason in ("BadDeviceToken", "Unregistered", "DeviceTokenNotForTopic"):
            return INVALID_TOKEN
        logger.warning("apns_send_failed", extra={"status": response.status_code, "reason": reason})
        return FAILED
    except (OSError, ValueError, KeyError, httpx.HTTPError, ImportError):
        logger.warning("apns_send_error", exc_info=True)
        return FAILED
    finally:
        if owns:
            await client.aclose()
