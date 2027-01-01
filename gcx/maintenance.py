"""Coordinate background updates and a cooperative, checkpointed Windows restart."""
from concurrent.futures import CancelledError
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess

from . import storage, updater
from .adapters import NO_WINDOW
from .installation import INSTALL_FAILED
from .state import FINAL, control, queue_ready


CHANGED = "The running projects or installed version changed. Review them before restarting."


def _work(s):
    return (s["phase"] not in FINAL and not s["paused"]) or queue_ready(s)


def _paused(s):
    return ((s["phase"] not in FINAL and s["paused"]) or
            (s["phase"] == "done" and s.get("queue_paused") and s.get("queue")
             and s.get("queue_after") == s["job"]))


def _queue_id(s):
    return s["queue"][0]["id"] if s.get("queue") else ""


def _active(states):
    """A step may finish while the dialog is open. Never approve a different job."""
    result = set()
    for p, s in states.items():
        if _work(s) or s["phase"] in {"running", "sending"} or (s["phase"] == "waiting" and p.linked):
            result.add((p.store.key, "work", s["job"], _queue_id(s)))
        if p.chat_turn:
            result.add((p.store.key, "chat", p.chat_turn[0]))
    return result


def _row(p, s):
    goal = s["queue"][0]["text"] if s["phase"] in FINAL and s.get("queue") else s.get("goal", "")
    if p.chat_turn and s["phase"] in FINAL and not queue_ready(s):
        goal = ""
    return dict(path=p.store.path, name=p.name, goal=goal[:120], step=s.get("step", 0),
                phase=s["phase"], chat=bool(p.chat_turn), queue=len(s.get("queue", [])))


def _key(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:32]


