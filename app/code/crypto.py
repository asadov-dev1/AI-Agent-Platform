"""Encryption of stored git-provider tokens (Fernet, authenticated).

The key comes from CODE_TOKEN_ENCRYPTION_KEY when set (a Fernet key), and
otherwise is derived with HKDF from APP_SECRET_KEY under a purpose label,
so a database dump alone never yields a usable token. Rotating the key
makes stored tokens undecryptable; the user must reconnect.
"""
import base64

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import Settings


class TokenCryptoError(Exception):
    pass


def _fernet(settings: Settings):
    explicit = getattr(settings, "code_token_encryption_key", None)
    if explicit:
        try:
            return Fernet(explicit.encode())
        except ValueError as exc:
            raise TokenCryptoError("CODE_TOKEN_ENCRYPTION_KEY is not a valid Fernet key") from exc
    keys = []
    for secret in settings.secret_key_ring():  # current first; rotation-window keys decrypt only
        derived = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None, info=b"ai-agent-platform/git-connection-token/v1"
        ).derive(secret.encode())
        keys.append(Fernet(base64.urlsafe_b64encode(derived)))
    return MultiFernet(keys)


def encrypt_token(settings: Settings, token: str) -> str:
    return _fernet(settings).encrypt(token.encode()).decode()


def decrypt_token(settings: Settings, ciphertext: str) -> str:
    try:
        return _fernet(settings).decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise TokenCryptoError("stored token cannot be decrypted; reconnect the account") from exc


def token_hint(token: str) -> str:
    return f"…{token[-4:]}" if len(token) >= 8 else "…"


def rotate_token(settings: Settings, ciphertext: str) -> str | None:
    """Re-encrypts under the CURRENT key (None when CODE_TOKEN_ENCRYPTION_KEY pins an explicit key)."""
    box = _fernet(settings)
    if not isinstance(box, MultiFernet):
        return None
    try:
        return box.rotate(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise TokenCryptoError("ciphertext is not decryptable with any configured key") from exc
