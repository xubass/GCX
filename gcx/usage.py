"""Account limits only. No prompts, session logs, login data or project state."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import unicodedata
from functools import partial

from .adapters import DATA, NO_WINDOW, build, run_json
from .instance import FileLock

# A private native package is used on PCs without Windows Package Manager.
CODEX_TOOLS = Path(os.environ.get("LOCALAPPDATA", Path.home()/"AppData/Local"))/"Programs/GCX Tools/Codex"


def codex_executable():
    # A GUI launched by Explorer may not inherit the desktop app's PATH.
    # Use a native binary, never a shell wrapper or a project-local command.
    folders = [Path(p.strip('"')) for p in os.get_exec_path() if Path(p.strip('"')).is_absolute()]
    # App installers update Explorer's environment, not this running process.
    for key, suffix in (("LOCALAPPDATA","Microsoft/WinGet/Links"), ("APPDATA","npm"),
                        ("USERPROFILE",".local/bin")):
        root = Path(os.environ.get(key, ""))
        if root.is_absolute():
            folders.append(root/suffix)
    for folder in folders:
        exe = folder / "codex.exe"
        if exe.is_file():
            return exe
    for folder in folders:
        if (folder / "codex.cmd").is_file():
            root = folder / "node_modules/@openai/codex"
            for layout in ("node_modules/@openai/codex-win32-*/vendor", "vendor"):
                for exe in root.glob(layout+"/*-pc-windows-msvc/*/codex.exe"):
                    if exe.is_file():
                        return exe
    private = CODEX_TOOLS/"bin/codex.exe"
    return private if private.is_file() else None


def _codex_request(proc):
    def send(**body):
        proc.stdin.write((json.dumps(body)+"\n").encode())
        proc.stdin.flush()

    send(id=1, method="initialize", params=dict(clientInfo=dict(name="gcx", title="GCX", version="1.1")))
    expected = 1
    for line in proc.stdout:
        msg = json.loads(line)
        if msg.get("id") != expected or "method" in msg:
            continue  # notifications and unrelated requests
        if msg.get("error") or "result" not in msg:
            return {}
        if expected == 2:
            return msg["result"]
        send(method="initialized")
        send(id=2, method="account/rateLimits/read", params=dict(excludeResetCreditDetails=True))
        expected = 2
    return {}


def codex_limits(data):
    buckets = data.get("rateLimitsByLimitId") or {}
    limits = buckets.get("codex") or data.get("rateLimits") or {}
    if limits.get("limitId") not in (None, "codex"):
        return dict(status="unavailable")
    windows = []
    for key in ("primary", "secondary"):
        row = limits.get(key)
        if not isinstance(row, dict):
            continue
        used, mins, reset = (row.get(k) for k in ("usedPercent", "windowDurationMins", "resetsAt"))
        if type(used) not in (int, float) or not 0 <= used <= 100:
            continue
        windows.append(dict(period=key, remaining=round(100-used, 2),
                            minutes=mins if type(mins) is int and mins > 0 else None,
                            resetAt=reset if type(reset) is int and 0 < reset < 253402300800 else None))
    if not windows:
        return dict(status="unavailable")
    return dict(status="ok", windows=windows, limited=limits.get("ordinaryUsageAllowed") is False)


def read_codex():
    exe = codex_executable()
    if not exe:
        return dict(status="missing")
    with subprocess.Popen([exe, "app-server", "--listen", "stdio://"], cwd=Path.home(),
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          creationflags=NO_WINDOW) as proc:
        # app-server needs stdin open until it sends the reply. Bound the whole
        # handshake even if it stalls or keeps sending unrelated notifications.
        timeout = threading.Timer(12, proc.kill)
        timeout.daemon = True
        timeout.start()
        try:
            return codex_limits(_codex_request(proc))
        finally:
            timeout.cancel()
            proc.stdin.close()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()


_GEMINI_PERIODS = {
    300: re.compile(r"(?<!\d)5[\s-]*(?:hours?\b|h\b|小[时時])|[会會][话話]|工作階段|\bsession\b"),
    10080: re.compile(r"[每本][周週]|\bweek(?:ly)?\b"),
}
_PERCENT = re.compile(r"(?<![\d.,<>~+-])(\d{1,3}(?:\.\d+)?)\s*%")
_USED = re.compile(r"已(?:使?用|消耗|耗用)|使用了|\b(?:used|consumed)\b")
_REMAINING = re.compile(r"剩[余餘]|[还還]剩|可用|\b(?:remaining|left|available)\b")
_RESET = re.compile(r"重置|重設|刷新|重新[计計]算|\bresets?\b")
_DURATION = re.compile(r"(?<![\d.])(\d+)\s*(天|小[时時]|分[钟鐘]?|(?:days?|hours?|hrs?|minutes?|mins?|[dhm])(?![a-z]))")
_CLOCK_LABEL = re.compile(r"(?:resets? (?:on |at )?)?(?:[a-z]{3,9} \d{1,2},? (?:at )?)?"
                          r"(?:(?:今天|明天|(?:于|将在)?\d{1,2}月\d{1,2}日)\s*)?"
                          r"(?:上午|下午|早上|晚上)?\s*(?:[01]?\d|2[0-3]):[0-5]\d(?: [ap]m)?(?:\s*(?:重置|刷新|重設))?")


def _reset_info(label, now):
    # Keep absolute times in the client's locale. Never guess its time zone
    # or manufacture a reset time from the nominal window length.
    if _CLOCK_LABEL.fullmatch(label):
        return dict(resetLabel=label)
    elif re.search(r"\bin\b|后|後|还[有需]|倒[计計][时時]",label):
        matches = _DURATION.findall(label)
        delta = sum(int(n)*(86400 if unit.startswith(("天","d")) else 3600
                           if unit.startswith(("小","h")) else 60) for n,unit in matches)
        if 0<delta<=7*86400:
            return dict(resetAt=now+delta)
    return {}


def gemini_limits(fields):
    """Accept explicit used/remaining percentages for a named window only."""
    groups, resets = {}, {}
    current = None
    heading = any(re.search(r"用量限[额制額]|usage\s+limits?",unicodedata.normalize("NFKC",str(field)),re.I)
                  for field in fields)
    for field in fields:
        text = " ".join(unicodedata.normalize("NFKC",field).lower().split())
        if not text or len(text)>110:
            continue
        if _RESET.search(text) and "%" not in text:
            if current:
                resets[current]=text
            continue
        labels = [mins for mins,pattern in _GEMINI_PERIODS.items() if pattern.search(text)]
        if labels:
            current = labels[0] if len(labels)==1 else None
        elif current is None and heading and _PERCENT.search(text) and 300 not in groups:
            # Gemini Desktop 1.29 exposes the first percentage without its
            # five-hour heading. The usage page's order makes this the only
            # safe inference available, and the explicit heading gates it.
            current = 300
        if current:
            groups.setdefault(current,[]).append(text)
    now = int(time.time())
    windows = []
    for mins,parts in sorted(groups.items()):
        text = " ".join(parts)
        used, remaining = bool(_USED.search(text)), bool(_REMAINING.search(text))
        values = set(map(float,_PERCENT.findall(text)))
        if used==remaining or len(values)!=1:
            continue
        value = values.pop()
        if value>100:
            continue
        windows.append(dict(period="primary" if mins==300 else "secondary", minutes=mins,
                            remaining=round(100-value if used else value,2),
                            **_reset_info(resets.get(mins,""),now)))
    return dict(status="ok", windows=windows) if windows else dict(status="unavailable")


def read_gemini(*, sync=False):
    """The native worker owns the live origin for the duration of one poll."""
    lease=FileLock(DATA/"gemini-desktop.lock")
    if not lease.acquire():
        return dict(status="busy")
    try:
        body=dict(op="sync_usage" if sync else "usage")
        surface = run_json([build()], json.dumps(body), timeout=24 if sync else 6)
    finally:
        lease.close()
    if surface.get("status")=="closed" and surface.get("reason") in ("settings-menu","return-link"):
        return dict(status="closed",reason=surface["reason"])
    if surface.get("status") in ("offline","closed","busy","deferred","foreground",
                                 "generating","draft","temporary","restore"):
        return dict(status=surface["status"])
    if surface.get("status")=="panel":
        return gemini_limits(surface.get("fields",[]))
    return dict(status="unavailable")


def sample(reader):
    try:
        result = reader()
        if result["status"] == "ok":
            result["updatedAt"] = int(time.time())
        return result
    except Exception:
        # Adapter exceptions may include local paths or server responses.
        return dict(status="unavailable")


READERS = {"gemini": read_gemini, "codex": read_codex}


class UsageMonitor:
    """Shared by every project. Never block task scheduling or desktop startup."""
    intervals = {"gemini": 15, "codex": 60}

    def __init__(self, readers=None):
        # The GUI may visit the limits page even before a project is bound.
        # The CLI's passive query never opens UI.
        self.readers = readers or dict(READERS,gemini=partial(read_gemini,sync=True))
        self.automatic = False
        self._lock = threading.Lock()
        self._started = {}
        self._readings = {}

    def refresh(self, manual=False, *, desktop_busy=False):
        if not manual and not self.automatic:
            return
        now = time.monotonic()
        with self._lock:
            for name, reader in self.readers.items():
                if name=="gemini" and desktop_busy:
                    continue
                previous = self._readings.get(name, {})
                retry = name=="gemini" and previous.get("status") in {"busy","deferred","foreground"}
                interval = 3 if manual or retry else self.intervals[name]
                if previous.get("loading") or now - self._started.get(name, float("-inf")) < interval:
                    continue
                self._started[name] = now
                self._readings[name] = dict(previous, loading=True)
                threading.Thread(target=self._read, args=(name, reader),
                                 name="gcx-usage-"+name, daemon=name!="gemini").start()

    def _read(self, name, reader):
        fresh = sample(reader)
        with self._lock:
            previous = self._readings[name]
            if fresh["status"] != "ok" and previous.get("windows"):
                cached = dict(previous,loading=False)
                cached.pop("reason",None)
                fresh = {**cached, **fresh}
            self._readings[name] = fresh

    def snapshot(self):
        with self._lock:
            return self._readings.copy()
