"""Review the fictional export or poll a configured mailbox and display its queue."""

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from collections.abc import Callable
from contextlib import ExitStack
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "output/queue.json"


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI options and reject live input or output paths in demo mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="View the saved report without inference")
    mode.add_argument("--build", action="store_true", help="Process local JSON without serving")
    mode.add_argument("--once", action="store_true", help="Poll a mailbox once, then exit")
    parser.add_argument("--mode", choices=("local", "sandbox", "live"), help="Override config mode")
    parser.add_argument("--input", type=Path, help="Inbox and service tickets JSON")
    parser.add_argument("--config", type=Path, help="Client configuration JSON")
    parser.add_argument("--output", type=Path, help="Destination for a fresh review")
    parser.add_argument("--port", type=int, default=os.getenv("PORT", "4173"))
    args = parser.parse_args(argv)
    if args.demo and (args.mode or args.input or args.config or args.output):
        parser.error("--demo cannot be combined with mode, input, config or output overrides")
    if not 0 <= args.port <= 65535:
        parser.error("Port must be between 0 and 65535")
    return args


def read_json(path: Path) -> dict:
    """Read a UTF-8 JSON object or exit without quoting potentially sensitive content."""
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(data, dict):
            raise ValueError
        return data
    except (OSError, ValueError) as exc:
        raise SystemExit(f"Cannot read a UTF-8 JSON object from {path}.") from exc


def load_report(args: argparse.Namespace, config: dict | None = None) -> dict:
    """Return a marked copy of the saved demo or run and save a fresh model review.

    Custom inputs and configurations default to a separate local output directory
    so experimenting with another inbox leaves the sample report intact.
    """
    if args.demo:
        report = read_json(SNAPSHOT)
        report["savedRun"] = True
        return report

    config_path = args.config or ROOT / "config/kelvin.json"
    config = config or read_json(config_path)
    inbox = args.input or ROOT / config.get("local", {}).get("input", "data/client-inbox.json")
    custom = args.input or args.config or inbox != ROOT / "data/client-inbox.json"
    output = args.output or (ROOT / "output/local/queue.json" if custom else SNAPSHOT)
    if output.exists() and (output.samefile(inbox) or output.samefile(config_path)):
        raise SystemExit("--output must be different from --input and --config.")

    from src.model import Reviewer
    from src.triage import triage

    data = read_json(inbox)
    reviewer = Reviewer(config)
    print(f"Reviewing {len(data['inbox'])} messages with {reviewer.source}...", flush=True)
    report = triage(data, config, reviewer)
    save_report(report, output)
    print(f"Saved {output}")
    return report


def save_report(report: dict, output: Path) -> None:
    """Publish a complete JSON file only after serialization succeeds."""
    from tempfile import NamedTemporaryFile

    output.parent.mkdir(parents=True, exist_ok=True)
    stream = NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="\n", dir=output.parent, delete=False
    )
    temp = Path(stream.name)
    try:
        with stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temp.replace(output)
    finally:
        temp.unlink(missing_ok=True)


def mailbox_poll(config: dict, mode: str) -> Callable[[], dict]:
    """Wire the selected mail transport to the ticket API and review model."""
    from src.mail import LocalConnector
    from src.model import Reviewer
    from src.ticket_api import TicketAPI
    from src.worker import MailboxWorker

    settings = config["mailbox"]
    age = settings["maxAgeMinutes"]
    if isinstance(age, bool) or not isinstance(age, int) or age <= 0:
        raise SystemExit("Set a positive mailbox.maxAgeMinutes in the configuration.")
    if mode == "sandbox":
        connector = LocalConnector(ROOT / settings["sandboxDir"])
        auto_reply = True  # The only destination is a local outbox.
        endpoint = settings["sandboxTicketApiUrl"]
    elif mode == "live":
        from src.imap_smtp import ImapSmtpConnector

        live = config["live"]
        endpoint = live["ticketApiUrl"]
        auto_reply = live.get("autoReply") is True
        try:
            connector = ImapSmtpConnector.from_config(live)
        except ValueError as error:
            raise SystemExit(str(error)) from None
    else:
        raise ValueError("Unknown mailbox mode.")
    try:
        tickets = TicketAPI(
            endpoint, sandbox=mode == "sandbox", timeout=settings["ticketTimeoutSeconds"]
        )
    except ValueError as error:
        raise SystemExit(str(error)) from None
    folder = ROOT / "output/local" / mode / connector.account
    worker = MailboxWorker(
        connector,
        tickets,
        Reviewer(config),
        config,
        folder / "delivery.sqlite",
        mode,
        auto_reply,
    )
    print(f"{mode} mode | {folder / 'queue.json'}", flush=True)

    def poll() -> dict:
        """Refresh the durable queue after one inbound and outbound cycle."""
        report = worker.run_once()
        save_report(report, folder / "queue.json")
        return report

    return poll


