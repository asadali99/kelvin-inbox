"""Verify delivery reservations using separate connections to a temporary SQLite file."""

import sqlite3
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from src.journal import Journal


class JournalTests(unittest.TestCase):
    """Exercise durable mail and thread reservations without a mail provider."""

    def setUp(self):
        """Give each test its own SQLite file shared by all its connections."""
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "mail.sqlite"

    def test_competing_workers_cannot_partially_claim_a_group(self):
        """Roll back the whole group on both existing and intra-group duplicates."""
        with Journal(self.path, "a") as first, Journal(self.path, "a") as second:
            self.assertTrue(first.claim(["one", "two"]))
            self.assertFalse(second.claim(["new", "two"]))
            self.assertEqual(second.seen(["one", "two", "new"]), {"one", "two"})
            self.assertTrue(first.claim(["new"]))
            self.assertFalse(second.claim(["same", "same"]))
            self.assertFalse(first.seen(["same"]))

    def test_first_thread_claim_survives_restart_and_conflicts_rollback(self):
        """A duplicate must not consume a different thread's first reservation."""
        with Journal(self.path, "a") as journal:
            self.assertTrue(journal.claim(["one", "two"], thread_key="thread"))
            self.assertFalse(journal.is_first("thread", "one"))
            self.assertFalse(journal.claim(["new", "two"], thread_key="other"))
        with Journal(self.path, "a") as restarted, Journal(self.path, "b") as other:
            self.assertTrue(restarted.claim(["later"], thread_key="thread"))
            self.assertTrue(restarted.is_first("thread", "two"))
            self.assertFalse(restarted.is_first("thread", "later"))
            self.assertTrue(restarted.claim(["new"], thread_key="other"))
            self.assertTrue(restarted.is_first("other", "new"))
            self.assertTrue(other.claim(["later"], thread_key="thread"))
            self.assertTrue(other.is_first("thread", "later"))

    def test_delivery_reason_updates_only_the_reserved_case(self):
        """Persist a safe reason with the final state, keeping all other case fields."""
        ids = ["first", "latest"]
        case = {"id": "latest", "messages": [{"id": mid} for mid in ids], "deliveryReason": "old"}
        with Journal(self.path, "a") as journal:
            self.assertTrue(journal.claim(ids, case, thread_key="thread"))
            with self.assertRaises(ValueError):
                journal.finish(["missing", "latest"], "held", reason="invalid")
            self.assertEqual(journal.cases(), [{**case, "delivery": "pending"}])
            journal.finish(ids, "held", reason="Agent review needed")
        with Journal(self.path, "a") as restarted:
            self.assertEqual(
                restarted.cases(),
                [{**case, "delivery": "held", "deliveryReason": "Agent review needed"}],
            )

    def test_restart_preserves_pending_and_finished_claims_per_account(self):
        """Block repeat deliveries only within the mailbox that claimed the IDs."""
        ids = ["sent", "held", "uncertain", "interrupted"]
        with Journal(self.path, "a") as journal:
            for mid in ids:
                self.assertTrue(journal.claim([mid]))
            for state in ids[:-1]:
                journal.finish([state], state)
        with Journal(self.path, "a") as restarted, Journal(self.path, "b") as other:
            self.assertEqual(restarted.seen(ids), set(ids))
            for mid in ids:
                self.assertFalse(restarted.claim([mid]))
            self.assertFalse(other.seen(ids))
            self.assertTrue(other.claim(ids))

    def test_finish_is_atomic_and_final_receipt_cannot_be_replaced(self):
        """Invalid transitions must preserve pending groups and completed receipts."""
        ids = ["first", "followup"]
        with Journal(self.path, "a") as journal:
            self.assertTrue(journal.claim(ids))
            with self.assertRaises(ValueError):
                journal.finish(ids, "retry")
            with self.assertRaises(ValueError):
                journal.finish(["first", "unknown"], "held")
            journal.finish(ids, "sent", "receipt-id")
            with self.assertRaises(ValueError):
                journal.finish(ids, "uncertain")
        db = sqlite3.connect(self.path)
        self.addCleanup(db.close)
        rows = db.execute("SELECT state, receipt FROM deliveries").fetchall()
        self.assertEqual(rows, [("sent", "receipt-id")] * len(ids))

    def test_cases_restore_one_sanitized_entry_per_group_with_current_state(self):
        """Restore only the account's visible cases, newest first and without receipts."""
        ids = ["one", "two"]
        case = {"id": "two", "topic": "Réparation", "delivery": "stale"}
        with Journal(self.path, "a") as journal:
            self.assertTrue(journal.claim(ids, case))
            self.assertFalse(journal.claim(["new", "two"], {"id": "conflict"}))
            journal.claim(["unlisted"])
            journal.claim(["later"], {"id": "later"})
            journal.finish(ids, "sent", "private-receipt")
        with Journal(self.path, "a") as restarted, Journal(self.path, "b") as other:
            self.assertEqual(other.cases(), [])
            self.assertEqual(
                restarted.cases(),
                [
                    {"id": "later", "delivery": "pending"},
                    {**case, "delivery": "sent"},
                ],
            )
            restarted.finish(["later"], "preview")
            self.assertEqual(restarted.cases()[0], {"id": "later", "delivery": "preview"})
