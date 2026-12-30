"""Read the per-user release pointer. Project folders never choose the updater."""
import json
from pathlib import Path
import subprocess
import time

from .adapters import ROOT, NO_WINDOW


class Release:
    def __init__(self, root=ROOT):
        self.root = root
        self.base = root.parent.parent
        meta = root / "release.json"
        self.version = json.loads(meta.read_text("utf-8"))["version"] if meta.is_file() else ""
        self.next_read = 0
        self.details = {}

    def info(self):
        if time.monotonic() >= self.next_read:
            self.next_read = time.monotonic() + 2
            self.details = dict(version=self.version)
            try:
                state = json.loads((self.base / "active.json").read_text("utf-8-sig"))
                self.details.update(current=state["Current"].split("-")[0],
                                    previous=(state.get("Previous") or "").split("-")[0],
                                    local=bool(state.get("Source") and state.get("Python")))
            except (OSError, ValueError, KeyError, AttributeError):
                pass  # Do not interrupt a running task during maintenance.
        return self.details

    def open(self, action):
        if self.version and action in ("publish", "rollback"):
            subprocess.Popen([self.base/"GCX.exe", "--" + action], cwd=self.base,
                             creationflags=NO_WINDOW)
