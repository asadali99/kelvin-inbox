"""Read one service ticket at a time through the proposed Kelvin API contract."""

import json
import os
import re
from http.client import HTTPException
from typing import Protocol
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from .tickets import checked_ticket


class TicketConnector(Protocol):
    """Read-only source of current bookings. Missing and unavailable are distinct."""

    def lookup(self, ref: str) -> dict | None:
        """Return a single time-stamped ticket, None for missing, or raise RuntimeError."""
        ...


class _NoRedirect(HTTPRedirectHandler):
    """Never forward a ticket reference or a bearer token to a redirect target."""

    def redirect_request(self, req, fp, code, msg, headers, newurl) -> None:
        """Decline redirects even when the host is unchanged."""
        return None


def _unique_fields(pairs: list[tuple]) -> dict:
    """Reject ambiguous JSON instead of silently accepting the last repeated field."""
    record = dict(pairs)
    if len(record) != len(pairs):
        raise ValueError("Repeated ticket field.")
    return record


class TicketAPI:
    """Authenticated HTTPS in live mode, credential-free loopback HTTP in sandbox."""

    def __init__(self, base_url: str, *, sandbox: bool = False, timeout: float = 5):
        """Validate the destination before reading credentials or making requests."""
        if not isinstance(base_url, str) or re.search(r"[\s\\?#]", base_url):
            raise ValueError("Invalid ticket API URL.")
        url = urlsplit(base_url)
        if url.username is not None or not url.hostname or url.port == 0:
            raise ValueError("Use a ticket API hostname without embedded credentials.")
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (float, int))
            or not 0 < timeout <= 30
        ):
            raise ValueError("Ticket request timeout must be between 0 and 30 seconds.")
        self._headers = {"Accept": "application/json", "Cache-Control": "no-cache"}
        if sandbox:
            if url.scheme != "http" or url.hostname != "127.0.0.1":
                raise ValueError("Sandbox tickets require a local http://127.0.0.1 endpoint.")
            self._opener = build_opener(ProxyHandler({}), _NoRedirect())
        else:
            host = url.hostname.rstrip(".")
            if url.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+", host):
                raise ValueError("Live ticket requests require HTTPS.")
            if "example" in host.split(".") or host.endswith((".invalid", ".test", ".localhost")):
                raise ValueError("Replace the placeholder ticket API URL before connecting.")
            token = os.getenv("TICKET_API_TOKEN", "").strip()
            if not token or not token.isascii() or not token.isprintable() or " " in token:
                raise ValueError("Set TICKET_API_TOKEN for live ticket access.")
            self._headers["Authorization"] = "Bearer " + token
            self._opener = build_opener(_NoRedirect())
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def lookup(self, ref: str) -> dict | None:
        """GET one exact ID. Discard response bodies and secrets on all failures."""
        if not re.fullmatch(r"[A-Z]+-[0-9]{1,32}", ref):
            raise RuntimeError("Invalid ticket reference.")
        request = Request(f"{self.base_url}/{ref}", headers=self._headers)
        limit = 64 * 1024
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                if (
                    response.status != 200
                    or response.headers.get_content_type() != "application/json"
                ):
                    raise ValueError
                body = response.read(limit + 1)
            if len(body) > limit:
                raise ValueError
            data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_fields)
            return checked_ticket(ref, data)
        except HTTPError as exc:
            exc.close()
            if exc.code == 404:
                return None
        except (OSError, HTTPException, ValueError, TypeError, RecursionError):
            pass
        raise RuntimeError("Ticket lookup failed or returned invalid evidence.") from None