class Maintenance:
    def __init__(self, console):
        self.console = console
        self.build = self.restart = self.offer = None
        self.worker = self.backup = None
        self.transfer = None
        self.progress = queue.SimpleQueue()
        self.restored = None
        self.relaunch = None

    def view(self):
        info = self.console.release.info().copy()
        if self.build:
            info["build"] = self.build
        if self.restart:
            info["restart"] = self.restart
        if self.restored:
            info["restored"] = self.restored
        return info

    def _notify(self, event, **data):
        self.console.emit("maintenance", event=event, **data)

    def _offer(self, action, value, **content):
        token = secrets.token_hex(16)
        self.offer = action, token, value
        self._notify(action, token=token, **content)

    def _take(self, action, args):
        offer, self.offer = self.offer, None
        if not offer or offer[:2] != (action, args.get("token")):
            raise ValueError(CHANGED)
        return offer[2]

    def _check(self, states):
        c = self.console
        if not Path(c.store.path).is_dir():
            raise ValueError("The current project folder is unavailable. Reopen it before restarting.")
        if c.setup.action or c.storage_change or any(p.importing or p.candidate or p.chat_match or
                (p.pending and p.pending[0] in {"inspect","bind"}) for p in states):
            raise ValueError("Finish the current setup or connection check before restarting.")
        if any(p.router.local_preview(s) for p, s in states.items()):
            raise ValueError("Review the local-only result before restarting. Its preview cannot be saved.")

    def handle(self, args):
        try:
            self._handle(args)
        except Exception as exc:
            self._notify("failed", message=str(exc))

    def _handle(self, args):
        c = self.console
        action = args.get("action")
        if self.restart:
            if action == "cancelRestart" and self.restart["stage"] == "waiting":
                self.restart = None
                self._notify("cancelled")
            return
        if action == "dismissRestore":
            self.restored = None
            return
        if action == "continueProject":
            self._resume(args)
            return
        if action == "cancelDownload":
            if self.transfer and args.get("id") == self.build["id"] and self.transfer.cancel():
                self.build = dict(self.build, cancelling=True)
            return
        if self.worker or not c.release.version:
            return
        if action in {"online", "confirmPublish"} and (c.setup.action == "install" or c.storage_change):
            raise ValueError("Finish the current setup or connection check before restarting.")
        if action == "online":
            transfer = c.updates.select(args.get("version"))
            if c.release.info().get("current") != c.release.version:
                raise updater.UpdateError(updater.CHANGED)
            self.offer = None
            self.worker = c.local_pool.submit(c.release.install_online, transfer, self.progress.put)
            self.transfer = transfer
            self.build = dict(stage="download", online=True, id=secrets.token_hex(8),
                              version=transfer.asset.version, received=0, size=transfer.asset.size)
            self._notify("started")
        elif action == "rollback":
            c.release.open("rollback")
        elif action == "publish":
            binding = c.release.binding()
            self._offer("local", binding, source=binding[1])
        elif action == "confirmPublish":
            binding = self._take("local", args)
            self.worker = c.local_pool.submit(c.release.publish, binding, self.progress.put)
            self.build = dict(stage="pack", version="", id=secrets.token_hex(8))
            self._notify("started")
        elif action in ("restart", "confirmRestart"):
            target = c.release.target()
            if args.get("version") != target.split("-")[0]:
                raise ValueError(CHANGED)
            states = c.states()
            self._check(states)
            active = _active(states)
            if action == "confirmRestart":
                prior, approved = self._take("pause", args)
                if prior != target or not active.issubset(approved):
                    raise ValueError(CHANGED)
            elif active:
                keys = {item[0] for item in active}
                self._offer("pause", (target, active), version=args["version"],
                            projects=[_row(p,s) for p,s in states.items() if p.store.key in keys])
                return
            self.offer = None
            self.target, self.approved = target, active
            self.restart = dict(stage="waiting", version=args["version"])

    def poll_build(self):
        if not self.worker:
            return False
        prior = self.build
        done = self.worker.done()
        while not self.progress.empty():
            stage, version, *received = self.progress.get_nowait()
            self.build = dict(self.build, stage=stage, version=version)
            if received:
                self.build["received"] = received[0]
        if done:
            worker, self.worker = self.worker, None
            transfer, self.transfer = self.transfer, None
            self.console.release.next_read = 0
            try:
                if self.build.get("cancelling"):
                    raise CancelledError()
                version = worker.result()
                self.build = dict(self.build, stage="ready" if version else "unchanged", version=version)
            except CancelledError:
                self.build = dict(self.build, stage="cancelled")
            except Exception as exc:
                message = str(exc) if not transfer or isinstance(exc, updater.UpdateError) else INSTALL_FAILED
                self.build = dict(self.build, stage="failed", message=message, recheck=message == updater.CHANGED)
        return prior != self.build

    def _pause(self):
        c = self.console
        with closing(c.store.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            for p in c.projects.values():
                with p.store.update(connection=db) as s:
                    if not _active({p:s}).issubset(self.approved) or s["phase"] in {"running","sending"}:
                        raise ValueError(CHANGED)
                    if _work(s):
                        control(s, "pause", expected=s["job"])
            db.commit()

    def advance(self):
        """Called instead of normal scheduling until cancelled or safe to close."""
        c = self.console
        try:
            if self.restart["stage"] == "waiting":
                if c.scheduler.drain(c.current, c.states()):
                    return False
                self._check(c.states())
                if c.release.target() != self.target:
                    raise ValueError(CHANGED)
                self._pause()
                self.backup = c.local_pool.submit(storage.snapshot, c.home)
                self.restart = dict(self.restart, stage="saving")
                return True
            if not self.backup.done():
                return False
            if not self.backup.result():
                raise ValueError("GCX could not verify the backup. The window will stay open.")
            states = c.states()
            self._check(states)
            if _active(states) or c.release.target() != self.target:
                raise ValueError(CHANGED)
            # Only identifiers travel to the new process. All data remains in SQLite.
            paused = {_key(p.store.key): [s["job"], _queue_id(s)] for p,s in states.items() if _paused(s)}
            self.relaunch = json.dumps([self.target, paused], separators=(",", ":"))
            if not c.can_close():
                raise ValueError(CHANGED)
        except Exception as exc:
            self.restart = self.relaunch = None
            self._notify("failed", message=str(exc))
        return True

    def launch(self):
        c = self.console
        subprocess.Popen([c.release.base / "GCX.exe", c.store.path], cwd=c.release.base,
                         env=dict(os.environ, GCX_REOPEN=self.relaunch), creationflags=NO_WINDOW)

    def restore(self, marker):
        """Open only known, still-paused projects before automatic connections are enabled."""
        c = self.console
        if not marker or not c.release.version:
            return
        try:
            identity, paused = json.loads(marker)
        except (TypeError, ValueError):
            return
        if identity != c.release.root.name or not isinstance(paused, dict):
            return
        original = c.store.path
        rows = []
        for key, path in c.store.recent_projects(limit=-1):
            expected = paused.get(_key(key))
            if not expected:
                continue
            try:
                if os.path.normcase(str(Path(path).resolve(strict=True))) != key:
                    continue
                c.select(path)
                p = c.current
                s = p.store.read()
                if p.store.key == key and _paused(s) and expected == [s["job"], _queue_id(s)]:
                    rows.append(dict(_row(p,s), job=s["job"], queueId=_queue_id(s)))
            except (OSError, ValueError):
                continue  # Missing folders and projects owned by another window stay in history.
        c.select(original)
        self.restored = dict(projects=rows, missing=len(paused)-len(rows))

    def _resume(self, args):
        c = self.console
        rows = self.restored["projects"] if self.restored else []
        row = next((item for item in rows if item["path"] == args.get("project")), None)
        if not row:
            raise ValueError(CHANGED)
        p = c.projects[os.path.normcase(row["path"])]
        s = p.store.read()
        if not _paused(s) or s["job"] != row["job"] or _queue_id(s) != row["queueId"]:
            raise ValueError(CHANGED)
        c.select(p.store.path, "work")
        if p.chat_mode:
            p.handle(dict(cmd="setMode", mode="work", path=p.store.path))
        cmd = "startNext" if s["phase"] in FINAL else "resume"
        c.handle(dict(cmd=cmd, path=p.store.path, job=s["job"], phase=s["phase"], id=row["queueId"]))
        self.restored = dict(self.restored, projects=[item for item in rows if item is not row])
