"""Read-only Codex CLI model metadata. Never select session text or change CLI settings."""
from __future__ import annotations

import os
import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path


def _home():
    return Path(os.environ.get("CODEX_HOME") or Path.home()/".codex")


def _model(name, effort):
    if not isinstance(name, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,99}", name):
        return None
    if effort not in ("none", "minimal", "low", "medium", "high", "xhigh", "max"):
        effort = ""
    return dict(name=name, effort=effort)


def cli_default():
    """A preference is only a hint until /cx has an identifiable CLI session."""
    try:
        import tomllib
        config = tomllib.loads((_home()/"config.toml").read_text(encoding="utf-8-sig"))
        profile = config.get("profiles", {}).get(config.get("profile"), {})
        return _model(profile.get("model", config.get("model")),
                      profile.get("model_reasoning_effort", config.get("model_reasoning_effort")))
    except (ImportError, OSError, ValueError, TypeError, AttributeError, RecursionError):
        return None


def session_model(workspace, session="", *, started="", prompt="", ended=""):
    """Prefer /cx's session ID. During the first call /cx hasn't returned it yet.

    In that case require a single new exec thread for this exact directory and
    full GCX prompt. oil-delegate appends its own context after the prompt.
    """
    if not session and not (started and prompt):
        return None
    try:
        databases = [p for p in _home().glob("state_*.sqlite") if p.stem[6:].isdigit()]
        if not databases:
            return None
        latest = max(databases, key=lambda p: int(p.stem[6:]))
        cwd = str(workspace).removeprefix("\\\\?\\")
        sql = """SELECT model, reasoning_effort FROM threads
                 WHERE source='exec' AND cwd COLLATE NOCASE IN (?,?)"""
        args = [cwd, "\\\\?\\"+cwd]
        if session:
            sql += " AND id=?"
            args.append(session)
            if started:
                sql += " AND updated_at>=?"
                args.append(int(datetime.fromisoformat(started).timestamp()))
        else:
            text = prompt.replace("\r\n", "\n").strip()
            sql += """ AND created_at>=? AND
                       substr(replace(first_user_message, char(13)||char(10), char(10))||char(10),
                              1,length(?)+1)=?||char(10)"""
            args.extend((int(datetime.fromisoformat(started).timestamp()), text, text))
            if ended:
                sql += " AND created_at<=?"
                args.append(int(datetime.fromisoformat(ended).timestamp()))
        with closing(sqlite3.connect(latest.as_uri()+"?mode=ro", uri=True, timeout=0.05)) as db:
            rows = db.execute(sql+" LIMIT 2", args).fetchall()
        return _model(*rows[0]) if len(rows)==1 else None
    except (sqlite3.Error, OSError, ValueError, OverflowError, TypeError):
        # Some CLI versions do not maintain this index. Model display must
        # never interrupt dispatch, delivery of a report or a queued task.
        return None
