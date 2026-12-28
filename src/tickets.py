"""Look up service records and minimize the customer data sent for review.

Mask contact details in both the UI and the model input. Replace service and
order references only in the model input so staff can still find the record.
"""

import re
from datetime import date, datetime


def timestamp(value: str) -> datetime:
    """Require an explicit UTC offset for all ticket and email timestamps."""
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed
    raise ValueError("Expected a timestamp with a time zone.")


def checked_ticket(ref: str, data: dict) -> dict:
    """Validate a single exact API match and discard unrelated provider fields."""
    fields = ("ticket", "status", "visit_date", "slot", "verified_email", "as_of")
    if (
        not isinstance(data, dict)
        or not all(key in data for key in fields)
        or data["ticket"] != ref
    ):
        raise ValueError("Not a single matching ticket.")
    timestamp(data["as_of"])
    if not isinstance(data["status"], str) or not re.fullmatch(r"[a-z_]{1,64}", data["status"]):
        raise ValueError("Missing or invalid ticket status.")
    for field in ("product", "verified_email"):
        if data.get(field) is not None and not isinstance(data[field], str):
            raise ValueError("Invalid ticket field.")
    if data["status"] == "scheduled" or data["visit_date"] is not None or data["slot"] is not None:
        if not valid_schedule(data):
            raise ValueError("Invalid service window.")
    return {key: data.get(key) for key in (*fields, "product")}


def mask(text: str) -> str:
    """Best-effort removal of identity numbers, phone numbers and email addresses."""
    text = re.sub(r"\b\d{4}[- ]?\d{4}[- ]?\d{4}\b", "[ID removed]", text)
    text = re.sub(
        r"(?:\+?\d{1,3}[ .-]?)?(?:\(?\d{3}\)?[ .-]?\d{3}[ .-]?\d{4}|\d{5}[ -]?\d{5})\b",
        "[phone removed]",
        text,
    )
    return re.sub(r"[\w.+-]+@[\w.-]+\.\w+", "[email removed]", text)


def valid_schedule(ticket: dict) -> bool:
    """Require an ISO date and an increasing, same-day 24-hour window."""
    day, slot = ticket.get("visit_date"), ticket.get("slot")
    if not isinstance(day, str) or not isinstance(slot, str):
        return False
    try:
        if date.fromisoformat(day).isoformat() != day:
            return False
    except ValueError:
        return False
    clock = r"(?:[01]\d|2[0-3]):[0-5]\d"
    return bool(re.fullmatch(f"{clock}-{clock}", slot)) and slot[:5] < slot[6:]


def booking_fields(row: dict) -> dict:
    """Project only the fields that can appear in the queue, excluding ownership data."""
    record = {key: row.get(key) for key in ("ticket", "product", "status", "visit_date", "slot")}
    record["validSchedule"] = valid_schedule(record)
    return record


class ReferenceParser:
    """Extract and mask identifiers without requiring access to service records."""

    def __init__(self, config: dict) -> None:
        """Use the configured prefixes for both sample messages and mailbox traffic."""
        self.service = config["servicePrefix"].upper()
        order = config["orderPrefix"].upper()
        if self.service == order or not all(
            re.fullmatch("[A-Z]+", p) for p in (self.service, order)
        ):
            raise ValueError("Service and order prefixes must be distinct letters.")
        self.pattern = re.compile(rf"\b({self.service}|{order})[ -]*(\d[\w-]*)", re.I)

    def redact(self, text: str) -> str:
        """Preserve the distinction between a service ticket and a sales order."""
        return self.pattern.sub(
            lambda m: "[ticket]" if m[1].upper() == self.service else "[order]", text
        )

    def references(self, text: str) -> tuple[str | None, str | None, str]:
        """Extract one exact service reference or explain why a lookup is ambiguous."""
        refs = set()
        order = None
        for prefix, suffix in self.pattern.findall(text.upper()):
            if prefix == self.service:
                refs.add(suffix)
            else:
                order = f"{prefix}-{suffix}"
        if len(refs) != 1:
            return None, order, "multiple references" if refs else "no service reference"
        suffix = refs.pop()
        ref = f"{self.service}-{suffix}"
        if not re.fullmatch(r"[0-9]{1,32}", suffix):
            return None, order, "unexpected format or length"
        return ref, order, "unique"


class TicketIndex(ReferenceParser):
    """Local replay only. Use the sample's observed widths to flag possible typos."""

    def __init__(self, tickets: list[dict], config: dict) -> None:
        """Index only fields the reviewer needs. Mark duplicate references as ambiguous."""
        super().__init__(config)
        self.records: dict[str, dict | None] = {}
        self.widths: set[int] = set()
        for row in tickets:
            match = self.pattern.fullmatch(row["ticket"].strip())
            if (
                not match
                or match[1].upper() != self.service
                or not re.fullmatch(r"[0-9]{1,32}", match[2])
            ):
                raise ValueError("Invalid ticket format. Check the configured service prefix.")
            ref = f"{self.service}-{match[2]}"
            self.widths.add(len(ref))
            self.records[ref] = (
                None if ref in self.records else booking_fields(dict(row, ticket=ref))
            )

    def lookup(self, text: str) -> tuple[str | None, str | None, dict | None, str]:
        """Look up an exact reference in the local sample, never completing a partial ID."""
        ref, order, outcome = self.references(text)
        if not ref:
            return None, order, None, outcome
        if self.widths and len(ref) not in self.widths:
            return None, order, None, "unexpected format or length"
        if ref not in self.records:
            return ref, order, None, "absent from export"
        ticket = self.records[ref]
        return ref, order, ticket, "unique" if ticket else "duplicate records"
