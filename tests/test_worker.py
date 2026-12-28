"""Exercise the full local mailbox, ticket export and delivery journal offline."""

import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from src.mail import LocalConnector
from src.tickets import read_ticket_csv
from src.worker import MailboxWorker


NOW = datetime(2031, 5, 12, 12, tzinfo=timezone.utc)
CUSTOMER = "owner@example.test"
TICKET = "JOB-86193"
CONFIG = json.loads(
    (Path(__file__).resolve().parents[1] / "config/kelvin.json").read_text(encoding="utf-8")
)
CONFIG.update(servicePrefix="JOB", timeZone="UTC", zoneLabel="UTC")


class Reviewer:
    """Propose a draft every time to exercise independent delivery checks."""

    source = "fake"

    def __init__(self):
        self.batches = []
        self.on_review = None

    def review(self, cases):
        self.batches.append(cases)
        if self.on_review:
            self.on_review()
        return [
            {
                "key": case["key"],
                "route": "draft",
                "priority": "normal",
                "owner": CONFIG["teams"][0],
                "topic": "Visit time",
                "reason": "Customer asked about a scheduled visit.",
                "action": "Check the appointment.",
                "draft": "As of {asOf}, the visit for {ticket} is scheduled for {date}, {window}.",
            }
            for case in cases
        ]


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        (self.folder / "inbox").mkdir()
        self.csv = self.folder / "tickets.csv"
        self.export()
        self.deliver("original")
        self.reviewer = Reviewer()
        clock = patch("src.worker.datetime")
        clock.start().now.return_value = NOW
        self.addCleanup(clock.stop)

    def export(self, owner=CUSTOMER, slot="12:15-13:45", age=2):
        stamp = (NOW - timedelta(minutes=age)).isoformat()
        visit = NOW.date() + timedelta(days=2)
        self.csv.write_text(
            "exported_at,ticket,status,visit_date,slot,verified_email\n"
            f"{stamp},{TICKET},scheduled,{visit},{slot},{owner}\n",
            encoding="utf-8",
        )

    def deliver(self, name, sender=CUSTOMER):
        message = EmailMessage()
        message["From"] = sender
        message["To"] = "support@example.invalid"
        message["Date"] = format_datetime(NOW - timedelta(minutes=4 if name == "original" else 1))
        message["Message-ID"] = f"<{name}@example.test>"
        if name != "original":
            message["References"] = "<original@example.test>"
        message["Subject"] = f"Appointment for {TICKET}"
        message.set_content("When should I expect the engineer?")
        (self.folder / "inbox" / f"{name}.eml").write_bytes(message.as_bytes())

    def poll(self, *, auto_reply=True):
        # Construct a new connector and worker on each poll, as if the process restarted.
        worker = MailboxWorker(
            LocalConnector(self.folder),
            lambda: read_ticket_csv(self.csv),
            self.reviewer,
            CONFIG,
            self.folder / "journal.db",
            "sandbox",
            auto_reply,
        )
        return worker.run_once()["cases"]

    def test_thread_gets_one_reply_to_latest_message_and_no_replay_after_restart(self):
        self.deliver("follow-up")
        [case] = self.poll()
        self.assertEqual(case["delivery"], "sent")
        self.assertEqual(self.poll(), [case])
        [[submitted]] = self.reviewer.batches
        self.assertEqual(len(submitted["messages"]), 2)
        self.assertNotRegex(json.dumps(submitted), r"@|86193|verified_email|thread_id|message_id")
        self.assertNotIn(CUSTOMER, json.dumps(case))
        [path] = (self.folder / "outbox").glob("*.eml")
        reply = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        self.assertEqual(reply["To"], CUSTOMER)
        self.assertEqual(reply["In-Reply-To"], "<follow-up@example.test>")
        self.assertIn(TICKET, reply.get_content())
        self.assertIn("12:15–13:45 UTC", reply.get_content())

    def test_same_ticket_and_thread_do_not_authorize_a_different_sender(self):
        self.deliver("stranger", "other@example.test")
        cases = self.poll()
        self.assertCountEqual([case["delivery"] for case in cases], ["sent", "held"])
        self.assertEqual([len(batch) for batch in self.reviewer.batches], [1, 1])
        [path] = (self.folder / "outbox").glob("*.eml")
        self.assertEqual(
            BytesParser(policy=policy.default).parsebytes(path.read_bytes())["To"],
            CUSTOMER,
        )

    def test_slot_change_during_review_prevents_delivery(self):
        self.reviewer.on_review = lambda: self.export(slot="17:00-18:00")
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertFalse((self.folder / "outbox").exists())

    def test_follow_up_in_a_later_poll_keeps_the_first_thread_decision(self):
        [original] = self.poll()
        self.assertEqual(original["delivery"], "sent")
        self.deliver("another-id")
        cases = self.poll()
        self.assertEqual([case["delivery"] for case in cases], ["held", "sent"])
        self.assertIn("conversation", cases[0]["deliveryReason"])
        self.assertEqual(len(list((self.folder / "outbox").glob("*.eml"))), 1)

    def test_local_midnight_during_inference_prevents_delivery(self):
        # Still the same UTC date, but the proposed appointment is now today in India.
        config = dict(CONFIG, timeZone="Asia/Kolkata", utcOffsetMinutes=330)
        worker = MailboxWorker(
            LocalConnector(self.folder),
            lambda: snapshot,
            self.reviewer,
            config,
            self.folder / "journal.db",
            "sandbox",
            True,
        )
        snapshot = read_ticket_csv(self.csv)
        snapshot["exported_at"] = "2031-05-12T18:20:00+00:00"
        ticket = dict(snapshot["tickets"][0], visit_date="2031-05-13", validSchedule=True)
        case = {"ticket": ticket, "priority": "normal", "route": "draft", "draft": "Approved text"}
        [incoming] = worker.connector.fetch()
        incoming = replace(incoming, received="2031-05-12T18:23:00+00:00")
        now = datetime(2031, 5, 12, 18, 40, tzinfo=timezone.utc)
        reason = worker.hold_reason(case, [incoming], snapshot, now)
        self.assertIn("future visit", reason)

    def test_stale_snapshot_is_held_even_when_the_visit_is_in_the_future(self):
        self.export(age=CONFIG["mailbox"]["maxAgeMinutes"] + 1)
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertFalse((self.folder / "outbox").exists())

    def test_ambiguous_send_is_not_retried_after_restart(self):
        with patch.object(LocalConnector, "reply", side_effect=TimeoutError) as send:
            for _ in range(2):
                [case] = self.poll()
                self.assertEqual(case["delivery"], "uncertain")
            send.assert_called_once()
        self.assertEqual(len(self.reviewer.batches), 1)

    def test_enabling_delivery_does_not_send_previous_previews(self):
        [case] = self.poll(auto_reply=False)
        self.assertEqual(case["delivery"], "preview")
        self.assertEqual(self.poll(), [case])
        self.assertFalse((self.folder / "outbox").exists())
