"""Fetch public Armory snapshots. No third-party dependencies or authentication."""
import argparse
import copy
import json
import logging
import math
import os
from pathlib import Path
import re
import socket
import tempfile
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

LOG = logging.getLogger("armory")
MAX_BYTES = 5 * 1024 * 1024
METADATA = {"fetchedAt", "fromCache"}
RESERVED = {"characters.json", "update-status.json"}


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def strict_json(text):
    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise ValueError("Duplicate JSON key: " + key)
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("Invalid JSON constant: " + value)
    return json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)


def read_json(path):
    return strict_json(path.read_text(encoding="utf-8"))


def timestamp(value):
    if value is None:
        return None
    if type(value) in (int, float):
        if not math.isfinite(value) or value < 0:
            raise ValueError("Invalid Unix millisecond timestamp")
        return datetime.fromtimestamp(value / 1000, timezone.utc).timestamp()
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError("Timestamp must include timezone")
        if parsed.timestamp() < 0:
            raise ValueError("Timestamp predates Unix epoch")
        return parsed.timestamp()
    raise ValueError("Timestamp must be Unix milliseconds or ISO 8601")


def load_config(path):
    config = read_json(path)
    if not isinstance(config, list) or not config:
        raise ValueError("Configuration must be a nonempty array")
    outputs = set()
    identities = set()
    for c in config:
        if not isinstance(c, dict):
            raise ValueError("Character configuration must be an object")
        for key in ("name", "region", "realm", "game_version", "output"):
            if not isinstance(c.get(key), str) or not c[key].strip():
                raise ValueError("Missing configuration field: " + key)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _'-]*", c["name"]):
            raise ValueError("Invalid character name")
        for key in ("region", "realm", "game_version"):
            if not re.fullmatch(r"[a-z0-9-]+", c[key]):
                raise ValueError("Invalid URL component: " + key)
        profiles = c.get("profiles", {})
        if not isinstance(profiles, dict) or any(not isinstance(k, str) or not k.strip() for k in profiles):
            raise ValueError("profiles must map tree names to output filenames")
        if len({k.casefold() for k in profiles}) != len(profiles):
            raise ValueError("Duplicate profile name")
        threshold = c.get("stale_after_hours", 24)
        if type(threshold) not in (int, float) or not math.isfinite(threshold) or threshold <= 0:
            raise ValueError("stale_after_hours must be finite and positive")
        for output in [c["output"], *profiles.values()]:
            if not isinstance(output, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*[.]json", output) or output in RESERVED or output in outputs:
                raise ValueError("Invalid, reserved or duplicate output: " + str(output))
            outputs.add(output)
        identity = tuple(c[k].casefold() for k in ("name", "region", "realm", "game_version"))
        if identity in identities:
            raise ValueError("Duplicate character identity")
        identities.add(identity)
    return config


def endpoint(c):
    parts = (c["game_version"], c["region"], c["realm"], c["name"].replace(" ", "-"))
    return "https://armorywowforever.com/api/character/" + "/".join(quote(p, safe="") for p in parts) + "?refresh=1&lang=en"


def retry_delay(headers, attempt):
    delay = 2 ** attempt
    raw = headers.get("Retry-After") if headers else None
    if raw:
        try:
            delay = max(delay, float(raw))
        except ValueError:
            try:
                delay = max(delay, parsedate_to_datetime(raw).timestamp() - time.time())
            except (ValueError, TypeError, OverflowError):
                pass
    return min(60, max(0, delay))


def fetch(c, opener=urlopen, sleep=time.sleep):
    request = Request(endpoint(c), headers={"Accept": "application/json", "User-Agent": "wow-forever-armory-updater/1.0"})
    for attempt in range(3):
        try:
            with opener(request, timeout=30) as response:
                raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError("Response exceeds 5 MiB")
            return strict_json(raw.decode("utf-8"))
        except HTTPError as error:
            if error.code == 403:
                raise ValueError("HTTP 403: access denied; possible Cloudflare restriction. No bypass attempted.") from error
            if (error.code != 429 and not 500 <= error.code <= 599) or attempt == 2:
                raise ValueError("HTTP " + str(error.code)) from error
            delay = retry_delay(error.headers, attempt)
            LOG.warning("HTTP %s; retrying in %.1fs", error.code, delay)
        except (URLError, TimeoutError, socket.timeout, ConnectionError, OSError) as error:
            if attempt == 2:
                raise ValueError("Network request failed: " + str(error)) from error
            delay = 2 ** attempt
            LOG.warning("Network failure; retrying in %ss", delay)
        sleep(delay)


def positive_int(value):
    return type(value) is int and value > 0


def validate(data, c):
    if not isinstance(data, dict):
        raise ValueError("Character response must be an object")
    for field, expected in (("name", c["name"]), ("region", c["region"]), ("server", c["realm"])):
        if not isinstance(data.get(field), str) or data[field].casefold() != expected.casefold():
            raise ValueError("Character identity mismatch: " + field)
    if type(data.get("level")) is not int or not 1 <= data["level"] <= 60:
        raise ValueError("Character level must be an integer from 1 to 60")
    for field in ("race", "className"):
        if not isinstance(data.get(field), str) or not data[field].strip():
            raise ValueError("Missing " + field)
    if not isinstance(data.get("items"), list) or not isinstance(data.get("talents"), list):
        raise ValueError("items and talents must be arrays")
    stats = data.get("stats")
    if not isinstance(stats, dict) or not stats or not any(type(v) in (int, float) for v in stats.values()):
        raise ValueError("stats must contain numeric attributes")
    for key, value in stats.items():
        if type(value) in (int, float) and not math.isfinite(value):
            raise ValueError("Nonfinite stat: " + key)
        if value is None or isinstance(value, (dict, list, bool)):
            raise ValueError("Invalid stat: " + key)
    slots = set()
    for item in data["items"]:
        if not isinstance(item, dict) or not positive_int(item.get("id")) or not isinstance(item.get("slot"), str) or not item["slot"]:
            raise ValueError("Invalid equipped item")
        if item["slot"] in slots:
            raise ValueError("Duplicate equipment slot")
        slots.add(item["slot"])
    for spec in data["talents"]:
        if not isinstance(spec, dict) or not isinstance(spec.get("trees"), list):
            raise ValueError("Invalid talent specialization")
        if "active" in spec and type(spec["active"]) is not bool:
            raise ValueError("Talent active flag must be boolean")
        for tree in spec["trees"]:
            if not isinstance(tree, dict) or not isinstance(tree.get("talents"), list) or type(tree.get("points")) is not int or tree["points"] < 0:
                raise ValueError("Invalid talent tree")
            for talent in tree["talents"]:
                if not isinstance(talent, dict) or not positive_int(talent.get("id")) or not positive_int(talent.get("rank")):
                    raise ValueError("Invalid talent rank")
    for field in ("fetchedAt", "lastLogin"):
        try:
            timestamp(data.get(field))
        except (ValueError, OverflowError, OSError) as error:
            raise ValueError("Invalid " + field + ": " + str(error)) from error
    if "fromCache" in data and type(data["fromCache"]) is not bool:
        raise ValueError("fromCache must be boolean")


def character_data(data):
    return {k: v for k, v in data.items() if k not in METADATA}


def classify_profile(data, config):
    active = [s for s in data["talents"] if s.get("active") is True]
    if len(active) != 1 or not active[0]["trees"]:
        return None
    trees = active[0]["trees"]
    most = max(t["points"] for t in trees)
    winners = [t for t in trees if t["points"] == most]
    if most <= 0 or len(winners) != 1:
        return None
    name = winners[0].get("name")
    return next((p for p in config.get("profiles", {})
                 if isinstance(name, str) and p.casefold() == name.casefold()), None)


def load_snapshot(path, config):
    if path.is_symlink():
        raise ValueError("Snapshot output must not be a symlink")
    if not path.exists():
        return None
    try:
        data = read_json(path)
        validate(data, config)
        return data
    except (ValueError, UnicodeError):
        LOG.warning("Invalid existing snapshot: %s", path)
        return None


def is_stale(data, previous):
    old_time = timestamp(previous.get("fetchedAt")) if previous else None
    new_time = timestamp(data.get("fetchedAt"))
    return old_time is not None and (new_time is None or new_time < old_time)


def should_publish(data, previous):
    if previous is None or character_data(previous) != character_data(data):
        return True
    old_time = timestamp(previous.get("fetchedAt"))
    new_time = timestamp(data.get("fetchedAt"))
    return (new_time is not None and (old_time is None or new_time > old_time)
            or previous.get("fromCache") != data.get("fromCache"))


def profile_status(root, config):
    result = {}
    for name, output in config.get("profiles", {}).items():
        data = load_snapshot(root / output, config)
        result[name] = {"output": output, "available": data is not None,
                        "source_fetched_at": data.get("fetchedAt") if data else None,
                        "source_from_cache": data.get("fromCache") if data else None}
    return result


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False, newline="\n") as handle:
            temp = handle.name
            json.dump(data, handle, indent=2, ensure_ascii=False, allow_nan=False)
            handle.write("\n")
        os.replace(temp, path)
    finally:
        if temp and os.path.exists(temp):
            os.unlink(temp)


