"""Exercise the ticket connector over loopback, with HTTPS calls mocked."""

import io
import json
import os
import unittest
from email.message import Message
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from unittest.mock import patch

from src.ticket_api import TicketAPI

TICKET = {
    "ticket": "SR-73261",
    "status": "scheduled",
    "visit_date": "2032-07-11",
    "slot": "09:15-11:45",
    "verified_email": None,
    "as_of": "2032-07-09T08:30:00+05:30",
}
BASE = "https://service.kelvin.dev/v1/tickets"


class TicketHandler(BaseHTTPRequestHandler):
    """Serve each test's chosen status and response bytes on loopback only."""

    def do_GET(self):
        """Record the request so tests can check its path and credentials."""
        self.server.requests.append((self.path, self.headers.get("Authorization")))
        self.send_response(self.server.status)
        self.send_header("Content-Type", self.server.content_type)
        if self.server.status == 302:
            self.send_header("Location", "/unexpected")
        self.end_headers()
        self.wfile.write(self.server.body)

    def log_message(self, *args):
        """Keep test output quiet."""


@patch.dict(os.environ, {"TICKET_API_TOKEN": "test-only", "NO_PROXY": "127.0.0.1"})
class TicketAPITests(unittest.TestCase):
    """Distinguish a missing ticket from a broken or untrusted service."""

    def sandbox(self):
        """Start a short-lived service on a free local port."""
        self.server = HTTPServer(("127.0.0.1", 0), TicketHandler)
        self.server.requests = []
        self.server.content_type = "application/json"
        thread = Thread(target=self.server.serve_forever, args=(0.01,))
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(self.server.shutdown)
        return TicketAPI(f"http://127.0.0.1:{self.server.server_port}/tickets", sandbox=True)

    def test_sandbox_uses_exact_path_without_token_and_maps_only_404_to_missing(self):
        api = self.sandbox()
        self.server.status = 200
        self.server.body = json.dumps({**TICKET, "internal_note": "private text"}).encode()
        result = api.lookup(TICKET["ticket"])
        self.assertEqual({key: result[key] for key in TICKET}, TICKET)
        self.assertNotIn("internal_note", result)
        self.server.status, self.server.body = 404, b"missing"
        self.assertIsNone(api.lookup(TICKET["ticket"]))
        self.assertEqual(self.server.requests, [("/tickets/" + TICKET["ticket"], None)] * 2)

    def test_rejects_redirects_and_unusable_records_without_echoing_content(self):
        api = self.sandbox()
        bad_record = {**TICKET, "product": "private text"}
        responses = [
            (201, TICKET),
            (302, b"private text"),
            (503, b"private text"),
            (200, b"private text"),
            (200, b'{"status":"closed",' + json.dumps(TICKET).encode()[1:]),
            (200, [bad_record]),
            (200, {**bad_record, "ticket": "SR-73262"}),
            (200, {**bad_record, "slot": "17:00-11:00"}),
            (200, {k: v for k, v in bad_record.items() if k != "verified_email"}),
            (200, {**bad_record, "as_of": "2032-07-09T08:30:00"}),
            (200, {**bad_record, "as_of": "invalid"}),
        ]
        for status, body in responses:
            with self.subTest(status=status, body=body):
                self.server.status = status
                self.server.body = body if isinstance(body, bytes) else json.dumps(body).encode()
                with self.assertRaises(RuntimeError) as error:
                    api.lookup(TICKET["ticket"])
                self.assertNotRegex(str(error.exception), "private text|test-only")
        self.assertEqual(len(self.server.requests), len(responses))

    def test_rejects_wrong_media_type_and_oversized_but_valid_json(self):
        api = self.sandbox()
        self.server.status, self.server.body = 200, json.dumps(TICKET).encode()
        self.server.content_type = "text/plain"
        with self.assertRaises(RuntimeError):
            api.lookup(TICKET["ticket"])
        self.server.content_type = "application/json"
        self.server.body += b" " * 65536
        with self.assertRaises(RuntimeError):
            api.lookup(TICKET["ticket"])

    @patch("src.ticket_api.build_opener")
    def test_live_uses_bearer_header_and_configured_timeout(self, opener):
        response = io.BytesIO(json.dumps(TICKET).encode())
        response.status = 200
        response.headers = Message()
        response.headers["Content-Type"] = "application/json"
        send = opener.return_value.open
        send.return_value = response
        api = TicketAPI(BASE, timeout=2)
        api.lookup(TICKET["ticket"])
        request = send.call_args.args[0]
        self.assertEqual(request.full_url, BASE + "/" + TICKET["ticket"])
        self.assertEqual(request.get_header("Authorization"), "Bearer test-only")
        self.assertEqual(send.call_args.kwargs["timeout"], 2)
        send.side_effect = TimeoutError("private text with test-only")
        with self.assertRaises(RuntimeError) as error:
            api.lookup(TICKET["ticket"])
        self.assertNotRegex(str(error.exception), "private text|test-only")

    def test_rejects_unsafe_configuration_before_lookup(self):
        for url, sandbox in [
            ("http://service.kelvin.dev/tickets", False),
            ("https://tickets.example.invalid", False),
            ("https://user:pass@service.kelvin.dev", False),
            (BASE + "?token=private", False),
            (BASE + "#fragment", False),
            ("http://192.0.2.1:8000/tickets", True),
        ]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                TicketAPI(url, sandbox=sandbox)
        del os.environ["TICKET_API_TOKEN"]
        with self.assertRaises(ValueError):
            TicketAPI(BASE)
