"""
Writes made to a YAML ledger by one process are not lost when another, which
read it earlier, saves (#361).
"""

import unittest

from asimov.ledger_merge import LedgerConflictError, merge
from tests.test_analysis_construction import ConstructionCase, analysis


class ConcurrentWrites(ConstructionCase):
    """``earlier`` reads the ledger, then ``self.ledger`` changes the file."""

    def setUp(self):
        super().setUp()
        self.apply(analysis("a"), "E")
        self.earlier = self.reopen()
        self.ledger = self.reopen()

    def save_earlier(self, status="wait"):
        event = self.earlier.get_event("E")[0]
        {p.name: p for p in event.productions}["a"].status = status
        self.earlier.update_event(event)

    def test_an_analysis_applied_meanwhile_survives_repeated_saves(self):
        self.apply(analysis("late"), "E")
        for status in ("wait", "running", "finished"):
            self.save_earlier(status)
            found = self.loaded()
            self.assertEqual(sorted(found), ["a", "late"])
            self.assertEqual(found["a"].status, status)

    def test_changes_made_between_saves_are_kept(self):
        self.save_earlier("wait")
        self.ledger = self.reopen()
        self.apply(analysis("late"), "E")
        self.save_earlier("running")
        self.ledger = self.reopen()
        self.apply(analysis("later"), "E")
        self.save_earlier("finished")
        found = self.loaded()
        self.assertEqual(sorted(found), ["a", "late", "later"])
        self.assertEqual(found["a"].status, "finished")

    def test_project_settings_and_new_subjects_survive(self):
        self.apply("kind: configuration\nscheduler: {request memory: 1234}\n")
        self.apply("kind: event\nname: F\n")
        self.save_earlier()
        ledger = self.reopen()
        self.assertEqual(ledger.data["scheduler"]["request memory"], 1234)
        self.assertEqual(sorted(ledger.events), ["E", "F"])

    def test_a_setting_changed_on_both_sides_is_reported(self):
        ledger = self.reopen()
        event = ledger.get_event("E")[0]
        event.productions[0].status = "stop"
        ledger.update_event(event)
        with self.assertLogs("asimov", level="ERROR") as logs:
            self.save_earlier("running")
        self.assertIn("events/E/productions/a", "\n".join(logs.output))
        self.assertEqual(self.loaded("a").status, "running")

    def test_a_deletion_is_not_undone(self):
        self.reopen().delete_analysis("E", "a")
        with self.assertLogs("asimov", level="ERROR"):
            self.save_earlier()
        self.assertEqual(self.loaded(), {})

    def test_the_same_name_added_twice_is_refused(self):
        self.apply(analysis("same", "comment: first\n"), "E")
        self.ledger = self.earlier
        with self.assertRaises(LedgerConflictError):
            self.apply(analysis("same", "comment: second\n"), "E")
        self.assertEqual(sorted(self.loaded()), ["a", "same"])


class Merge(unittest.TestCase):
    def test_unchanged_parts_come_from_the_file(self):
        base = {"a": 1, "b": {"c": 1}}
        merged, conflicts = merge(base, {"a": 2, "b": {"c": 1}}, {"a": 1, "b": {"c": 3, "d": 4}})
        self.assertEqual(merged, {"a": 2, "b": {"c": 3, "d": 4}})
        self.assertEqual(conflicts, [])

    def test_a_removed_setting_stays_removed(self):
        merged, conflicts = merge({"a": 1, "b": 1}, {"b": 1}, {"a": 1, "b": 2})
        self.assertEqual(merged, {"b": 2})
        self.assertEqual(conflicts, [])


if __name__ == "__main__":
    unittest.main()
