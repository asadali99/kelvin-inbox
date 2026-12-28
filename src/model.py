"""Run the same structured review through the OpenAI API or a signed-in Codex CLI."""

import json
import os
import subprocess
from http.client import HTTPException
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


PROMPT = Path(__file__).with_name("review-prompt.txt").read_text(encoding="utf-8")
SCHEMA_PATH = Path(__file__).resolve().with_name("review.schema.json")
SCHEMA = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))


class _NoRedirect(HTTPRedirectHandler):
    """Keep credentials and case data on the original API endpoint."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        """Decline redirects so the original request stays on the configured host."""
        return None


class Reviewer:
    """Select the API when a key is present, otherwise use the signed-in CLI.

    A failed request never triggers a second submission through another provider.
    """

    def __init__(self, config: dict) -> None:
        """Record the selected model and team names without making a network call."""
        self.model = config["model"]
        self.teams = config["teams"]
        self._key = os.getenv("OPENAI_API_KEY", "").strip()
        self.source = self.model + (" via OpenAI API" if self._key else " via Codex")

    def review(self, cases: list[dict]) -> list[dict]:
        """Submit one masked batch and decode the model's proposed reviews.

        Triage prepares the input and checks case keys, decisions and ticket facts
        before any proposal reaches the queue.
        """
        payload = json.dumps({"teams": self.teams, "cases": cases}, ensure_ascii=False)
        text = self._responses(payload) if self._key else self._codex(payload)
        try:
            rows = json.loads(text)["reviews"]
        except (ValueError, TypeError, KeyError):
            raise ValueError("The model returned an invalid review document.") from None
        if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
            raise ValueError("Expected a list of model reviews.")
        return rows

    def _responses(self, payload: str) -> str:
        """Extract a single completed answer without exposing upstream error bodies."""
        body = {
            "model": self.model,
            "instructions": PROMPT,
            "input": payload,
            "store": False,
            "reasoning": {"effort": "low"},
            "text": {
                "format": {
                    "type": "json_schema",
                    "name": "inbox_review",
                    "strict": True,
                    "schema": SCHEMA,
                }
            },
        }
        request = Request(
            "https://api.openai.com/v1/responses",
            data=json.dumps(body).encode("utf-8"),
            headers={"Authorization": f"Bearer {self._key}", "Content-Type": "application/json"},
        )
        try:
            with build_opener(_NoRedirect()).open(request, timeout=180) as response:
                result = json.load(response)
            parts = [
                part
                for item in result["output"]
                if item["type"] == "message"
                for part in item["content"]
            ]
            if (
                result["status"] == "completed"
                and len(parts) == 1
                and parts[0]["type"] == "output_text"
            ):
                return parts[0]["text"]
        except HTTPError as error:
            error.close()
            raise RuntimeError(f"OpenAI request failed (HTTP {error.code}).") from None
        except (OSError, HTTPException):
            raise RuntimeError(
                "OpenAI connection failed. Check network and proxy access."
            ) from None
        except (ValueError, TypeError, KeyError):
            pass  # A raw parser error can include untrusted response text.
        raise RuntimeError("OpenAI returned no complete structured answer.")

    def _codex(self, payload: str) -> str:
        """Pass mail via stdin and run Codex in an empty temporary directory."""
        command = [
            "codex",
            "exec",
            "--model",
            self.model,
            "--effort",
            "low",
            "--ephemeral",
            "--skip-git-repo-check",
            "--sandbox",
            "read-only",
            "--ignore-user-config",
            "--no-read-memories",
            "--no-subagents",
            "--disable",
            "shell_tool",
            "--disable",
            "apps",
            "--web-search",
            "disabled",
            "--output-schema",
            str(SCHEMA_PATH),
            "-",
        ]
        try:
            with TemporaryDirectory(prefix="inbox-review-") as cwd:
                return subprocess.run(
                    command,
                    cwd=cwd,
                    # Keep service credentials out of the model subprocess.
                    env={
                        k: v
                        for k, v in os.environ.items()
                        if not k.upper().startswith(("MAIL_", "TICKET_API_"))
                    },
                    check=True,
                    timeout=240,
                    encoding="utf-8",
                    input=PROMPT + "\n\n" + payload,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                ).stdout
        except subprocess.TimeoutExpired:
            raise RuntimeError("Codex timed out. No report was written.") from None
        except (OSError, subprocess.CalledProcessError, UnicodeError):
            raise RuntimeError(
                "Codex failed. Check CLI installation and sign-in or set OPENAI_API_KEY."
            ) from None
