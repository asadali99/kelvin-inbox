"""Test both model transports with simulated responses and no live credentials."""

import io
import json
import subprocess
import unittest
from unittest.mock import patch
from urllib.error import HTTPError

from src.model import Reviewer, SCHEMA


CONFIG = {"model": "test-model", "teams": ["Service team"]}
CASES = [{"key": "a", "messages": [{"body": "Can I add a second appliance?"}]}]
REVIEWS = [{"key": "a", "route": "manual", "draft": None}]
ANSWER = json.dumps({"reviews": REVIEWS})


class ProviderTests(unittest.TestCase):
    @patch("src.model.os.getenv", return_value="test-only")
    @patch("src.model.build_opener")
    @patch("src.model.subprocess.run")
    def test_api_uses_auth_header_and_strict_schema(self, run, opener, getenv):
        result = {
            "status": "completed",
            "output": [{"type": "message", "content": [{"type": "output_text", "text": ANSWER}]}],
        }
        opener.return_value.open.return_value = io.BytesIO(json.dumps(result).encode())
        self.assertEqual(Reviewer(CONFIG).review(CASES), REVIEWS)
        run.assert_not_called()
        request = opener.return_value.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.openai.com/v1/responses")
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
        self.assertNotIn(b"test-only", request.data)
        body = json.loads(request.data)
        self.assertEqual(json.loads(body["input"])["cases"], CASES)
        self.assertFalse(body["store"])
        self.assertTrue(body["text"]["format"]["strict"])
        self.assertEqual(body["text"]["format"]["schema"], SCHEMA)
        handler = opener.call_args.args[0]
        self.assertIsNone(
            handler.redirect_request(request, None, 302, "", {}, "https://other.invalid")
        )

    @patch("src.model.os.getenv", return_value="")
    @patch("src.model.build_opener")
    @patch("src.model.subprocess.run")
    def test_codex_uses_stdin_in_an_isolated_directory(self, run, opener, getenv):
        run.return_value.stdout = ANSWER
        with patch.dict(
            "os.environ", {"TICKET_API_TOKEN": "test-only", "MAIL_PASSWORD": "test-only"}
        ):
            self.assertEqual(Reviewer(CONFIG).review(CASES), REVIEWS)
        opener.assert_not_called()
        args, options = run.call_args
        self.assertEqual(args[0][:2], ["codex", "exec"])
        text = CASES[0]["messages"][0]["body"]
        self.assertNotIn(text, " ".join(args[0]))
        self.assertIn(text, options["input"])
        self.assertIn("cwd", options)
        self.assertNotIn("TICKET_API_TOKEN", options["env"])
        self.assertNotIn("MAIL_PASSWORD", options["env"])
        self.assertEqual(options["stderr"], subprocess.DEVNULL)

    @patch("src.model.os.getenv", return_value="test-only")
    @patch("src.model.build_opener")
    @patch("src.model.subprocess.run")
    def test_api_failure_never_replays_mail_or_exposes_provider_details(self, run, opener, getenv):
        opener.return_value.open.side_effect = HTTPError(
            "https://api.openai.com", 401, "test-only", {}, io.BytesIO(b"private upstream details")
        )
        with self.assertRaisesRegex(RuntimeError, r"^OpenAI request failed \(HTTP 401\)\.$"):
            Reviewer(CONFIG).review(CASES)
        run.assert_not_called()
