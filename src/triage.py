"""Turn an inbox and ticket snapshot into a review queue.

The reviewer proposes each route and writes any reply. The mailbox worker
separately checks identity and current evidence before allowing delivery.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .model import SCHEMA
from .tickets import TicketIndex, mask

# Bound each model request while keeping all messages about a ticket together.
BATCH_SIZE = 25
# Display order is independent of how the model lists its results.
ROUTE_ORDER = ("escalate", "manual", "draft", "other")


class ReviewProvider(Protocol):
    """Minimal interface shared by the live reviewer and offline test doubles."""

    source: str

    def review(self, cases: list[dict]) -> list[dict]:
        """Return one proposal per case key, in any order."""
        ...


@dataclass
class Case:
    """Chronological messages and local evidence for a single review decision.

    The temporary key connects the model answer to this case without revealing
    an email ID. The latest message ID identifies the case in the final report.
    """

    key: str
    ref: str | None
    order: str | None
    ticket: dict | None
    match: str
    messages: list[dict] = field(default_factory=list)
    sensitive: bool = False
    current: bool = True
    days_to_visit: int | None = None

    def model_input(self, index: TicketIndex) -> dict:
        """Allow only masked text, lookup evidence, status and relative timing."""
        return {
            "key": self.key,
            "messages": [
                {name: index.redact(m[name]) for name in ("subject", "body")} for m in self.messages
            ],
            "sameDayExport": self.current,
            "serviceLookup": self.match,
            "orderReference": bool(self.order),
            "ticket": {
                "status": self.ticket["status"],
                "daysFromLatestEmailToVisit": self.days_to_visit,
            }
            if self.ticket
            else None,
        }


def timestamp(value: str) -> datetime:
    """Parse an offset-aware timestamp so the host's local zone cannot change a date."""
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed
    except (ValueError, AttributeError):
        pass
    raise ValueError("Expected a timestamp with a time zone.")


def service_time(stamp: datetime, config: dict) -> datetime:
    """Use the same service clock at inference and dispatch, even across midnight."""
    try:
        zone = ZoneInfo(config["timeZone"])
    except ZoneInfoNotFoundError:
        # Bare Windows installations may lack IANA data. The configured fallback
        # is appropriate only for locations with a fixed UTC offset.
        minutes = 0 if config["timeZone"] == "UTC" else config["utcOffsetMinutes"]
        zone = timezone(timedelta(minutes=minutes))
    return stamp.astimezone(zone)


def group_mail(
    inbox: list[dict], index: TicketIndex, exported: datetime, *, connected: bool = False
) -> list[Case]:
    """Sort by receipt time and group messages only on a unique ticket match.

    The sample lacks sender and thread identifiers. Connected messages must
    also share both identifiers. Neither identifier goes into the report.
    """
    groups, seen, ordered = {}, set(), []
    for message in inbox:
        if (
            not isinstance(message, dict)
            or not all(isinstance(message.get(k), str) for k in ("id", "body", "subject"))
            or not message["id"].strip()
            or not message["body"].strip()
        ):
            raise ValueError("Invalid message.")
        if message["id"] in seen:
            raise ValueError("Duplicate message ID.")
        seen.add(message["id"])
        received = timestamp(message.get("received")).astimezone(exported.tzinfo)
        ordered.append((received, message["id"], message))

    for received, message_id, email in sorted(ordered):
        subject, body = email["subject"], email["body"]
        ref, order, ticket, match = index.lookup(subject + "\n" + body)
        # Two people can quote the same missing or duplicated reference.
        group = ("message", message_id)
        if ticket is not None:
            if not connected:
                group = ("ticket", ref)
            elif email.get("sender") and email.get("thread_id"):
                group = ("thread", email["sender"], email["thread_id"], ref)
        if group not in groups:
            groups[group] = Case(f"q{len(groups)+1}", ref, order, ticket, match)
        case = groups[group]
        case.order = case.order or order
        # A live ticket refresh may come after receipt. Historical replay must
        # never use future evidence to simulate an earlier decision.
        same_day = exported.date() == received.date()
        case.current = case.current and same_day and (connected or exported <= received)
        masked = {"subject": mask(subject), "body": mask(body)}
        case.sensitive = case.sensitive or masked["subject"] != subject or masked["body"] != body
        case.messages.append({"id": message_id, "received": email["received"], **masked})
        if ticket and ticket["validSchedule"]:
            # The latest email determines what "tomorrow" means for this case.
            visit = date.fromisoformat(ticket["visit_date"])
            case.days_to_visit = (visit - received.date()).days
    return list(groups.values())


def validate_reviews(rows: list[dict], batch: list[Case], teams: list[str]) -> dict[str, dict]:
    """Index proposals by case key and reject an invalid batch as a whole.

    Reordering is harmless. Missing, duplicate or unexpected keys could attach
    one customer's proposed reply to another customer's record.
    """
    shape = SCHEMA["properties"]["reviews"]["items"]
    pending = {case.key for case in batch}
    result = {}
    if not isinstance(rows, list) or len(rows) != len(batch):
        raise ValueError("Incomplete model response.")
    for row in rows:
        if not isinstance(row, dict) or set(row) != set(shape["required"]):
            raise ValueError("Invalid review fields.")
        for name, value in row.items():
            if name == "draft" and value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                raise ValueError("Invalid review text.")
            allowed = shape["properties"][name].get("enum")
            if allowed and value not in allowed:
                raise ValueError("Invalid review decision.")
        if row["key"] not in pending or row["owner"] not in teams:
            raise ValueError("Unknown team or missing, duplicate or foreign case key.")
        pending.remove(row["key"])
        result[row["key"]] = row
    return result


