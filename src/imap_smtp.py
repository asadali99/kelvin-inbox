"""Read unseen mail without marking it read and send replies over verified TLS.

Set authServer only if the receiving server strips untrusted authentication
results for its own name and prepends its own Authentication-Results header.
Without this trust boundary, leave it unset to disable replies.
"""

import imaplib
import re
import smtplib
import ssl
from dataclasses import dataclass, field, replace
from datetime import timezone
from email import policy
from email.errors import MessageError
from email.message import Message
from email.parser import BytesParser
from email.utils import parsedate_to_datetime
from hashlib import sha256
from os import getenv

from .mail import Mail, build_reply, check_threads, parse_mail


MAX_MESSAGE_BYTES = 256 * 1024  # Includes headers and attachments.


def _required(name: str) -> str:
    """Read one required account value without echoing its contents on failure."""
    value = getenv(name, "")
    if not value.strip() or "\r" in value or "\n" in value:
        raise ValueError(f"Set a valid {name} for mailbox access.")
    return value


def _host(settings: dict, name: str) -> str:
    """Reject unconfigured example destinations before opening any socket."""
    host = settings.get(name)
    if not isinstance(host, str) or not re.fullmatch(r"[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)+", host):
        raise ValueError(f"Set {name} to the full hostname of your mail provider.")
    host = host.lower()
    if host.endswith((".example", ".invalid", ".test")) or any(
        label in {"example", "yourdomain", "your-domain", "placeholder"}
        for label in host.split(".")
    ):
        raise ValueError(f"Replace the placeholder {name} before connecting.")
    return host


def _authenticated(headers: Message, sender: str, trusted: str) -> bool:
    """Check only the top receiver's unambiguous DMARC result for the From domain."""
    domain = sender.rpartition("@")[2].lower()
    if not trusted or not sender or not domain:
        return False
    header = headers.get("Authentication-Results", "")
    value = str(header).lower()
    # Reject complex quoting and nested comments rather than risk misreading a delimiter.
    value = re.sub(r"\([^()]*\)", " ", value)
    if any(char in value for char in '()"\\'):
        return False
    server, *checks = value.split(";")
    dmarc = [check.strip() for check in checks if re.match(r"\s*dmarc\b", check)]
    if server.strip() != trusted.lower() or len(dmarc) != 1:
        return False
    match = re.fullmatch(
        r"dmarc\s*=\s*pass\s+(?:action=\w+\s+)?header\.from\s*=\s*([a-z0-9.-]+)", dmarc[0]
    )
    return bool(match and match[1] == domain)


def _ok(result: tuple) -> list:
    """Check the IMAP status before reading the operation's untrusted data."""
    status, data = result
    if status != "OK":
        raise RuntimeError("The IMAP server rejected a mailbox operation.")
    return data


