"""
Post-monitor hooks which read configuration files are only told of files which
exist (#329).
"""

import os
import tempfile
import unittest

from asimov.git import EventRepo, existing_files_only


class ExistingFilesOnly(unittest.TestCase):
    def test_find_prods(self):
        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "analyses"))
            repo = EventRepo(root)
            built = os.path.join(root, "analyses", "built.ini")
            open(built, "w").close()

            with existing_files_only():
                self.assertEqual(repo.find_prods("built", "analyses"), [built])
                self.assertEqual(repo.find_prods("unbuilt", "analyses"), [])

            # Otherwise it gives the path the file is to be written to.
            self.assertEqual(
                repo.find_prods("unbuilt", "analyses"),
                [os.path.join(root, "analyses", "unbuilt.ini")],
            )


if __name__ == "__main__":
    unittest.main()