def ground_draft(
    case: Case, row: dict, exported: datetime, config: dict
) -> tuple[str | None, str | None]:
    """Return a filled draft or a reason the suggestion needs manual review.

    Require each expected placeholder exactly once. All numbers in the final
    booking details come from the local record. The agent still checks meaning.
    """
    ticket = case.ticket
    if case.sensitive or row["priority"] == "urgent":
        return None, "Urgent cases and messages with redacted personal data need a person."
    if not ticket or case.order:
        return None, "There is no unique service record for this request."
    if not case.current:
        return None, "The export must precede the email on the same local day."

    zone = config["zoneLabel"]
    fields = {
        "ticket": ticket["ticket"],
        "asOf": f"{exported.day} {exported:%b, %H:%M} {zone}",
    }
    if ticket["status"] == "scheduled":
        if case.days_to_visit is None or case.days_to_visit <= 0:
            return None, "A complete future visit window is required."
        visit = date.fromisoformat(ticket["visit_date"])
        fields["date"] = f"{visit.day} {visit:%B %Y}"
        fields["window"] = ticket["slot"].replace("-", "–") + " " + zone
    elif (
        ticket["status"] not in ("awaiting_part", "unassigned")
        or ticket["slot"] is not None
        or ticket["visit_date"] is not None
    ):
        return None, "The service record does not support a status reply."

    text = row["draft"]
    if not text or re.search(r"[\d@\[\]]", text):
        return None, "Missing text or unverified numbers or contact details in the draft."
    placeholders = re.compile(r"\{(\w+)\}")
    if sorted(placeholders.findall(text)) != sorted(fields) or re.search(
        r"[{}]", placeholders.sub("", text)
    ):
        return None, "The proposed reply does not match the required booking fields."
    filled = placeholders.sub(lambda m: fields[m[1]], text.strip())
    return filled + "\n\n" + config["signature"], None


def assemble(case: Case, row: dict, exported: datetime, config: dict) -> dict:
    """Combine a proposal with local facts and link earlier mail to one case.

    Preserve the original route and rejection reason when a draft is withheld.
    """
    draft, blocked = None, None
    if row["route"] == "draft":
        draft, blocked = ground_draft(case, row, exported, config)
    route = "manual" if blocked else row["route"]
    latest = case.messages[-1]["id"]
    return {
        "id": latest,
        "ref": case.ref,
        "order": case.order,
        "priority": row["priority"],
        "route": route,
        "owner": row["owner"],
        "topic": mask(row["topic"]),
        "reason": mask(row["reason"]),
        "action": mask(row["action"]),
        **({"modelRoute": row["route"], "blockedReason": blocked} if blocked else {}),
        "ticket": case.ticket,
        "draft": draft,
        "messages": [
            {**m, "disposition": route if m["id"] == latest else "linked", "reviewWith": latest}
            for m in case.messages
        ],
    }


def triage(data: dict, config: dict, reviewer: ReviewProvider) -> dict:
    """Adapt the supplied combined JSON export to the same pipeline as mailbox traffic."""
    return review_mail(data["inbox"], data["open_tickets_export"], config, reviewer)


def review_mail(
    inbox: list[dict],
    snapshot: dict,
    config: dict,
    reviewer: ReviewProvider,
    *,
    connected: bool = False,
) -> dict:
    """Process mail and service evidence from independent sources, urgent items first.

    Keep connected conversations in separate model calls. The fictional
    sample can be batched. No provider metadata enters the model payload.
    """
    if not isinstance(inbox, list) or not isinstance(snapshot["tickets"], list):
        raise ValueError("Expected inbox and open_tickets_export.tickets arrays.")
    exported = service_time(timestamp(snapshot["exported_at"]), config)

    index = TicketIndex(snapshot["tickets"], config)
    groups = group_mail(inbox, index, exported, connected=connected)
    batch_size = 1 if connected else BATCH_SIZE
    cases = []
    for start in range(0, len(groups), batch_size):
        batch = groups[start : start + batch_size]
        rows = reviewer.review([case.model_input(index) for case in batch])
        by_key = validate_reviews(rows, batch, config["teams"])
        cases.extend(assemble(case, by_key[case.key], exported, config) for case in batch)

    cases.sort(key=lambda c: (c["priority"] != "urgent", ROUTE_ORDER.index(c["route"])))
    return {
        "brand": config["brand"],
        "timeZone": config["timeZone"],
        "zoneLabel": config["zoneLabel"],
        "source": reviewer.source,
        "exportedAt": snapshot["exported_at"],
        "messageCount": len(inbox),
        "cases": cases,
    }
