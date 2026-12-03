"""Direct Forever API adapter. Never log responses, credentials or request objects."""
import base64
import math
import os
import re
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # urllib otherwise forwards Authorization to a redirected host.
        return None


def request_json(request, opener=None, sleep=time.sleep):
    from update_armory import MAX_BYTES, retry_delay, strict_json
    opener = opener or build_opener(NoRedirect()).open
    for attempt in range(3):
        try:
            with opener(request, timeout=30) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Blizzard response exceeds size limit")
            try:
                data = strict_json(raw.decode("utf-8"))
            except (ValueError, UnicodeError):
                raise ValueError("Blizzard returned invalid JSON") from None
            if not isinstance(data, dict):
                raise ValueError("Blizzard response must be an object")
            return data
        except HTTPError as error:
            code = error.code
            headers = error.headers
            error.close()
            if (code != 429 and not 500 <= code <= 599) or attempt == 2:
                raise ValueError("Blizzard HTTP " + str(code)) from None
            delay = retry_delay(headers, attempt)
        except (URLError, TimeoutError, ConnectionError, OSError):
            if attempt == 2:
                raise ValueError("Blizzard network request failed") from None
            delay = 2 ** attempt
        sleep(delay)


def endpoint(config, suffix=""):
    region = config["region"]
    if region not in {"us", "eu", "kr", "tw"} or config["game_version"] != "forever":
        raise ValueError("Unsupported Blizzard region or game version")
    if suffix not in {"", "equipment", "statistics", "specializations"}:
        raise ValueError("Unsupported Blizzard resource")
    slug = "-".join(config["name"].lower().split())
    return (f"https://{region}.api.blizzard.com/profile/wow/character/"
            + quote(slug, safe="") + ("/" + suffix if suffix else "") + "?"
            + urlencode({"namespace": "profile-forever-" + region, "locale": "en_US"}))


class BlizzardProvider:
    def __init__(self, environ=None, opener=None, sleep=time.sleep, clock=time.monotonic):
        self.environ = os.environ if environ is None else environ
        self.opener, self.sleep, self.clock = opener, sleep, clock
        self._token = None
        self._expires = 0

    def token(self):
        if self._token and self.clock() < self._expires:
            return self._token
        client = self.environ.get("BLIZZARD_CLIENT_ID", "")
        secret = self.environ.get("BLIZZARD_CLIENT_SECRET", "")
        if not client or not secret:
            raise ValueError("Missing BLIZZARD_CLIENT_ID or BLIZZARD_CLIENT_SECRET")
        auth = base64.b64encode((client + ":" + secret).encode()).decode("ascii")
        request = Request("https://oauth.battle.net/token", data=b"grant_type=client_credentials",
                          headers={"Authorization": "Basic " + auth,
                                   "Content-Type": "application/x-www-form-urlencoded",
                                   "Accept": "application/json"})
        data = request_json(request, self.opener, self.sleep)
        token, lifetime = data.get("access_token"), data.get("expires_in")
        if (not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._~+/=-]+", token)
                or str(data.get("token_type", "")).lower() != "bearer"
                or type(lifetime) not in (int, float) or not math.isfinite(lifetime) or lifetime <= 0):
            raise ValueError("Invalid Blizzard OAuth response")
        self._token = token
        self._expires = self.clock() + max(0, lifetime - 60)
        return token

    def get(self, config, suffix=""):
        url = endpoint(config, suffix)
        for attempt in range(2):
            request = Request(url, headers={"Authorization": "Bearer " + self.token(),
                                            "Accept": "application/json",
                                            "User-Agent": "armory-updater/2.0"})
            try:
                return request_json(request, self.opener, self.sleep)
            except ValueError as error:
                if str(error) != "Blizzard HTTP 401" or attempt:
                    raise
                self._token = None

    def __call__(self, config):
        from update_armory import utc_now
        profile = self.get(config)
        documents = [self.get(config, name) for name in ("equipment", "statistics", "specializations")]
        # Refuse a mixed observation if the character changed while fetching subresources.
        after = self.get(config)
        if profile != after:
            raise ValueError("Blizzard profile changed during retrieval; retry next run")
        return normalize(config, profile, *documents, retrieved_at=utc_now())


def normalize(config, profile, equipment, statistics, specializations, retrieved_at):
    from update_armory import positive_int, timestamp, validate
    stage = "profile identity"
    try:
        full_name = profile["name"] + " " + profile["surname"]
        if full_name.casefold() != config["name"].casefold() or not positive_int(profile["id"]):
            raise ValueError()
        stage = "ruleset"
        rulesets = {1: "pvp", 2: "normal", 3: "roleplay", 15: "roleplay-pvp"}
        server = rulesets[profile["ruleset"]["id"]]
        if server != config["realm"]:
            raise ValueError()
        stage = "subresource identity"
        for doc in (equipment, statistics, specializations):
            if doc["character"]["id"] != profile["id"]:
                raise ValueError()
        stage = "source timestamp"
        source_time = profile["last_login_timestamp"]
        if type(source_time) is not int or source_time <= 0 or timestamp(source_time) > timestamp(retrieved_at) + 300:
            raise ValueError()
        stage = "equipment"
        items = []
        for item in equipment["equipped_items"]:
            items.append({"id": item["item"]["id"], "slot": item["slot"]["type"],
                          "name": item["name"], "quality": item["quality"]["type"],
                          "enchantments": item.get("enchantments", []),
                          "stats": item.get("stats", [])})
            # Forever can omit item level on equipped items; do not fabricate it.
            if "level" in item:
                level = item["level"]["value"]
                if type(level) is not int or level < 0:
                    raise ValueError()
                items[-1]["ilvl"] = level
        stage = "talents"
        talents = []
        for group in specializations["specialization_groups"]:
            trees = []
            for tree in group.get("specializations", []):
                trees.append({"name": tree["specialization_name"], "points": tree["spent_points"],
                              "talents": [{"id": t["talent"]["id"], "rank": t["talent_rank"]}
                                          for t in tree["talents"]]})
            talents.append({"active": group["is_active"], "trees": trees})
        stage = "statistics"
        stats = {}
        for key, value in statistics.items():
            if key in {"_links", "character"}:
                continue
            if type(value) in (int, float):
                stats[key] = value
            elif isinstance(value, dict):
                # Preserve distinct rating/base/effective measures without guessing equivalence.
                for measure, number in value.items():
                    if type(number) in (int, float):
                        stats[key + "_" + measure] = number
        data = {"provider": "blizzard", "schema": "blizzard-normalized-v1",
                "blizzardId": profile["id"], "name": full_name, "region": config["region"],
                "server": server, "race": profile["race"]["name"],
                "className": profile["character_class"]["name"], "level": profile["level"],
                "items": items, "stats": stats, "talents": talents,
                "lastLogin": source_time, "sourceUpdatedAt": source_time,
                "retrievedAt": retrieved_at}
        stage = "normalized validation"
        validate(data, config)
        return data
    except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as error:
        # No upstream-controlled strings can reach public logs or update-status.json.
        field = ""
        if isinstance(error, KeyError) and error.args[0] in {"name", "surname", "id", "ruleset", "character", "last_login_timestamp", "equipped_items", "item", "slot", "type", "quality", "level", "value", "specialization_groups", "specialization_name", "spent_points", "talents", "talent", "talent_rank", "is_active", "race", "character_class"}:
            field = "; missing " + error.args[0]
        raise ValueError("Blizzard character response failed schema or identity validation: " + stage + field) from None
