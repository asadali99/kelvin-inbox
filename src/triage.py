"""Group related messages, request model judgments and ground the proposed replies."""

from dataclasses import dataclass, field
from datetime import date, datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .model import SCHEMA
from .tickets import TicketIndex, mask


@dataclass
class Case:
    key: str
    ref: str | None
    order: str | None
    ticket: dict | None
    match: str
    messages: list[dict] = field(default_factory=list)
    sensitive: bool = False
    current: bool = True
    days_to_visit: int | None = None

    def model_input(self, index):
        """Send only masked text, lookup evidence and relative timing, never the export."""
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


def timestamp(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed
    except (ValueError, AttributeError):
        pass
    raise ValueError("Expected a timestamp with a time zone.")


def group_mail(inbox, index, exported):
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
        # Never combine unrelated mail just because both messages lack a ticket.
        group = ("ticket", ref) if ref else ("message", message_id)
        if group not in groups:
            groups[group] = Case(f"q{len(groups)+1}", ref, order, ticket, match)
        case = groups[group]
        case.order = case.order or order
        case.current = case.current and exported <= received and exported.date() == received.date()
        masked = {"subject": mask(subject), "body": mask(body)}
        case.sensitive = case.sensitive or masked["subject"] != subject or masked["body"] != body
        case.messages.append({"id": message_id, "received": email["received"], **masked})
        if ticket and ticket["validSchedule"]:
            visit = date.fromisoformat(ticket["visit_date"])
            case.days_to_visit = (visit - received.date()).days
    return list(groups.values())


def validate_reviews(rows, batch, teams):
    """Return decisions by opaque key. Never rely on the model's response order."""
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


def ground_draft(case, row, exported, config):
    """Only validate an existing model proposal. No text or intent is generated here."""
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


def assemble(case, row, exported, config):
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


def triage(data, config, reviewer):
    snapshot = data["open_tickets_export"]
    if not isinstance(data["inbox"], list) or not isinstance(snapshot["tickets"], list):
        raise ValueError("Expected inbox and open_tickets_export.tickets arrays.")
    exported = timestamp(snapshot["exported_at"])
    try:
        local_zone = ZoneInfo(config["timeZone"])
    except ZoneInfoNotFoundError:
        # Windows may lack IANA data. The snapshot gives the offset for this day.
        local_zone = exported.tzinfo
    exported = exported.astimezone(local_zone)

    index = TicketIndex(snapshot["tickets"], config)
    groups = group_mail(data["inbox"], index, exported)
    cases = []
    batch_size = 25
    for start in range(0, len(groups), batch_size):
        batch = groups[start : start + batch_size]
        rows = reviewer.review([case.model_input(index) for case in batch])
        by_key = validate_reviews(rows, batch, config["teams"])
        cases.extend(assemble(case, by_key[case.key], exported, config) for case in batch)

    order = ["escalate", "manual", "draft", "other"]
    cases.sort(key=lambda c: (c["priority"] != "urgent", order.index(c["route"])))
    return {
        "brand": config["brand"],
        "timeZone": config["timeZone"],
        "zoneLabel": config["zoneLabel"],
        "source": reviewer.source,
        "exportedAt": snapshot["exported_at"],
        "messageCount": len(data["inbox"]),
        "cases": cases,
    }
