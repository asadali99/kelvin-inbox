"""Contract tests with in-memory IMAP and SMTP peers only."""

import io
import json
import ssl
import unittest
from dataclasses import replace
from datetime import datetime, timezone
from email.message import Message
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app
from src.imap_smtp import MAX_MESSAGE_BYTES, ImapSmtpConnector


PASS = "mx.example; dkim=pass;\r\n dmarc=pass (p=reject) header.from=customer.example"


def incoming(auth=PASS, sender="buyer@customer.example", mid="<order@customer.example>"):
    return (
        f"Authentication-Results: {auth}\r\n"
        f"From: {sender}\r\nMessage-ID: {mid}\r\n"
        "Date: Fri, 1 Jan 1999 01:00:00 +0000\r\n"
        "Cc: other@customer.example\r\nSubject: Visit\r\n\r\nWhen is my visit?"
    ).encode()


class ConnectorTests(unittest.TestCase):
    def setUp(self):
        self.settings = {
            "imapHost": "imap.mock.internal",
            "smtpHost": "smtp.mock.internal",
            "authServer": "mx.example",
        }
        self.env = {"MAIL_USER": "desk@example.invalid", "MAIL_PASSWORD": "mock-password"}
        for name, target in [
            ("getenv", "getenv"),
            ("imap", "imaplib.IMAP4_SSL"),
            ("secure", "smtplib.SMTP_SSL"),
            ("starttls", "smtplib.SMTP"),
        ]:
            mock = patch("src.imap_smtp." + target)
            setattr(self, name, mock.start())
            self.addCleanup(mock.stop)
        self.getenv.side_effect = self.env.get
        self.inbox = self.imap.return_value.__enter__.return_value
        self.inbox.select.return_value = ("OK", [b"1"])
        self.inbox.response.return_value = ("UIDVALIDITY", [b"918"])
        self.rows = {b"31": incoming()}
        self.inbox.uid.side_effect = self.uid

    def uid(self, command, uid, spec):
        if command == "SEARCH":
            self.assertEqual((uid, spec), (None, "UNSEEN UNANSWERED"))
            return "OK", [b" ".join(self.rows)]
        self.assertEqual(command, "FETCH")
        self.assertEqual(spec, f"(INTERNALDATE BODY.PEEK[]<0.{MAX_MESSAGE_BYTES + 1}>)")
        raw = self.rows[uid][: MAX_MESSAGE_BYTES + 1]
        return "OK", [(b'1 (INTERNALDATE "22-Apr-2027 08:30:00 +0530"', raw), b")"]

    def test_oversized_and_broken_messages_are_isolated_without_returning_partial_text(self):
        connector = ImapSmtpConnector.from_config(self.settings)
        self.rows[b"32"] = incoming() + b"private content" + b"x" * MAX_MESSAGE_BYTES
        self.rows[
            b"33"
        ] = b'Content-Type: multipart/mixed; boundary="missing"\r\n\r\nprivate content'
        rows = connector.fetch()
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(not m.auto_reply_blocked for m in rows), 1)
        self.assertNotIn("private content", repr(rows))
        for mail in rows:
            if mail.auto_reply_blocked:
                self.assertFalse(mail.sender or mail.message_id or mail.sender_authenticated)
                with self.assertRaises(ValueError):
                    connector.reply(mail, "Do not send.")
        self.secure.assert_not_called()
        self.assertEqual(connector.fetch(), rows)

    def test_complete_message_at_size_limit_is_not_truncated(self):
        self.rows[b"31"] = incoming().ljust(MAX_MESSAGE_BYTES, b" ")
        (mail,) = ImapSmtpConnector.from_config(self.settings).fetch()
        self.assertFalse(mail.auto_reply_blocked)
        self.assertTrue(mail.sender_authenticated)

    def test_placeholder_settings_rejected_before_connecting(self):
        for field, value in [
            ("imapHost", "imap.example.com"),
            ("smtpHost", "smtp.example.invalid"),
        ]:
            with self.assertRaises(ValueError):
                ImapSmtpConnector.from_config({**self.settings, field: value})
        self.imap.assert_not_called()
        self.secure.assert_not_called()
        self.starttls.assert_not_called()

    def test_live_config_routes_only_a_verified_booking_to_smtp_once(self):
        """Connect the real parser, delivery policy and journal to simulated network peers."""
        settings = app.read_json(app.ROOT / "config/kelvin.json")
        trusted = "mx.mock.internal"
        settings["live"] = dict(
            self.settings,
            authServer=trusted,
            autoReply=True,
            ticketApiUrl="https://tickets.mock.internal/v1/tickets",
        )
        auth = PASS.replace("mx.example", trusted)
        self.rows = {
            str(i).encode(): incoming(auth, sender, f"<{i}@customer.example>").replace(
                b"Subject: Visit", b"Subject: Visit SR-71234"
            )
            for i, sender in enumerate(("buyer@customer.example", "someone@customer.example"))
        }
        smtp = self.secure.return_value
        smtp.__enter__.return_value = smtp
        smtp.send_message.return_value = {}
        with (
            TemporaryDirectory() as directory,
            patch.object(app, "ROOT", Path(directory)),
            patch("app.print"),
            patch.dict("os.environ", {"TICKET_API_TOKEN": "simulated"}),
            patch("src.ticket_api.build_opener") as opener,
            patch("src.worker.datetime") as clock,
            patch("src.model.Reviewer.review") as review,
        ):
            clock.now.return_value = datetime(2027, 4, 22, 3, 5, tzinfo=timezone.utc)

            def lookup(request, timeout):
                self.assertEqual(request.full_url, settings["live"]["ticketApiUrl"] + "/SR-71234")
                payload = dict(
                    ticket="SR-71234",
                    status="scheduled",
                    slot="12:00-14:00",
                    visit_date="2027-04-23",
                    verified_email="buyer@customer.example",
                    as_of="2027-04-22T08:29:00+05:30",
                )
                response = io.BytesIO(json.dumps(payload).encode())
                response.status = 200
                response.headers = Message()
                response.headers["Content-Type"] = "application/json"
                return response

            opener.return_value.open.side_effect = lookup

            def proposal(cases):
                return [
                    dict(
                        key=cases[0]["key"],
                        route="draft",
                        priority="normal",
                        owner=settings["teams"][0],
                        topic="Visit time",
                        reason="Unique booking.",
                        action="Verify ownership.",
                        draft="As of {asOf}, the visit for {ticket} was scheduled for {date}, {window}.",
                    )
                ]

            review.side_effect = proposal
            for _ in range(2):
                result = app.mailbox_poll(settings, "live")()
                self.assertCountEqual([c["delivery"] for c in result["cases"]], ["held", "sent"])
            self.assertEqual(review.call_count, 2)
            self.assertEqual(opener.return_value.open.call_count, 3)
            smtp.send_message.assert_called_once()
            args, kwargs = smtp.send_message.call_args
            self.assertEqual(kwargs["to_addrs"], ["buyer@customer.example"])
            self.assertEqual(args[0]["In-Reply-To"], "<0@customer.example>")
            self.assertIn("12:00–14:00 IST", args[0].get_content())

    def test_fetch_uses_read_only_tls_server_time_and_stable_ids(self):
        connector = ImapSmtpConnector.from_config(self.settings)
        (first,) = connector.fetch()
        self.assertTrue(self.inbox.select.call_args.kwargs["readonly"])
        self.assertEqual(self.imap.call_args.args, ("imap.mock.internal", 993))
        context = self.imap.call_args.kwargs["ssl_context"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertEqual(first.received, "2027-04-22T03:00:00+00:00")
        self.assertRegex(first.id, r"^[a-f0-9]{64}$")
        self.assertTrue(first.sender_authenticated)
        self.assertEqual(connector.fetch(), [first])  # first model call may have failed
        self.assertEqual(self.inbox.uid.call_count, 3)  # two searches, one download
        self.rows[b"32"] = incoming()
        self.rows[b"33"] = incoming(mid="<new@customer.example>")
        self.assertEqual(len(connector.fetch()), 2)
        self.assertEqual(connector.account, ImapSmtpConnector.from_config(self.settings).account)
        self.settings["folder"] = "Repairs"
        self.assertNotEqual(connector.account, ImapSmtpConnector.from_config(self.settings).account)

    def test_authentication_fails_closed_before_smtp(self):
        for auth in [
            "foreign.example; dmarc=pass header.from=customer.example\r\nAuthentication-Results: "
            + PASS,
            "mx.example; dmarc=pass header.from=other.example",
            "mx.example; dmarc=fail header.from=customer.example",
            PASS + "; dmarc=fail header.from=customer.example",
            "mx.example; spf=pass (dmarc=pass header.from=customer.example)",
        ]:
            with self.subTest(auth=auth):
                self.rows[b"31"] = incoming(auth)
                connector = ImapSmtpConnector.from_config(self.settings)
                (mail,) = connector.fetch()
                self.assertFalse(mail.sender_authenticated)
                with self.assertRaises(ValueError):
                    connector.reply(mail, "Reply")
        self.rows[b"31"] = incoming()
        self.settings.pop("authServer")
        (mail,) = ImapSmtpConnector.from_config(self.settings).fetch()
        self.assertFalse(mail.sender_authenticated)
        self.secure.assert_not_called()
        self.starttls.assert_not_called()

    def test_send_to_original_sender_only_and_never_to_self(self):
        for port, factory in [(465, self.secure), (587, self.starttls)]:
            with self.subTest(port=port):
                self.settings["smtpPort"] = port
                connector = ImapSmtpConnector.from_config(self.settings)
                (mail,) = connector.fetch()
                with self.assertRaises(ValueError):
                    connector.reply(replace(mail, sender=self.env["MAIL_USER"]), "Reply")
                factory.assert_not_called()
                server = factory.return_value
                server.__enter__.return_value = server
                server.send_message.return_value = {}
                receipt = connector.reply(mail, "A message with हिन्दी")
                server.send_message.assert_called_once()
                args, kwargs = server.send_message.call_args
                self.assertEqual(kwargs["to_addrs"], [mail.sender])
                self.assertEqual(receipt, args[0]["Message-ID"])
                self.assertEqual(args[0]["In-Reply-To"], mail.message_id)
                self.assertNotIn("Cc", args[0])
                if port == 587:
                    calls = [call[0] for call in server.method_calls]
                    self.assertLess(calls.index("starttls"), calls.index("login"))
                    context = server.starttls.call_args.kwargs["context"]
                else:
                    context = factory.call_args.kwargs["context"]
                self.assertTrue(context.check_hostname)
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_starttls_failure_never_falls_back_to_cleartext(self):
        self.settings["smtpPort"] = 587
        connector = ImapSmtpConnector.from_config(self.settings)
        (mail,) = connector.fetch()
        server = self.starttls.return_value
        server.starttls.side_effect = OSError("mock-password")
        with self.assertRaises(RuntimeError) as failure:
            connector.reply(mail, "Reply")
        self.assertNotIn("mock-password", str(failure.exception))
        server.login.assert_not_called()
        server.send_message.assert_not_called()
