"""GCX storage. The stable per-user directory also works for pre-migration clients."""
from __future__ import annotations

from contextlib import closing, contextmanager
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import time
import uuid

DB = "projects.sqlite3"
CONFIG = "storage.json"
DEFAULT_LIMIT = 5
BACKUP = re.compile(r"\d{8}-\d{6}-[0-9a-f]{8}")
BUSY = "Close other GCX windows and finish pending tasks and chats before moving data."
COMPACT_BUSY = "Finish pending tasks, chats and backups before compacting the database."
NO_SPACE = "There is not enough free disk space to compact the database."
CHANGED = "The storage location changed. Restart GCX before continuing."
INVALID = "Choose an empty local folder outside the current GCX data folder."
CACHES = ("Cache", "Code Cache", "GPUCache")


def root_path():
    return Path(os.environ.get("GCX_HOME") or Path(os.getenv("LOCALAPPDATA",Path.home()))/"GCX").absolute()


def _link(path):
    return path.is_symlink() or path.is_junction()


def location(root=None):
    root = root or root_path()
    if _link(root):
        # An offline drive must never silently create an empty profile.
        home = root.resolve(strict=True)
        if not (home/DB).is_file():
            raise ValueError("The GCX data drive is unavailable. Reconnect it and reopen GCX.")
        return home
    if not root.exists() and _journal(root).exists():
        raise ValueError("A storage move was interrupted. Restore the original GCX folder before starting.")
    return root.resolve()


@contextmanager
def _lease(path, exclusive):
    """Concurrent GCX readers, exclusive moves, including across the root rename."""
    if os.name == "nt":
        from ctypes import wintypes as wt
        kernel = ctypes.WinDLL("kernel32",use_last_error=True)
        create = kernel.CreateFileW
        create.argtypes = [wt.LPCWSTR,wt.DWORD,wt.DWORD,wt.LPVOID,wt.DWORD,wt.DWORD,wt.HANDLE]
        create.restype = wt.HANDLE
        handle = create(str(path),0xC0000000,0 if exclusive else 3,None,4,0x80,None)
        if handle == wt.HANDLE(-1).value:
            error = ctypes.get_last_error()
            if error in (32,33):
                raise ValueError(BUSY)
            raise ctypes.WinError(error)
        try:
            yield
        finally:
            kernel.CloseHandle(wt.HANDLE(handle))
    else:
        import fcntl
        with path.open("a+b") as fd:
            try:
                fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)|fcntl.LOCK_NB)
            except BlockingIOError:
                raise ValueError(BUSY) from None
            yield


@contextmanager
def access(home, *, exclusive=False, root=None):
    root = root or root_path()
    root.parent.mkdir(parents=True,exist_ok=True)
    with _lease(root.with_name("."+root.name+".access.lock"),exclusive):
        if location(root)!=home:
            raise ValueError(CHANGED)
        yield


def _check_limit(number):
    if type(number) is not int or not 1 <= number <= 100:
        raise ValueError("Choose a backup limit from 1 to 100.")
    return number


def limit(home):
    path = home/CONFIG
    if not path.exists():
        return DEFAULT_LIMIT
    return _check_limit(json.loads(path.read_text("utf-8"))["backupLimit"])


def _tree(path, *, sizes=False):
    """No traversal across junctions, symlinks or other reparse points."""
    try:
        meta = path.lstat()
        if stat.S_ISLNK(meta.st_mode) or getattr(meta,"st_file_attributes",0)&0x400:
            raise ValueError("GCX cannot copy or remove linked files in its data folder.")
        if stat.S_ISDIR(meta.st_mode):
            for child in path.iterdir():
                yield from _tree(child,sizes=sizes)
        elif stat.S_ISREG(meta.st_mode):
            yield meta.st_size if sizes else path
        else:
            raise ValueError(INVALID)
    except FileNotFoundError:
        # Only size estimates can tolerate WebView2 rotating cache files.
        if not sizes:
            raise


def _size(path):
    return sum(_tree(path,sizes=True))


