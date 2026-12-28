"""Check the saved output against the inbox and protect local files during CLI runs."""

import io
import unittest
from contextlib import redirect_stderr
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory

import app


class CliTests(unittest.TestCase):
    def test_demo_is_explicit_and_does_not_write_to_the_snapshot(self):
        original = app.SNAPSHOT.read_bytes()
        saved = app.load_report(app.arguments(["--demo"]))
        self.assertTrue(saved.pop("savedRun"))
        self.assertEqual(saved, app.read_json(app.SNAPSHOT))
        self.assertEqual(app.SNAPSHOT.read_bytes(), original)
        self.assertFalse(app.arguments([]).demo)
        for option in ("--input", "--config", "--output"):
            with self.subTest(option=option), redirect_stderr(io.StringIO()), self.assertRaises(
                SystemExit
            ):
                app.arguments(["--demo", option, "another.json"])

    def test_saved_run_covers_every_input_once_and_uses_matching_bookings(self):
        data = app.read_json(app.ROOT / "data/client-inbox.json")
        report = app.read_json(app.SNAPSHOT)
        tickets = {t["ticket"]: t for t in data["open_tickets_export"]["tickets"]}
        self.assertEqual(report["messageCount"], len(data["inbox"]))
        self.assertCountEqual(
            [m["id"] for case in report["cases"] for m in case["messages"]],
            [m["id"] for m in data["inbox"]],
        )
        for case in report["cases"]:
            with self.subTest(case=case["id"]):
                for message in case["messages"]:
                    self.assertEqual(message["reviewWith"], case["id"])
                if case["route"] != "draft":
                    self.assertIsNone(case["draft"])
                    continue
                ticket = tickets[case["ref"]]
                self.assertIn(ticket["ticket"], case["draft"])
                if ticket["slot"]:
                    self.assertIn(ticket["slot"].replace("-", "–"), case["draft"])
                    visit = date.fromisoformat(ticket["visit_date"])
                    self.assertIn(f"{visit.day} {visit:%B %Y}", case["draft"])

    def test_live_job_protects_its_input_and_hides_invalid_message_content(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "another inbox.json"
            path.write_text("{}", encoding="utf-8")
            with self.assertRaisesRegex(SystemExit, "must be different"):
                app.main(["--build", "--input", str(path), "--output", str(path)])
            self.assertEqual(path.read_text(encoding="utf-8"), "{}")

            path.write_text("not JSON, private customer message", encoding="utf-8")
            with self.assertRaises(SystemExit) as error:
                app.main(["--build", "--input", str(path)])
            self.assertNotIn("private customer message", str(error.exception))
