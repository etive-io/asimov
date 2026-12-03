"""
Settings which asimov works out for an analysis (e.g. the maximum frequency,
from the sample rate) must not be mistaken for settings made on the analysis:
until it has run, an analysis must keep following its event.
"""

import os
import shutil
import tempfile
import unittest

from asimov import config
from asimov.analysis import remove_derived_settings, restore_derived_settings
from asimov.cli.application import apply_page
from asimov.cli.project import make_project
from asimov.ledger import Ledger, YAMLLedger

EVENT = """
kind: event
name: GW150914
interferometers: [H1, L1]
event time: 1126259462.4
data: {segment length: 16}
likelihood: {sample rate: 4096, reference frequency: 20}
quality: {minimum frequency: {H1: 20, L1: 20}}
"""

UPDATE = """
kind: event
name: GW150914
likelihood: {sample rate: 2048, minimum frequency: {H1: 25, L1: 25}}
waveform: {reference frequency: 30}
"""

OLD_MAXIMUM = {"H1": 1792, "L1": 1792}
NEW_MAXIMUM = {"H1": 896, "L1": 896}


class _DerivedSettings:
    """The tests, which are run against each kind of ledger."""

    engine = None

    def setUp(self):
        self.cwd = os.getcwd()
        self.root = tempfile.mkdtemp()
        os.chdir(self.root)
        make_project(name="Test project", root=self.root, engine=self.engine)
        config.set("general", "git_default", "checkouts")
        config.set("general", "calibration_directory", "analyses")
        self.ledger = self.load()
        self.apply(EVENT)

    def load(self):
        """Read the project's ledger afresh."""
        if self.engine == "yamlfile":
            return YAMLLedger(location=os.path.join(".asimov", "ledger.yml"))
        return Ledger.create()

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.root)

    def apply(self, blueprint, **kwargs):
        path = os.path.join(self.root, "blueprint.yaml")
        with open(path, "w") as blueprint_file:
            blueprint_file.write(blueprint)
        apply_page(path, ledger=self.ledger, **kwargs)

    def add_analysis(self, name="pe", extra=""):
        self.apply(
            f"kind: analysis\nname: {name}\npipeline: simpletestpipeline\n{extra}",
            event="GW150914",
        )

    def analysis(self, name="pe"):
        productions = self.ledger.get_event("GW150914")[0].productions
        return next(p for p in productions if p.name == name)

    def set_status(self, status, name="pe"):
        production = self.analysis(name)
        production.status = status
        self.ledger.update_event(production.event)
        self.ledger.save()

    def resave(self):
        """Save the event, as the monitor does."""
        self.ledger.update_event(self.ledger.get_event("GW150914")[0])
        self.ledger.save()

    def update(self):
        self.apply(UPDATE, update_unstarted=True)

    def assertUpdated(self, meta):
        self.assertEqual(meta["likelihood"]["sample rate"], 2048)
        self.assertEqual(meta["likelihood"]["maximum frequency"], NEW_MAXIMUM)
        self.assertEqual(meta["likelihood"]["minimum frequency"], {"H1": 25, "L1": 25})
        self.assertEqual(meta["waveform"]["reference frequency"], 30)

    def assertOriginal(self, meta):
        self.assertEqual(meta["likelihood"]["sample rate"], 4096)
        self.assertEqual(meta["likelihood"]["maximum frequency"], OLD_MAXIMUM)
        self.assertEqual(meta["likelihood"]["minimum frequency"], {"H1": 20, "L1": 20})
        self.assertEqual(meta["waveform"]["reference frequency"], 20)

    def test_unstarted_analyses_follow_the_event(self):
        for status in ["ready", "wait"]:
            with self.subTest(status=status):
                self.tearDown()
                self.setUp()
                self.add_analysis()
                self.set_status(status)
                self.resave()
                self.update()
                self.assertUpdated(self.analysis().meta)
                # ... and still does once reloaded and saved again
                self.resave()
                self.assertUpdated(self.analysis().meta)

    def test_analysis_added_after_an_update_gets_the_new_settings(self):
        self.add_analysis()
        self.update()
        self.add_analysis("later")
        self.assertUpdated(self.analysis("later").meta)

    def test_analyses_which_have_run_are_unchanged(self):
        for status in ["running", "finished", "uploaded"]:
            with self.subTest(status=status):
                self.tearDown()
                self.setUp()
                self.add_analysis()
                self.set_status(status)
                self.update()
                self.assertOriginal(self.analysis().meta)
                self.resave()
                self.assertOriginal(self.analysis().meta)

    def test_settings_made_on_an_analysis_are_kept(self):
        self.add_analysis(
            extra="likelihood: {maximum frequency: {H1: 500, L1: 500}, reference frequency: 15}\n"
        )
        self.resave()
        self.update()
        meta = self.analysis().meta
        self.assertEqual(meta["likelihood"]["maximum frequency"], {"H1": 500, "L1": 500})
        self.assertEqual(meta["waveform"]["reference frequency"], 15)

    def test_settings_of_a_finished_analysis_are_not_replaced_by_the_event(self):
        self.add_analysis(extra="likelihood: {sample rate: 1024}\n")
        self.set_status("finished")
        self.update()
        self.assertEqual(self.analysis().meta["likelihood"]["sample rate"], 1024)

    def test_derived_settings_already_in_the_ledger_are_worked_out_again(self):
        """Ledgers written by earlier versions hold the derived values."""
        self.add_analysis(
            extra=(
                "likelihood:\n"
                "  maximum frequency: {H1: 1792, L1: 1792}\n"
                "  minimum frequency: {H1: 20, L1: 20}\n"
                "waveform: {reference frequency: 20}\n"
            )
        )
        self.update()
        self.assertUpdated(self.analysis().meta)

    def test_copied_settings_survive_an_unrelated_update(self):
        """Some pipelines read these while being constructed."""
        self.add_analysis()
        self.apply(
            "kind: event\nname: GW150914\npriors: {mass ratio: {minimum: 0.2}}\n",
            update_unstarted=True,
        )
        stored = self.analysis().to_dict(event=False)
        self.assertEqual(stored["likelihood"]["minimum frequency"], {"H1": 20, "L1": 20})
        self.assertNotIn("maximum frequency", stored["likelihood"])

    def test_plain_update_freezes_the_maximum_frequency(self):
        """Without --update-unstarted even a ready analysis keeps its settings."""
        for reload_first in [False, True]:
            with self.subTest(reload_first=reload_first):
                self.tearDown()
                self.setUp()
                self.add_analysis()
                if reload_first:
                    self.ledger = self.load()
                    self.resave()
                self.apply(
                    "kind: event\nname: GW150914\n"
                    "likelihood: {sample rate: 2048, maximum frequency: {H1: 500, L1: 500}}\n",
                    update_page=True,
                )
                self.ledger = self.load()
                self.assertEqual(
                    self.analysis().meta["likelihood"]["maximum frequency"], OLD_MAXIMUM
                )

    def test_other_kinds_of_analysis_keep_their_settings(self):
        """Only gravitational-wave analyses have settings derived for them."""
        for extra in ["type: simple\n", "analyses: [pe]\n"]:
            with self.subTest(extra=extra):
                self.tearDown()
                self.setUp()
                self.add_analysis()
                self.add_analysis(
                    "other", extra + "likelihood: {maximum frequency: {H1: 1792, L1: 1792}}\n"
                )
                self.update()
                self.ledger = self.load()
                self.assertEqual(
                    self.analysis("other").meta["likelihood"]["maximum frequency"], OLD_MAXIMUM
                )

    def amplitude_order(self, name="pe"):
        return self.analysis(name).meta["waveform"].get("pn amplitude order")

    def event_amplitude_order(self, value, **kwargs):
        self.apply(
            f"kind: event\nname: GW150914\npriors: {{amplitude order: {value}}}\n", **kwargs
        )

    def test_old_amplitude_order_is_taken_from_the_event(self):
        """``priors: amplitude order`` is the old place for this setting."""
        self.event_amplitude_order(1, update_page=True)
        self.add_analysis()
        self.ledger = self.load()
        self.assertEqual(self.amplitude_order(), 1)

    def test_old_amplitude_order_is_taken_from_the_analysis(self):
        self.add_analysis(extra="priors: {amplitude order: 4}\n")
        self.ledger = self.load()
        self.assertEqual(self.amplitude_order(), 4)

    def test_the_waveform_amplitude_order_wins(self):
        self.add_analysis(
            extra="priors: {amplitude order: 4}\nwaveform: {pn amplitude order: 0}\n"
        )
        self.ledger = self.load()
        self.assertEqual(self.amplitude_order(), 0)

    def test_no_amplitude_order_is_invented(self):
        self.add_analysis()
        self.assertIsNone(self.amplitude_order())

    def test_unstarted_analyses_follow_a_changed_amplitude_order(self):
        self.event_amplitude_order(1, update_page=True)
        self.add_analysis()
        self.resave()
        self.event_amplitude_order(9, update_unstarted=True)
        self.ledger = self.load()
        self.assertEqual(self.amplitude_order(), 9)

    def test_a_finished_analysis_keeps_its_amplitude_order(self):
        self.event_amplitude_order(1, update_page=True)
        self.add_analysis()
        self.set_status("finished")
        self.event_amplitude_order(9, update_unstarted=True)
        self.ledger = self.load()
        self.assertEqual(self.amplitude_order(), 1)


