"""Read the per-user release pointer. Project folders never choose the updater."""
import json
import os
from pathlib import Path
import re
import subprocess
import time

from .adapters import DATA, ROOT, NO_WINDOW
from .instance import FileLock


IDENTITY = re.compile(r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})-([a-f0-9]{16})")
STAGE = re.compile(r"GCX_STAGE (pack|verify|install) ([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})")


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

    def _active(self):
        if not self.version:
            raise ValueError("This operation requires an installed copy of GCX.")
        state = json.loads((self.base / "active.json").read_text("utf-8-sig"))
        if not isinstance(state, dict) or not IDENTITY.fullmatch(str(state.get("Current"))):
            raise ValueError("The installed version could not be verified.")
        return state

    def binding(self):
        state = self._active()
        if (state["Current"] != self.root.name or not state.get("Source") or not state.get("Python")
                or not Path(state["Source"]).is_absolute() or not Path(state["Python"]).is_absolute()):
            raise ValueError("The installation changed. Check the local update settings again.")
        return state["Current"], state["Source"], state["Python"]

    def target(self):
        """Re-read the installer pointer, never a path or version supplied by the WebView."""
        identity = self._active()["Current"]
        version, prefix = IDENTITY.fullmatch(identity).groups()
        folder = self.base / "versions" / identity
        if (version == self.version or folder.resolve() != folder or
                not (self.base / "GCX.exe").is_file() or not (folder / "console.pyw").is_file()
                or not (folder / "runtime/pythonw.exe").is_file()):
            raise ValueError("The installed version could not be verified.")
        meta = json.loads((folder / "release.json").read_text("utf-8"))
        if meta.get("version") != version or meta.get("sourceHash", "")[:16] != prefix:
            raise ValueError("The installed version could not be verified.")
        return identity

    def publish(self, binding, progress):
        """Run the versioned publisher so the stable launcher can be replaced on Windows."""
        lock = FileLock(DATA / ".publish.lock")
        if not lock.acquire():
            raise ValueError("Another window is already preparing an update.")
        try:
            if self.binding() != binding:
                raise ValueError("The installation changed. Check the local update settings again.")
            current, source, python = binding
            env = dict(os.environ, GCX_LOCAL_CURRENT=current, GCX_LOCAL_SOURCE=source, GCX_LOCAL_PYTHON=python)
            with subprocess.Popen([self.root / "GCX.exe", "--publish", "--quiet"], cwd=self.root,
                                  env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  encoding="utf-8", errors="replace", creationflags=NO_WINDOW) as proc:
                detail = ""
                for line in proc.stdout:
                    marker = STAGE.fullmatch(line.strip())
                    if marker:
                        progress(marker.groups())
                    else:
                        detail = (detail + line)[-800:]
                if proc.wait():
                    raise RuntimeError(detail.strip() or "Local update failed.")
            if self._active()["Current"] == current:
                return ""
            return self.target().split("-")[0]
        finally:
            lock.close()
