"""Release selection and UI dispatch tests. No installer or user data involved."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from gcx.installation import Release


@unittest.skipUnless(os.name == "nt", "Windows release tools")
class ReleaseTests(unittest.TestCase):
    def setUp(self):
        from release import publish
        self.select = publish.select_version
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base/"versions/2.1.7-0123456789abcdef"
        self.root.mkdir(parents=True)
        (self.root/"release.json").write_text(json.dumps(dict(version="2.1.7", sourceHash="test")), "utf-8")

    def test_repeated_publish_and_automatic_patch_number(self):
        self.assertEqual(self.select(self.base, "test", None), "2.1.7")
        self.assertEqual(self.select(self.base, "change", None), "2.1.8")
        self.assertEqual(self.select(self.base, "change", "3.0.0"), "3.0.0")
        for bad in ("..", "1.1", "1.1.1-beta", "1.0.0/extra", "-1.0.0", "1.000.1"):
            with self.assertRaises(ValueError):
                self.select(self.base, "new", bad)

    def test_release_info_does_not_expose_paths(self):
        (self.base/"active.json").write_text(json.dumps(dict(Current="2.1.8-abcdef0123456789",
            Previous=self.root.name, Python="private", Source="private")), "utf-8")
        self.assertEqual(Release(self.root).info(),
                         dict(current="2.1.8", previous="2.1.7", local=True, version="2.1.7"))
        (self.base/"active.json").write_text("broken", "utf-8")
        self.assertEqual(Release(self.root).info(), dict(version="2.1.7"))

    @patch("gcx.installation.subprocess.Popen")
    def test_only_native_maintenance_actions_are_exposed(self, popen):
        release = Release(self.root)
        for action in ("uninstall", "--publish", "cmd.exe", "", None):
            release.open(action)
        Release(self.base).open("rollback")
        popen.assert_not_called()
        for action in ("publish", "rollback"):
            release.open(action)
            self.assertEqual(popen.call_args.args[0], [self.base/"GCX.exe", "--"+action])


if __name__ == "__main__":
    unittest.main()
