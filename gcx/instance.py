"""One GUI owns dispatch for any given workspace, even across CLI invocations."""
import hashlib
import os
import subprocess
import sys
import time
from pathlib import Path

from .adapters import PYTHON, ROOT, NO_WINDOW


class FileLock:
    """Nonblocking lease shared by GCX windows, released on process exit."""
    def __init__(self, path):
        self.path = path
        self.handle = None

    def acquire(self):
        if self.handle is not None:
            return True
        self.handle = self.path.open("a+b")
        try:
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            self.close()
            return False

    def close(self):
        if self.handle:
            self.handle.close()
            self.handle = None

    def owner(self):
        # Only byte zero is locked on Windows. Read the advisory metadata
        # beyond it while the scheduler holds the corresponding admission lock.
        with self.path.open("rb") as reader:
            reader.seek(1)
            return reader.read().decode("utf-8")

    def identify(self, value):
        if self.handle is None:
            raise RuntimeError("Cannot label an unlocked resource.")
        self.handle.truncate(0)
        self.handle.write(b" "+value.encode("utf-8"))
        self.handle.flush()


class ProjectLock(FileLock):
    def __init__(self, store):
        key = hashlib.sha256(store.key.encode()).hexdigest()[:24]
        super().__init__(store.home / (key + ".lock"))

    def acquire(self):
        # A window disappears before the WebView2 profile and controller
        # have finished closing. Only a confirmed shutdown gets a grace
        # period. The actual lock is always required for a new owner.
        if self.handle is not None:
            return True
        deadline = time.monotonic()+3
        while not super().acquire():
            if time.monotonic()>=deadline or self.owner()!="closing":
                return False
            time.sleep(.06)
        return True

    def mark(self, state):
        try:
            self.identify(state)
        except OSError:
            # Advisory metadata must never prevent closing the window.
            pass


def is_open(store):
    lock = ProjectLock(store)
    if not lock.acquire():
        return True
    lock.close()
    return False


def launch(store):
    if is_open(store):
        # A login-launched window can be waiting in the tray for its first
        # activation. A CLI open/submit must wake it like the desktop icon.
        launcher = ROOT.parent.parent/"GCX.exe"
        if (ROOT/"release.json").is_file() and launcher.is_file():
            subprocess.Popen([launcher], cwd=launcher.parent, creationflags=NO_WINDOW)
        return "已打开"
    pythonw = PYTHON.with_name("pythonw.exe")
    subprocess.Popen([pythonw, "-B", "-X", "utf8", ROOT/"console.pyw", store.path], cwd=ROOT,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     creationflags=NO_WINDOW)
    return "正在打开 GCX 并自动连接项目对应的 Gemini 对话"
