"""Re-encrypts every stored credential under the CURRENT APP_SECRET_KEY.

Rotation procedure (docs/OPERATIONS.md "Secret rotation"):
  1. Set APP_SECRET_KEY=<new> and APP_SECRET_KEY_PREVIOUS=<old>; deploy.
     Existing access tokens, stored credentials and audit seals keep working.
  2. Run this command (dry-run by default; --apply writes):
       docker compose exec api python -m app.maintenance.rotate_secrets --apply
  3. After the access-token lifetime has passed and the command reports
     nothing left to rotate, remove APP_SECRET_KEY_PREVIOUS and redeploy.

Safe to re-run (idempotent) and to interrupt: each batch commits on its own and
a row already under the current key is simply re-encrypted again. Ciphertexts
are never printed. Rows that no configured key can decrypt are COUNTED and
left untouched -- never overwritten.
"""
import argparse
import asyncio
import sys

from sqlalchemy import select

from app.code import crypto as code_crypto
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.database.session import dispose_engine, get_session_factory
from app.domain.browser.models import BrowserSession
from app.domain.code.models import GitConnection
from app.domain.developer.models import WebhookEndpoint
from app.domain.marketplace.models import IntegrationCredential
from app.domain.organizations.models import OrganizationSsoConfig, UserMfa
from app.domain.tool_operations.models import ToolOperation
from app.marketplace import secret_box
from app.services.mfa_service import PURPOSE as MFA_PURPOSE
from app.services.sso_service import SECRET_PURPOSE as SSO_PURPOSE
from app.tools.idempotency import ARGUMENTS_PURPOSE as TOOL_ARGUMENTS_PURPOSE
from app.tools.idempotency import RESULT_PURPOSE as TOOL_RESULT_PURPOSE

logger = get_logger(__name__)
BATCH = 200

# (label, model, ciphertext column, primary-key column, rotate function)
TARGETS = (
    ("integration_credentials", IntegrationCredential, "ciphertext", "install_id", lambda s, c: secret_box.rotate(s, c)),
    ("git_connections", GitConnection, "token_ciphertext", "id", code_crypto.rotate_token),
    ("webhook_endpoints", WebhookEndpoint, "secret_encrypted", "id", code_crypto.rotate_token),
    ("browser_sessions", BrowserSession, "storage_state_enc", "id", code_crypto.rotate_token),
    ("user_mfa", UserMfa, "secret_encrypted", "user_id", lambda s, c: secret_box.rotate(s, c, MFA_PURPOSE)),
    ("sso_configs", OrganizationSsoConfig, "client_secret_encrypted", "organization_id",
     lambda s, c: secret_box.rotate(s, c, SSO_PURPOSE)),
    ("tool_operations", ToolOperation, "result_sealed", "id",
     lambda s, c: secret_box.rotate(s, c, TOOL_RESULT_PURPOSE)),
    ("tool_operation_arguments", ToolOperation, "arguments_sealed", "id",
     lambda s, c: secret_box.rotate(s, c, TOOL_ARGUMENTS_PURPOSE)),
)


async def rotate_all(apply: bool) -> dict:
    settings = get_settings()
    report = {}
    factory = get_session_factory()
    for label, model, column, pk_name, rotate in TARGETS:
        counts = {"rotated": 0, "skipped_explicit_key": 0, "undecryptable": 0}
        pk = getattr(model, pk_name)
        last = None
        while True:
            async with factory() as session:
                stmt = select(model).order_by(pk).limit(BATCH)
                if last is not None:
                    stmt = stmt.where(pk > last)
                rows = list((await session.execute(stmt)).scalars())
                if not rows:
                    break
                for row in rows:
                    last = getattr(row, pk_name)
                    value = getattr(row, column)
                    if not value:
                        continue
                    try:
                        new = rotate(settings, value)
                    except (secret_box.SecretBoxError, code_crypto.TokenCryptoError):
                        counts["undecryptable"] += 1
                        continue
                    if new is None:
                        counts["skipped_explicit_key"] += 1
                        continue
                    counts["rotated"] += 1
                    if apply:
                        setattr(row, column, new)
                if apply:
                    await session.commit()
        report[label] = counts
    return report


async def _main(apply: bool) -> int:
    configure_logging()
    try:
        report = await rotate_all(apply)
    finally:
        await dispose_engine()
    mode = "APPLIED" if apply else "DRY RUN (use --apply to write)"
    print(f"secret rotation: {mode}")
    for label, counts in report.items():
        print(f"  {label:26s} rotated={counts['rotated']} skipped_explicit_key={counts['skipped_explicit_key']} "
              f"undecryptable={counts['undecryptable']}")
    return 1 if any(c["undecryptable"] for c in report.values()) else 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--apply", action="store_true", help="write the re-encrypted values")
    sys.exit(asyncio.run(_main(parser.parse_args().apply)))


if __name__ == "__main__":
    main()