def update(root, config, fetcher=fetch, now=utc_now):
    status_path = root / "update-status.json"
    status = read_json(status_path) if status_path.exists() else {}
    if not isinstance(status, dict):
        raise ValueError("Existing status must be an object")
    original_status = copy.deepcopy(status)
    failed = False
    for c in config:
        key = c["output"]
        checked = now()
        previous = status.get(key, {})
        entry = dict(previous)
        entry["name"] = c["name"]
        try:
            old = load_snapshot(root / key, c)
            data = fetcher(c)
            validate(data, c)
            entry.update(observed_fetched_at=data.get("fetchedAt"),
                         observed_from_cache=data.get("fromCache"))
            if is_stale(data, old):
                since = previous.get("stale_since") or checked
                elapsed = max(0, timestamp(checked) - timestamp(since))
                exceeded = elapsed >= c.get("stale_after_hours", 24) * 3600
                entry.update(outcome="stale_source", character_changed=False,
                             stale_since=since, threshold_exceeded=exceeded,
                             updater_health="error" if exceeded else "warning",
                             source_freshness="stale_source", last_error=None,
                             last_error_at=None)
                entry.setdefault("source_fetched_at", old.get("fetchedAt") if old else None)
                entry.setdefault("source_from_cache", old.get("fromCache") if old else None)
                entry.setdefault("last_successful_published_snapshot", None)
                entry.setdefault("last_successful_check", None)
                entry["profiles"] = profile_status(root, c)
                entry["active_profile"] = None
                failed = failed or exceeded
                LOG.warning("%s: stale_source; observed=%s accepted=%s since=%s threshold_exceeded=%s check=%s",
                            c["name"], data.get("fetchedAt"), old.get("fetchedAt"),
                            since, exceeded, checked)
            else:
                changed = old is None or character_data(old) != character_data(data)
                publish = should_publish(data, old)
                profile = classify_profile(data, c)
                profile_written = False
                # Preserve an observed historical spec before the latest switches.
                if old and profile:
                    old_profile = classify_profile(old, c)
                    if old_profile:
                        target = root / c["profiles"][old_profile]
                        if not target.exists():
                            atomic_write(target, old)
                            profile_written = True
                if profile:
                    target = root / c["profiles"][profile]
                    previous_profile = load_snapshot(target, c)
                    if not is_stale(data, previous_profile) and should_publish(data, previous_profile):
                        atomic_write(target, data)
                        profile_written = True
                if publish:
                    atomic_write(root / key, data)
                    entry["last_successful_published_snapshot"] = checked
                else:
                    entry.setdefault("last_successful_published_snapshot", None)
                if changed:
                    outcome = "character_changed"
                elif data.get("fromCache") is True:
                    outcome = "cached_unchanged"
                elif data.get("fromCache") is False:
                    outcome = "source_refreshed_unchanged"
                else:
                    outcome = "unchanged_freshness_unknown"
                freshness = ("cached" if data.get("fromCache") is True else
                             "refreshed" if data.get("fromCache") is False else "unknown")
                entry.update(outcome=outcome, source_fetched_at=data.get("fetchedAt"),
                             source_from_cache=data.get("fromCache"), character_changed=changed,
                             updater_health="ok", source_freshness=freshness,
                             stale_since=None, threshold_exceeded=False, active_profile=profile,
                             last_error=None, last_error_at=None)
                entry["profiles"] = profile_status(root, c)
                meaningful = publish or profile_written or any(entry.get(k) != previous.get(k) for k in entry)
                if meaningful or not previous:
                    entry["last_successful_check"] = checked
                LOG.info("%s: %s; fetchedAt=%s fromCache=%s profile=%s candidate_written=%s check=%s; upstream freshness not guaranteed",
                         c["name"], outcome, data.get("fetchedAt"), data.get("fromCache"),
                         profile or "unknown", publish, checked)
        except (ValueError, OSError, UnicodeError) as error:
            failed = True
            message = str(error)
            entry.update(outcome="failed", character_changed=False, last_error=message,
                         updater_health="error", source_freshness="unknown")
            for field in ("last_successful_check", "last_successful_published_snapshot",
                          "source_fetched_at", "source_from_cache"):
                entry.setdefault(field, None)
            if previous.get("last_error") != message or previous.get("outcome") != "failed":
                entry["last_error_at"] = checked
            LOG.error("%s: %s; check=%s", c["name"], message, checked)
        status[key] = entry
    if status != original_status:
        atomic_write(status_path, status)
    return 1 if failed else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=Path("characters.json"))
    parser.add_argument("--output-dir", type=Path, default=Path("."))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        return update(args.output_dir, load_config(args.config))
    except (ValueError, OSError, UnicodeError) as error:
        LOG.error("Updater failed: %s", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

