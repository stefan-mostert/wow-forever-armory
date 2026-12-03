"""Authenticated verification without retaining or publishing Blizzard payloads."""
import logging
import re
from pathlib import Path
import shutil
import tempfile

from blizzard_provider import BlizzardProvider
from publish_armory import output_paths
from update_armory import load_config, read_json, update


def main():
    logging.disable(logging.CRITICAL)
    try:
        config = load_config(Path("characters.json"))
        with tempfile.TemporaryDirectory(prefix="armory-verify-") as folder:
            root = Path(folder)
            for name in output_paths(config):
                source = Path(name)
                if source.is_file():
                    shutil.copy2(source, root / name)
            result = update(root, config, fetcher=BlizzardProvider())
            status = read_json(root / "update-status.json")
            if result or any(e.get("outcome") in {"failed", "stale_source"} for e in status.values()):
                print("Blizzard verification failed; existing snapshots were preserved.")
                for entry in status.values():
                    error = entry.get("last_error") or ""
                    if re.fullmatch(r"Blizzard HTTP [0-9]{3}", error) or re.fullmatch(
                        r"Blizzard character response failed schema or identity validation: (profile identity|ruleset|subresource identity|source timestamp|equipment|talents|statistics|normalized validation)(; missing (name|surname|id|ruleset|character|last_login_timestamp|equipped_items|item|slot|type|quality|level|value|specialization_groups|specialization_name|spent_points|talents|talent|talent_rank|is_active|race|character_class))?", error) or error in {
                        "Missing BLIZZARD_CLIENT_ID or BLIZZARD_CLIENT_SECRET",
                        "Invalid Blizzard OAuth response",
                        "Blizzard character response failed schema or identity validation",
                        "Blizzard profile changed during retrieval; retry next run",
                        "Blizzard network request failed", "Blizzard returned invalid JSON",
                        "Blizzard response exceeds size limit", "Blizzard response must be an object"}:
                        print(error)
                return 1
        print("Blizzard OAuth, profile normalization and snapshot validation passed. No payloads published.")
        return 0
    except (ValueError, OSError):
        print("Blizzard verification could not complete. No payloads published.")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