@dataclass(repr=False)
class ImapSmtpConnector:
    """Keep credentials out of mail records. Read the password only when connecting."""

    imap_host: str
    smtp_host: str
    user: str
    address: str
    folder: str
    auth_server: str
    imap_port: int
    smtp_port: int
    _cache: dict[bytes, Mail] = field(default_factory=dict, init=False)

    @classmethod
    def from_config(cls, settings: dict) -> "ImapSmtpConnector":
        """Load provider settings from JSON and account details from the environment."""
        imap_host = _host(settings, "imapHost")
        smtp_host = _host(settings, "smtpHost")
        folder, trusted = settings.get("folder", "INBOX"), settings.get("authServer", "")
        if not isinstance(folder, str) or not folder.strip() or any(c in folder for c in '\r\n"\\'):
            raise ValueError("Invalid IMAP folder.")
        if not isinstance(trusted, str) or (
            trusted and not re.fullmatch(r"[a-zA-Z0-9.-]+", trusted)
        ):
            raise ValueError("Invalid authServer.")
        if settings.get("autoReply") is True:
            _host(settings, "authServer")
        try:
            imap_port = int(settings.get("imapPort", 993))
            smtp_port = int(settings.get("smtpPort", 465))
            if not (0 < imap_port <= 65535 and 0 < smtp_port <= 65535):
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Invalid imapPort or smtpPort.") from None
        user = _required("MAIL_USER")
        return cls(
            imap_host,
            smtp_host,
            user,
            getenv("MAIL_FROM") or user,
            folder,
            trusted,
            imap_port,
            smtp_port,
        )

    @property
    def account(self) -> str:
        """Namespace journal records by mailbox, independent of its password."""
        scope = "\0".join((self.imap_host.lower(), str(self.imap_port), self.user, self.folder))
        return sha256(scope.encode()).hexdigest()

    def _read(self, client: imaplib.IMAP4_SSL, uid: bytes, token: bytes) -> Mail:
        """Use server receipt time and keep MIME content separate from routing metadata."""
        # One extra byte distinguishes a complete message at the limit from a truncated one.
        spec = f"(INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES + 1}>)"
        data = _ok(client.uid("FETCH", uid, spec))
        metadata, raw = next(part for part in data if isinstance(part, tuple))
        stamp = re.search(rb'INTERNALDATE "([^"]+)"', metadata, re.I)
        if not stamp:
            raise ValueError("Missing IMAP receipt date.")
        received = parsedate_to_datetime(stamp[1].decode("ascii"))
        if received.tzinfo is None:
            raise ValueError("Missing IMAP receipt offset.")
        local_id = sha256(token).hexdigest()
        stamp_utc = received.astimezone(timezone.utc).isoformat()

        def hold(reason: str) -> Mail:
            # Keep the queue item without exposing a partial or malformed body or headers.
            return Mail(
                local_id, stamp_utc, "Manual message review", reason, "", local_id, "", True
            )

        if len(raw) > MAX_MESSAGE_BYTES:
            return hold("Message exceeds the size limit. Review the original in the mailbox.")
        try:
            # Check MIME structure strictly before extracting text with the normal mail parser.
            headers = BytesParser(policy=policy.compat32.clone(raise_on_defect=True)).parsebytes(
                raw
            )
            mail = parse_mail(raw, uid=local_id, received=stamp_utc)
            authenticated = _authenticated(headers, mail.sender, self.auth_server)
        except (
            MessageError,
            ValueError,
            TypeError,
            LookupError,
            RecursionError,
            AttributeError,
            OverflowError,
            AssertionError,
        ):
            return hold("Unable to parse the message. Review the original in the mailbox.")
        # A valid RFC Message-ID survives copies and changes to the server's UID namespace.
        mid = sha256(mail.message_id.encode()).hexdigest() if mail.message_id else mail.id
        own = mail.sender.casefold() in {self.address.casefold(), self.user.casefold()}
        return replace(
            mail,
            id=mid,
            auto_reply_blocked=mail.auto_reply_blocked or own,
            sender_authenticated=not own and authenticated,
        )

    def fetch(self) -> list[Mail]:
        """Read unseen, unanswered mail and cache only candidates still eligible.

        Return retryable candidates even on cache hits. The delivery journal owns
        durable deduplication, including after a process restart.
        """
        password = _required("MAIL_PASSWORD")
        current = {}
        try:
            with imaplib.IMAP4_SSL(
                self.imap_host, self.imap_port, ssl_context=ssl.create_default_context(), timeout=30
            ) as client:
                client.login(self.user, password)
                _ok(client.select(f'"{self.folder}"', readonly=True))
                validity = client.response("UIDVALIDITY")[1][0]
                if not validity or not validity.isdigit():
                    raise ValueError("Missing UIDVALIDITY.")
                unseen = _ok(client.uid("SEARCH", None, "UNSEEN UNANSWERED"))[0].split()
                for uid in reversed(unseen):
                    token = validity + b":" + uid
                    current[token] = self._cache.get(token) or self._read(client, uid, token)
        except (imaplib.IMAP4.error, OSError, ValueError, TypeError, IndexError, StopIteration):
            raise RuntimeError(
                "Unable to read IMAP mail. Check access and mailbox settings."
            ) from None
        self._cache = current
        return check_threads(list({mail.id: mail for mail in current.values()}.values()))

    def reply(self, mail: Mail, text: str) -> str:
        """Send once to the original sender. A failed attempt must be reconciled by the caller."""
        if not self.auth_server:
            raise ValueError("Sending requires a trusted authServer.")
        if mail.sender.casefold() == self.user.casefold():
            raise ValueError("Cannot reply to this account.")
        message = build_reply(mail, text, self.address)
        password = _required("MAIL_PASSWORD")
        context = ssl.create_default_context()
        try:
            if self.smtp_port == 587:
                client = smtplib.SMTP(self.smtp_host, self.smtp_port, timeout=30)
            else:
                client = smtplib.SMTP_SSL(
                    self.smtp_host, self.smtp_port, context=context, timeout=30
                )
            with client:
                if self.smtp_port == 587:
                    client.starttls(context=context)
                client.login(self.user, password)
                refused = client.send_message(
                    message, from_addr=self.address, to_addrs=[mail.sender]
                )
                if refused:
                    raise RuntimeError("The SMTP server refused delivery.")
        except (OSError, ValueError):
            raise RuntimeError("SMTP delivery failed or could not be confirmed.") from None
        return str(message["Message-ID"])
