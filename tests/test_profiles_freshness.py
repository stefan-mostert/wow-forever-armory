import copy
import json
from pathlib import Path
import unittest
from unittest.mock import Mock

import test_update_armory as fixtures
import update_armory as armory

BASE = fixtures.BASE
CONFIG = fixtures.CONFIG


def snapshot(tree="Protection", fetched=None):
    data = copy.deepcopy(BASE)
    data["talents"] = [{"active": True, "trees": [
        {"name": tree, "points": 30, "talents": []},
        {"name": "Retribution", "points": 10, "talents": []}]}]
    if fetched is not None:
        data["fetchedAt"] = fetched
    return data


class ProfileFreshnessTests(unittest.TestCase):
    run_update = fixtures.UpdaterTests.run_update
    saved = fixtures.UpdaterTests.saved

    def setUp(self):
        fixtures.UpdaterTests.setUp(self)
        self.config = dict(CONFIG, stale_after_hours=24, profiles={
            "Holy": "otheos-holy.json", "Protection": "otheos-protection.json"})

    def check(self, data):
        return self.run_update(data, config=[self.config])

    def entry(self):
        return self.saved("update-status.json")["otheos.json"]

    def test_profiles_switch_and_preserve_other(self):
        prot = snapshot()
        self.check(prot)
        holy = snapshot("Holy", BASE["fetchedAt"] + 1000)
        holy["stats"]["health"] = 500
        self.check(holy)
        self.assertEqual(self.saved("otheos-protection.json"), prot)
        self.assertEqual(self.saved("otheos-holy.json"), holy)
        self.assertEqual(self.saved(), holy)
        self.assertEqual(self.entry()["active_profile"], "Holy")

    def test_stale_does_not_update_any_snapshot(self):
        prot = snapshot()
        self.check(prot)
        self.assertEqual(self.check(snapshot("Holy", BASE["fetchedAt"] - 1000)), 0)
        self.assertEqual(self.saved(), prot)
        self.assertFalse((self.root / "otheos-holy.json").exists())
        self.assertEqual(self.entry()["updater_health"], "warning")
        self.assertEqual(self.entry()["source_freshness"], "stale_source")

    def test_stale_threshold_and_recovery(self):
        self.check(snapshot())
        stale = snapshot(fetched=BASE["fetchedAt"] - 1)
        self.clock.return_value = "2026-11-13T01:00:00Z"
        self.assertEqual(self.check(stale), 0)
        self.clock.return_value = "2026-11-14T00:59:59Z"
        self.assertEqual(self.check(stale), 0)
        self.clock.return_value = "2026-11-14T01:00:00Z"
        self.assertEqual(self.check(stale), 1)
        self.assertTrue(self.entry()["threshold_exceeded"])
        self.assertEqual(self.check(snapshot()), 0)
        self.assertIsNone(self.entry()["stale_since"])
        self.assertEqual(self.entry()["updater_health"], "ok")

    def test_stale_timer_survives_network_error_and_restart(self):
        self.check(snapshot())
        stale = snapshot(fetched=BASE["fetchedAt"] - 1)
        self.check(stale)
        since = self.entry()["stale_since"]
        self.run_update(config=[self.config], fetcher=Mock(side_effect=ValueError("HTTP 503")))
        self.clock.return_value = "2026-11-14T00:00:00Z"
        self.assertEqual(self.check(stale), 1)
        self.assertEqual(self.entry()["stale_since"], since)

    def test_repeated_stale_no_timestamp_only_commit(self):
        self.check(snapshot())
        stale = snapshot(fetched=BASE["fetchedAt"] - 1)
        self.check(stale)
        before = (self.root / "update-status.json").read_bytes()
        self.clock.return_value = "2026-11-13T01:00:00Z"
        self.check(stale)
        self.assertEqual(before, (self.root / "update-status.json").read_bytes())

    def test_missing_fetched_at_cannot_replace_timestamped_snapshot(self):
        prot = snapshot()
        self.check(prot)
        data = snapshot("Holy")
        del data["fetchedAt"]
        self.assertEqual(self.check(data), 0)
        self.assertEqual(self.saved(), prot)
        self.assertEqual(self.entry()["outcome"], "stale_source")

    def test_unknown_profiles_do_not_create_files(self):
        for mode in ("tie", "missing", "multiple", "zero", "untracked"):
            with self.subTest(mode=mode):
                data = snapshot()
                if mode == "tie":
                    data["talents"][0]["trees"][1]["points"] = 30
                elif mode == "missing":
                    del data["talents"][0]["active"]
                elif mode == "multiple":
                    data["talents"].append(copy.deepcopy(data["talents"][0]))
                elif mode == "zero":
                    for tree in data["talents"][0]["trees"]:
                        tree["points"] = 0
                else:
                    data["talents"][0]["trees"][0]["name"] = "Retribution"
                self.assertEqual(self.check(data), 0)
                self.assertFalse((self.root / "otheos-protection.json").exists())
                self.assertFalse((self.root / "otheos-holy.json").exists())

    def test_inactive_trees_not_used(self):
        data = snapshot("Holy")
        inactive = snapshot()["talents"][0]
        inactive["active"] = False
        data["talents"].append(inactive)
        self.check(data)
        self.assertTrue((self.root / "otheos-holy.json").exists())
        self.assertFalse((self.root / "otheos-protection.json").exists())

    def test_bootstrap_preserves_historical_source_time(self):
        prot = snapshot()
        armory.atomic_write(self.root / "otheos.json", prot)
        self.check(snapshot("Holy", BASE["fetchedAt"] + 1))
        self.assertEqual(self.saved("otheos-protection.json"), prot)

    def test_newer_profile_is_not_replaced(self):
        newer = snapshot("Holy", BASE["fetchedAt"] + 100)
        armory.atomic_write(self.root / "otheos-holy.json", newer)
        self.check(snapshot("Holy"))
        self.assertEqual(self.saved("otheos-holy.json"), newer)

    def test_old_unchanged_source_is_not_regression(self):
        self.check(snapshot())
        self.clock.return_value = "2026-12-03T00:00:00Z"
        self.assertEqual(self.check(snapshot()), 0)
        self.assertEqual(self.entry()["outcome"], "cached_unchanged")

    def test_config_profiles_and_thresholds(self):
        path = self.root / "characters.json"
        for change in ({"stale_after_hours": 0}, {"stale_after_hours": True},
                       {"profiles": {"Holy": "../evil.json"}},
                       {"profiles": {"Holy": "otheos.json"}},
                       {"profiles": {"Holy": "x.json", "holy": "y.json"}},
                       {"profiles": {"Holy": "x.json", "Protection": "x.json"}}):
            path.write_text(json.dumps([dict(self.config, **change)]))
            with self.assertRaises(ValueError):
                armory.load_config(path)
        path.write_text(json.dumps([self.config]))
        self.assertEqual(armory.load_config(path), [self.config])
