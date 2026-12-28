"""Look up service records and minimize the customer data sent for review.

Mask contact details in both the UI and the model input. Replace service and
order references only in the model input so staff can still find the record.
"""

import csv
import re
from datetime import date
from pathlib import Path


def read_ticket_csv(path: Path) -> dict:
    """Read one independent service export, including trusted owner addresses.

    Require an explicit snapshot time. Copying an old file must not make it
    look fresh. The verified_email column stays local to the delivery check.
    """
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        required = {"exported_at", "ticket", "status", "visit_date", "slot", "verified_email"}
        fields = reader.fieldnames or []
        if not required.issubset(fields) or len(fields) != len(set(fields)):
            raise ValueError("Missing or duplicate service columns.")
        records = []
        stamps = set()
        for row in reader:
            if None in row or None in row.values():
                raise ValueError("Invalid service row.")
            stamps.add(row.pop("exported_at").strip())
            records.append({name: value.strip() or None for name, value in row.items()})
    if len(stamps) != 1:
        raise ValueError("Expected one nonempty service snapshot.")
    return {"exported_at": stamps.pop(), "tickets": records}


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


class TicketIndex:
    """Match the entire reference. Observed widths help diagnose typos, never complete them."""

    def __init__(self, tickets: list[dict], config: dict) -> None:
        """Index only fields the reviewer needs. Mark duplicate references as ambiguous."""
        self.service = config["servicePrefix"].upper()
        order = config["orderPrefix"].upper()
        if not self.service.isalpha() or not order.isalpha() or self.service == order:
            raise ValueError("Service and order prefixes must be distinct letters.")
        self.pattern = re.compile(rf"\b({self.service}|{order})[ -]*(\d[\w-]*)", re.I)
        self.records: dict[str, dict | None] = {}
        self.owners: dict[str, str] = {}
        self.widths: set[int] = set()
        for row in tickets:
            match = self.pattern.fullmatch(row["ticket"].strip())
            if not match or match[1].upper() != self.service or not match[2].isdigit():
                raise ValueError("Invalid ticket format. Check the configured service prefix.")
            ref = f"{self.service}-{match[2]}"
            self.widths.add(len(ref))
            # Don't copy unrelated fields from the export into the browser.
            record = {k: row.get(k) for k in ("product", "status", "visit_date", "slot")}
            record.update(ticket=ref, validSchedule=valid_schedule(record))
            self.records[ref] = None if ref in self.records else record
            self.owners[ref] = row.get("verified_email") or ""

    def confirms(self, record: dict, sender: str) -> bool:
        """Match one unchanged booking and its registered address immediately before sending."""
        ref = record["ticket"]
        return bool(sender and self.records.get(ref) == record and self.owners.get(ref) == sender)

    def redact(self, text: str) -> str:
        """Preserve the distinction between a service ticket and a sales order."""
        return self.pattern.sub(
            lambda m: "[ticket]" if m[1].upper() == self.service else "[order]", text
        )

    def lookup(self, text: str) -> tuple[str | None, str | None, dict | None, str]:
        """Return the service ID, order ID, unique ticket and lookup outcome.

        Repeating one reference is fine. Multiple distinct references, partial
        IDs and duplicate export rows never supply facts for a reply.
        """
        refs = set()
        order = None
        for prefix, suffix in self.pattern.findall(text.upper()):
            if prefix == self.service:
                refs.add(suffix)
            else:
                order = f"{prefix}-{suffix}"
        if len(refs) != 1:
            return None, order, None, "multiple references" if refs else "no service reference"
        suffix = refs.pop()
        ref = f"{self.service}-{suffix}"
        if not suffix.isdigit() or (self.widths and len(ref) not in self.widths):
            return None, order, None, "unexpected format or length"
        if ref not in self.records:
            return ref, order, None, "absent from export"
        ticket = self.records[ref]
        return ref, order, ticket, "unique" if ticket else "duplicate records"
