"""
``asimov apply`` outside a project says so, and writes nothing.
"""

import os
import subprocess
import sys
import tempfile
import unittest


class ApplyOutsideAProject(unittest.TestCase):
    def test_clear_error_and_nothing_created(self):
        with tempfile.TemporaryDirectory() as root:
            empty = os.path.join(root, "empty")
            os.mkdir(empty)
            blueprint = os.path.join(root, "event.yaml")
            with open(blueprint, "w") as handle:
                handle.write("kind: event\nname: ev\n")
            environment = dict(os.environ, HOME=root)
            environment["PYTHONPATH"] = os.pathsep.join(p for p in sys.path if p)

            for extra in ([], ["--dry-run"]):
                result = subprocess.run(
                    [sys.executable, "-c", "from asimov.olivaw import olivaw; olivaw()",
                     "apply", "-f", blueprint, *extra],
                    cwd=empty, env=environment, capture_output=True, text=True,
                )

                self.assertEqual(result.returncode, 1, result.stderr)
                self.assertIn("There is no asimov project in", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertEqual(os.listdir(empty), [])


if __name__ == "__main__":
    unittest.main()
