"""SSRF guards of the http_fetch tool. No test here opens a connection."""
import asyncio
import socket

import pytest

from app.tools import http_fetch_tool
from app.tools.base import ToolExecutionError
from app.tools.http_fetch_tool import (
    HttpFetchTool,
    is_public_address,
    resolve_public_address,
    to_plain_text,
    validate_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",  # not https
        "ftp://example.com/x",
        "file:///etc/passwd",
        "https://user:pw@example.com/",  # credentials
        "https://example.com:8443/",  # non-default port
        "https://example.com:22/",
        "https:///nohost",
        "https://[::1",  # malformed
        "gopher://example.com",
        "javascript:alert(1)",
    ],
)
def test_url_validation_rejects(url):
    with pytest.raises(ToolExecutionError):
        validate_url(url)


def test_url_validation_accepts_plain_https():
    assert validate_url("https://example.com") == ("example.com", "/")
    assert validate_url("https://Example.com:443/a/b?q=1#frag") == ("example.com", "/a/b?q=1")


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1", "10.0.0.5", "172.17.0.2", "192.168.1.1", "169.254.169.254",
        "100.64.0.1", "0.0.0.0", "224.0.0.1", "255.255.255.255", "::1", "fe80::1",
        "fc00::1", "::ffff:127.0.0.1", "::ffff:10.0.0.1", "not-an-ip", "",
    ],
)
def test_non_public_addresses_are_rejected(address):
    assert is_public_address(address) is False


@pytest.mark.parametrize("address", ["93.184.216.34", "8.8.8.8", "2606:4700:4700::1111"])
def test_public_addresses_are_accepted(address):
    assert is_public_address(address) is True


def _fake_resolver(monkeypatch, addresses):
    async def getaddrinfo(host, port, **kwargs):
        if addresses is None:
            raise socket.gaierror("nope")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (a, port)) for a in addresses]

    loop = asyncio.get_running_loop()
    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


async def test_host_resolving_to_a_private_address_is_refused(monkeypatch):
    _fake_resolver(monkeypatch, ["10.1.2.3"])
    with pytest.raises(ToolExecutionError, match="not a public"):
        await resolve_public_address("internal.example")


async def test_one_private_address_among_public_ones_is_enough_to_refuse(monkeypatch):
    # A name with both a public and a private record is the classic
    # rebinding setup; every address must be public.
    _fake_resolver(monkeypatch, ["93.184.216.34", "127.0.0.1"])
    with pytest.raises(ToolExecutionError):
        await resolve_public_address("rebind.example")


async def test_public_host_resolves_to_a_pinned_ipv4(monkeypatch):
    _fake_resolver(monkeypatch, ["2606:4700:4700::1111", "93.184.216.34"])
    assert await resolve_public_address("example.com") == "93.184.216.34"


async def test_unresolvable_host_and_literal_private_ips(monkeypatch):
    _fake_resolver(monkeypatch, None)
    with pytest.raises(ToolExecutionError, match="could not be resolved"):
        await resolve_public_address("nx.example")
    for literal in ("127.0.0.1", "169.254.169.254", "::1"):
        with pytest.raises(ToolExecutionError):
            await resolve_public_address(literal)


async def test_tool_refuses_internal_targets_before_any_connection(monkeypatch):
    class NoNetwork:
        def __init__(self, *args, **kwargs):
            raise AssertionError("no HTTP client may be created for a refused URL")

    monkeypatch.setattr(http_fetch_tool.httpx, "AsyncClient", NoNetwork)
    _fake_resolver(monkeypatch, ["172.18.0.3"])
    tool = HttpFetchTool()
    for url in ("https://postgres/", "https://redis.internal/x", "http://example.com/"):
        with pytest.raises(ToolExecutionError):
            await tool.execute({"url": url})


async def test_tool_connects_to_the_vetted_ip_with_the_real_hostname_for_tls(monkeypatch):
    captured = {}

    class FakeResponse:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        encoding = "utf-8"

        async def aiter_bytes(self):
            yield b"<html><script>evil()</script><p>Hello &amp; welcome</p></html>"

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

    class FakeClient:
        def __init__(self, **kwargs):
            captured["client_kwargs"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def stream(self, method, url, headers=None, extensions=None):
            captured.update(method=method, url=url, headers=headers, extensions=extensions)
            return FakeResponse()

    monkeypatch.setattr(http_fetch_tool.httpx, "AsyncClient", FakeClient)
    _fake_resolver(monkeypatch, ["93.184.216.34"])

    output = await HttpFetchTool().execute({"url": "https://example.com/page?x=1"})
    assert captured["url"] == "https://93.184.216.34/page?x=1"  # the vetted IP, not the name
    assert captured["headers"]["Host"] == "example.com"
    assert captured["extensions"] == {"sni_hostname": "example.com"}
    assert captured["client_kwargs"]["follow_redirects"] is False
    assert captured["client_kwargs"]["trust_env"] is False
    assert "Hello & welcome" in output and "evil()" not in output
    assert output.startswith("[The following is content fetched from the public internet")


def test_html_is_reduced_to_text():
    text = to_plain_text("<style>p{}</style><p>a</p>\n\n\n<b>b</b>", "text/html")
    assert "p{}" not in text and "a" in text and "b" in text
    assert to_plain_text('{"a": 1}', "application/json") == '{"a": 1}'
