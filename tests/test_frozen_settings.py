"""
An analysis which has already run must keep the settings it ran with when an
event is updated, whichever of the project, pipeline or event they came from.
"""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from asimov.cli.application import apply_page
from asimov.testing import AsimovTestCase

EVENT_UPDATE = """\
kind: event
name: S000000
event time: 909
rate: 2000
new setting: 13
likelihood:
  start frequency: 12.5
"""


class FrozenSettingsMixin:
    """Checks, for any ledger, that --update-unstarted spares finished analyses."""

    def _make_ledger_state(self):
        data = self.ledger.data
        data.setdefault("pipelines", {}).setdefault("simpletestpipeline", {})["rate"] = 100
        self.ledger.save()

    def _prepare(self, status):
        event = self.ledger.get_event("S000000")[0]
        prod = event.productions[0]
        prod.status = status
        self.ledger.update_event(event)
        self._make_ledger_state()
        update_file = os.path.join(self.update_dir, "update.yaml")
        with open(update_file, "w") as handle:
            handle.write(EVENT_UPDATE)
        return update_file

    def _update(self, status, flag="update_unstarted"):
        update_file = self._prepare(status)
        apply_page(
            update_file,
            event="S000000",
            ledger=self.ledger,
            **{flag: True},
        )
        return self.ledger.get_event("S000000")[0].productions[0].meta

    def _check_frozen(self, meta):
        self.assertEqual(meta["rate"], 100)
        self.assertIsNone(meta["new setting"])
        self.assertIsNone(meta["likelihood"]["start frequency"])
        self.assertEqual(meta["event time"], 900)

    def test_finished_analysis_keeps_what_it_used(self):
        self._check_frozen(self._update("finished"))

    def test_finished_analysis_keeps_what_it_used_with_update(self):
        self._check_frozen(self._update("finished", flag="update_page"))

    def test_finished_analysis_keeps_where_the_event_is_kept(self):
        """The event's bookkeeping is not a setting, so it is not frozen as one."""
        meta = self._update("finished")
        self.assertIsNotNone(meta.get("working directory"))
        self.assertNotIn("productions", meta)

    def test_unstarted_analysis_takes_new_settings(self):
        meta = self._update("ready")
        self.assertEqual(meta["rate"], 2000)
        self.assertEqual(meta["new setting"], 13)
        self.assertEqual(meta["likelihood"]["start frequency"], 12.5)

    def test_analysis_own_setting_is_left_alone(self):
        event = self.ledger.get_event("S000000")[0]
        event.productions[0].meta["rate"] = 8192
        self.ledger.update_event(event)
        meta = self._update("finished")
        self.assertEqual(meta["rate"], 8192)


class YAMLFrozenSettingsTests(FrozenSettingsMixin, AsimovTestCase):
    def setUp(self):
        super().setUp()
        self.update_dir = tempfile.mkdtemp()
        data = f"{self.cwd}/tests/test_data"
        apply_page(f"{data}/test_event.yaml", event="S000000", ledger=self.ledger)
        apply_page(f"{data}/test_analysis_S000000.yaml", event="S000000", ledger=self.ledger)

    def tearDown(self):
        shutil.rmtree(self.update_dir)
        super().tearDown()


class DatabaseFrozenSettingsTests(FrozenSettingsMixin, unittest.TestCase):
    def setUp(self):
        from asimov.ledger import DatabaseLedger

        self.cwd = os.getcwd()
        self.test_dir = tempfile.mkdtemp()
        self.update_dir = self.test_dir
        db_path = os.path.join(self.test_dir, "ledger.db")
        self.config_patcher = patch("asimov.database.config")
        mock_config = self.config_patcher.start()
        mock_config.get.side_effect = lambda section, key, fallback=None: {
            ("ledger", "engine"): "sqlalchemy",
            ("ledger", "location"): db_path,
        }.get((section, key), fallback or db_path)
        self.ledger = DatabaseLedger(engine="sqlalchemy")
        self.ledger.db.create_tables()
        data = f"{self.cwd}/tests/test_data"
        apply_page(f"{data}/test_event.yaml", event="S000000", ledger=self.ledger)
        apply_page(f"{data}/test_analysis_S000000.yaml", event="S000000", ledger=self.ledger)

    def tearDown(self):
        self.config_patcher.stop()
        shutil.rmtree(self.test_dir)


if __name__ == "__main__":
    unittest.main()
