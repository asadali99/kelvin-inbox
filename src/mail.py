"""Normalize incoming mail and construct single-recipient, threaded replies."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime, make_msgid
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class Mail:
    """Keep delivery metadata outside the model input."""

    id: str
    received: str
    subject: str
    body: str
    sender: str
    thread_id: str
    message_id: str
    auto_reply_blocked: bool = False
    sender_authenticated: bool = False

    def as_input(self) -> dict:
        """Return local grouping fields and content, excluding delivery credentials and headers."""
        fields = ("id", "received", "subject", "body", "sender", "thread_id")
        return {field: getattr(self, field) for field in fields}


class MailConnector(Protocol):
    """IDs are stable within account. Reply returns the outbound message ID."""

    @property
    def account(self) -> str:
        """Scope the delivery journal to this mailbox."""
        ...

    def fetch(self) -> list[Mail]:
        """Return available messages. The caller checks the journal for prior deliveries."""
        ...

    def reply(self, mail: Mail, text: str) -> str:
        """Deliver one approved reply, returning the sent Message-ID on success."""
        ...


class _PlainText(HTMLParser):
    """Extract text without opening links, downloading images or running scripts."""

    def __init__(self):
        """Collect visible words and track nested excluded elements."""
        super().__init__()
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        """Suppress page metadata, styles and scripts."""
        if tag in ("head", "script", "style"):
            self.hidden += 1

    def handle_endtag(self, tag):
        """Resume visible text after the excluded element closes."""
        if tag in ("head", "script", "style"):
            self.hidden = max(0, self.hidden - 1)

    def handle_data(self, data):
        """Keep only visible words for plain-text review."""
        if not self.hidden:
            self.parts.extend(data.split())


def _body(message: EmailMessage) -> tuple[str, bool]:
    """Prefer plain text. Never descend into attached messages or read their contents."""
    bodies = {"text/plain": [], "text/html": []}
    blocked = False

    def collect(part):
        """Traverse MIME containers while skipping attachments and unsupported parts."""
        nonlocal blocked
        kind = part.get_content_type()
        if (
            part.get_content_disposition() not in (None, "inline")
            or part.get_filename() is not None
        ):
            blocked = True
        elif part.is_multipart() and kind.startswith("multipart/"):
            for child in part.iter_parts():
                collect(child)
        elif kind in bodies:
            try:
                text = part.get_content().strip()
                if text:
                    bodies[kind].append(text)
            except (LookupError, UnicodeError):
                blocked = True
        else:
            blocked = True

    collect(message)
    text = "\n".join(bodies["text/plain"])
    if not text:
        html = _PlainText()
        html.feed("\n".join(bodies["text/html"]))
        html.close()
        text = " ".join(html.parts)
    return text or "[No readable message body]", blocked or not text


# Restrict automated delivery to simple single mailboxes and unambiguous message IDs.
_ATOM = r"[a-zA-Z0-9!#$%&'*+/=?^_\x60{|}~-]+"
_ADDRESS = re.compile(rf"{_ATOM}(?:\.{_ATOM})*@[a-zA-Z0-9-]+(?:\.[a-zA-Z0-9-]+)*")
_ID = re.compile(rf"<{_ADDRESS.pattern}>")


def _address(message, name):
    """Require one well-formed mailbox in a single header of the requested name."""
    headers = message.get_all(name, [])
    if len(headers) != 1 or headers[0].defects or len(headers[0].addresses) != 1:
        return ""
    address = headers[0].addresses[0].addr_spec
    return address if _ADDRESS.fullmatch(address) else ""


def _automated(message):
    """Detect common list, bulk, bounce and automatic-response headers."""
    return (
        any(name.lower().startswith("list-") for name in message)
        or any(h.strip().lower() != "no" for h in message.get_all("Auto-Submitted", []))
        or message.get("Precedence", "").strip().lower() in ("bulk", "list", "junk")
        or message.get("Return-Path", "").strip() == "<>"
        or any(
            name in message for name in ("X-Auto-Response-Suppress", "X-Autoreply", "X-Autorespond")
        )
        or message.get_content_type() == "multipart/report"
    )


class _MissingDate(ValueError):
    """A local file can supply an approximate receipt time for manual review."""


def _thread_root(message: EmailMessage, mid: str) -> str | None:
    """Return the root ID, or None for conflicting or malformed ancestry."""
    refs = message.get_all("References", [])
    parents = message.get_all("In-Reply-To", [])
    if len(refs) > 1 or len(parents) > 1:
        return None
    chain = refs[0].split() if refs else []
    if refs and (not chain or len(set(chain)) != len(chain) or mid in chain):
        return None
    if any(not _ID.fullmatch(ref) for ref in chain):
        return None
    if parents:
        parent = parents[0].strip()
        if not _ID.fullmatch(parent) or parent == mid or (chain and parent != chain[-1]):
            return None
        return chain[0] if chain else parent
    return chain[0] if chain else mid


def check_threads(messages: list[Mail]) -> list[Mail]:
    """Hold replies whose original sender and root message cannot be verified in this poll."""
    roots = {
        (m.sender, m.id)
        for m in messages
        if m.id == m.thread_id and m.sender_authenticated and not m.auto_reply_blocked
    }
    return [
        m if (m.sender, m.thread_id) in roots else replace(m, auto_reply_blocked=True)
        for m in messages
    ]


def parse_mail(
    raw: bytes, *, uid: str, received: str | None = None, thread_id: str | None = None
) -> Mail:
    """Use provider receipt time and thread ID when supplied. Headers never prove identity."""
    message = BytesParser(policy=policy.default).parsebytes(raw)
    stamp = (
        datetime.fromisoformat(received.replace("Z", "+00:00"))
        if received
        else getattr(message.get("Date"), "datetime", None)
    )
    if not stamp or stamp.tzinfo is None:
        raise _MissingDate("An offset-aware message receipt time is required.")
    sender = _address(message, "From")
    ids = message.get_all("Message-ID", [])
    mid = str(ids[0]).strip() if len(ids) == 1 and not ids[0].defects else ""
    if not _ID.fullmatch(mid):
        mid = ""
    root = _thread_root(message, mid)
    if not thread_id:
        thread_id = sha256((root or mid or uid).encode()).hexdigest()
    body, blocked = _body(message)
    blocked = (
        blocked
        or not mid
        or root is None
        or not sender
        or _automated(message)
        or any(
            header in message and _address(message, header) != sender
            for header in ("Reply-To", "Sender")
        )
    )
    subject = " ".join(str(message.get("Subject", "")).split())
    return Mail(uid, stamp.isoformat(), subject, body, sender, thread_id, mid, blocked)


def build_reply(mail: Mail, text: str, from_address: str) -> EmailMessage:
    """Address the verified sender only. Ignore all original recipients and reply targets."""
    if (
        mail.auto_reply_blocked
        or not mail.sender_authenticated
        or not _ADDRESS.fullmatch(mail.sender)
        or not _ADDRESS.fullmatch(from_address)
        or mail.sender.casefold() == from_address.casefold()
        or not _ID.fullmatch(mail.message_id)
        or not text.strip()
        or re.search(r"[\x00-\x1f\x7f]", mail.subject)
    ):
        raise ValueError("Unsafe or incomplete reply. Review manually.")
    reply = EmailMessage(policy=policy.SMTP)
    reply["From"] = from_address
    reply["To"] = mail.sender
    reply["Subject"] = (
        mail.subject if mail.subject.lower().startswith("re:") else "Re: " + mail.subject
    )
    reply["In-Reply-To"] = mail.message_id
    reply["References"] = mail.message_id
    reply["Auto-Submitted"] = "auto-replied"
    reply["Date"] = format_datetime(datetime.now(timezone.utc))
    reply["Message-ID"] = make_msgid(domain=from_address.split("@")[1])
    reply.set_content(text)
    return reply


class LocalConnector:
    """Offline .eml simulation only. Local fixtures simulate authenticated users."""

    def __init__(self, folder: Path, address: str = "support@example.invalid"):
        """Use separate inbox and outbox directories beneath one fixture root."""
        self.folder = Path(folder).resolve()
        self.address = address
        scope = f"local:{self.folder}:{address.casefold()}"
        self.account = sha256(scope.encode()).hexdigest()

    def fetch(self) -> list[Mail]:
        """Deduplicate by Message-ID or raw bytes. Undated fixtures remain review-only."""
        inbox = self.folder / "inbox"
        if inbox.resolve() != inbox:
            raise ValueError("Expected a local inbox directory.")
        unique = {}
        for path in sorted(inbox.glob("*.eml")):
            if not path.is_file() or path.is_symlink():
                continue
            raw = path.read_bytes()
            uid = sha256(raw).hexdigest()
            try:
                mail = parse_mail(raw, uid=uid)
            except _MissingDate:
                stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
                mail = parse_mail(raw, uid=uid, received=stamp.isoformat())
                mail = replace(mail, auto_reply_blocked=True)
            if mail.message_id:
                uid = sha256(mail.message_id.encode()).hexdigest()
            unique.setdefault(uid, replace(mail, id=uid, sender_authenticated=True))
        return check_threads(list(unique.values()))

    def reply(self, mail: Mail, text: str) -> str:
        """Write one new .eml per inbound Message-ID. Never send over the network."""
        reply = build_reply(mail, text, self.address)
        outbox = self.folder / "outbox"
        if outbox.resolve() != outbox:
            raise ValueError("Expected a local outbox directory.")
        outbox.mkdir(parents=True, exist_ok=True)
        name = sha256(mail.message_id.encode()).hexdigest() + ".eml"
        with (outbox / name).open("xb") as stream:
            stream.write(reply.as_bytes())
        return str(reply["Message-ID"])
