"""Publish only configured snapshots, with bounded non-destructive Git retries."""
import argparse
import logging
from pathlib import Path
import shutil
import subprocess

from update_armory import load_config, read_json

LOG = logging.getLogger("publisher")


def git(*args, check=True):
    return subprocess.run(["git", *args], check=check)


def output_paths(config):
    paths = []
    for character in config:
        paths.append(character["output"])
        paths.extend(character.get("profiles", {}).values())
    return paths + ["update-status.json"]


def publish(config, candidate, branch, attempts=3):
    # API data needs deletion/retention controls; public Git history cannot provide them.
    for name in output_paths(config):
        source = candidate / name
        if source.is_file() and name != "update-status.json":
            if read_json(source).get("provider") == "blizzard":
                raise ValueError("Blizzard payload publication to Git is disabled; see DATA_POLICY.md")
    if not branch or branch.startswith("-") or git("check-ref-format", "--branch", branch, check=False).returncode:
        raise ValueError("Invalid publication branch")
    if not 1 <= attempts <= 3:
        raise ValueError("Publication attempts must be between 1 and 3")
    # Fail if unrelated edits exist; rebases must never carry unexpected work.
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"]).strip():
        raise ValueError("Checkout has tracked changes before publication")
    paths = output_paths(config)
    for name in paths:
        source = candidate / name
        if source.is_file():
            shutil.copy2(source, name)
    existing = [name for name in paths if Path(name).is_file()]
    if existing:
        git("add", "--", *existing)
    difference = git("diff", "--cached", "--quiet", check=False).returncode
    if difference == 0:
        LOG.info("No meaningful changes; skipping commit")
        return
    if difference != 1:
        raise ValueError("Cannot inspect staged changes")
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email", "41898282+github-actions[bot]@users.noreply.github.com")
    git("commit", "-m", "Update Armory snapshots and status")
    for attempt in range(attempts):
        git("fetch", "origin", "refs/heads/" + branch)
        result = git("rebase", "FETCH_HEAD", check=False)
        if result.returncode:
            git("rebase", "--abort")
            raise ValueError("Publication conflict; no files auto-resolved and no force push attempted")
        result = git("push", "origin", "HEAD:refs/heads/" + branch, check=False)
        if result.returncode == 0:
            LOG.info("Publication succeeded on attempt %s", attempt + 1)
            return
        LOG.warning("Push rejected/failed; will fetch and rebase before retry (%s/%s)", attempt + 1, attempts)
    raise ValueError("Publication failed after bounded retries; remote was not force-updated")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--branch", required=True)
    parser.add_argument("--candidate-dir", type=Path, default=Path("candidate"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        publish(load_config(Path("characters.json")), args.candidate_dir, args.branch)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        LOG.error("%s", error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

