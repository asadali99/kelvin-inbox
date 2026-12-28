"""Check the saved output against the inbox and protect local files during CLI runs."""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import app


class CliTests(unittest.TestCase):
    @patch("app.ThreadingHTTPServer", side_effect=OSError("Port in use"))
    @patch("app.mailbox_poll")
    def test_port_error_prevents_live_poll_and_delivery(self, factory, server):
        with self.assertRaises(SystemExit):
            app.main(["--mode", "live"])
        server.assert_called_once()
        factory.return_value.assert_not_called()

    @patch("app.mailbox_poll")
    def test_live_config_uses_only_the_connector_and_local_override_never_polls(self, factory):
        with TemporaryDirectory() as temp:
            settings = Path(temp) / "config.json"
            config = app.read_json(app.ROOT / "config/kelvin.json")
            config["mode"] = "live"
            settings.write_text(json.dumps(config), encoding="utf-8")
            factory.return_value.return_value = {"source": "test", "cases": [], "messageCount": 0}
            with redirect_stdout(io.StringIO()), patch("app.load_report") as local:
                app.main(["--config", str(settings), "--once"])
                local.assert_not_called()
                factory.assert_called_once_with(config, "live")
                factory.return_value.assert_called_once_with()
                factory.reset_mock()
                local.return_value = {"source": "test", "cases": [], "messageCount": 0}
                app.main(["--config", str(settings), "--mode", "local", "--build"])
                local.assert_called_once()
                factory.assert_not_called()

    @patch("app.mailbox_poll")
    def test_mixed_settings_do_not_contact_a_mailbox(self, factory):
        for args in (["--build"], ["--input", "inbox.json"], ["--output", "queue.json"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                app.main(["--mode", "live", *args])
        factory.assert_not_called()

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

    def test_fresh_run_preserves_the_included_demo(self):
        """A reviewer can rerun the model and still open the report in the client note."""
        with (
            TemporaryDirectory() as temp,
            patch.object(app, "ROOT", Path(temp)),
            patch.object(app, "SNAPSHOT", Path(temp) / "output/queue.json"),
            patch("src.triage.triage", return_value={"source": "fresh"}),
            redirect_stdout(io.StringIO()),
        ):
            app.save_report({"source": "original"}, app.SNAPSHOT)
            app.save_report({"inbox": []}, app.ROOT / "data/client-inbox.json")
            app.load_report(app.arguments([]), {"model": "test", "teams": []})
            self.assertEqual(app.read_json(app.SNAPSHOT)["source"], "original")
            fresh = app.read_json(app.ROOT / "output/local/queue.json")
            self.assertEqual(fresh["source"], "fresh")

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
