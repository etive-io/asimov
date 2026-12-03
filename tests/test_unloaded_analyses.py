"""
An analysis whose pipeline isn't installed is reported, kept in the ledger, and
holds back whatever might need it (#330).
"""

import unittest

from asimov.cli.manage import report_unresolved_needs
from asimov import logger
from tests.test_analysis_construction import ConstructionCase, DatabaseCase, analysis


class Tests:
    def setUp(self):
        super().setUp()
        self.apply(analysis("a"), "E")
        self.add_ghost()
        self.ledger = self.reopen()  # (see what has just been added)

    def stored_names(self):
        raise NotImplementedError

    def test_it_is_reported_as_an_error(self):
        with self.assertLogs("asimov", level="ERROR") as logs:
            self.loaded()
        self.assertIn("ghost", "\n".join(logs.output))

    def test_saving_the_subject_keeps_it(self):
        for _ in range(2):
            ledger = self.reopen()
            event = ledger.get_event("E")[0]
            event.productions[0].status = "wait"
            ledger.update_event(event)
        self.assertEqual(self.stored_names(), ["a", "ghost"])

    def test_its_name_cannot_be_used_again(self):
        self.apply(analysis("ghost"), "E")
        self.assertEqual(self.stored_names(), ["a", "ghost"])

    def test_what_might_need_it_is_held_back(self):
        self.apply(analysis("b", "needs: [ghost]\n"), "E")
        self.assertTrue(report_unresolved_needs(self.loaded("b"), logger))
        self.assertFalse(report_unresolved_needs(self.loaded("a"), logger))


class YAMLTests(Tests, ConstructionCase):
    def stored_names(self):
        entries = self.reopen().events["E"]["productions"]
        return sorted(name for entry in entries for name in entry)


class DatabaseTests(Tests, DatabaseCase):
    def stored_names(self):
        return sorted(
            row["name"]
            for row in self.reopen().db.query("production", "event_name", "E")
        )


if __name__ == "__main__":
    unittest.main()
