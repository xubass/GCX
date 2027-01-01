"""Read public GCX release metadata. Only the user's browser downloads installers."""
from __future__ import annotations

from concurrent.futures import Future
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, Request, build_opener


LATEST = "https://api.github.com/repos/xubass/GCX/releases/latest"
DOWNLOAD = "https://github.com/xubass/GCX/releases/download"
MAX_RESPONSE = 512 * 1024
CACHE_SECONDS = 12 * 3600
PART = r"(?:0|[1-9][0-9]{0,3})"
VERSION = re.compile(rf"{PART}\.{PART}\.{PART}")


def numbers(version):
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError("Invalid GCX version")
    return tuple(map(int, version.split(".")))


def source_version(root):
    try:
        version = (root / "release/VERSION").read_text("utf-8-sig").strip()
        numbers(version)
        return version
    except (OSError, ValueError):
        return ""


def download_url(version):
    numbers(version)
    return f"{DOWNLOAD}/v{version}/GCX-Setup-{version}.exe"


_CATEGORIES = {"新增": "new", "新增功能": "new", "优化": "improved", "体验优化": "improved",
               "改进": "improved", "修复": "fixed", "问题修复": "fixed", "修复问题": "fixed",
               "new": "new", "added": "new", "improved": "improved", "fixed": "fixed"}


def release_notes(body):
    """Only the changelog bullet list, never download links, HTML or installation instructions."""
    notes = []
    level = 0
    category = "change"
    for line in body.splitlines():
        line = line[:2048].strip().replace("**", "").replace("`", "")
        heading = re.fullmatch(r"(#{1,6})\s+(.+)", line)
        if heading:
            name = heading[2].strip().rstrip("：:").lower()
            if not level:
                if name in ("本次更新", "更新内容", "what's new", "release notes"):
                    level = len(heading[1])
            elif len(heading[1]) <= level:
                break
            else:
                category = _CATEGORIES.get(name, "change")
            continue
        if not level:
            continue
        if line.startswith(("<", "---", "[")):
            break
        bullet = re.match(r"^[-*+]\s+(.+)", line)
        if not bullet:
            continue
        text = bullet[1]
        kind = category
        prefix = re.match(r"^(新增|优化|改进|修复)\s*[：:· ]\s*(.+)", text)
        if prefix:
            kind, text = _CATEGORIES[prefix[1]], prefix[2]
        text = re.sub(r"!?\[([^\]]*)\]\([^)]+\)", r"\1", text)
        if text and "<" not in text and "://" not in text:
            notes.append(dict(kind=kind, text=text[:400].encode("utf-8", "replace").decode("utf-8")))
            if len(notes) == 30:
                break
    return notes


def parse_release(data, running):
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Not a stable release")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("Missing version")
    version = tag[1:]
    if numbers(version) <= numbers(running):
        return dict(status="current")
    name = f"GCX-Setup-{version}.exe"
    assets = data.get("assets")
    if not isinstance(assets, list) or not any(
            isinstance(a, dict) and a.get("name") == name and a.get("state") == "uploaded"
            and a.get("browser_download_url") == download_url(version) for a in assets):
        raise ValueError("Missing official installer")
    body = data.get("body")
    return dict(status="available", version=version, notes=release_notes(body if isinstance(body, str) else ""))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def fetch_release():
    request = Request(LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "GCX-Windows"})
    with build_opener(_NoRedirect()).open(request, timeout=7) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Release metadata too large")
    return json.loads(raw.decode("utf-8"))


def _cached_offer(cache, running):
    """An offline client can still show a known update, never claim it is current."""
    try:
        with cache.open("rb") as stream:
            saved = json.loads(stream.read(MAX_RESPONSE + 1))
        checked = saved["checked"]
        if type(checked) is int and 0 <= time.time() - checked < CACHE_SECONDS:
            result = parse_release(saved["release"], running)
            if result["status"] == "available":
                return dict(checked=checked, cached=True, **result)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        pass
    return None


def _check(cache, running, manual):
    # The window schedules periodic checks. A new launch must see releases
    # published since the previous window, even if it closed a minute ago.
    try:
        data = fetch_release()
    except HTTPError:
        raise  # Honor explicit server errors, including rate limits and removals.
    except (OSError, HTTPException):
        if not manual and (offer := _cached_offer(cache, running)):
            return offer, None
        raise
    result = parse_release(data, running)
    result["checked"] = int(time.time())
    return result, data


def _save(cache, checked, data):
    # Only public metadata is cached. Re-validate it on read, including after an upgrade or rollback.
    raw = json.dumps(dict(checked=checked, release=data), ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_RESPONSE:
        return
    with tempfile.NamedTemporaryFile(dir=cache.parent, delete=False) as stream:
        temp = Path(stream.name)
        stream.write(raw)
    try:
        temp.replace(cache)
    finally:
        temp.unlink(missing_ok=True)


class Checker:
    def __init__(self, home, version):
        self.version = version
        self.cache = home / "update-cache.json"
        self.available = ""
        self.pending = None

    def start(self, manual):
        if self.pending or not self.version:
            return
        future = Future()

        def check():
            try:
                future.set_result(_check(self.cache, self.version, manual))
            except HTTPError as exc:
                exc.close()
                future.set_result((dict(status="limited" if exc.code in (403, 429) else "offline"), None))
            except (OSError, HTTPException):
                future.set_result((dict(status="offline"), None))
            except Exception:
                future.set_result((dict(status="invalid"), None))

        # A slow DNS resolver must not hold the project pool or delay quitting.
        self.pending = future
        self.deadline = time.monotonic() + 15
        threading.Thread(target=check, name="gcx-update", daemon=True).start()

    def poll(self):
        if not self.pending:
            return None
        if self.pending.done():
            result, data = self.pending.result()
        elif time.monotonic() >= self.deadline:
            result, data = dict(status="offline"), None
        else:
            return None
        self.pending = None
        self.available = result.get("version", "")
        if data is not None:
            try:
                _save(self.cache, result["checked"], data)
            except (OSError, ValueError):
                pass  # The current check still succeeded on a read-only data drive.
        return result

    def download(self, version):
        # A WebView message never gets to supply a URL, executable or command line.
        if not self.available or version != self.available:
            return False
        try:
            os.startfile(download_url(self.available), "open")
            return True
        except OSError:
            return False
