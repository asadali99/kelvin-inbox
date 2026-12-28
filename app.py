"""Run a fresh inbox review or inspect a saved report on loopback."""

import argparse
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SNAPSHOT = ROOT / "output/queue.json"


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    """Parse CLI options and reject live input or output paths in demo mode."""
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--demo", action="store_true", help="View the saved report without inference")
    mode.add_argument("--build", action="store_true", help="Run inference and write JSON only")
    parser.add_argument("--input", type=Path, help="Inbox and service tickets JSON")
    parser.add_argument("--config", type=Path, help="Client configuration JSON")
    parser.add_argument("--output", type=Path, help="Destination for a fresh review")
    parser.add_argument("--port", type=int, default=os.getenv("PORT", "4173"))
    args = parser.parse_args(argv)
    if args.demo and (args.input or args.config or args.output):
        parser.error("--demo cannot be combined with --input, --config or --output")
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


def load_report(args: argparse.Namespace) -> dict:
    """Return a marked copy of the saved demo or run and save a fresh model review.

    Custom inputs and configurations default to a separate local output directory
    so experimenting with another inbox leaves the sample report intact.
    """
    if args.demo:
        report = read_json(SNAPSHOT)
        report["savedRun"] = True
        return report

    inbox = args.input or ROOT / "data/client-inbox.json"
    config_path = args.config or ROOT / "config/kelvin.json"
    output = args.output or (
        ROOT / "output/local/queue.json" if args.input or args.config else SNAPSHOT
    )
    data, config = read_json(inbox), read_json(config_path)
    if output.exists() and (output.samefile(inbox) or output.samefile(config_path)):
        raise SystemExit("--output must be different from --input and --config.")

    from src.model import Reviewer
    from src.triage import triage

    reviewer = Reviewer(config)
    print(f"Reviewing {len(data['inbox'])} messages with {reviewer.source}...", flush=True)
    report = triage(data, config, reviewer)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n"
    )
    print(f"Saved {output}")
    return report


def serve(report: dict, port: int) -> None:
    """Serve the in-memory report and review UI on loopback until interrupted.

    Pass port zero to let the operating system choose an available port.
    """
    web = ROOT / "web"
    assets = {
        "/": ("text/html", (web / "index.html").read_bytes()),
        "/app.js": ("text/javascript", (web / "app.js").read_bytes()),
        "/style.css": ("text/css", (web / "style.css").read_bytes()),
        "/queue.json": ("application/json", json.dumps(report, ensure_ascii=False).encode()),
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

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"Open http://127.0.0.1:{server.server_port}", flush=True)
        server.serve_forever()


def main(argv: list[str] | None = None) -> int | None:
    """Print a review summary and start the local server unless running with --build."""
    args = arguments(argv)
    try:
        report = load_report(args)
        print(
            f"{'Saved run | ' if args.demo else ''}{report['source']} | "
            f"{report['messageCount']} messages | {len(report['cases'])} cases"
        )
        if not args.build:
            serve(report, args.port)
    except KeyboardInterrupt:
        return 0
    except OSError:
        sys.exit("Check file permissions and whether the selected port is available.")
    except RuntimeError as error:
        sys.exit(f"{error} Use --demo for saved results.")
    except (ValueError, KeyError, TypeError, AttributeError, ImportError):
        sys.exit(
            "Review failed. Check the input, configuration and model access. Use --demo for saved results."
        )


if __name__ == "__main__":
    main()
