"""Exercise the review pipeline on unfamiliar tickets with controlled model proposals."""

import json
import unittest
from pathlib import Path

from src.triage import triage


ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/kelvin.json").read_text(encoding="utf-8"))
CONFIG.update(servicePrefix="FIX", signature="Orchard Repairs")
BOOKING = {
    "ticket": "FIX-7031284",
    "product": "Wine cooler",
    "status": "scheduled",
    "visit_date": "2028-03-16",
    "slot": "08:45-09:30",
}
INQUIRY = {
    "id": "orchard-mail",
    "received": "2028-03-12T11:20:00+05:30",
    "subject": "fix 7031284",
    "body": "When can I expect the engineer to arrive?",
}
DRAFT = "Our diary as of {asOf} shows {ticket} booked for {date}, {window}."


def dataset(*messages, tickets=None, exported="2028-03-12T09:15:00+05:30"):
    """Build a fictional snapshot. An explicit empty ticket list simulates missing evidence."""
    return {
        "inbox": list(messages) or [INQUIRY.copy()],
        "open_tickets_export": {
            "exported_at": exported,
            "tickets": [BOOKING.copy()] if tickets is None else tickets,
        },
    }


class Reviewer:
    """Record the model input and return proposals in reverse order by default."""

    source = "fake"

    def __init__(self, reorder=reversed, **decision):
        self.seen = []
        self.reorder = reorder
        self.decision = decision

    def review(self, cases):
        self.seen.extend(cases)
        row = {
            "route": "draft",
            "priority": "normal",
            "owner": CONFIG["teams"][0],
            "reason": "The customer asks about arrival.",
            "action": "Check the booking before replying.",
            "draft": DRAFT,
            **self.decision,
        }
        rows = [dict(row, key=case["key"], topic=case["key"]) for case in cases]
        return list(self.reorder(rows))


