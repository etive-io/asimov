"""
``asimov production create`` says what to do instead (#307).
"""

import unittest

from click.testing import CliRunner

from asimov.cli.production import production


class ProductionCreate(unittest.TestCase):
    def test_it_points_to_apply(self):
        for arguments in ([], ["GW150914", "bilby", "--approximant", "IMRPhenomXPHM"]):
            result = CliRunner().invoke(production, ["create", *arguments])
            self.assertEqual(result.exit_code, 1, result.output)
            self.assertIn("asimov apply", result.output)


if __name__ == "__main__":
    unittest.main()
