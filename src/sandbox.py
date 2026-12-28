"""Fictional mail and a loopback ticket service for a one-command connector demonstration."""

import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from tempfile import mkdtemp
from threading import Thread

from .triage import service_time


@contextmanager
def example_service(config: dict, root: Path):
    """Give this run its own mailbox. Neither the live API nor the sample export is used."""
    parent = root / config["mailbox"]["sandboxDir"]
    parent.mkdir(parents=True, exist_ok=True)
    folder = Path(mkdtemp(prefix="example-", dir=parent))
    (folder / "inbox").mkdir()
    now = service_time(datetime.now(timezone.utc), config)
    ref = config["servicePrefix"].upper() + "-73261"
    booking = {
        "ticket": ref,
        "product": "Freezer",
        "status": "scheduled",
        "visit_date": (now.date() + timedelta(days=3)).isoformat(),
        "slot": "09:15-11:45",
        "verified_email": "owner@example.invalid",
    }
    # Same question, different senders. The ticket system owns the address binding.
    for sender in ("owner", "visitor"):
        message = EmailMessage()
        message["From"] = sender + "@example.invalid"
        message["To"] = "support@example.invalid"
        message["Date"] = format_datetime(now)
        message["Message-ID"] = make_msgid(domain="example.invalid")
        message["Subject"] = "Freezer appointment " + ref
        message.set_content(
            "Can you share the scheduled date and time window? I need to plan my day."
        )
        (folder / "inbox" / f"{sender}.eml").write_bytes(message.as_bytes())

    class Service(BaseHTTPRequestHandler):
        """Serve the proposed single-ticket contract over real HTTP on loopback."""

        def do_GET(self) -> None:
            """Provide a fresh observation time on every successful lookup."""
            if self.path != "/v1/tickets/" + ref:
                self.send_error(404)
                return
            data = dict(booking, as_of=datetime.now(timezone.utc).isoformat())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def log_message(self, *args) -> None:
            """Keep ticket IDs out of the HTTP access log."""

    with HTTPServer(("127.0.0.1", 0), Service) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/v1/tickets"
            print(f"Fictional mailbox | {folder}", flush=True)
            yield dict(
                config,
                mailbox=dict(config["mailbox"], sandboxDir=str(folder), sandboxTicketApiUrl=url),
            )
        finally:
            server.shutdown()
            thread.join()
