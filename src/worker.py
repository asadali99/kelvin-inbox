"""Receive mail, review it against independent service records and deliver eligible replies."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from .journal import Journal
from .mail import Mail, MailConnector
from .tickets import TicketIndex
from .triage import ROUTE_ORDER, ReviewProvider, review_mail, service_time, timestamp


@dataclass
class MailboxWorker:
    """Process a single mailbox and check delivery independently of the model.

    The model chooses the route and writes the prose. Delivery requires a positive
    match against independent evidence, even for a perfectly formed draft.
    """

    connector: MailConnector
    tickets: Callable[[], dict]
    reviewer: ReviewProvider
    config: dict
    database: Path
    mode: str
    auto_reply: bool

    def hold_reason(
        self, case: dict, messages: list[Mail], snapshot: dict, now: datetime
    ) -> str | None:
        """Only a recent, verified, future appointment can receive an automatic reply."""
        if case["route"] != "draft" or not case["draft"] or case["priority"] != "normal":
            return "Review required by the proposed route or evidence checks."
        ticket = case["ticket"]
        if not ticket or ticket["status"] != "scheduled" or not ticket["validSchedule"]:
            return "Only future scheduled visits qualify for automatic replies."
        if any(m.auto_reply_blocked or not m.sender_authenticated for m in messages):
            return "Sender authentication or message safety checks failed."
        limit = timedelta(minutes=self.config["mailbox"]["maxAgeMinutes"])
        exported = timestamp(snapshot["exported_at"])
        times = [exported, *(timestamp(m.received) for m in messages)]
        if not all(timedelta(0) <= now - t <= limit for t in times):
            return "The message or ticket snapshot is outside the permitted time window."
        today = service_time(now, self.config).date()
        if (
            service_time(exported, self.config).date() != today
            or date.fromisoformat(ticket["visit_date"]) <= today
        ):
            return "A current snapshot and future visit are required at delivery time."
        # Re-read after inference. The customer, status or booking may have changed.
        original = TicketIndex(snapshot["tickets"], self.config)
        if not all(original.confirms(ticket, m.sender) for m in messages):
            return "The sender does not match the registered address."
        current = self.tickets()
        index = TicketIndex(current["tickets"], self.config)
        if current["exported_at"] != snapshot["exported_at"] or not all(
            index.confirms(ticket, m.sender) for m in messages
        ):
            return "The registered address or current booking could not be confirmed."
        return None

    def run_once(self) -> dict:
        """Read only new messages and rebuild the queue from durable per-account decisions."""
        snapshot = self.tickets()
        with Journal(self.database, self.connector.account) as journal:
            inbox = {message.id: message for message in self.connector.fetch()}
            known = journal.seen(list(inbox))
            pending = [m.as_input() for mid, m in inbox.items() if mid not in known]
            report = review_mail(pending, snapshot, self.config, self.reviewer, connected=True)
            for case in report["cases"]:
                ids = [message["id"] for message in case["messages"]]
                messages = [inbox[mid] for mid in ids]
                case["exportedAt"] = snapshot["exported_at"]
                reason = self.hold_reason(case, messages, snapshot, datetime.now(timezone.utc))
                if reason:
                    case["deliveryReason"] = reason
                # Commit before attempting SMTP. A crash or timeout must never
                # produce a second send simply because IMAP still shows unread.
                last = messages[-1]
                thread_key = sha256((last.sender + "\0" + last.thread_id).encode()).hexdigest()
                if not journal.claim(ids, case, thread_key=thread_key):
                    continue
                if not journal.is_first(thread_key, last.id):
                    journal.finish(
                        ids,
                        "held",
                        reason="An earlier case exists in this conversation. Review the thread together.",
                    )
                    continue
                if reason or not self.auto_reply:
                    journal.finish(ids, "held" if reason else "preview")
                    continue
                try:
                    receipt = self.connector.reply(last, case["draft"])
                except (RuntimeError, ValueError, OSError):
                    journal.finish(ids, "uncertain")
                else:
                    journal.finish(ids, "sent", receipt)

            cases = journal.cases()
            cases.sort(
                key=lambda c: (
                    c["delivery"] == "sent",
                    c["priority"] != "urgent",
                    ROUTE_ORDER.index(c["route"]),
                )
            )
            report.update(
                cases=cases,
                messageCount=sum(len(case["messages"]) for case in cases),
                mode=self.mode,
                autoReply=self.auto_reply,
                mailbox=self.connector.account,
            )
            return report
