"""Synthetic API fixtures only; no captured Blizzard payloads or credentials."""
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
from urllib.request import Request

import blizzard_provider as provider
import update_armory as armory

CONFIG = {"name": "Example Hero", "region": "us", "realm": "normal", "game_version": "forever",
          "output": "example.json", "profiles": {"Holy": "holy.json", "Protection": "prot.json"}}
PROFILE = {"id": 123, "name": "Example", "surname": "Hero", "ruleset": {"id": 2},
           "race": {"name": "Human"}, "character_class": {"name": "Paladin"}, "level": 60,
           "last_login_timestamp": 1796000000000}
EQUIPMENT = {"character": {"id": 123}, "equipped_items": [
    {"item": {"id": 456}, "slot": {"type": "HEAD"}, "name": "Synthetic Helm",
     "quality": {"type": "RARE"}, "level": {"value": 60}}]}
STATS = {"character": {"id": 123}, "health": 2000, "strength": {"base": 30, "effective": 50}}
TALENTS = {"character": {"id": 123}, "specialization_groups": [{"is_active": True,
    "specializations": [{"specialization_name": "Holy", "spent_points": 31,
                         "talents": [{"talent": {"id": 789}, "talent_rank": 5}]}]}]}
ENV = {"BLIZZARD_CLIENT_ID": "synthetic-client", "BLIZZARD_CLIENT_SECRET": "synthetic-secret"}
TOKEN = {"access_token": "synthetic-token", "token_type": "bearer", "expires_in": 3600}


def response(data):
    return io.BytesIO(data if isinstance(data, bytes) else json.dumps(data).encode())


def snapshot(tree="Holy", source=1796000000000):
    p, t = copy.deepcopy(PROFILE), copy.deepcopy(TALENTS)
    p["last_login_timestamp"] = source
    t["specialization_groups"][0]["specializations"][0]["specialization_name"] = tree
    return provider.normalize(CONFIG, p, EQUIPMENT, STATS, t, "2026-12-03T00:00:00Z")


