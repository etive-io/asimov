"""
A ``comment:`` given on an analysis is kept, whichever ledger is in use.
"""

import unittest

from asimov.analysis import SubjectAnalysis
from tests.test_reapply_analysis import ReapplyTestCase, analysis_blueprint


class AnalysisComment(ReapplyTestCase):
    def test_comment_survives_apply_and_reload(self):
        self.apply(analysis_blueprint("first", comment="some text"))
        self.assertEqual(self.analyses()[0].comment, "some text")

    def test_comment_survives_saving_the_event_again(self):
        self.apply(analysis_blueprint("first", comment="some text"))
        ledger = self.ledger()
        ledger.update_event(ledger.get_event("GW150914_095045")[0])
        self.assertEqual(self.analyses()[0].comment, "some text")

    def test_comment_of_a_subject_analysis(self):
        self.apply(analysis_blueprint("first", comment="combined", analyses=["nothing"]))
        analysis = self.analyses()[0]
        self.assertIsInstance(analysis, SubjectAnalysis)
        self.assertEqual(analysis.comment, "combined")


class DatabaseAnalysisComment(AnalysisComment):
    engine = "sqlite"


if __name__ == "__main__":
    unittest.main()
