"""
An event repository with a relative directory keeps pointing at the same place
when the working directory changes (as it does while some pipelines build).
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from asimov.git import EventRepo
from asimov.utils import set_directory


class RelativeRepository(unittest.TestCase):
    def setUp(self):
        self.cwd = os.getcwd()
        self.root = os.path.realpath(tempfile.mkdtemp())
        os.chdir(self.root)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.root, ignore_errors=True)

    def check(self):
        repo = EventRepo.create("checkouts/ev")
        category = os.path.join(repo.directory, "analyses")
        os.makedirs(category, exist_ok=True)
        with set_directory(category):
            for name in ("x.txt", "gpstime.txt"):
                with open(name, "w") as handle:
                    handle.write("x")
            repo.add_file("x.txt", "analyses/y.txt")
            self.assertEqual(repo.find_timefile("analyses"), "gpstime.txt")
            self.assertEqual(
                repo.find_prods("first", "analyses"),
                [os.path.join(self.root, "checkouts/ev/analyses/first.ini")],
            )
        self.assertTrue(os.path.exists(os.path.join(category, "y.txt")))
        self.assertFalse(os.path.exists(os.path.join(category, "checkouts")))
        # What is stored in the ledger stays relative to the project.
        self.assertEqual(repo.directory, "checkouts/ev")

    def test_without_git(self):
        with patch.object(EventRepo, "git_enabled", return_value=False):
            self.check()

    def test_with_git(self):
        environment = {
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.org",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.org",
        }
        with patch.object(EventRepo, "git_enabled", return_value=True), patch.dict(os.environ, environment):
            self.check()


if __name__ == "__main__":
    unittest.main()
