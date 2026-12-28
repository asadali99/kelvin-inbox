import unittest
from dataclasses import replace
from email import policy
from email.message import EmailMessage
from email.parser import BytesParser
from pathlib import Path
from tempfile import TemporaryDirectory

from src.mail import LocalConnector, build_reply, parse_mail


def fixture():
    message = EmailMessage()
    message["From"] = "A Customer <customer@example.test>"
    message["To"] = "support@example.invalid"
    message["Cc"] = "someone@example.test"
    message["Subject"] = "Re: Réparation"
    message["Date"] = "Fri, 12 Jan 2024 14:05:00 +0530"
    message["Message-ID"] = "<first@example.test>"
    message.set_content("Can you check the visit?")
    return message


class MailTests(unittest.TestCase):
    def test_prefers_provider_metadata_and_plain_text(self):
        message = fixture()
        message.add_alternative("<p>Alternate HTML</p>", subtype="html")
        received = "2024-01-12T11:22:33+00:00"
        mail = parse_mail(message.as_bytes(), uid="m", received=received, thread_id="t")
        self.assertEqual(
            mail.as_input(),
            {
                "id": "m",
                "received": received,
                "thread_id": "t",
                "sender": "customer@example.test",
                "subject": "Re: Réparation",
                "body": "Can you check the visit?",
            },
        )
        self.assertFalse(mail.auto_reply_blocked)
        self.assertFalse(mail.sender_authenticated)

    def test_html_only_and_thread_fallback(self):
        first = parse_mail(fixture().as_bytes(), uid="a")
        follow_up = fixture()
        follow_up.replace_header("Message-ID", "<next@example.test>")
        follow_up["References"] = "<first@example.test> <middle@example.test>"
        follow_up.set_content(
            "<style>hidden</style><p>Tom &amp; Jo</p><script>hide</script>",
            subtype="html",
        )
        second = parse_mail(follow_up.as_bytes(), uid="b")
        self.assertEqual(first.received, "2024-01-12T14:05:00+05:30")
        self.assertEqual(second.body, "Tom & Jo")
        self.assertEqual(second.thread_id, first.thread_id)

    def test_attached_messages_and_files_are_never_part_of_the_body(self):
        message = fixture()
        message.add_attachment("Sensitive invoice", filename="invoice.txt")
        attachment = fixture()
        attachment.set_content("Unknown forwarded text")
        message.add_attachment(attachment)
        mail = parse_mail(message.as_bytes(), uid="m")
        self.assertEqual(mail.body, "Can you check the visit?")
        self.assertTrue(mail.auto_reply_blocked)

    def test_unresolved_reply_parent_requires_review(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            inbox = root / "inbox"
            inbox.mkdir()
            follow_up = fixture()
            follow_up.replace_header("Message-ID", "<next@example.test>")
            follow_up["In-Reply-To"] = "<first@example.test>"
            (inbox / "followup.eml").write_bytes(follow_up.as_bytes())
            connector = LocalConnector(root)
            [alone] = connector.fetch()
            self.assertTrue(alone.auto_reply_blocked)
            (inbox / "original.eml").write_bytes(fixture().as_bytes())
            first, second = connector.fetch()
            self.assertEqual(first.thread_id, second.thread_id)
            self.assertFalse(first.auto_reply_blocked or second.auto_reply_blocked)

    def test_ambiguous_or_automated_mail_cannot_trigger_a_reply(self):
        raw = fixture().as_bytes()
        for candidate in (
            b"Auto-Submitted: auto-replied\n" + raw,
            b"Precedence: bulk\n" + raw,
            b"List-Id: <group.example.test>\n" + raw,
            b"In-Reply-To: <first@example.test>\n" + raw,
            b"In-Reply-To: <one@example.test> <two@example.test>\n" + raw,
            b"References: <one@example.test>\nIn-Reply-To: <two@example.test>\n" + raw,
            b"References: <one@example.test>\nReferences: <two@example.test>\n" + raw,
            b"Reply-To: someone@example.test\n" + raw,
            b"From: other@example.test\n" + raw,
            raw.replace(b"customer@example.test>", b"customer@example.test>, other@example.test"),
            raw.replace(b"Message-ID:", b"X-Original-ID:"),
            raw.replace(b"<first@example.test>", b"<bad id>"),
        ):
            with self.subTest(headers=candidate[:50]):
                mail = parse_mail(candidate, uid="m")
                self.assertTrue(mail.auto_reply_blocked)
                with self.assertRaises(ValueError):
                    build_reply(
                        replace(mail, sender_authenticated=True),
                        "Thanks.",
                        "help@example.test",
                    )

    def test_even_manually_constructed_mail_must_pass_delivery_checks(self):
        mail = parse_mail(fixture().as_bytes(), uid="m")
        trusted = replace(mail, sender_authenticated=True)
        for unsafe in (
            mail,
            replace(trusted, sender="help@example.test"),
            replace(trusted, sender="one@example.test, two@example.test"),
            replace(trusted, message_id="<id@example.test>\nCc: other@example.test"),
            replace(trusted, subject="Hi\r\nBcc: other@example.test"),
        ):
            with self.subTest(mail=unsafe), self.assertRaises(ValueError):
                build_reply(unsafe, "Thanks.", "help@example.test")

    def test_local_mailbox_deduplicates_and_writes_only_one_threaded_reply(self):
        with TemporaryDirectory() as folder:
            root = Path(folder)
            inbox = root / "inbox"
            inbox.mkdir()
            raw = fixture().as_bytes()
            (inbox / "first.eml").write_bytes(raw)
            (inbox / "second.eml").write_bytes(b"X-Copy: yes\n" + raw)
            connector = LocalConnector(root)
            [mail] = connector.fetch()
            self.assertTrue(mail.sender_authenticated)
            sent_id = connector.reply(mail, "Checking this for you.")
            [file] = (root / "outbox").glob("*.eml")
            reply = BytesParser(policy=policy.default).parsebytes(file.read_bytes())
            self.assertEqual(reply["Message-ID"], sent_id)
            self.assertEqual(reply["To"], mail.sender)
            self.assertIsNone(reply["Cc"])
            self.assertIsNone(reply["Bcc"])
            self.assertEqual(reply["Subject"], mail.subject)
            self.assertEqual(reply["Auto-Submitted"], "auto-replied")
            self.assertEqual(reply["References"], mail.message_id)
            self.assertEqual(reply["In-Reply-To"], mail.message_id)
            self.assertEqual(reply.get_content().strip(), "Checking this for you.")
            with self.assertRaises(FileExistsError):
                connector.reply(mail, "Do not duplicate.")

    def test_missing_date_only_blocks_the_affected_local_message(self):
        with TemporaryDirectory() as folder:
            inbox = Path(folder) / "inbox"
            inbox.mkdir()
            (inbox / "dated.eml").write_bytes(fixture().as_bytes())
            message = fixture()
            del message["Date"]
            message.replace_header("Message-ID", "<undated@example.test>")
            path = inbox / "undated.eml"
            path.write_bytes(message.as_bytes())
            connector = LocalConnector(Path(folder))
            dated, undated = connector.fetch()
            self.assertFalse(dated.auto_reply_blocked)
            self.assertTrue(undated.auto_reply_blocked)
            self.assertTrue(undated.received.endswith("+00:00"))
            with self.assertRaises(ValueError):
                connector.reply(undated, "A reply would be inappropriate.")
            self.assertFalse((Path(folder) / "outbox").exists())
