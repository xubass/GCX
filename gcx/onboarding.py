"""First use and Settings share one asynchronous, per-window environment check."""
from __future__ import annotations

import ast
import os
from pathlib import Path
import shutil
import subprocess

from .adapters import CX, DELEGATE, NO_WINDOW, build, run_json
from .setup_install import COMPONENTS, GEMINI, SetupError, install
from .usage import codex_executable


def runtime_present():
    """Make a newly installed CLI discoverable by GCX's child processes only."""
    cli = codex_executable()
    if cli and not shutil.which("codex"):
        os.environ["PATH"] = os.pathsep.join([str(cli.parent), *os.get_exec_path()])
    return bool(CX.is_file() and DELEGATE.is_file() and (cli or shutil.which("codex")))


def gemini_status():
    if not GEMINI.is_file():
        return "missing"
    try:
        value = run_json([build()], '{"op":"setup_status"}', timeout=7).get("state")
        if value in ("closed", "available", "login"):
            return value
    except (RuntimeError, OSError, subprocess.SubprocessError):
        pass
    return "unknown"


def codex_status():
    cli = codex_executable()
    if not cli:
        return "unknown" if shutil.which("codex") else "missing"
    try:
        # Even an abbreviated API key or account name must stay out of the UI and logs.
        result = subprocess.run([cli, "login", "status"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                cwd=Path.home(), timeout=8, creationflags=NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return "unknown"
    return {0:"ready", 1:"login"}.get(result.returncode, "unknown")


def bridge_status():
    if not CX.is_file() or not DELEGATE.is_file():
        return "missing"
    for file, expected in ((CX, {"main","cmd_dispatch"}), (DELEGATE, {"main","build_invocation"})):
        try:
            # Inspect structure without importing or executing a user's scripts.
            tree = ast.parse(file.read_bytes())
            if not expected <= {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}:
                return "unknown"
        except (SyntaxError, OSError, ValueError):
            return "unknown"
    return "ready"


def check():
    return dict(gemini=gemini_status(), codex=codex_status(), bridge=bridge_status())


def open_login(component):
    if component == "gemini" and GEMINI.is_file():
        subprocess.Popen([GEMINI], cwd=GEMINI.parent)
        return
    if component == "codex":
        cli = codex_executable()
        if cli:
            subprocess.Popen([cli, "login"], cwd=Path.home(), creationflags=subprocess.CREATE_NEW_CONSOLE)
            return
    raise SetupError("open")


def run_action(action, component):
    error = ""
    try:
        if action == "install":
            install(component)
        elif action == "login":
            open_login(component)
    except SetupError as exc:
        error = str(exc)
    except (OSError, subprocess.SubprocessError):
        error = "open" if action == "login" else "install"
    return check(), error


class Setup:
    def __init__(self):
        self.phase = ""
        self.project = None
        self.future = None
        self.action = self.component = ""
        self.queue = []
        self.items = {}
        self.errors = {}
        self.revision = 0

    def snapshot(self):
        return dict(phase=self.phase, revision=self.revision, items=self.items.copy(), errors=self.errors.copy(),
                    action=self.action, component=self.component)

    def begin(self, console):
        self.phase = "checking"
        self.project = console.current
        self.request(console, "check")

    def request(self, console, action, component=""):
        if self.future:
            return
        if action == "check":
            component = ""
        elif action == "install" and component in (*COMPONENTS, "all"):
            # Authorize only the components the user saw as missing. The worker
            # checks the filesystem again immediately before each installation.
            candidates = ("bridge", "gemini", "codex") if component == "all" else (component,)
            self.queue = [key for key in candidates if self.items.get(key) == "missing"]
            if not self.queue:
                return
            component = self.queue.pop(0)
        elif action == "login" and component in ("gemini", "codex"):
            if self.items.get(component) not in ("login", "closed", "unknown"):
                return
        else:
            raise ValueError("Unknown action.")
        self.errors = {}
        self._start(console, action, component)

    def _start(self, console, action, component):
        self.action, self.component = action, component
        self.future = console.local_pool.submit(run_action, action, component)
        self.future.add_done_callback(lambda _: console.scheduler.wake())

    def finish(self, console, enter):
        self.phase = "done"
        p = console.current
        if (enter and p is self.project and console.automatic and not p.disconnected_by_user
                and not (p.pending or p.chat_turn or p.importing or p.candidate)
                and not (console.scheduler.chat_linked if p.chat_mode else p.linked)):
            if p.started:
                p.startup(open_chat=True)
            else:
                console.startup()
        self.project = None

    def _can_start(self, console):
        p = console.current
        return not (p.pending or p.started or p.chat_turn or p.importing or p.candidate)

    def poll(self, console):
        p = console.current
        if self.phase == "connecting" and (p is not self.project or not p.pending):
            # Reuse the application's ordinary connection result. Never send
            # another probe because setup was open or a status was uncertain.
            linked = console.scheduler.chat_linked if p.chat_mode else p.linked
            if p is self.project and not linked and not p.disconnected_by_user and not p.stop.is_set():
                self.phase = "welcome"
                self.request(console, "check")
            else:
                self.finish(console, False)
            return True
        if not self.future or not self.future.done():
            return False
        # A quick login recheck may finish within the same UI tick and return
        # identical status. Still acknowledge it so the next recheck can run.
        self.revision += 1
        if self.future.exception():
            self.items = dict.fromkeys(COMPONENTS, "unknown")
            error = "check"
        else:
            self.items, error = self.future.result()
        if error:
            self.errors[self.component] = error
        self.future = None
        self.component = self.action = ""
        console.installed = runtime_present() and self.items["bridge"] == "ready"
        if self.queue:
            self._start(console, "install", self.queue.pop(0))
        elif self.phase == "checking":
            if p is not self.project or not self._can_start(console):
                self.finish(console, False)
            elif (self.items["gemini"] not in ("missing", "login")
                  and (p.chat_mode or self.items["codex"] == self.items["bridge"] == "ready")):
                if self.items["gemini"] == "available":
                    self.finish(console, True)
                elif console.automatic and not p.disconnected_by_user:
                    self.phase = "connecting"
                    console.startup()
                else:
                    self.finish(console, False)
            else:
                self.phase = "welcome"
        return True
