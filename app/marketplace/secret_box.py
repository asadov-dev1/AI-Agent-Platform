"""Encryption of marketplace integration credentials (Fernet).

Key: MARKETPLACE_ENCRYPTION_KEY when set, otherwise HKDF-derived from
APP_SECRET_KEY under a purpose label distinct from every other use, so a
database dump alone never yields a credential. Credentials are decrypted
only inside IntegrationService, for the owning user's own install."""
import base64
import json

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import Settings


class SecretBoxError(Exception):
    pass


_DEFAULT_PURPOSE = "marketplace-integration-credential"


def _fernet(settings: Settings, purpose: str = _DEFAULT_PURPOSE):
    if settings.marketplace_encryption_key and purpose == _DEFAULT_PURPOSE:
        try:
            return Fernet(settings.marketplace_encryption_key.encode())
        except ValueError as exc:
            raise SecretBoxError("MARKETPLACE_ENCRYPTION_KEY is not a valid Fernet key") from exc
    return _ring(settings, purpose)


def _ring(settings: Settings, purpose: str) -> MultiFernet:
    """Encrypts with the current key, decrypts with the current or any
    rotation-window key (APP_SECRET_KEY_PREVIOUS)."""
    keys = []
    for secret in settings.secret_key_ring():
        derived = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=None,
            info=f"ai-agent-platform/{purpose}/v1".encode(),
        ).derive(secret.encode())
        keys.append(Fernet(base64.urlsafe_b64encode(derived)))
    return MultiFernet(keys)


def seal(settings: Settings, payload: dict, purpose: str = _DEFAULT_PURPOSE) -> str:
    """``purpose`` selects an independent HKDF-derived key, so a secret
    sealed for one use (MFA, SSO) can never be opened as another."""
    return _fernet(settings, purpose).encrypt(json.dumps(payload).encode()).decode()


def unseal(settings: Settings, ciphertext: str, purpose: str = _DEFAULT_PURPOSE) -> dict:
    try:
        return json.loads(_fernet(settings, purpose).decrypt(ciphertext.encode()))
    except (InvalidToken, ValueError) as exc:
        raise SecretBoxError("Stored credentials cannot be decrypted; reconnect the integration") from exc


def hint(secret: str) -> str:
    return f"…{secret[-4:]}" if len(secret) >= 8 else "…"


def rotate(settings: Settings, ciphertext: str, purpose: str = _DEFAULT_PURPOSE) -> str | None:
    """Re-encrypts under the CURRENT key. None when this purpose uses an
    explicit key (MARKETPLACE_ENCRYPTION_KEY) that rotation does not manage."""
    box = _fernet(settings, purpose)
    if not isinstance(box, MultiFernet):
        return None
    try:
        return box.rotate(ciphertext.encode()).decode()
    except InvalidToken as exc:
        raise SecretBoxError("ciphertext is not decryptable with any configured key") from exc
