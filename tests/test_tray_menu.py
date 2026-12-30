"""Exercise the actual WinForms renderer without opening a desktop window."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "nt", "Windows notification area")
class TrayMenuTests(unittest.TestCase):
    def test_layout_and_commands(self):
        compiler = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as folder:
            exe = Path(folder) / "TrayMenuChecks.exe"
            subprocess.run([compiler, "/nologo", "/platform:x64", "/codepage:65001",
                            "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", f"/out:{exe}",
                            ROOT / "tests/TrayMenuChecks.cs", ROOT / "desktop/TrayMenu.cs"],
                           check=True, timeout=45)
            subprocess.run([exe], check=True, timeout=30)
