"""Durable, per-account mail reservations and sanitized review cases."""

import json
import sqlite3
from pathlib import Path


class Journal:
    """Keep pending claims after a crash until delivery can be reconciled."""

    def __init__(self, path: Path, account: str):
        """Open the local journal and scope every lookup to one mailbox account."""
        if not account.strip():
            raise ValueError("A mailbox account ID is required.")
        path.parent.mkdir(parents=True, exist_ok=True)
        self.account = account
        self._db = sqlite3.connect(path)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS deliveries (
                account TEXT NOT NULL,
                message_id TEXT NOT NULL,
                state TEXT NOT NULL,
                receipt TEXT NOT NULL DEFAULT '',
                payload TEXT,
                PRIMARY KEY (account, message_id)
            );
            CREATE TABLE IF NOT EXISTS thread_claims (
                account TEXT NOT NULL,
                thread_key TEXT NOT NULL,
                first_id TEXT NOT NULL,
                PRIMARY KEY (account, thread_key)
            );
            """
        )

    def __enter__(self) -> "Journal":
        """Return this account's journal for the duration of a poll."""
        return self

    def __exit__(self, *args) -> None:
        """Close the connection even when processing raises an exception."""
        self._db.close()

    def seen(self, ids: list[str]) -> set[str]:
        """Find requested IDs in any state, including pending and uncertain."""
        found = set()
        # Stay below SQLite's parameter limit even for large inboxes.
        for start in range(0, len(ids), 500):
            batch = ids[start : start + 500]
            placeholders = ",".join("?" for _ in batch)
            rows = self._db.execute(
                f"SELECT message_id FROM deliveries WHERE account=? AND message_id IN ({placeholders})",
                (self.account, *batch),
            )
            found.update(row[0] for row in rows)
        return found

    def claim(self, ids: list[str], case: dict | None = None, *, thread_key: str = "") -> bool:
        """Reserve all IDs, the sanitized case and any first-thread claim atomically.

        The caller supplies an opaque sender/thread key. Later cases for that
        key can still enter the queue but cannot replace the first case's ID.
        """
        if not ids or any(not mid.strip() for mid in ids):
            return False
        payload = json.dumps(case, ensure_ascii=False) if case is not None else None
        try:
            with self._db:
                if thread_key:
                    self._db.execute(
                        "INSERT OR IGNORE INTO thread_claims (account, thread_key, first_id) "
                        "VALUES (?, ?, ?)",
                        (self.account, thread_key, ids[-1]),
                    )
                self._db.executemany(
                    "INSERT INTO deliveries (account, message_id, state, payload) "
                    "VALUES (?, ?, 'pending', ?)",
                    ((self.account, mid, payload if mid == ids[-1] else None) for mid in ids),
                )
        except sqlite3.IntegrityError:
            return False
        return True

    def is_first(self, thread_key: str, message_id: str) -> bool:
        """Check whether this ID represents the first case reserved for the thread."""
        row = self._db.execute(
            "SELECT 1 FROM thread_claims WHERE account=? AND thread_key=? AND first_id=?",
            (self.account, thread_key, message_id),
        ).fetchone()
        return row is not None

    def finish(
        self,
        ids: list[str],
        state: str,
        receipt: str = "",
        *,
        reason: str = "",
        withdraw: bool = False,
    ) -> None:
        """Finalize a pending group in claim order, optionally recording a safe UI reason."""
        if not ids or state not in {"sent", "held", "uncertain", "preview"}:
            raise ValueError("Expected a nonempty delivery group and a valid final state.")
        with self._db:
            changed = self._db.executemany(
                "UPDATE deliveries SET state=?, receipt=? "
                "WHERE account=? AND message_id=? AND state='pending'",
                ((state, receipt, self.account, mid) for mid in ids),
            )
            if changed.rowcount != len(ids):
                raise ValueError("Every message in the group must be pending.")
            if reason or withdraw:
                key = (self.account, ids[-1])
                (payload,) = self._db.execute(
                    "SELECT payload FROM deliveries WHERE account=? AND message_id=?", key
                ).fetchone()
                if payload is not None:
                    case = json.loads(payload)
                    case["deliveryReason"] = reason
                    if withdraw:
                        # Do not leave a stale reply available for copying after a failed refresh.
                        case.update(
                            modelRoute=case["route"],
                            route="manual",
                            draft=None,
                            ticket=None,
                            action="Verify the latest conversation and booking.",
                        )
                        case["messages"][-1]["disposition"] = "manual"
                    self._db.execute(
                        "UPDATE deliveries SET payload=? WHERE account=? AND message_id=?",
                        (json.dumps(case, ensure_ascii=False), *key),
                    )

    def cases(self) -> list[dict]:
        """Return this account's newest claims first, with current state and no receipts."""
        rows = self._db.execute(
            "SELECT payload, state FROM deliveries "
            "WHERE account=? AND payload IS NOT NULL ORDER BY rowid DESC",
            (self.account,),
        )
        return [{**json.loads(payload), "delivery": state} for payload, state in rows]
