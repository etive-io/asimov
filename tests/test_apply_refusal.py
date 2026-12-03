"""
A refused ``asimov apply`` says why, without a traceback on the terminal.
"""

import os
import subprocess
import sys
import unittest

from tests.test_reapply_analysis import SUBJECT, ReapplyTestCase, analysis_blueprint


class ApplyRefusal(ReapplyTestCase):
    def run_apply(self, event, *extra):
        with open("analysis.yaml", "w") as handle:
            handle.write(analysis_blueprint("first"))
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.pathsep.join(
            [self.cwd] + [p for p in sys.path if p]
        )
        return subprocess.run(
            [sys.executable, "-c", "from asimov.olivaw import olivaw; olivaw()",
             "apply", "-f", "analysis.yaml", "-e", event, *extra],
            env=environment, capture_output=True, text=True,
        )

    def test_applying_an_analysis_again(self):
        self.assertEqual(self.run_apply(SUBJECT).returncode, 0)

        for extra in ([], ["--dry-run"]):
            result = self.run_apply(SUBJECT, *extra)
            output = result.stdout + result.stderr
            # Scripts rely on a refusal not failing, for now.
            self.assertEqual(result.returncode, 0, output)
            self.assertNotIn("Traceback", output)
            if not extra:
                self.assertIn("an analysis already exists with this name", output)
                self.assertIn("--iterate", output)

    def test_naming_a_subject_which_does_not_exist(self):
        result = self.run_apply("nobody")
        output = result.stdout + result.stderr
        self.assertNotIn("Traceback", output)
        self.assertIn("nobody", output)
        # The two ledgers have always differed here.
        self.assertEqual(result.returncode, 0 if self.engine == "yamlfile" else 1, output)


class DatabaseApplyRefusal(ApplyRefusal):
    engine = "sqlite"


if __name__ == "__main__":
    unittest.main()
