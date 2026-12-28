"""Join each new mailbox conversation to one ticket and check it again before delivery."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path

from .journal import Journal
from .mail import Mail, MailConnector
from .ticket_api import TicketConnector
from .tickets import ReferenceParser, booking_fields, checked_ticket, timestamp
from .triage import ROUTE_ORDER, Case, ReviewProvider, assemble, review_batch, service_time


@dataclass
class MailboxWorker:
    """Coordinate independent mail, service and model connectors for one mailbox."""

    connector: MailConnector
    tickets: TicketConnector
    reviewer: ReviewProvider
    config: dict
    database: Path
    mode: str
    auto_reply: bool

    def now(self) -> datetime:
        """Read the service clock again after each potentially slow external call."""
        return service_time(datetime.now(timezone.utc), self.config)

    def lookup(self, ref: str, sender: str) -> tuple[dict | None, str | None]:
        """Return a verified booking or a safe reason to withhold the record."""
        try:
            result = self.tickets.lookup(ref)
            if result is None:
                return None, "The ticket service found no matching record."
            record = checked_ticket(ref, result)
            observed = timestamp(record["as_of"])
        except (RuntimeError, ValueError, OSError, TypeError, OverflowError):
            return None, "Ticket service unavailable or returned invalid evidence."
        if not sender or record["verified_email"] != sender:
            return None, "The sender does not match the registered address."
        if not self.recent(observed, self.now()):
            return None, "The ticket service returned an outdated or future reading."
        return record, None

    def recent(self, moment: datetime, now: datetime) -> bool:
        """Apply the configured age limit and the service location's calendar day."""
        limit = timedelta(minutes=self.config["mailbox"]["maxAgeMinutes"])
        return (
            timedelta(0) <= now - moment <= limit
            and service_time(moment, self.config).date() == now.date()
        )

    def review(self, messages: list[Mail], parser: ReferenceParser) -> dict:
        """Resolve one thread locally. Even a failed lookup must allow a safety escalation."""
        text = "\n".join(f"{m.subject}\n{m.body}" for m in messages)
        ref, order, outcome = parser.references(text)
        record, problem = None, None
        if any(m.auto_reply_blocked or not m.sender_authenticated for m in messages):
            problem = "Sender authentication or message safety checks failed."
        elif ref and not order:
            record, problem = self.lookup(ref, messages[-1].sender)
        elif order:
            problem = "A service ticket cannot verify an order request."

        # The model and browser never receive an account's registered email.
        ticket = booking_fields(record) if record else None
        observed = service_time(timestamp(record["as_of"]), self.config) if record else self.now()
        case = Case("q1", ref, order, ticket, problem or outcome, current=bool(record))
        for mail in messages:
            case.add(mail.as_input(), service_time(timestamp(mail.received), self.config), observed)
        try:
            [result] = review_batch([case], parser, observed, self.config, self.reviewer)
        except (RuntimeError, ValueError, OSError):
            # An operational failure is visible to the team. Never invent a customer reply.
            problem = "Model review failed. Check the original message manually."
            result = assemble(
                case,
                {
                    "route": "manual",
                    "priority": "normal",
                    "owner": "Unassigned",
                    "topic": "Review unavailable",
                    "reason": problem,
                    "draft": None,
                    "action": "Assign this conversation to a person.",
                },
                observed,
                self.config,
            )
        if record:
            result["checkedAt"] = record["as_of"]
        if problem:
            result["deliveryReason"] = problem
        return result

    def recheck(self, case: dict, messages: list[Mail]) -> str | None:
        """Require the same unanswered conversation, owner and booking immediately before send."""
        last = messages[-1]
        latest, problem = self.lookup(case["ref"], last.sender)
        if problem:
            return problem
        # Observation time may advance while the booking itself is unchanged.
        first = timestamp(case["checkedAt"])
        if timestamp(latest["as_of"]) < first or booking_fields(latest) != case["ticket"]:
            return "The ticket changed or the service returned an older version."
        # Check the conversation last in case a follow-up arrived during the API request.
        try:
            current = {
                m.id: m
                for m in self.connector.fetch()
                if (m.sender, m.thread_id) == (last.sender, last.thread_id)
            }
        except (RuntimeError, ValueError, OSError):
            return "Could not confirm the mailbox state."
        if current != {m.id: m for m in messages}:
            return "The conversation changed or was handled while the draft was being prepared."
        now = self.now()
        if not all(
            self.recent(t, now) for t in [first, *(timestamp(m.received) for m in messages)]
        ):
            return "The message or original ticket reading is no longer current."
        if date.fromisoformat(latest["visit_date"]) <= now.date():
            return "Only future appointments qualify for automatic replies."
        return None

    def handle(self, journal: Journal, messages: list[Mail], parser: ReferenceParser) -> None:
        """Reserve the conversation before SMTP, leaving uncertain attempts for reconciliation."""
        case = self.review(messages, parser)
        last = messages[-1]
        ids = [m.id for m in messages]
        key = sha256((last.sender + "\0" + last.thread_id).encode()).hexdigest()
        if not journal.claim(ids, case, thread_key=key):
            return
        if not journal.is_first(key, last.id):
            journal.finish(
                ids, "held", reason="Review this follow-up with the earlier conversation."
            )
        elif case["route"] != "draft" or not case["draft"] or case["priority"] != "normal":
            journal.finish(ids, "held")
        elif case["ticket"]["status"] != "scheduled":
            journal.finish(
                ids, "held", reason="Only scheduled visits qualify for automatic replies."
            )
        elif not self.auto_reply:
            journal.finish(ids, "preview")
        elif reason := self.recheck(case, messages):
            journal.finish(ids, "held", reason=reason, withdraw=True)
        else:
            try:
                receipt = self.connector.reply(last, case["draft"])
            except (RuntimeError, ValueError, OSError):
                journal.finish(ids, "uncertain")
            else:
                journal.finish(ids, "sent", receipt)

    def run_once(self) -> dict:
        """Filter previously handled IDs before ticket or model calls, then isolate each thread."""
        with Journal(self.database, self.connector.account) as journal:
            inbox = {message.id: message for message in self.connector.fetch()}
            known = journal.seen(list(inbox))
            threads = defaultdict(list)
            for mail in inbox.values():
                if mail.id not in known:
                    threads[(mail.sender, mail.thread_id)].append(mail)
            parser = ReferenceParser(self.config)
            for messages in threads.values():
                messages.sort(key=lambda m: (timestamp(m.received), m.id))
                self.handle(journal, messages, parser)
            cases = journal.cases()
        cases.sort(
            key=lambda c: (
                c["delivery"] == "sent",
                c["priority"] != "urgent",
                ROUTE_ORDER.index(c["route"]),
            )
        )
        return {
            "brand": self.config["brand"],
            "timeZone": self.config["timeZone"],
            "zoneLabel": self.config["zoneLabel"],
            "source": self.reviewer.source,
            "polledAt": self.now().isoformat(),
            "cases": cases,
            "messageCount": sum(len(c["messages"]) for c in cases),
            "mode": self.mode,
            "autoReply": self.auto_reply,
            "mailbox": self.connector.account,
        }