def _snapshots(home):
    folder = home/"backups"
    if _link(folder):
        raise ValueError("The GCX backup folder cannot be a link.")
    if not folder.is_dir():
        return []
    # Only GCX-generated bundles are subject to retention. Leave manual copies,
    # incomplete snapshots and any directories containing unrelated files alone.
    result = []
    for item in folder.iterdir():
        if (not BACKUP.fullmatch(item.name) or _link(item) or not item.is_dir()
                or not (item/DB).is_file() or _link(item/DB)
                or any(p.name not in (DB,"drafts","recent.txt") or _link(p)
                       or (p.is_dir() != (p.name=="drafts")) for p in item.iterdir())):
            continue
        drafts = item/"drafts"
        if drafts.exists() and any(_link(p) or not p.is_file() for p in drafts.iterdir()):
            continue
        with (item/DB).open("rb") as stream:
            if stream.read(16)!=b"SQLite format 3\x00":
                continue
        result.append(item)
    return sorted(result,key=lambda p:(p.name[:15],p.stat().st_mtime_ns,p.name),reverse=True)


def _verify(db):
    if db.execute("PRAGMA integrity_check").fetchall()!=[("ok",)]:
        raise ValueError("Database integrity check failed. The original data was kept.")


def _check_db(path):
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        _verify(db)


def _prune(home, count, newest=None):
    bundles = _snapshots(home)
    if newest:
        bundles.remove(newest)
        bundles.insert(0,newest)
    if len(bundles)<=count:
        return 0
    _check_db(bundles[0]/DB)
    for item in bundles[count:]:
        if item.resolve(strict=True).parent!=(home/"backups").resolve(strict=True):
            raise ValueError(INVALID)
        list(_tree(item))
        shutil.rmtree(item)
    return len(bundles)-count


def set_limit(home, number):
    number = _check_limit(number)
    with _lease(home/".backup.lock",True):
        temp = home/(".storage-"+uuid.uuid4().hex+".tmp")
        try:
            temp.write_text(json.dumps(dict(backupLimit=number)),"utf-8")
            temp.replace(home/CONFIG)
        finally:
            temp.unlink(missing_ok=True)
        return _prune(home,number)


def _pages(db):
    size = db.execute("PRAGMA page_size").fetchone()[0]
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    free = db.execute("PRAGMA freelist_count").fetchone()[0]
    return pages*size, free*size


def _compact_copy(source, target, deadline):
    # Keep partial output (including any journal) separate from the backup API.
    if sqlite3.sqlite_version_info < (3,27,0):
        return False
    total, free = _pages(source)
    if free<=4*1024**2 or free*5<=total:
        return False
    if shutil.disk_usage(target.parent).free < 2*(total-free):
        return False
    with tempfile.TemporaryDirectory(dir=target.parent) as stage:
        output = Path(stage)/DB
        source.set_progress_handler(lambda: time.monotonic()>=deadline, 10000)
        try:
            source.execute("VACUUM main INTO ?", (str(output),))
        except sqlite3.OperationalError as exc:
            # Only retry transient contention, interrupted work or omitted VACUUM
            # support. Do not mask disk, permission or database corruption errors.
            code = getattr(exc, "sqlite_errorcode", 0) & 255
            if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED, sqlite3.SQLITE_INTERRUPT) or (
                    code==sqlite3.SQLITE_ERROR and "syntax error" in str(exc)):
                return False
            raise
        finally:
            source.set_progress_handler(None, 0)
        output.rename(target)
        return True


def _backup_db(path, target):
    deadline = time.monotonic()+60
    def guard(*_):
        if time.monotonic()>=deadline:
            raise TimeoutError(BUSY)
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as source:
        # Reserve half the existing copy budget for the ordinary online backup.
        if not _compact_copy(source, target, deadline-30):
            guard()
            with closing(sqlite3.connect(target)) as dest:
                source.backup(dest,pages=256,progress=guard)
        guard()
    _check_db(target)


