import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import publish_armory as publisher


class PublisherTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.remote = self.root / "remote.git"
        self.work = self.root / "work"
        self.other = self.root / "other"
        self.call("init", "--bare", str(self.remote))
        self.call("clone", str(self.remote), str(self.work))
        self.call("checkout", "-b", "main", cwd=self.work)
        self.identity(self.work)
        (self.work / "otheos.json").write_text('{"state":"old"}\n')
        self.call("add", ".", cwd=self.work)
        self.call("commit", "-m", "initial", cwd=self.work)
        self.call("push", "-u", "origin", "main", cwd=self.work)
        self.call("clone", "-b", "main", str(self.remote), str(self.other))
        self.identity(self.other)
        self.candidate = self.root / "candidate"
        self.candidate.mkdir()
        (self.candidate / "otheos.json").write_text('{"state":"new"}\n')
        self.config = [{"output": "otheos.json"}]
        self.previous = Path.cwd()
        os.chdir(self.work)
        self.addCleanup(os.chdir, self.previous)

    def call(self, *args, cwd=None):
        result = subprocess.run(["git", *args], cwd=cwd,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if result.returncode:
            raise AssertionError(result.stderr.decode(errors="replace"))
        return result

    def identity(self, path):
        self.call("config", "user.name", "Test", cwd=path)
        self.call("config", "user.email", "test@example.com", cwd=path)

    def advance(self, filename="other.txt"):
        (self.other / filename).write_text("concurrent\n")
        self.call("add", filename, cwd=self.other)
        self.call("commit", "-m", "concurrent", cwd=self.other)
        self.call("push", cwd=self.other)

    def test_rebases_unrelated_remote_change(self):
        self.advance()
        publisher.publish(self.config, self.candidate, "main")
        self.call("pull", "--ff-only", cwd=self.other)
        self.assertEqual((self.other / "otheos.json").read_text(), '{"state":"new"}\n')
        self.assertEqual((self.other / "other.txt").read_text(), "concurrent\n")

    def test_conflicting_snapshot_aborts_without_push(self):
        self.advance("otheos.json")
        remote_before = self.call("rev-parse", "HEAD", cwd=self.other).stdout
        with self.assertRaisesRegex(ValueError, "conflict"):
            publisher.publish(self.config, self.candidate, "main")
        self.assertEqual(self.call("ls-remote", "origin", "refs/heads/main", cwd=self.work).stdout.split()[0],
                         remote_before.strip())
        self.assertFalse((self.work / ".git/rebase-merge").exists())

    def test_retry_when_remote_advances_between_fetch_and_push(self):
        original = publisher.git
        advanced = False

        def raced(*args, **kwargs):
            nonlocal advanced
            if args[0] == "push" and not advanced:
                advanced = True
                self.advance()
            return original(*args, **kwargs)

        with patch.object(publisher, "git", side_effect=raced):
            publisher.publish(self.config, self.candidate, "main")
        self.call("pull", "--ff-only", cwd=self.other)
        self.assertEqual((self.other / "otheos.json").read_text(), '{"state":"new"}\n')
        self.assertTrue((self.other / "other.txt").exists())

    def test_no_empty_commit(self):
        shutil.copy2(self.work / "otheos.json", self.candidate / "otheos.json")
        before = self.call("rev-parse", "HEAD", cwd=self.work).stdout
        publisher.publish(self.config, self.candidate, "main")
        self.assertEqual(before, self.call("rev-parse", "HEAD", cwd=self.work).stdout)

    def test_bounded_push_failures(self):
        original = publisher.git
        pushes = []

        def rejected(*args, **kwargs):
            if args[0] == "push":
                pushes.append(args)
                return subprocess.CompletedProcess(args, 1)
            return original(*args, **kwargs)

        with patch.object(publisher, "git", side_effect=rejected), self.assertRaisesRegex(ValueError, "bounded retries"):
            publisher.publish(self.config, self.candidate, "main")
        self.assertEqual(len(pushes), 3)
        self.assertFalse(any("--force" in args for args in pushes))


if __name__ == "__main__":
    unittest.main()

