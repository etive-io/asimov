"""
A review note without a verdict can be added and then shown.
"""

import os
import subprocess
import sys
import unittest

from tests.test_reapply_analysis import SUBJECT, ReapplyTestCase, analysis_blueprint


class ReviewWithoutVerdict(ReapplyTestCase):
    def run_review(self, *args):
        # The command binds the ledger of the directory it is started in, so
        # run it as a process in the project.
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(
            [self.cwd] + [p for p in sys.path if p]
        )
        result = subprocess.run(
            [sys.executable, "-c", "from asimov.olivaw import olivaw; olivaw()",
             "review", *args],
            cwd=self.test_dir, env=environment, capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result.stdout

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