def snapshot(home):
    """Rotate only after verification and publication, regardless of copy method."""
    if not (home/DB).is_file():
        return None
    with _lease(home/".backup.lock",True):
        folder = home/"backups"
        if _link(folder):
            raise ValueError("The GCX backup folder cannot be a link.")
        folder.mkdir(exist_ok=True)
        count = limit(home)
        suffix = time.strftime("%Y%m%d-%H%M%S-")+uuid.uuid4().hex[:8]
        pending = folder/(".pending-"+suffix)
        pending.mkdir()
        final = folder/suffix
        try:
            _backup_db(home/DB,pending/DB)
            recent = home/"recent.txt"
            if recent.is_file() and not _link(recent):
                shutil.copyfile(recent,pending/recent.name)
            drafts = home/"drafts"
            if drafts.is_dir() and not _link(drafts):
                (pending/"drafts").mkdir()
                for item in drafts.iterdir():
                    if item.is_file() and not _link(item):
                        shutil.copyfile(item,pending/"drafts"/item.name)
            pending.rename(final)
        except Exception:
            shutil.rmtree(pending,ignore_errors=True)
            raise
        _prune(home,count,final)
        return final


def _cache_dirs(home):
    profile = home/"WebView2"/"EBWebView"/"Default"
    for name in CACHES:
        path = profile/name
        if path.is_dir() and path.resolve()==path:
            yield path


def info(home, root=None):
    root = root or root_path()
    pictures = database = reclaimable = 0
    if (home/DB).is_file():
        with closing(sqlite3.connect((home/DB).as_uri()+"?mode=ro",uri=True)) as db:
            db.execute("BEGIN")
            _, free = _pages(db)
            database = _size(home/DB)
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='chat_images'").fetchone():
                pictures = db.execute("SELECT coalesce(sum(length(content)),0) FROM chat_images").fetchone()[0]
            reclaimable = min(free, max(0,database-pictures))
    return dict(location=str(home),default=str(root),custom=home!=root,
                limit=limit(home),count=len(_snapshots(home)),database=database,images=pictures,
                reclaimable=reclaimable,databaseUsed=database-reclaimable,
                backups=_size(home/"backups")+_size(home/"legacy-backups"),profile=_size(home/"WebView2"),
                cache=sum(_size(p) for p in _cache_dirs(home)),drafts=_size(home/"drafts"))


def _duplicate_images(db):
    """Compare only same-length candidates. Never return or persist fingerprints."""
    count = total = 0
    seen = set()
    rows = db.execute("""
        SELECT rowid,length(content) FROM chat_images
        WHERE length(content) IN (
            SELECT length(content) FROM chat_images GROUP BY length(content) HAVING count(*) > 1)
        ORDER BY length(content)""")
    previous = None
    for rowid, length in rows:
        if length != previous:
            seen.clear()
            previous = length
        digest = hashlib.sha256()
        with db.blobopen("chat_images", "content", rowid, readonly=True) as image:
            while chunk := image.read(256 * 1024):
                digest.update(chunk)
        fingerprint = digest.digest()
        if fingerprint in seen:
            count += 1
            total += length
        else:
            seen.add(fingerprint)
    return count, total


