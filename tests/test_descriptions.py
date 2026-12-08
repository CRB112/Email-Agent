"""Plain-English rule and action summaries shown on Rules and Results."""
import unittest

from app.rules.definitions import describe_action, describe_actions, describe_match
from app.services.execution import plan_actions
from tests.fakes import make_email, make_rule


class DescriptionTests(unittest.TestCase):
    def test_matches(self):
        self.assertEqual(describe_match(make_rule()), 'Subject contains "invoice"')
        self.assertEqual(describe_match(make_rule("match_body_contains", {
            "Words": ["a", "b"], "Type": "All", "CaseSensitive": True})),
            'Body contains all of "a", "b" (case-sensitive)')
        self.assertEqual(describe_match(make_rule("match_domain", {"Domain": "example.com"})),
                         'Sender domain is "example.com"')
        self.assertEqual(describe_match(make_rule("match_default", {})), "Every email no other rule matched")
        self.assertIn("no words set", describe_match(make_rule(settings={"Words": []})))

    def test_actions_use_folder_names_and_run_order(self):
        self.assertEqual(describe_action("Mark", {"Mark_type": "Read", "Mark_op": "Unread"}), "Mark as unread")
        self.assertEqual(describe_action("Mark", {"Mark_type": "Importance", "Mark_op": "High"}),
                         "Set importance to high")
        self.assertEqual(describe_actions({"Delete": {}, "Move": {"Folder": "id-1"}},
                                          {"Receipts": "id-1"}), "Move to Receipts, then Delete")
        self.assertEqual(describe_actions({}), "No actions")


class RecordSenderTests(unittest.TestCase):
    def test_plan_records_sender_for_results(self):
        records = plan_actions([make_email(subject="invoice 1", sender="billing@example.com")],
                               {"rules": [make_rule()]})
        self.assertEqual(records[0]["sender"], "billing@example.com")


if __name__ == "__main__":
    unittest.main()
