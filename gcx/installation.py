"""Stage updates for the current user. Project folders never choose the updater."""
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import time
from zipfile import BadZipFile, ZipFile

from . import updater
from .adapters import DATA, ROOT, NO_WINDOW
from .instance import FileLock


IDENTITY = re.compile(r"([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})-([a-f0-9]{16})")
STAGE = re.compile(r"GCX_STAGE (pack|verify|install) ([0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4})")
INSTALL_FAILED = "Could not install the update. Check disk space and permissions, then retry."


@contextmanager
def _update_lock():
    lock = FileLock(DATA / ".publish.lock")
    if not lock.acquire():
        raise updater.UpdateError("Another window is already preparing an update.")
    try:
        yield
    finally:
        lock.close()


def _read_only(path, *, replaceable=False):
    if os.name != "nt":
        return path.open("rb")
    # Reads of active.json must allow Setup to atomically replace that file.
    # For an executable, forbid writes and replacement from verification to exit.
    import _winapi
    import msvcrt
    share = 1 | 2 | 4 if replaceable else 1  # FILE_SHARE_READ, WRITE, DELETE
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(fd, "rb")


def _verify_package(stream, asset, trial):
    if hashlib.file_digest(stream, "sha256").hexdigest() != asset.digest:
        raise updater.UpdateError(updater.INVALID)
    # The GCX self-extracting executable includes the versioned ZIP payload.
    # Check its identity before running it, including the test/production boundary.
    try:
        with ZipFile(stream) as archive:
            if archive.getinfo("release.json").file_size > 4096:
                raise ValueError()
            meta = json.loads(archive.read("release.json"))
        if (not isinstance(meta, dict) or meta.get("version") != asset.version
                or meta.get("trial", False) is not trial or meta.get("schema") != 1
                or not isinstance(meta.get("sourceHash"), str) or not re.fullmatch("[0-9a-f]{64}", meta["sourceHash"])):
            raise ValueError()
        return asset.version + "-" + meta["sourceHash"][:16]
    except (BadZipFile, KeyError, TypeError, ValueError, RuntimeError):
        raise updater.UpdateError(updater.INVALID) from None


class Release:
    def __init__(self, root=ROOT):
        self.root = root
        self.base = root.parent.parent
        meta = root / "release.json"
        details = json.loads(meta.read_text("utf-8")) if meta.is_file() else {}
        self.version = details.get("version", "")
        self.trial = details.get("trial", False)
        self.next_read = 0
        self.details = {}

    def info(self):
        if time.monotonic() >= self.next_read:
            self.next_read = time.monotonic() + 2
            self.details = dict(version=self.version)
            try:
                state = self._active()
                self.details.update(current=state["Current"].split("-")[0],
                                    previous=(state.get("Previous") or "").split("-")[0],
                                    local=bool(state.get("Source") and state.get("Python")))
            except (PermissionError, FileNotFoundError):
                self.next_read = time.monotonic() + .2  # The installer can be switching the pointer.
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
        with _read_only(self.base / "active.json", replaceable=True) as stream:
            state = json.load(stream)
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
        with _update_lock():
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

    def install_online(self, transfer, progress):
        """Keep the running copy intact while Setup backs up and stages the new one."""
        asset = transfer.asset
        try:
            with _update_lock():
                if (self._active()["Current"] != self.root.name
                        or updater.numbers(asset.version) <= updater.numbers(self.version)):
                    raise updater.UpdateError(updater.CHANGED)
                with tempfile.TemporaryDirectory(dir=self.base, prefix=".update-", ignore_cleanup_errors=True) as tmp:
                    setup = Path(tmp) / f"GCX-Setup-{asset.version}.exe"
                    transfer.fetch(self.version, setup, progress)
                    progress(("verify", asset.version))
                    with _read_only(setup) as stream:
                        identity = _verify_package(stream, asset, self.trial)
                        if self._active()["Current"] != self.root.name:
                            raise updater.UpdateError(updater.CHANGED)
                        transfer.begin_install()
                        progress(("install", asset.version))
                        result = subprocess.run([setup, "--quiet", "--update-from", self.root.name, identity],
                                                cwd=tmp, stdin=subprocess.DEVNULL, capture_output=True,
                                                creationflags=NO_WINDOW)
                    if result.returncode or self.target() != identity:
                        raise updater.UpdateError(INSTALL_FAILED)
                    return asset.version
        except (OSError, ValueError, subprocess.SubprocessError):
            raise updater.UpdateError(INSTALL_FAILED) from None
