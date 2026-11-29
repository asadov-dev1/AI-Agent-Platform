"""safe_http reports whether a failed request may have reached the service
(the idempotency ledger treats a sent-but-unanswered write as uncertain)."""
import httpx
import pytest

from app.marketplace import safe_http


@pytest.mark.parametrize("error, sent", [
    (httpx.ConnectError("refused"), False),
    (httpx.ConnectTimeout("slow connect"), False),
    (httpx.ReadTimeout("no answer"), True),
    (httpx.RemoteProtocolError("dropped"), True),
])
async def test_failed_request_says_whether_it_was_sent(monkeypatch, error, sent):
    async def resolve(host):
        return "93.184.216.34"

    monkeypatch.setattr(safe_http, "resolve_public_address", resolve)

    def stream(self, *args, **kwargs):
        raise error

    monkeypatch.setattr(httpx.AsyncClient, "stream", stream)
    with pytest.raises(safe_http.ConnectorHttpError) as caught:
        await safe_http.request("POST", "https://api.example.com/x", json_body={})
    assert caught.value.sent is sent


async def test_refused_url_is_never_sent():
    with pytest.raises(safe_http.ConnectorHttpError) as caught:
        await safe_http.request("POST", "http://127.0.0.1/x")
    assert caught.value.sent is False
