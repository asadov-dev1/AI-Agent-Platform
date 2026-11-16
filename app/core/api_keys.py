"""API key generation and hashing. The one place that knows the format."""
import hashlib
import hmac
import secrets

KEY_PREFIX = "aap_"
_ID_LEN = 8


def looks_like_api_key(token: str) -> bool:
    return token.startswith(KEY_PREFIX)


def generate_api_key() -> tuple[str, str, str]:
    """Returns (plaintext, display_prefix, sha256_hex).

    Format ``aap_<8 id chars>_<43 secret chars>``; the first two parts are
    the non-secret display prefix."""
    public_id = secrets.token_hex(_ID_LEN // 2)
    secret = secrets.token_urlsafe(32)
    plaintext = f"{KEY_PREFIX}{public_id}_{secret}"
    return plaintext, f"{KEY_PREFIX}{public_id}", hash_api_key(plaintext)


def hash_api_key(plaintext: str) -> str:
    return hashlib.sha256(plaintext.encode("utf-8")).hexdigest()


def hashes_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a, b)