def print_summary(report: dict) -> None:
    """Report counts without exposing message or ticket details."""
    print(
        f"{'Saved run | ' if report.get('savedRun') else ''}{report['source']} | "
        f"{report['messageCount']} messages | {len(report['cases'])} cases",
        flush=True,
    )
    if report.get("mailbox"):
        counts = Counter(case["delivery"] for case in report["cases"])
        destination = "local outbox" if report["mode"] == "sandbox" else "SMTP accepted"
        print(
            f"{counts['sent']} {destination} | {counts['held']} held | "
            f"{counts['preview']} preview | {counts['pending'] + counts['uncertain']} to reconcile",
            flush=True,
        )


def serve(source: dict | Callable[[], dict], port: int, interval: int = 0) -> None:
    """Serve the in-memory report and review UI on loopback until interrupted.

    Pass port zero to let the operating system choose an available port.
    """
    web = ROOT / "web"
    poll = source if callable(source) else None
    assets = {
        "/": ("text/html", (web / "index.html").read_bytes()),
        "/app.js": ("text/javascript", (web / "app.js").read_bytes()),
        "/style.css": ("text/css", (web / "style.css").read_bytes()),
    }

    class Handler(BaseHTTPRequestHandler):
        """Expose a fixed list of read-only assets for this report."""

        def do_GET(self) -> None:
            """Serve only the listed assets, keeping source data and configuration private."""
            if self.path not in assets:
                self.send_error(404)
                return
            mime_type, body = assets[self.path]
            self.send_response(200)
            self.send_header("Content-Type", mime_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; "
                "base-uri 'none'; form-action 'none'",
            )
            self.end_headers()
            self.wfile.write(body)

    stop = Event()

    def refresh() -> None:
        """Poll serially so a slow model call cannot start overlapping cycles."""
        if poll is None:
            return
        latest = report
        while not stop.wait(interval):
            try:
                latest = poll()
                snapshot = latest
            except (OSError, sqlite3.Error, RuntimeError, ValueError, TypeError, KeyError):
                snapshot = dict(latest, pollFailed=True)
                print(
                    "Mailbox update failed. Keeping the previous queue and retrying.",
                    file=sys.stderr,
                )
            assets["/queue.json"] = ("application/json", json.dumps(snapshot).encode())

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        # Bind before the first poll. A port conflict must never trigger an SMTP attempt.
        report = poll() if poll else source
        print_summary(report)
        assets["/queue.json"] = ("application/json", json.dumps(report).encode())
        print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
        if poll and interval:
            Thread(target=refresh, daemon=True).start()
        try:
            server.serve_forever()
        finally:
            stop.set()


def main(argv: list[str] | None = None) -> int | None:
    """Select one input mode before any network connection or model request."""
    args = arguments(argv)
    resources = ExitStack()
    try:
        config = {} if args.demo else read_json(args.config or ROOT / "config/kelvin.json")
        mode = args.mode or config.get("mode", "local")
        if mode == "local":
            if args.once:
                raise SystemExit("Use --build for local JSON or --once for a mailbox.")
            report = load_report(args, config)
            if args.build:
                print_summary(report)
            else:
                serve(report, args.port)
        elif mode in ("sandbox", "live"):
            if args.build or args.input or args.output:
                raise SystemExit("Mailbox modes use --once and their configured input and output.")
            interval = config["mailbox"]["pollSeconds"]
            if isinstance(interval, bool) or not isinstance(interval, int) or interval <= 0:
                raise SystemExit("Set mailbox.pollSeconds to a positive number of seconds.")
            if mode == "sandbox" and config["mailbox"]["sandboxTicketApiUrl"] is None:
                from src.sandbox import example_service

                config = resources.enter_context(example_service(config, ROOT))
            poll = mailbox_poll(config, mode)
            if args.once:
                print_summary(poll())
            else:
                serve(poll, args.port, interval)
        else:
            raise SystemExit("Choose local, sandbox or live mode.")
    except KeyboardInterrupt:
        return 0
    except (OSError, sqlite3.Error):
        sys.exit("Check local file access, mailbox settings and the selected port.")
    except RuntimeError as error:
        sys.exit(f"{error} Use --demo for saved results.")
    except (ValueError, KeyError, TypeError, AttributeError, ImportError):
        sys.exit(
            "Review failed. Check the input, configuration and model access. Use --demo for saved results."
        )
    finally:
        resources.close()


if __name__ == "__main__":
    main()
