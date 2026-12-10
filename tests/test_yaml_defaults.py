"""
The YAML ledger must store only what an event sets itself, so that the event
keeps following the project defaults when they change (asimov#327). The database
ledger already does.
"""

import os
import tempfile
import unittest

import yaml

from asimov.cli.application import apply_page
from asimov.ledger import YAMLLedger
from asimov.testing import AsimovTestCase

BASE = """\
kind: configuration
quality:
  state vector: {H1: H1:STATE, L1: L1:STATE}
waveform:
  minimum frequency: {H1: 20, L1: 20}
"""

DEFAULTS_V1 = """\
kind: configuration
priors:
  spin 1: {minimum: 0, maximum: 0.99, type: Uniform}
  luminosity distance: {minimum: 10, maximum: 1000, type: PowerLaw}
likelihood:
  psd length: 4
  sample rate: 2048
"""

DEFAULTS_V2 = """\
kind: configuration
priors:
  spin 1: {minimum: 0, maximum: 0.8, type: Uniform}
likelihood:
  psd length: 8
"""

EVENT = """\
kind: event
name: GW_DEFAULTS
event time: 1126259462.391
interferometers: [H1, L1]
priors:
  chirp mass: {minimum: 20, maximum: 40, type: UniformInComponentsChirpMass}
"""

ANALYSIS = """\
kind: analysis
name: a-one
pipeline: simpletestpipeline
status: ready
event: GW_DEFAULTS
"""


class YAMLDefaultsTests(AsimovTestCase):
    def _apply(self, text):
        with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as handle:
            handle.write(text)
        try:
            apply_page(handle.name, event=None, ledger=self._reload())
        finally:
            os.unlink(handle.name)

    def _update_event(self, text):
        path = os.path.join(os.getcwd(), "event-update.yaml")
        with open(path, "w") as handle:
            handle.write(text)
        apply_page(path, event=None, ledger=self._reload(), update_page=True)

    def _reload(self):
        # A new ledger each time, as every asimov command starts one
        return YAMLLedger(".asimov/ledger.yml")

    def _stored(self, name):
        """The event exactly as written in the ledger file, defaults not merged in."""
        with open(".asimov/ledger.yml") as handle:
            data = yaml.safe_load(handle)
        return next(e for e in data["events"] if e["name"] == name)

    def setUp(self):
        super().setUp()
        self._apply("kind: configuration\npipelines:\n  simpletestpipeline: {}\n")
        self._apply(BASE)
        self._apply(DEFAULTS_V1)
        self._apply(EVENT)
        self._apply(ANALYSIS)

    def test_event_stores_only_what_it_sets(self):
        stored = self._stored("GW_DEFAULTS")
        self.assertEqual(set(stored["priors"]), {"chirp mass"})
        for inherited in ("likelihood", "quality", "waveform"):
            self.assertNotIn(inherited, stored)

    def test_event_updated_stores_only_what_it_sets(self):
        self._update_event(EVENT.replace("40", "42"))
        stored = self._stored("GW_DEFAULTS")
        self.assertEqual(set(stored["priors"]), {"chirp mass"})
        self.assertEqual(stored["priors"]["chirp mass"]["maximum"], 42)
        for inherited in ("likelihood", "quality", "waveform"):
            self.assertNotIn(inherited, stored)

    def test_changed_default_reaches_event(self):
        # writing the event back (as adding an analysis, or --update, does)
        # must not copy the defaults into it
        self._update_event(EVENT.replace("40", "42"))
        self._apply(DEFAULTS_V2)
        ledger = self._reload()
        event = ledger.get_event("GW_DEFAULTS")[0]
        self.assertEqual(event.meta["priors"]["spin 1"]["maximum"], 0.8)
        self.assertEqual(event.meta["priors"]["chirp mass"]["maximum"], 42)

    def test_an_event_setting_still_beats_the_default(self):
        self._update_event(EVENT.replace("priors:", "likelihood: {psd length: 2}\npriors:"))
        self._apply(DEFAULTS_V2)
        event = self._reload().get_event("GW_DEFAULTS")[0]
        self.assertEqual(event.meta["likelihood"]["psd length"], 2)


if __name__ == "__main__":
    unittest.main()
