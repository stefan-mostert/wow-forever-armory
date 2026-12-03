import contextlib
import io
import logging
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import publish_armory
import verify_blizzard
import update_armory
from test_blizzard_provider import CONFIG, snapshot


class VerificationSafetyTests(unittest.TestCase):
    def test_blizzard_payload_blocked_before_git(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            update_armory.atomic_write(root / CONFIG["output"], snapshot())
            with patch.object(publish_armory, "git") as git:
                with self.assertRaisesRegex(ValueError, "publication to Git is disabled"):
                    publish_armory.publish([CONFIG], root, "main")
                git.assert_not_called()

    def test_verification_removes_candidates_and_only_logs_fixed_result(self):
        roots = []
        original = update_armory.update

        def update(root, config, fetcher):
            roots.append(root)
            return original(root, config, fetcher)

        before = Path("otheos.json").read_bytes()
        for fetcher in (Mock(return_value=snapshot()), Mock(side_effect=ValueError("secret-token"))):
            output = io.StringIO()
            with patch.object(verify_blizzard, "load_config", return_value=[CONFIG]), \
                    patch.object(verify_blizzard, "BlizzardProvider", return_value=fetcher), \
                    patch.object(verify_blizzard, "update", side_effect=update), \
                    contextlib.redirect_stdout(output):
                try:
                    verify_blizzard.main()
                finally:
                    logging.disable(logging.NOTSET)
            self.assertNotIn("secret-token", output.getvalue())
            self.assertNotIn("Example Hero", output.getvalue())
            self.assertTrue(all(not root.exists() for root in roots))
            self.assertEqual(Path("otheos.json").read_bytes(), before)
