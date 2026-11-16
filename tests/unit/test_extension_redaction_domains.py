import pytest

from app.core.exceptions import ValidationAppError
from app.extension.domains import clean_url_for_storage, host_of, matching_rule, normalize_domain
from app.extension.redaction import redact


def test_redacts_credentials_and_cards_but_keeps_ordinary_text():
    text = (
        "token sk-abcdefghijklmnopqrstuvwx and password: hunter2hunter2 "
        "card 4111 1111 1111 1111 not-a-card 1234 5678 9012 3456 "
        "aws AKIAABCDEFGHIJKLMNOP ssn 123-45-6789 Bearer abcdefghijklmnop1234 normal prose."
    )
    result = redact(text)
    for secret in ("sk-abcdefghijklmnopqrstuvwx", "hunter2hunter2", "4111 1111 1111 1111",
                   "AKIAABCDEFGHIJKLMNOP", "123-45-6789", "abcdefghijklmnop1234"):
        assert secret not in result.text
    assert "1234 5678 9012 3456" in result.text  # fails Luhn: not a card
    assert "normal prose." in result.text
    assert {"api_key", "credential_assignment", "payment_card", "us_ssn", "bearer_token"} <= set(result.counts)


def test_redacts_private_key_blocks_jwts_and_platform_keys():
    pem = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\n-----END RSA PRIVATE KEY-----"
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcdefghijklmnop"
    platform = "aap_0123abcd_" + "A" * 30
    out = redact(f"{pem} {jwt} {platform}")
    assert "MIIEabc" not in out.text and jwt not in out.text and platform not in out.text
    assert out.total == 3


def test_host_of_accepts_only_http_pages():
    assert host_of("https://Docs.Example.com:8443/a?b=1") == "docs.example.com"
    for bad in ("file:///etc/passwd", "chrome://settings", "javascript:alert(1)", "data:text/html,x", "about:blank", "https:///x"):
        with pytest.raises(ValidationAppError):
            host_of(bad)


def test_domain_rules_cover_subdomains_most_specific_wins():
    rules = {"example.com": "block", "docs.example.com": "allow"}
    assert matching_rule("www.example.com", rules) == "block"
    assert matching_rule("docs.example.com", rules) == "allow"
    assert matching_rule("a.docs.example.com", rules) == "allow"
    assert matching_rule("notexample.com", rules) is None


def test_normalize_domain_rejects_urls_and_wildcards():
    assert normalize_domain(" Example.COM. ") == "example.com"
    for bad in ("https://example.com", "*.example.com", "a@b.com", "nodot", ""):
        with pytest.raises(ValidationAppError):
            normalize_domain(bad)


def test_stored_url_drops_credentials_query_and_fragment():
    assert clean_url_for_storage("https://user:pw@example.com:8443/p/a?token=abc#frag") == "https://example.com:8443/p/a"
