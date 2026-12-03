"""
An analysis whose pipeline isn't installed is reported by a database ledger,
and holds back whatever might need it (#330).
"""

import unittest

from asimov import logger
from asimov.cli.manage import report_unresolved_needs
from tests.test_reapply_analysis import SUBJECT, ReapplyTestCase, analysis_blueprint


class UnloadedAnalyses(ReapplyTestCase):
    engine = "sqlite"

    def setUp(self):
        super().setUp()
        self.apply(analysis_blueprint("a"))
        self.ledger().db.insert_production(
            {"name": "ghost", "pipeline": "nosuchpipeline", "status": "ready",
             "event_name": SUBJECT, "meta": {}}
        )

    def loaded(self, name):
        return {p.name: p for p in self.analyses()}[name]

    def stored_names(self):
        rows = self.ledger().db.query("production", "event_name", SUBJECT)
        return sorted(row["name"] for row in rows)

    def test_it_is_reported_as_an_error(self):
        with self.assertLogs("asimov", level="ERROR") as logs:
            self.analyses()
        self.assertIn("ghost", "\n".join(logs.output))

    def test_saving_the_subject_keeps_it(self):
        ledger = self.ledger()
        ledger.update_event(ledger.get_event(SUBJECT)[0])
        self.assertEqual(self.stored_names(), ["a", "ghost"])

    def test_its_name_cannot_be_used_again(self):
        self.apply(analysis_blueprint("ghost"))
        self.assertEqual(self.stored_names(), ["a", "ghost"])

    def test_what_might_need_it_is_held_back(self):
        self.apply(analysis_blueprint("b", needs=["ghost"]))
        self.assertTrue(report_unresolved_needs(self.loaded("b"), logger))
        self.assertFalse(report_unresolved_needs(self.loaded("a"), logger))


if __name__ == "__main__":
    unittest.main()
