"""Exercise the local mailbox and journal against a simulated ticket API."""

import io
import json
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from email.utils import format_datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

import app
from src.mail import LocalConnector
from src.worker import MailboxWorker


NOW = datetime(2031, 5, 12, 12, tzinfo=timezone.utc)
CUSTOMER = "owner@example.test"
TICKET = "JOB-86193"
CONFIG = json.loads(
    (Path(__file__).resolve().parents[1] / "config/kelvin.json").read_text(encoding="utf-8")
)
CONFIG.update(servicePrefix="JOB", timeZone="UTC", zoneLabel="UTC")


def booking(**changes):
    return {
        "ticket": TICKET,
        "verified_email": CUSTOMER,
        "status": "scheduled",
        "visit_date": (NOW.date() + timedelta(days=2)).isoformat(),
        "slot": "12:15-13:45",
        "as_of": (NOW - timedelta(minutes=2)).isoformat(),
        **changes,
    }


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


class SandboxTests(unittest.TestCase):
    """Use the actual HTTP service and the CLI with only the model replaced."""

    def test_builtin_service_only_replies_to_the_owner_without_a_local_export(self):
        with (
            TemporaryDirectory() as temp,
            patch.object(app, "ROOT", Path(temp)),
            patch("src.model.Reviewer", return_value=Reviewer()),
            patch("src.imap_smtp.ImapSmtpConnector.from_config") as live,
            redirect_stdout(io.StringIO()) as output,
        ):
            settings = app.ROOT / "settings.json"
            settings.write_text(json.dumps(dict(CONFIG, servicePrefix="job")), encoding="utf-8")
            app.main(["--config", str(settings), "--mode", "sandbox", "--once"])
            live.assert_not_called()
            self.assertIn("1 local outbox | 1 held", output.getvalue())
            [path] = app.ROOT.rglob("queue.json")
            queue = app.read_json(path)
            self.assertCountEqual([case["delivery"] for case in queue["cases"]], ["sent", "held"])
            held, sent = queue["cases"]
            self.assertIsNone(held["ticket"])
            self.assertIsNone(held["draft"])
            self.assertIn("checkedAt", sent)
            self.assertNotIn("owner@example.invalid", json.dumps(queue))
            [outgoing] = app.ROOT.glob("private/mailbox/*/outbox/*.eml")
            reply = BytesParser(policy=policy.default).parsebytes(outgoing.read_bytes())
            self.assertEqual(reply["To"], "owner@example.invalid")
            self.assertIn(sent["ref"], reply.get_content())


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        (self.folder / "inbox").mkdir()
        self.tickets = Mock(spec=["lookup"])
        self.tickets.lookup.return_value = booking()
        self.deliver("original")
        self.reviewer = Reviewer()
        clock = patch("src.worker.datetime", wraps=datetime)
        self.clock = clock.start()
        self.clock.now.return_value = NOW
        self.addCleanup(clock.stop)

    def deliver(self, name, sender=CUSTOMER, *, ref=TICKET, received=None, related=True):
        message = EmailMessage()
        message["From"] = sender
        message["To"] = "support@example.invalid"
        stamp = received or NOW - timedelta(minutes=4 if name == "original" else 1)
        message["Date"] = format_datetime(stamp)
        message["Message-ID"] = f"<{name}@example.test>"
        if name != "original" and related:
            message["References"] = "<original@example.test>"
        message["Subject"] = f"Appointment for {ref}"
        message.set_content("When should I expect the engineer?")
        (self.folder / "inbox" / f"{name}.eml").write_bytes(message.as_bytes())

    def poll(self, *, auto_reply=True, config=CONFIG, database="journal.db"):
        # Construct a new connector and worker on each poll, as if the process restarted.
        worker = MailboxWorker(
            LocalConnector(self.folder),
            self.tickets,
            self.reviewer,
            config,
            self.folder / database,
            "sandbox",
            auto_reply,
        )
        return worker.run_once()["cases"]

    def test_thread_gets_one_reply_to_latest_message_and_no_replay_after_restart(self):
        self.deliver("follow-up")
        self.tickets.lookup.side_effect = [booking(), booking(as_of=NOW.isoformat())]
        [case] = self.poll()
        self.assertEqual(case["delivery"], "sent")
        self.assertEqual(self.poll(), [case])
        self.assertEqual(self.tickets.lookup.call_args_list, [call(TICKET), call(TICKET)])
        [[submitted]] = self.reviewer.batches
        self.assertEqual(len(submitted["messages"]), 2)
        self.assertNotRegex(
            json.dumps(submitted),
            r"@|86193|verified_email|thread_id|message_id|12:15|13:45",
        )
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

    def test_ticket_api_is_not_called_without_a_service_reference(self):
        self.deliver("original", ref="")
        [case] = self.poll()
        self.tickets.lookup.assert_not_called()
        self.assertEqual(case["delivery"], "held")

    def test_model_error_holds_only_the_affected_conversation(self):
        self.deliver("unrelated", related=False)

        def fail_first():
            if len(self.reviewer.batches) == 1:
                raise RuntimeError("Private model error")

        self.reviewer.on_review = fail_first
        cases = self.poll()
        self.assertEqual([c["delivery"] for c in cases], ["held", "sent"])
        self.assertNotIn("Private model error", json.dumps(cases))
        [path] = (self.folder / "outbox").glob("*.eml")
        reply = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        self.assertEqual(reply["In-Reply-To"], "<unrelated@example.test>")

    def test_ticket_service_failure_allows_review_and_delivery_of_unrelated_mail(self):
        other = "JOB-96325"
        self.deliver("unrelated", ref=other, related=False)

        def lookup(ref):
            if ref == TICKET:
                raise RuntimeError("Service unavailable")
            return booking(ticket=other)

        self.tickets.lookup.side_effect = lookup
        cases = self.poll()
        self.assertEqual({c["ref"]: c["delivery"] for c in cases}, {TICKET: "held", other: "sent"})
        self.assertEqual(len(self.reviewer.batches), 2)
        self.assertNotRegex(json.dumps(self.reviewer.batches), r"86193|96325|@")

    def test_unsafe_api_evidence_at_lookup_or_recheck_prevents_delivery(self):
        age = timedelta(minutes=CONFIG["mailbox"]["maxAgeMinutes"] + 1)
        failures = {
            "not_found": None,
            "unavailable": RuntimeError("Private details from ticket service"),
            "wrong_reference": booking(ticket="JOB-78432"),
            "stale": booking(as_of=(NOW - age).isoformat()),
            "different_owner": booking(verified_email="other@example.test"),
        }
        for name, bad in failures.items():
            for stage in ("initial", "recheck"):
                with self.subTest(name=name, stage=stage):
                    self.tickets.lookup.side_effect = (
                        [bad] if stage == "initial" else [booking(), bad]
                    )
                    self.tickets.lookup.reset_mock()
                    [case] = self.poll(database=f"{name}-{stage}.db")
                    self.assertEqual(case["delivery"], "held")
                    self.assertIsNone(case["draft"])
                    self.assertEqual(self.tickets.lookup.call_count, 1 if stage == "initial" else 2)
                    self.assertFalse((self.folder / "outbox").exists())
                    self.assertNotIn("Private details", json.dumps(case))
        self.assertNotRegex(json.dumps(self.reviewer.batches), r"@|86193|78432|Private details")

    def test_slot_change_during_review_prevents_delivery(self):
        self.tickets.lookup.side_effect = [booking(), booking(slot="17:00-18:00")]
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertIsNone(case["draft"])
        self.assertFalse((self.folder / "outbox").exists())

    def test_older_reading_cannot_confirm_a_booking_even_within_the_age_limit(self):
        earlier = booking(as_of=(NOW - timedelta(minutes=3)).isoformat())
        self.tickets.lookup.side_effect = [booking(), earlier]
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertIsNone(case["ticket"])
        self.assertIsNone(case["draft"])
        self.assertFalse((self.folder / "outbox").exists())

    def test_new_message_in_same_thread_stops_reply_to_previous_message(self):
        self.reviewer.on_review = lambda: self.deliver("during-review")
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertFalse((self.folder / "outbox").exists())

    def test_followup_during_final_ticket_read_blocks_delivery(self):
        def lookup(ref):
            if self.tickets.lookup.call_count == 2:
                self.deliver("during-final-lookup")
            return booking(ticket=ref)

        self.tickets.lookup.side_effect = lookup
        [case] = self.poll()
        self.assertEqual(case["delivery"], "held")
        self.assertIsNone(case["draft"])
        self.assertFalse((self.folder / "outbox").exists())

    def test_message_moved_out_of_inbox_during_review_is_not_answered(self):
        original = self.folder / "inbox" / "original.eml"
        self.reviewer.on_review = lambda: original.rename(self.folder / "archived.eml")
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
        config = dict(CONFIG, timeZone="Asia/Kolkata", zoneLabel="IST", utcOffsetMinutes=330)
        before = NOW.replace(hour=18, minute=25)
        self.clock.now.return_value = before
        self.deliver("original", received=before - timedelta(minutes=1))
        self.tickets.lookup.return_value = booking(
            as_of=before.isoformat(),
            visit_date=(before.date() + timedelta(days=1)).isoformat(),
        )

        def cross_midnight():
            self.clock.now.return_value = before + timedelta(minutes=10)

        self.reviewer.on_review = cross_midnight
        [case] = self.poll(config=config)
        self.assertEqual(case["modelRoute"], "draft")
        self.assertIsNone(case["draft"])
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
