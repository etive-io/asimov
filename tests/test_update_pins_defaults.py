"""
After ``asimov apply --update`` an existing analysis is pinned: it keeps the
settings it had, even if a project default is changed afterwards. This must
hold for both ledger engines. Without ``--update`` the analysis follows the
defaults (it was never frozen).
"""

import os
import shutil
import tempfile
import unittest

from asimov import config
from asimov.cli.application import apply_page
from asimov.cli.project import make_project
from asimov.ledger import Ledger, YAMLLedger

DEFAULTS_V1 = """\
kind: configuration
priors:
  spin 1: {minimum: 0, maximum: 0.99, type: Uniform}
likelihood:
  sample rate: 2048
"""

DEFAULTS_V2 = """\
kind: configuration
priors:
  spin 1: {minimum: 0, maximum: 0.8, type: Uniform}
"""

EVENT = """\
kind: event
name: GW_PIN
event time: 1126259462.391
interferometers: [H1, L1]
priors:
  chirp mass: {minimum: 20, maximum: 40, type: UniformInComponentsChirpMass}
"""

EVENT_UPDATE = EVENT.replace("40", "42")

ANALYSIS = """\
kind: analysis
name: a-one
pipeline: simpletestpipeline
status: ready
event: GW_PIN
"""


class _Pinning:
    engine = None

    def setUp(self):
        self.cwd = os.getcwd()
        self.root = tempfile.mkdtemp()
        os.chdir(self.root)
        make_project(name="Test project", root=self.root, engine=self.engine)
        config.set("general", "git_default", "checkouts")
        config.set("general", "calibration_directory", "analyses")
        self.apply("kind: configuration\npipelines:\n  simpletestpipeline: {}\n")
        self.apply(DEFAULTS_V1)
        self.apply(EVENT)
        self.apply(ANALYSIS)

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.root)

    def load(self):
        if self.engine == "yamlfile":
            return YAMLLedger(location=os.path.join(".asimov", "ledger.yml"))
        return Ledger.create()

    def apply(self, text, **kwargs):
        path = os.path.join(self.root, "blueprint.yaml")
        with open(path, "w") as handle:
            handle.write(text)
        apply_page(path, ledger=self.load(), **kwargs)

    def spin_maximum(self):
        event = self.load().get_event("GW_PIN")[0]
        analysis = next(p for p in event.productions if p.name == "a-one")
        return analysis.meta["priors"]["spin 1"]["maximum"]

    def test_default_change_reaches_analysis_without_update(self):
        self.apply(DEFAULTS_V2)
        self.assertEqual(self.spin_maximum(), 0.8)

    def test_update_pins_existing_analysis(self):
        self.apply(EVENT_UPDATE, update_page=True)
        self.assertEqual(self.spin_maximum(), 0.99)
        self.apply(DEFAULTS_V2)
        self.assertEqual(self.spin_maximum(), 0.99)

    def test_update_pins_after_a_further_save(self):
        self.apply(EVENT_UPDATE, update_page=True)
        ledger = self.load()
        ledger.update_event(ledger.get_event("GW_PIN")[0])
        ledger.save()
        self.apply(DEFAULTS_V2)
        self.assertEqual(self.spin_maximum(), 0.99)


class YAMLPinningTests(_Pinning, unittest.TestCase):
    engine = "yamlfile"


class DatabasePinningTests(_Pinning, unittest.TestCase):
    engine = "sqlite"


if __name__ == "__main__":
    unittest.main()
