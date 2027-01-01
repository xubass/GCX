"""Check public GCX releases and fetch only the official, selected Windows package."""
from __future__ import annotations

from concurrent.futures import CancelledError, Future
from dataclasses import dataclass
from http.client import HTTPException
import json
from pathlib import Path
import re
import tempfile
import threading
import time
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


LATEST = "https://api.github.com/repos/xubass/GCX/releases/latest"
DOWNLOAD = "https://github.com/xubass/GCX/releases/download"
MAX_RESPONSE = 512 * 1024
MAX_INSTALLER = 128 * 1024 * 1024
CACHE_SECONDS = 12 * 3600
PART = r"(?:0|[1-9][0-9]{0,3})"
VERSION = re.compile(rf"{PART}\.{PART}\.{PART}")
CHANGED = "The release changed. Check for updates again."
INVALID = "The installer did not pass verification. Nothing was installed."
OFFLINE = "Download failed. Check the network and retry."
LIMITED = "GitHub is limiting requests. Please try again later."


class UpdateError(RuntimeError):
    """Only user-facing explanations, never signed URLs, paths or response bodies."""


@dataclass(frozen=True)
class Asset:
    version: str
    size: int
    digest: str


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


def _asset(data, running):
    if not isinstance(data, dict) or data.get("draft") is not False or data.get("prerelease") is not False:
        raise ValueError("Not a stable release")
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise ValueError("Missing version")
    version = tag[1:]
    if numbers(version) <= numbers(running):
        return None
    name = f"GCX-Setup-{version}.exe"
    assets = data.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Missing release assets")
    matches = [a for a in assets if isinstance(a, dict) and a.get("name") == name]
    if len(matches) != 1:
        raise ValueError("Missing official installer")
    asset = matches[0]
    size, digest = asset.get("size"), asset.get("digest")
    if (asset.get("state") != "uploaded" or asset.get("browser_download_url") != download_url(version)
            or type(size) is not int or not 0 < size <= MAX_INSTALLER
            or not isinstance(digest, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", digest)):
        raise ValueError("Invalid official installer")
    return Asset(version, size, digest[7:])


def parse_release(data, running):
    asset = _asset(data, running)
    if not asset:
        return dict(status="current")
    body = data.get("body")
    return dict(status="available", version=asset.version, size=asset.size, digest=asset.digest,
                notes=release_notes(body if isinstance(body, str) else ""))


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


class _AssetRedirect(HTTPRedirectHandler):
    """Check the destination before following GitHub's signed release CDN redirect."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        dest = urlsplit(newurl)
        if (dest.scheme != "https" or dest.netloc != "release-assets.githubusercontent.com"
                or not re.fullmatch(r"/github-production-release-asset/1518261154/[A-Za-z0-9_-]+", dest.path)):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_release():
    request = Request(LATEST, headers={"Accept": "application/vnd.github+json", "User-Agent": "GCX-Windows"})
    with build_opener(_NoRedirect()).open(request, timeout=7) as response:
        raw = response.read(MAX_RESPONSE + 1)
    if len(raw) > MAX_RESPONSE:
        raise ValueError("Release metadata too large")
    return json.loads(raw.decode("utf-8"))


class Download:
    """A single user-requested transfer. Cancellation ends at the install boundary."""
    def __init__(self, asset):
        self.asset = asset
        self._gate = threading.Lock()
        self._cancelled = threading.Event()
        self._installing = False

    def cancel(self):
        with self._gate:
            if self._installing:
                return False
            self._cancelled.set()
            return True

    def _check_cancelled(self):
        if self._cancelled.is_set():
            raise CancelledError()

    def begin_install(self):
        with self._gate:
            self._check_cancelled()
            self._installing = True

    def fetch(self, running, path, progress):
        try:
            self._check_cancelled()
            # A cached offer may be shown offline. It never authorizes executing
            # a file. Reconfirm the same release, size and hash directly with GitHub.
            if _asset(fetch_release(), running) != self.asset:
                raise UpdateError(CHANGED)
            self._check_cancelled()
            request = Request(download_url(self.asset.version), headers={"User-Agent": "GCX-Windows"})
            with build_opener(_AssetRedirect()).open(request, timeout=15) as response:
                length = response.headers.get("Content-Length")
                if response.status != 200 or (length is not None and length != str(self.asset.size)):
                    raise UpdateError(INVALID)
                self._receive(response, path, progress)
        except HTTPError as exc:
            exc.close()
            self._check_cancelled()
            raise UpdateError(LIMITED if exc.code in (403, 429) else OFFLINE) from None
        except (ValueError, RecursionError):
            raise UpdateError(INVALID) from None
        except (OSError, HTTPException):
            self._check_cancelled()
            raise UpdateError(OFFLINE) from None

    def _receive(self, response, path, progress):
        size = self.asset.size
        received = 0
        deadline = time.monotonic() + 300
        try:
            with path.open("xb") as stream:
                while True:
                    self._check_cancelled()
                    if time.monotonic() >= deadline:
                        raise UpdateError(OFFLINE)
                    try:
                        block = response.read1(128 * 1024)
                    except (OSError, HTTPException):
                        self._check_cancelled()
                        raise UpdateError(OFFLINE) from None
                    if not block:
                        break
                    if received + len(block) > size:
                        raise UpdateError(INVALID)
                    stream.write(block)
                    before = received
                    received += len(block)
                    if received * 100 // size != before * 100 // size:
                        progress(("download", self.asset.version, received))
        except OSError:
            raise UpdateError("Cannot save the update. Check disk space and permissions.") from None
        if received != size:
            raise UpdateError(INVALID)
        self._check_cancelled()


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
        self.available = None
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
        self.available = (Asset(result["version"], result["size"], result.pop("digest"))
                          if result["status"] == "available" else None)
        if data is not None:
            try:
                _save(self.cache, result["checked"], data)
            except (OSError, ValueError):
                pass  # The current check still succeeded on a read-only data drive.
        return result

    def select(self, version):
        # The WebView can only echo the version of the last offer.
        if self.pending or not self.available or version != self.available.version:
            raise UpdateError(CHANGED)
        return Download(self.available)
