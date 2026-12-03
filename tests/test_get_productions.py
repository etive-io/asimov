"""
``get_productions(event)`` returns the analyses of that event, on either ledger.
"""

import unittest

from tests.test_reapply_analysis import SUBJECT, ReapplyTestCase, analysis_blueprint


class GetProductions(ReapplyTestCase):
    def test_productions_of_an_event(self):
        self.apply(analysis_blueprint("first"))
        found = self.ledger().get_productions(SUBJECT)
        self.assertEqual([p.name for p in found], ["first"])

    def test_productions_of_an_event_with_filters(self):
        self.apply(analysis_blueprint("first"))
        self.apply(analysis_blueprint("second", status="finished"))
        found = self.ledger().get_productions(SUBJECT, filters={"status": "finished"})
        self.assertEqual([p.name for p in found], ["second"])


class DatabaseGetProductions(GetProductions):
    engine = "sqlite"


if __name__ == "__main__":
    unittest.main()
