"""
A review note without a verdict can be added and then shown.
"""

import unittest

from click.testing import CliRunner

from asimov.cli import review
from asimov.project import Project
from tests.test_reapply_analysis import SUBJECT, ReapplyTestCase, analysis_blueprint


class ReviewWithoutVerdict(ReapplyTestCase):
    def run_review(self, *args):
        with Project.load(self.test_dir):
            result = CliRunner().invoke(review.review, list(args))
        self.assertEqual(result.exit_code, 0, f"{result.output}\n{result.exception!r}")
        return result.output

    def test_status_of_analyses_with_only_a_note(self):
        self.apply(analysis_blueprint("first"))
        self.apply(analysis_blueprint("second"))
        added = self.run_review("add", SUBJECT, "first", "--message", "Looking at this")
        self.assertIn("note added", added)

        output = self.run_review("status", SUBJECT)

        self.assertIn("no verdict", output)
        self.assertIn("Looking at this", output)
        self.assertIn("second", output)

    def test_status_with_a_verdict_and_a_note(self):
        self.apply(analysis_blueprint("first"))
        self.run_review("add", SUBJECT, "first", "approved", "--message", "Good")
        self.run_review("add", SUBJECT, "first", "--message", "One more thing")

        output = self.run_review("status", SUBJECT)

        self.assertIn("approved", output)
        self.assertIn("[approved] Good", output)
        self.assertIn("One more thing", output)


class DatabaseReviewWithoutVerdict(ReviewWithoutVerdict):
    engine = "sqlite"


if __name__ == "__main__":
    unittest.main()