class CopiedMaximumFrequencyTests(unittest.TestCase):
    def test_maximum_frequency_copied_from_quality_stays_stored(self):
        """Like the other copies, it may be read while a pipeline is constructed."""
        maximum = {"H1": 700, "L1": 700}
        inherited = {"quality": {"maximum frequency": maximum}}
        own = {"likelihood": {"maximum frequency": dict(maximum)}}
        removed = remove_derived_settings(own, inherited)
        self.assertNotIn("likelihood", own)
        restore_derived_settings(own, inherited, removed)
        self.assertEqual(own["likelihood"]["maximum frequency"], maximum)


class YAMLLedgerDerivedSettingsTests(_DerivedSettings, unittest.TestCase):
    engine = "yamlfile"


class DatabaseLedgerDerivedSettingsTests(_DerivedSettings, unittest.TestCase):
    engine = "sqlite"

    def test_unstarted_analyses_follow_changed_project_defaults(self):
        # (Not on the YAML ledger: it copies the project defaults into events
        # when it saves them, so the sample rate itself no longer follows.)
        self.apply(
            "kind: event\nname: GW170817\ninterferometers: [H1, L1]\nevent time: 1187008882.4\n"
        )
        self.apply("kind: configuration\nlikelihood: {sample rate: 4096}\n")
        self.apply(
            "kind: analysis\nname: pe\npipeline: simpletestpipeline\n", event="GW170817"
        )
        self.ledger = self.load()
        event = self.ledger.get_event("GW170817")[0]
        self.assertEqual(
            event.productions[0].meta["likelihood"]["maximum frequency"], OLD_MAXIMUM
        )
        self.ledger.update_event(event)
        self.ledger.save()
        self.apply(
            "kind: configuration\nlikelihood: {sample rate: 2048}\n", update_page=True
        )
        self.ledger = self.load()
        meta = self.ledger.get_event("GW170817")[0].productions[0].meta
        self.assertEqual(meta["likelihood"]["maximum frequency"], NEW_MAXIMUM)