def _analyze_db(path, *, live):
    if _link(path):
        raise ValueError("GCX cannot analyze a linked database.")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True, timeout=1)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        total, free = _pages(db)
        tables = {name for name, in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        images = size = largest = 0
        if "chat_images" in tables:
            images, size, largest = db.execute("""
                SELECT count(*),coalesce(sum(length(content)),0),coalesce(max(length(content)),0)
                FROM chat_images""").fetchone()
        result = dict(databaseBytes=total, freePageBytes=free, imageCount=images, imageBytes=size)
        if live:
            duplicates, saved = _duplicate_images(db) if images > 1 else (0, 0)
            events = messages = 0
            if "events" in tables:
                events, messages = db.execute("""
                    SELECT count(*),coalesce(sum(length(CAST(message AS BLOB))),0) FROM events
                """).fetchone()
            result.update(largestImageBytes=largest, duplicateImageCount=duplicates,
                          duplicateImageBytes=saved, eventCount=events, messageBytes=messages)
        return result


def analyze(home):
    """Opt-in aggregate diagnostics. Keep BLOB reads out of startup and settings."""
    live = _analyze_db(home/DB, live=True) if (home/DB).is_file() else None
    backups = dict(databaseBytes=0, freePageBytes=0, imageCount=0, imageBytes=0)
    read = skipped = 0
    for folder in _snapshots(home):
        try:
            values = _analyze_db(folder/DB, live=False)
        except (sqlite3.Error, OSError, ValueError):
            # A locked or unreadable old snapshot is not a zero-byte snapshot.
            skipped += 1
            continue
        read += 1
        for key in backups:
            backups[key] += values[key]
    return dict(live=live, backups=dict(backups, analyzed=read, skipped=skipped))


def _check_idle(db, reason):
    for (raw,) in db.execute("SELECT data FROM projects"):
        s = json.loads(raw)
        if s.get("phase") not in {"done","cancelled","idle","error"} or s.get("queue"):
            raise ValueError(reason)
    if db.execute("SELECT 1 FROM chats WHERE pending=1").fetchone():
        raise ValueError(reason)


def check_idle(home):
    with closing(sqlite3.connect((home/DB).as_uri()+"?mode=ro",uri=True)) as db:
        _check_idle(db,BUSY)


def compact(home):
    """Reclaim free pages on explicit request, without replacing the live file."""
    path = home/DB
    if _link(path):
        raise ValueError("GCX cannot copy or remove linked files in its data folder.")
    if not path.is_file():
        return 0
    try:
        with _lease(home/".backup.lock",True), closing(sqlite3.connect(
                path.as_uri()+"?mode=rw", uri=True, isolation_level=None, timeout=0.5)) as db:
            # An open window already holds the directory's shared lease. Retain
            # SQLite's lock across the idle check and VACUUM (outside a transaction).
            db.execute("PRAGMA locking_mode=EXCLUSIVE")
            db.execute("BEGIN EXCLUSIVE")
            _check_idle(db,COMPACT_BUSY)
            total, free = _pages(db)
            if not free:
                return 0
            if shutil.disk_usage(home).free < 2*total:
                raise ValueError(NO_SPACE)
            _verify(db)
            before = path.stat().st_size
            db.execute("COMMIT")
            db.execute("VACUUM")
            return max(0,before-path.stat().st_size)
    except ValueError as exc:
        if str(exc)==BUSY:
            raise ValueError(COMPACT_BUSY) from None
        raise
    except sqlite3.OperationalError as exc:
        code = getattr(exc,"sqlite_errorcode",0) & 255
        if code in (sqlite3.SQLITE_BUSY,sqlite3.SQLITE_LOCKED):
            raise ValueError(COMPACT_BUSY) from None
        if code==sqlite3.SQLITE_FULL:
            raise ValueError(NO_SPACE) from None
        raise


def _offline(home):
    # Pre-1.0.30 consoles do not know about the storage lease.
    from .instance import FileLock
    for path in home.glob("*.lock"):
        if re.fullmatch(r"[0-9a-f]{24}\.lock|gemini-desktop\.lock|project-slot-\d+\.lock",path.name):
            lock = FileLock(path)
            try:
                if not lock.acquire():
                    raise ValueError(BUSY)
            finally:
                lock.close()
    check_idle(home)


def clear_cache(home, *, root=None):
    with access(home,exclusive=True,root=root):
        _offline(home)
        for path in _cache_dirs(home):
            list(_tree(path))
            shutil.rmtree(path)


def destination(home, path, root=None):
    root = root or root_path()
    target = Path(path)
    if target==root and home!=root and _link(root):
        return target
    if (not target.is_absolute() or not target.name or target==home or target==root
            or not target.parent.is_dir() or target.resolve()!=target or _link(target)
            or target.is_relative_to(home) or home.is_relative_to(target)
            or target.is_relative_to(root) or root.is_relative_to(target)
            or (target.exists() and (not target.is_dir() or any(target.iterdir())))):
        raise ValueError(INVALID)
    if os.name=="nt" and (target.drive.startswith("\\\\") or
                          ctypes.windll.kernel32.GetDriveTypeW(str(target.anchor))!=3):
        raise ValueError(INVALID)
    return target


def _fingerprints(home):
    files = {}
    for item in _tree(home):
        with item.open("rb") as stream:
            files[item.relative_to(home)] = hashlib.file_digest(stream,"sha256").digest()
    return files


def _private(path):
    # A drive root can grant inherited read access to every local user.
    if os.name!="nt":
        path.chmod(0o700)
        return
    system = Path(os.environ["SystemRoot"])/"System32"
    options = dict(check=True,capture_output=True,creationflags=subprocess.CREATE_NO_WINDOW)
    raw = subprocess.run([system/"whoami.exe","/user","/fo","csv","/nh"],**options).stdout
    sid = re.search(rb'S-1-\d+(?:-\d+)+',raw).group().decode("ascii")
    subprocess.run([system/"icacls.exe",path,"/inheritance:r","/grant:r",
                    f"*{sid}:(OI)(CI)F","*S-1-5-18:(OI)(CI)F","*S-1-5-32-544:(OI)(CI)F"],**options)


def _junction(target, link):
    if os.name=="nt":
        import _winapi
        _winapi.CreateJunction(str(target),str(link))
    else:
        link.symlink_to(target,target_is_directory=True)


def _journal(root):
    return root.with_name("."+root.name+".moving.json")


def migrate(home, path, *, root=None):
    """Cold, verified move with a stable entry for the native helper and older releases."""
    root = root or root_path()
    with access(home,exclusive=True,root=root):
        _offline(home)
        target = destination(home,path,root)
        _check_db(home/DB)
        if shutil.disk_usage(target.parent).free < _size(home)+_size(home/DB):
            raise ValueError("The destination drive does not have enough free space.")
        snapshot(home)
        expected = _fingerprints(home)
        token = uuid.uuid4().hex[:12]
        old = root.with_name(root.name+".before-move-"+token)
        link = root.with_name("."+root.name+".link-"+token)
        journal = _journal(root)
        stage = Path(tempfile.mkdtemp(prefix=".gcx-move-",dir=target.parent))
        restoring = target==root
        moved = False
        try:
            _private(stage)
            shutil.copytree(home,stage,dirs_exist_ok=True,symlinks=True)
            _check_db(stage/DB)
            if expected!=_fingerprints(stage) or expected!=_fingerprints(home):
                raise ValueError("Storage verification failed. The original data was kept.")
            if not restoring:
                if target.exists():
                    target.rmdir()  # Only a still-empty folder selected by the user.
                stage.rename(target)
                _junction(target,link)
                if link.resolve(strict=True)!=target:
                    raise ValueError(INVALID)
            with journal.open("x",encoding="utf-8") as out:
                json.dump(dict(source=str(home),saved=str(old),destination=str(target)),out)
                out.flush()
                os.fsync(out.fileno())
            try:
                root.rename(old)
                moved = True
                (stage if restoring else link).rename(root)
                if location(root)!=target:
                    raise ValueError(CHANGED)
                _check_db(root/DB)
            except Exception:
                if moved:
                    if _link(root) or root.exists():
                        root.rename(stage if restoring else link)
                    old.rename(root)
                raise
            finally:
                if root.exists():
                    journal.unlink(missing_ok=True)
            previous = old if home==root else home
            if _link(old):
                old.rmdir() if os.name=="nt" else old.unlink()
            return dict(location=str(target),previous=str(previous),verifiedFiles=len(expected),
                        backups=len(_snapshots(target)))
        finally:
            if _link(link):
                link.rmdir() if os.name=="nt" else link.unlink()
            if stage.is_dir() and not _link(stage) and stage.resolve().parent==target.parent:
                shutil.rmtree(stage,ignore_errors=True)