class ProviderTests(unittest.TestCase):
    def test_equipment_level_can_be_absent_but_not_malformed(self):
        equipment = copy.deepcopy(EQUIPMENT)
        del equipment["equipped_items"][0]["level"]
        data = provider.normalize(CONFIG, PROFILE, equipment, STATS, TALENTS, "2026-12-03T00:00:00Z")
        self.assertNotIn("ilvl", data["items"][0])
        equipment["equipped_items"][0]["level"] = {"value": "unknown"}
        with self.assertRaisesRegex(ValueError, "equipment"):
            provider.normalize(CONFIG, PROFILE, equipment, STATS, TALENTS, "2026-12-03T00:00:00Z")

    def test_endpoint_and_host_allowlist(self):
        self.assertEqual(provider.endpoint(CONFIG, "equipment"),
                         "https://us.api.blizzard.com/profile/wow/character/example-hero/equipment?namespace=profile-forever-us&locale=en_US")
        for region in ("evil.example", "cn", "us/evil"):
            with self.assertRaises(ValueError):
                provider.endpoint(dict(CONFIG, region=region))

    def test_oauth_and_complete_fetch(self):
        opener = Mock(side_effect=[response(x) for x in (TOKEN, PROFILE, EQUIPMENT, STATS, TALENTS, PROFILE)])
        client = provider.BlizzardProvider(ENV, opener)
        result = client(CONFIG)
        armory.validate(result, CONFIG)
        calls = [c.args[0] for c in opener.call_args_list]
        self.assertEqual(calls[0].full_url, "https://oauth.battle.net/token")
        self.assertEqual(calls[0].data, b"grant_type=client_credentials")
        self.assertTrue(calls[0].get_header("Authorization").startswith("Basic "))
        for request in calls[1:]:
            self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-token")
            self.assertNotIn("synthetic-token", request.full_url)
        self.assertEqual(result["stats"]["strength_effective"], 50)
        self.assertNotIn("fetchedAt", result)
        self.assertNotIn("fromCache", result)
        self.assertEqual(armory.classify_profile(result, CONFIG), "Holy")
        self.assertTrue(all(c.kwargs["timeout"] == 30 for c in opener.call_args_list))

    def test_missing_credentials_and_invalid_token(self):
        opener = Mock()
        with self.assertRaisesRegex(ValueError, "Missing BLIZZARD"):
            provider.BlizzardProvider({}, opener).token()
        opener.assert_not_called()
        for token in ({}, dict(TOKEN, access_token="secret\nvalue"), dict(TOKEN, expires_in=True)):
            with self.assertRaisesRegex(ValueError, "Invalid Blizzard OAuth"):
                provider.BlizzardProvider(ENV, Mock(return_value=response(token))).token()

    def test_expiry_and_401_reauthenticate_once(self):
        clock = Mock(return_value=0)
        opener = Mock(side_effect=[response(TOKEN), response(TOKEN)])
        client = provider.BlizzardProvider(ENV, opener, clock=clock)
        client.token()
        client.token()
        self.assertEqual(opener.call_count, 1)
        clock.return_value = 3600
        client.token()
        self.assertEqual(opener.call_count, 2)
        opener = Mock(side_effect=[response(TOKEN), HTTPError("secret", 401, "secret", {}, None),
                                   response(TOKEN), response(PROFILE)])
        self.assertEqual(provider.BlizzardProvider(ENV, opener).get(CONFIG), PROFILE)

    def test_retries_and_safe_errors(self):
        for code, count in ((301, 1), (401, 1), (403, 1), (404, 1), (429, 3), (503, 3)):
            opener = Mock(side_effect=HTTPError("secret", code, "secret", {"Retry-After": "999"}, None))
            sleep = Mock()
            with self.assertRaises(ValueError) as caught:
                provider.request_json(Request("https://example.test"), opener, sleep)
            self.assertEqual(str(caught.exception), "Blizzard HTTP " + str(code))
            self.assertEqual(opener.call_count, count)
            self.assertTrue(all(c.args[0] <= 60 for c in sleep.call_args_list))
        with self.assertRaisesRegex(ValueError, "^Blizzard network request failed$"):
            provider.request_json(Request("https://example.test"), Mock(side_effect=URLError("secret")), Mock())
        self.assertIsNone(provider.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test"))

    def test_invalid_and_oversized_json_is_not_echoed(self):
        for raw in (b'<html>secret</html>', b'{"secret":1,"secret":2}', b'{"secret":NaN}', b'[]', b'x' * (armory.MAX_BYTES + 1)):
            with self.assertRaises(ValueError) as caught:
                provider.request_json(Request("https://example.test"), Mock(return_value=response(raw)))
            self.assertNotIn("secret", str(caught.exception))

    def test_schema_and_identity_fail_closed(self):
        for doc_index, field, value in ((0, "surname", "Other"), (0, "last_login_timestamp", None),
                                      (1, "character", {"id": 999}), (1, "equipped_items", None),
                                      (2, "health", float("inf")), (3, "specialization_groups", None)):
            docs = copy.deepcopy([PROFILE, EQUIPMENT, STATS, TALENTS])
            docs[doc_index][field] = value
            with self.assertRaisesRegex(ValueError, "schema or identity"):
                provider.normalize(CONFIG, *docs, "2026-12-03T00:00:00Z")

    def test_mid_fetch_change_rejected(self):
        opener = Mock(side_effect=[response(x) for x in
                      (TOKEN, PROFILE, EQUIPMENT, STATS, TALENTS, dict(PROFILE, level=59))])
        with self.assertRaisesRegex(ValueError, "changed during retrieval"):
            provider.BlizzardProvider(ENV, opener)(CONFIG)

    def test_profiles_migration_and_24_hour_policy(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old = snapshot("Protection")
            old.pop("provider")
            old.pop("sourceUpdatedAt")
            old["fetchedAt"] = 1796200000000  # Third-party retrieval clock is later than logout.
            armory.atomic_write(root / "example.json", old)
            now = Mock(return_value="2026-12-03T00:00:00Z")
            current = snapshot(source=1796000001000)
            self.assertEqual(armory.update(root, [CONFIG], Mock(return_value=current), now), 0)
            self.assertEqual(armory.read_json(root / "prot.json"), old)
            self.assertEqual(armory.read_json(root / "holy.json"), current)
            stale = snapshot("Protection", 1796000000000)
            self.assertEqual(armory.update(root, [CONFIG], Mock(return_value=stale), now), 0)
            now.return_value = "2026-12-03T23:59:59Z"
            self.assertEqual(armory.update(root, [CONFIG], Mock(return_value=stale), now), 0)
            now.return_value = "2026-12-04T00:00:00Z"
            self.assertEqual(armory.update(root, [CONFIG], Mock(return_value=stale), now), 1)
            self.assertEqual(armory.read_json(root / "example.json"), current)
            self.assertEqual(armory.read_json(root / "prot.json"), old)
            self.assertEqual(armory.update(root, [CONFIG], Mock(return_value=current), now), 0)

    def test_retrieval_time_does_not_change_character_or_refresh_source(self):
        old = snapshot()
        new = dict(old, retrievedAt="2026-12-04T00:00:00Z")
        self.assertEqual(armory.character_data(old), armory.character_data(new))
        self.assertFalse(armory.should_publish(new, old))
        self.assertFalse(armory.is_stale(new, old))


if __name__ == "__main__":
    unittest.main()
