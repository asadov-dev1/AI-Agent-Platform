"""Outbound email for notification delivery.

Same delivery rules as push (push_service.py): best-effort, never part of
the business transaction, scheduled only after it commits, failures logged
without the recipient address or message content. Disabled unless SMTP is
configured; nothing here runs in tests unless a test configures it.
"""
import asyncio
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from sqlalchemy import event

from app.core.config import Settings, get_settings
from app.core.logging import get_logger

logger = get_logger(__name__)
_tasks: set[asyncio.Task] = set()

_MAX_SUBJECT = 150
_MAX_BODY = 4000


def email_enabled(s: Settings | None = None) -> bool:
    s = s or get_settings()
    return bool(s.smtp_host and s.smtp_from_address)


def _password(s: Settings) -> str | None:
    if not s.smtp_password_file:
        return None
    with open(s.smtp_password_file, encoding="utf-8") as fh:
        return fh.read().strip()


def build_message(s: Settings, to: str, subject: str, body: str) -> EmailMessage:
    msg = EmailMessage()
    # Header injection: EmailMessage rejects CR/LF in header values; we
    # also collapse whitespace so a title can never smuggle a header.
    msg["Subject"] = " ".join(subject.split())[:_MAX_SUBJECT]
    msg["From"] = s.smtp_from_address
    msg["To"] = to
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=(s.smtp_from_address or "localhost").rpartition("@")[2] or None)
    msg["Auto-Submitted"] = "auto-generated"
    msg.set_content(body[:_MAX_BODY])
    return msg


def _send_blocking(to: str, subject: str, body: str) -> None:
    s = get_settings()
    msg = build_message(s, to, subject, body)
    context = ssl.create_default_context()
    if s.smtp_security == "ssl":
        server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds,
                                                 context=context)
    else:
        server = smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=s.smtp_timeout_seconds)
    with server:
        if s.smtp_security == "starttls":
            server.starttls(context=context)
        if s.smtp_username:
            server.login(s.smtp_username, _password(s) or "")
        server.send_message(msg)


async def send(to: str, subject: str, body: str) -> bool:
    """Returns True on success. Never raises."""
    if not email_enabled():
        return False
    try:
        await asyncio.to_thread(_send_blocking, to, subject, body)
        return True
    except Exception as exc:  # noqa: BLE001 -- delivery is best-effort
        logger.warning("email_send_failed", extra={"error_type": type(exc).__name__})
        return False


def schedule_after_commit(session, to: str, subject: str, body: str) -> None:
    """Send once, only if the surrounding transaction commits."""
    if not email_enabled():
        return

    def _fire(_sync_session) -> None:
        task = asyncio.get_running_loop().create_task(send(to, subject, body))
        _tasks.add(task)
        task.add_done_callback(_tasks.discard)

    event.listen(session.sync_session, "after_commit", _fire, once=True)


async def drain(timeout: float) -> None:
    """Wait (bounded) for scheduled sends. Celery tasks run in a loop that
    asyncio.run() tears down on return, which would cancel them."""
    loop = asyncio.get_running_loop()  # threads pool: other threads own other loops
    pending = [t for t in list(_tasks) if not t.done() and t.get_loop() is loop]
    if pending:
        _done, still = await asyncio.wait(pending, timeout=timeout)
        if still:
            logger.warning("email_send_abandoned", extra={"count": len(still)})