class TriageTests(unittest.TestCase):
    def test_same_unresolved_reference_never_combines_two_messages(self):
        other = dict(INQUIRY, id="second-mail", body="Please check this for my neighbour.")
        for records in ([], [BOOKING, BOOKING.copy()]):
            with self.subTest(matching_records=len(records)):
                reviewer = Reviewer()
                data = dataset(INQUIRY, other, tickets=records)
                cases = triage(data, CONFIG, reviewer)["cases"]
                self.assertEqual(len(reviewer.seen), 2)
                self.assertEqual(len(cases), 2)
                for case in cases:
                    self.assertEqual(len(case["messages"]), 1)
                    self.assertIsNone(case["ticket"])
                    self.assertIsNone(case["draft"])
                    self.assertEqual(case["route"], "manual")

    def test_relative_date_uses_the_latest_message_and_local_calendar_day(self):
        # The follow-up at 20:00 UTC is already the next day in India.
        follow_up = dict(
            INQUIRY,
            id="later",
            received="2028-03-14T20:00:00Z",
            body="Is this still booked for tomorrow?",
        )
        reviewer = Reviewer()
        result = triage(dataset(follow_up, INQUIRY), CONFIG, reviewer)
        [submitted] = reviewer.seen
        self.assertEqual(submitted["ticket"]["daysFromLatestEmailToVisit"], 1)
        self.assertFalse(submitted["sameDayExport"])
        self.assertIsNone(result["cases"][0]["draft"])

    def test_reviewer_receives_masked_text_and_its_manual_decision_is_used(self):
        note = "Email x@invalid.test or call +91 78125 36246. ID 7494 1936 3698."
        reviewer = Reviewer(route="manual", draft=None, reason="Verify the customer's identity.")
        result = triage(dataset(dict(INQUIRY, body=note)), CONFIG, reviewer)
        sent = json.dumps(reviewer.seen)
        self.assertNotRegex(sent, r"7031284|orchard-mail|08:45|09:30|2028-03-16|visit_date")
        for text in [sent, json.dumps(result)]:
            self.assertNotRegex(text, r"invalid\.test|78125|36246|7494|1936|3698")
        [case] = result["cases"]
        self.assertEqual(case["route"], "manual")
        self.assertEqual(case["reason"], reviewer.decision["reason"])
        self.assertIsNone(case["draft"])

    def test_reversed_results_and_different_reference_widths_keep_the_right_facts(self):
        other = dict(BOOKING, ticket="FIX-82", visit_date="2028-03-19", slot="15:15-16:50")
        second = dict(
            INQUIRY, id="second-mail", subject=other["ticket"], body="Can I get an update?"
        )
        reviewer = Reviewer()
        data = dataset(INQUIRY, second, tickets=[other, BOOKING])
        cases = triage(data, CONFIG, reviewer)["cases"]
        by_topic = {item["key"]: item["messages"][0]["body"] for item in reviewer.seen}
        self.assertEqual(len(cases), 2)
        for case in cases:
            self.assertEqual(by_topic[case["topic"]], case["messages"][0]["body"])
            self.assertTrue(case["draft"].startswith("Our diary as of "))
            self.assertTrue(case["draft"].endswith(CONFIG["signature"]))
        drafts = {case["id"]: case["draft"] for case in cases}
        self.assertRegex(drafts[INQUIRY["id"]], r"09:15.*FIX-7031284.*16 March 2028.*08:45–09:30")
        self.assertRegex(drafts[second["id"]], r"09:15.*FIX-82.*19 March 2028.*15:15–16:50")

    def test_one_chronological_case_per_reference_and_each_message_accounted_for(self):
        later = dict(
            INQUIRY,
            id="follow-up",
            subject=BOOKING["ticket"],
            received="2028-03-12T12:15:00+05:30",
            body="I need to plan my afternoon.",
        )
        other = dict(INQUIRY, id="unrelated", subject="Another question")
        data = dataset(later, other, INQUIRY)
        reviewer = Reviewer()
        cases = triage(data, CONFIG, reviewer)["cases"]
        self.assertEqual(len(cases), 2)
        self.assertCountEqual(
            [m["id"] for c in cases for m in c["messages"]],
            [m["id"] for m in data["inbox"]],
        )
        group = next(c for c in cases if c["id"] == later["id"])
        self.assertEqual([m["disposition"] for m in group["messages"]], ["linked", "draft"])
        sent = next(c for c in reviewer.seen if len(c["messages"]) == 2)
        self.assertEqual([m["body"] for m in sent["messages"]], [INQUIRY["body"], later["body"]])

    def test_incomplete_duplicate_or_foreign_review_keys_are_rejected(self):
        data = dataset(INQUIRY, dict(INQUIRY, id="other", subject="Separate question"))
        corruptions = {
            "missing": lambda rows: rows[1:],
            "duplicate": lambda rows: [rows[0]] * 2,
            "foreign": lambda rows: [dict(rows[0], key="unknown"), rows[1]],
        }
        for name, change in corruptions.items():
            with self.subTest(error=name), self.assertRaises(ValueError):
                triage(data, CONFIG, Reviewer(reorder=change))

    def test_unsupported_records_and_unverified_claims_block_even_a_proposed_draft(self):
        for data, draft in (
            (dataset(tickets=[]), DRAFT),
            (dataset(tickets=[BOOKING, BOOKING.copy()]), DRAFT),
            (dataset(dict(INQUIRY, subject=BOOKING["ticket"][:-1])), DRAFT),
            (dataset(tickets=[dict(BOOKING, status="closed")]), DRAFT),
            (dataset(tickets=[dict(BOOKING, visit_date="2028-03-12")]), DRAFT),
            (dataset(tickets=[dict(BOOKING, slot="15:15-11:00")]), DRAFT),
            (dataset(exported="2028-03-11T09:15:00+05:30"), DRAFT),
            (dataset(exported="2028-03-12T14:15:00+05:30"), DRAFT),
            (dataset(), DRAFT + " I guarantee arrival at 18:30."),
            (dataset(), DRAFT.replace("{date}", "{other}")),
        ):
            with self.subTest(data=data, draft=draft):
                [case] = triage(data, CONFIG, Reviewer(draft=draft))["cases"]
                self.assertEqual(case["route"], "manual")
                self.assertIsNone(case["draft"])
                self.assertTrue(case["blockedReason"])
