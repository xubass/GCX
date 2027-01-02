"""Recover a published baseline displaced by the v2 read-only review bug."""
from __future__ import annotations

import json
import re
import sqlite3
from contextlib import closing

from . import knowledge


def _published(data, job):
    if (not job or data.get("job")!=job or data.get("phase")!="done"
            or not data.get("remember") or not data.get("use_memory",True)):
        return {}
    result = {}
    for field in knowledge.STATUS_FIELDS:
        item = data["auto_notes"][field]
        if (item.get("source") not in ("report","review") or item.get("job")!=job
                or not knowledge._fact(item.get("text"))):
            return {}
        result[field] = knowledge._item(item["text"],job,item["source"],item["at"])
    if result["verdict"]["text"]!="通过" or knowledge.PENDING_REVIEW.search(result["progress"]["text"]):
        return {}
    return result


def _prior_baseline(store, db, state):
    # Only automatic installer snapshots, only an immediately preceding
    # completed work task still present in this workspace. Never replay chats.
    root = store.home/"backups"
    if not root.is_dir() or root.is_symlink() or root.is_junction():
        return {}
    rows = db.execute("""SELECT id,at,job,author FROM events
                         WHERE workspace=? AND id < (
                            SELECT min(id) FROM events WHERE workspace=? AND job=?)
                         ORDER BY id DESC LIMIT 1""",(store.key,store.key,state["job"])).fetchone()
    if not rows or rows[3]!="Gemini · 结论":
        return {}
    candidates = sorted((p for p in root.iterdir() if re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{8}",p.name)),
                        reverse=True)
    for folder in candidates[:8]:
        path = folder/"projects.sqlite3"
        if folder.is_symlink() or folder.is_junction() or path.is_symlink() or not path.is_file():
            continue
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro&immutable=1",uri=True)) as prior:
            entry = prior.execute("SELECT data FROM projects WHERE workspace=?",(store.key,)).fetchone()
            if not entry:
                continue
            old = json.loads(entry[0])
            if old.get("job")==state["job"]:
                continue  # The upgrade itself backed up the already displaced revision.
            if (old.get("chat")!=state["chat"] or old.get("context_version") not in (1,2)
                    or old.get("mode")!="workspace-write" or old.get("job")!=rows[2]
                    or old.get("notebook_version")!=state["notebook_version"]-1
                    or old.get("issue_counter")!=state.get("issue_counter")):
                return {}
            original = prior.execute("""SELECT id,at,job,author FROM events
                                        WHERE workspace=? ORDER BY id DESC LIMIT 1""",(store.key,)).fetchone()
            if original==rows:
                return _published(old,rows[2])
            return {}
    return {}


def upgrade(store, db, state):
    """One-shot, within the same transaction as the first subsequent project update."""
    if state.get("context_version")!=2 or state.get("phase")!="done" or not state.get("use_memory",True):
        return
    # This one-shot repair produces the v3 baseline. The next enqueue chooses
    # the current prompt format and freezes its memory separately.
    state["context_version"] = 3
    if (state.get("permission")!="read" or state.get("mode")!="read" or not state.get("chat")
            or not state.get("remember") or not state.get("notebook_version")):
        return
    try:
        if not _published(state,state["job"]):
            return
        baseline = _prior_baseline(store,db,state)
    except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,AttributeError):
        # Missing, damaged or incompatible snapshots never block startup.
        return
    if baseline:
        # Keep current issues, recent work, history, task, binding and drafts.
        # Only the three independently validated status fields come from disk.
        state["auto_notes"] = {**state["auto_notes"],**baseline}
        state["notebook_version"] += 1
