"""Short SQLite transactions synchronize the console, Gemini and the CLI."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from contextlib import contextmanager, closing, nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from .adapters import DATA, DEFAULT_MODEL, FirstTurn, check_model
from .execution import options
from . import compaction, knowledge, memory_upgrade, progress
from .reports import STATUS, is_progress, prepare_report

LABELS = {
    "idle": "等待任务", "queued": "待发给 Gemini", "sending": "正在发送", "waiting": "Gemini 思考中",
    "approve": "待确认写入", "run": "等待 Codex", "running": "Codex 执行中", "report": "待回传",
    "question": "等你补充", "held": "需人工摘要", "done": "已完成", "cancelled": "已取消",
    "error": "需要检查", "visual": "待提交文字回执",  # Unconfirmed receipts from earlier versions.
}
FINAL = {"idle", "done", "cancelled", "error"}
STEERABLE = {"queued", "sending", "waiting", "approve", "run", "running", "report"}
WITHDRAW_SECONDS = 5
SOURCES = {"console": "控制台", "antigravity": "Antigravity", "gemini": "Gemini", "cli": "命令行"}
PERMISSIONS = ("read", "ask", "task")
HISTORY_PAGE = 200


def unsent_chat(trace, message, previous=""):
    """Return the reason for a proven pre-submit failure, otherwise fail closed."""
    stages = [entry[0] for entry in trace]
    if stages == ["queued","read","failed"]:
        # A read-only attempt cannot erase or create evidence of submission.
        return previous
    if stages in (["queued","open","failed"], ["queued","open","new","failed"]):
        return message
    if stages[-2:] == ["notSent","failed"] and "wait" not in stages and "read" not in stages:
        return message
    # Older workers could throw this exact guard error before Invoke only.
    # Never infer non-delivery from a generic timeout or an empty reply.
    if (message == "Gemini could not open in the background. Nothing was sent."
            and stages[:3] == ["queued","open","send"] and stages[3:] in (
                ["failed"], ["restoreDraft","draftSaved","failed"], ["restoreDraft","draftRestored","failed"])):
        return message
    return ""


def permission(s):
    # Older tasks and all non-console entries retain the approval gate.
    mode = s.get("permission", "ask")
    if mode == "task" and s.get("source") != "console":
        return "ask"
    return mode if mode in PERMISSIONS else "ask"


def stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def empty():
    return dict(phase="idle", paused=False, job="", goal="", source="", step=0,
                session="", last="", chat="", title="", detail="", updated="", summary="")


def _idle_project(s):
    # Keep the project binding and cursor so a deleted turn cannot be picked
    # up again. Never promote an old task or advance a paused queue.
    idle = empty()
    for field in ("chat","last","title","link","task_mode","display_path","opened_at",
                  "preferred_model","preferred_execution","gemini_model","queue","preferred_mode","chat_model",
                  "autoplan","use_memory","sync_progress","notes","suggestions","notebook_version",
                  "rule_bridge",
                  "auto_notes","context_version","issue_counter","checkpoint_counter","progress_used","progress_lines","progress_dismissed",*knowledge.WORK_HISTORY):
        if field in s:
            idle[field] = s[field]
    return idle


def log(s, author, message):
    s.setdefault("_events", []).append((stamp(), s["job"], author, str(message)[:4000]))
    s["detail"] = str(message)[:2000]
    s["updated"] = stamp()


def clean(text):
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not 1 <= len(text) <= 2800 or "\0" in text:
        raise ValueError("请填写 1 至 2800 字的任务或答复。")
    return text


def enqueue(s, text, source, *, access="ask", model=DEFAULT_MODEL, execution=None, workflow=None,
            from_queue=False):
    check_model(model)
    selected_mode = isinstance(execution, dict) and "strategy" in execution
    execution = options(execution, saved=from_queue)
    text = clean(text)
    if access not in PERMISSIONS or (access == "task" and source != "console"):
        raise ValueError("无效的任务权限，请重新选择。")
    if s["phase"] not in FINAL:
        raise ValueError("当前项目有未结束的任务。请先继续或取消。")
    knowledge.migrate(s)
    for key in ("payload", "payload_source", "request", "tag", "asked", "deadline", "mode", "approval",
                "show_status", "cancel_after", "hold_reason", "step_limit", "confirm_until", "rechecking",
                "codex_started", "codex_model", "suggested_effort","requested_codex", "queue_paused", "review_id",
                "reply_guard", "reply_limit", "reply_verify_until", "report_after", "review_only",
                "instructions", "pending_instructions", "instruction_after", "plan", "plan_missing", "planning", "remember",
                "discussion", "proposal", "reply_fix", "external_progress", "progress_id", "pending_progress_lines", "auto_progress",
                *knowledge.TASK_CONTEXT,
                "visual", "visual_target", "outgoing", "review_images", "image_status", "visual_note"):
        s.pop(key, None)
    s.update(job=secrets.token_hex(5), source=source, phase="queued", goal=text, step=0, session="",
             paused=False, summary="", payload=text, permission=access, gemini_model=model, execution=execution)
    workflow = workflow or {}
    strategy = execution["strategy"]
    s["planning"] = strategy!="fast" and (selected_mode or workflow.get("planning", s.get("autoplan", False)))
    if s["planning"]:
        s["discussion"] = {"stage":"open"}
    # The project owns this policy. Honor a previously queued explicit opt-out.
    s["remember"] = s.get("use_memory", True) and workflow.get("memory", True)
    # Older clients can edit the JSON without refreshing the derived index.
    # Check it only when a task actually needs history, never on idle polls.
    if (s["remember"] and s.get("_memory_db") is not None
            and any(s.get(field) for field in knowledge.WORK_HISTORY)):
        if not Store._sync_memory_fts(s["_memory_db"], s, s["_memory_workspace"], check=True):
            s["_memory_db"] = None
    if s["remember"] or s.get("rule_bridge", True):
        knowledge.prepare(s, text)
    if source=="console" and workflow.get("external_progress"):
        progress.attach(s, workflow["external_progress"])
    elif source=="console" and s["remember"] and s.get("sync_progress"):
        # Never substitute a different update for a manually reviewed attachment.
        s["auto_progress"] = True
    if source == "console" and workflow.get("references"):
        s["outgoing"] = workflow["references"]
    if source == "console" and workflow.get("visual") and access != "read":
        s["visual"] = True
        s["visual_target"] = workflow.get("visual_target", "auto")
    log(s, SOURCES[source], text)
    s["task_started"] = s["_events"][-1][0]
    if access=="task":
        log(s, "系统", "仅本次任务可修改项目文件，无需逐步确认。")
    elif access=="read":
        log(s, "系统", "本次任务只读，禁止修改文件。")


def queue_followup(s, text, access="ask", model=DEFAULT_MODEL, execution=None, workflow=None):
    check_model(model)
    """Keep future console requests local and separate from the current model turn."""
    if access not in PERMISSIONS:
        raise ValueError("无效的任务权限，请重新选择。")
    text = clean(text)
    # A queue click can arrive just after a paused turn completed.
    if not s.get("queue") and s["phase"] in FINAL and not s.get("queue_paused"):
        enqueue(s,text,"console",access=access,model=model,execution=execution,workflow=workflow)
        return
    if not s.get("queue"):
        s["queue_after"] = s["job"]
    # Store.update compares a shallow snapshot. Replace the list on every edit.
    item = dict(id=secrets.token_hex(8),text=text,permission=access,model=model,execution=options(execution))
    if workflow:
        item["workflow"] = workflow
    s["queue"] = [*s.get("queue",[]),item]


def queue_ready(s):
    return bool(s.get("queue") and not s.get("queue_paused")
                and s["phase"]=="done" and s["job"]==s.get("queue_after"))


def start_next(s, *, confirmed=None):
    """After a failure, cancellation or unrelated job, wait for an explicit restart."""
    if not s.get("queue") or s["phase"] not in FINAL:
        raise ValueError("This task changed. Check its current state before continuing.")
    item = s["queue"][0]
    allowed = queue_ready(s) if confirmed is None else confirmed==item["id"]
    if not allowed:
        raise ValueError("This task changed. Check its current state before continuing.")
    s["queue"] = s["queue"][1:]
    enqueue(s,item["text"],"console",access=item["permission"],model=item.get("model",DEFAULT_MODEL),
            execution=item.get("execution"), workflow=item.get("workflow"), from_queue=True)
    if s["queue"]:
        s["queue_after"] = s["job"]
    else:
        s.pop("queue_after",None)


def can_steer(s):
    return (s["phase"] in STEERABLE and not s.get("cancel_after") and not s.get("review_only")
            and not s.get("report_after") and not s.get("rechecking"))


def reset_plan(s):
    """A changed brief invalidates both the old plan and any per-step grant."""
    for key in ("approval", "plan", "plan_missing", "proposal", "reply_fix"):
        s.pop(key, None)
    if "discussion" in s:
        s["discussion"] = {"stage":"open", "feedback":s["discussion"].get("feedback", [])}


def replan(s):
    """Discard an unstarted action. Keep the task, step budget and any checked report."""
    reset_plan(s)
    for key in ("request", "mode", "suggested_effort"):
        s.pop(key, None)
    # This is a continuation of a verified conversation. Unlike an initial
    # queued task it cannot be rebound to a different chat on reconnect.
    s["phase"] = "report"
    if not s.get("payload_source"):
        s.update(payload_source="instruction", payload="")


def add_instruction(s, text):
    if not can_steer(s) or not isinstance(text, str):
        raise ValueError("This task changed. Check its current state before continuing.")
    text = clean(text)
    pending = [*s.get("pending_instructions", []), text]
    s["pending_instructions"] = pending
    if s["phase"] in {"approve", "run"}:
        replan(s)
    # Do not reset the running step's elapsed time or overwrite its diagnostics.
    s.setdefault("_events", []).append((stamp(), s["job"], "用户指令", text))


def holding_instructions(s):
    # Only defer the next outgoing request, never an in-flight step or its reply.
    # A backwards clock adjustment must not strand the task.
    return (s["phase"] in {"queued", "report"} and bool(s.get("pending_instructions"))
            and 0 < s.get("instruction_after", 0) - time.time() <= WITHDRAW_SECONDS)


def pending_instruction_ids(s, rows):
    """The router claims the whole pending batch. Only the latest unwithdrawn
    instruction events can belong to it, even when the same text occurs twice.
    """
    pending = s.get("pending_instructions")
    if not pending or s["phase"] in FINAL or s.get("cancel_after"):
        return []
    ids = []
    for row in reversed(rows):
        if row[2] != s["job"] or row[3] != "用户指令":
            continue
        if row[4] != pending[-1-len(ids)]:
            return []
        ids.append(row[0])
        if len(ids) == len(pending):
            break
    return ids[::-1]


def needs_decision(s):
    """Only an explicit response to a live proposal can clear this gate."""
    discussion = s.get("discussion")
    return (discussion is not None and discussion["stage"] != "confirmed"
            and (s["execution"]["strategy"] == "deep" or discussion["stage"] == "discuss"))


def _record_answer(s, answer, confirm):
    discussion = s["discussion"]
    proposal = s.pop("proposal", False)
    stage = discussion["stage"]
    if proposal:
        stage = "confirmed" if confirm else "discuss"
    kind = ("定案" if confirm else "讨论") if proposal else "补充"
    # Record the position relative to in-flight user instructions. The latest
    # requirement must remain the latest even if it arrived via another UI.
    feedback = [*discussion.get("feedback", []), dict(after=len(s.get("instructions",[])),kind=kind,text=answer)]
    # A new choice must produce a fresh plan, even if an investigation
    # response provided a tentative plan before the question.
    reset_plan(s)
    s["discussion"] = dict(stage=stage, feedback=feedback, question=s.get("request",""))


def control(s, cmd, text="", expected=None, *, confirm_plan=False):
    if expected is not None and s["job"] != expected:
        raise ValueError("当前任务已变化，请重新确认。")
    phase = s["phase"]
    # A native pause can be observed in the same scan as the final reply.
    # Only control the queue that actually follows this completed job.
    if phase=="done" and s.get("queue") and s.get("queue_after")==s["job"]:
        if cmd=="pause":
            s["queue_paused"]=True
            log(s,"系统","已暂停后续步骤。")
            return
        if cmd=="resume" and s.get("queue_paused"):
            s.pop("queue_paused")
            log(s,"系统","已继续。")
            return
    if phase in FINAL:
        raise ValueError("没有运行中的任务。")
    if cmd == "pause":
        s["paused"] = True
        log(s, "系统", "已暂停后续步骤。正在执行的请求会先返回。")
    elif cmd == "resume":
        s["paused"] = False
        log(s, "系统", "已继续。")
    elif cmd == "cancel":
        if phase in {"running", "sending"}:
            s["cancel_after"] = True
            s["paused"] = True
            log(s, "系统", "等待当前调用返回后取消，后续步骤不会执行。")
        else:
            stop(s)
    elif cmd == "approve" and phase == "approve" and not s["paused"] and expected and permission(s)=="ask":
        s.update(phase="run", approval=s["tag"])
        log(s, "控制台", "已批准本轮工作区写入。")
    elif cmd == "reply" and phase in {"question", "held"}:
        if type(confirm_plan) is not bool or (confirm_plan and (
                phase!="question" or not s.get("proposal") or s["paused"] or "discussion" not in s)):
            raise ValueError("The request changed. Review the latest task before continuing.")
        answer = clean(text)
        if phase == "held":
            if is_progress(answer):
                raise ValueError(STATUS)
            answer, reason = prepare_report(answer)
            if reason:
                raise ValueError(reason)
            s.pop("hold_reason", None)
            knowledge.stage(s,answer)
        elif "discussion" in s:
            _record_answer(s, answer, confirm_plan)
        s.update(phase="report", payload=answer,
                 payload_source="manual" if phase == "held" else "user")
        log(s, "人工摘要" if phase == "held" else "用户补充", answer)
    else:
        raise ValueError("当前状态无法执行这个操作。")


def stop(s):
    s.pop("outgoing", None)
    s.pop("review_images", None)
    s.pop("pending_instructions", None)
    s.pop("instruction_after", None)
    s.pop("confirm_until",None)
    s.pop("rechecking",None)
    s.update(phase="cancelled", paused=False, cancel_after=False)
    knowledge.release(s)
    log(s, "系统", "已取消。已经执行的操作会保留。")


class Store:
    def __init__(self, workspace, home=DATA):
        path = Path(workspace).expanduser().resolve(strict=True)
        if not path.is_dir():
            raise ValueError("请选择有效的项目文件夹。")
        self.path = str(path)
        self.key = os.path.normcase(self.path)
        self.home = Path(home)
        self.home.mkdir(parents=True, exist_ok=True)
        self.db = self.home / "projects.sqlite3"
        with closing(self.connect()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS projects(
                workspace TEXT PRIMARY KEY, chat TEXT UNIQUE, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events(
                id INTEGER PRIMARY KEY, workspace TEXT, at TEXT, job TEXT, author TEXT, message TEXT);
            CREATE INDEX IF NOT EXISTS by_workspace ON events(workspace, id);
            CREATE INDEX IF NOT EXISTS by_thread ON events(workspace, job, id);
            CREATE TABLE IF NOT EXISTS execution_models(
                event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                model TEXT NOT NULL, effort TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS execution_outputs(
                event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                files TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS visual_batches(
                workspace TEXT NOT NULL, batch TEXT NOT NULL, position INTEGER NOT NULL, content BLOB NOT NULL,
                PRIMARY KEY(workspace,batch,position));
            CREATE TABLE IF NOT EXISTS chats(
                workspace TEXT, job TEXT, url TEXT UNIQUE, last TEXT DEFAULT '',
                pending INTEGER DEFAULT 0, PRIMARY KEY(workspace,job));
            CREATE TABLE IF NOT EXISTS first_turns(
                workspace TEXT NOT NULL, job TEXT NOT NULL, home TEXT NOT NULL,
                url TEXT NOT NULL, query_id TEXT NOT NULL,
                PRIMARY KEY(workspace,job),
                FOREIGN KEY(workspace,job) REFERENCES chats(workspace,job) ON DELETE CASCADE);
            CREATE TABLE IF NOT EXISTS chat_layouts(
                event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                body TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chat_activity(
                event_id INTEGER PRIMARY KEY REFERENCES events(id) ON DELETE CASCADE,
                trace TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS chat_images(
                event_id INTEGER REFERENCES events(id) ON DELETE CASCADE,
                position INTEGER NOT NULL, kind TEXT NOT NULL, content BLOB NOT NULL,
                PRIMARY KEY(event_id,position));
            """)
            self._memory_fts = False
            try:
                existing_fts = db.execute(
                    "SELECT sql FROM sqlite_master WHERE name='memory_fts' COLLATE NOCASE"
                ).fetchone()
                schema = """CREATE VIRTUAL TABLE memory_fts USING fts5(
                    workspace UNINDEXED, row_key UNINDEXED, job UNINDEXED,
                    progress, checkpoint, verdict UNINDEXED,
                    milestone UNINDEXED, checkpointable UNINDEXED)"""
                expected = "".join(schema.lower().split())
                found = "".join((existing_fts[0] or "").lower().split()) if existing_fts else ""
                legacy = expected[:-1] + ",tokenize='trigram')"
                if not existing_fts or found == legacy:
                    # Only replace the known disposable projection, atomically.
                    db.execute("BEGIN IMMEDIATE")
                    if existing_fts:
                        db.execute("DROP TABLE memory_fts")
                    db.execute(schema.replace("TABLE memory_fts", "TABLE IF NOT EXISTS memory_fts"))
                    db.commit()
                    self._memory_fts = True
                else:
                    self._memory_fts = found == expected
            except sqlite3.OperationalError:
                # Some bundled SQLite builds omit FTS5. The JSON state remains
                # fully functional and compaction.py has a lexical fallback.
                db.rollback()

    def connect(self):
        db = sqlite3.connect(self.db, timeout=8, isolation_level=None)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def load(self, db):
        row = db.execute("SELECT data FROM projects WHERE workspace=?", (self.key,)).fetchone()
        return json.loads(row[0]) if row else empty()

    @staticmethod
    def _memory_rows(s, workspace):
        rows = []
        for source, values in (("checkpoint", s.get("checkpoints", [])),
                               ("recent", s.get("recent_work", []))):
            for index, row in enumerate(values):
                if not isinstance(row, dict) or row.get("superseded_by"):
                    continue
                rows.append((workspace, compaction.row_key(source, index, row),
                             str(row.get("job", "")),
                             compaction.fts_text(str(row.get("progress", ""))),
                             compaction.fts_text(str(row.get("checkpoint", ""))),
                             str(row.get("verdict", "")),
                             "1" if row.get("milestone") else "0",
                             "0" if row.get("checkpointable") is False else "1"))
        return rows

    @staticmethod
    def _sync_memory_fts(db, s, key, *, check=False):
        rows = Store._memory_rows(s, key)
        db.execute("SAVEPOINT memory_index")
        try:
            if check and rows == db.execute(
                    "SELECT * FROM memory_fts WHERE workspace=? ORDER BY rowid", (key,)).fetchall():
                return True
            db.execute("DELETE FROM memory_fts WHERE workspace=?", (key,))
            if rows:
                db.executemany("""INSERT INTO memory_fts(
                    workspace,row_key,job,progress,checkpoint,verdict,milestone,checkpointable)
                    VALUES(?,?,?,?,?,?,?,?)""", rows)
            return True
        except sqlite3.Error:
            # Never commit a partially rebuilt index, or continue after a
            # disk error has rolled back the surrounding project transaction.
            db.execute("ROLLBACK TO memory_index")
            return False
        finally:
            db.execute("RELEASE memory_index")

    @contextmanager
    def update(self, *, connection=None):
        """Use a caller-owned transaction when pausing several projects together."""
        with (closing(self.connect()) if connection is None else nullcontext(connection)) as db:
            if connection is None:
                db.execute("BEGIN IMMEDIATE")
            s = self.load(db)
            original = s.copy()
            memory_upgrade.upgrade(self,db,s)
            # This connection is transient and removed before persistence. It
            # lets knowledge.prepare use the same SQLite transaction without
            # changing any public enqueue() signatures or saved JSON fields.
            s["_memory_db"] = db if self._memory_fts else None
            s["_memory_workspace"] = self.key
            s["_memory_path"] = self.path
            try:
                yield s
            finally:
                s.pop("_memory_db", None)
                s.pop("_memory_workspace", None)
                s.pop("_memory_path", None)
            events = s.pop("_events", [])
            outputs = s.pop("_outputs", [])
            batch = s.pop("_batch", None)
            if batch:
                token, pictures = batch
                db.executemany("INSERT INTO visual_batches VALUES(?,?,?,?)",
                               ((self.key,token,i,data) for i,data in enumerate(pictures)))
            expired = self._batches(original) - self._batches(s)
            if expired:
                db.executemany("DELETE FROM visual_batches WHERE workspace=? AND batch=?",
                               ((self.key,token) for token in expired))
            if s != original or events:
                if s.get("phase") != original.get("phase"):
                    s["updated"] = stamp()
                chat = urlsplit(s["chat"]).path.rstrip("/").split("/")[-1] if s["chat"] else None
                try:
                    db.execute("""INSERT INTO projects VALUES (?,?,?) ON CONFLICT(workspace)
                        DO UPDATE SET chat=excluded.chat, data=excluded.data""",
                               (self.key, chat, json.dumps(s, ensure_ascii=False)))
                except sqlite3.IntegrityError:
                    raise ValueError("该 Gemini 对话已绑定另一项目，请在 Gemini 新建专用对话。") from None
                if events:
                    for event in events:
                        row = db.execute("INSERT INTO events(workspace,at,job,author,message) VALUES(?,?,?,?,?)",
                                         (self.key, *event))
                        model = s.get("codex_model")
                        if model and (event[2]=="Codex" or
                                      (original["phase"]=="running" and event[2] in ("需检查","系统"))):
                            db.execute("INSERT INTO execution_models VALUES(?,?,?)",
                                       (row.lastrowid,model["name"],model["effort"]))
                    if outputs:
                        db.execute("INSERT INTO execution_outputs VALUES(?,?)",
                                   (row.lastrowid,json.dumps(outputs,ensure_ascii=False)))
                if self._memory_fts and any(s.get(k) != original.get(k) for k in knowledge.WORK_HISTORY):
                    self._sync_memory_fts(db, s, self.key)
            if connection is None:
                db.commit()

    @staticmethod
    def _batches(s):
        groups = [s.get("outgoing"), s.get("review_images")]
        groups.extend(item.get("workflow", {}).get("references") for item in s.get("queue", []))
        return {g["batch"] for g in groups if g}

    def pictures(self, group):
        with closing(self.connect()) as db:
            rows = dict(db.execute("SELECT position,content FROM visual_batches WHERE workspace=? AND batch=?",
                                   (self.key, group["batch"])))
        try:
            return [rows[i] for i in group["positions"]]
        except KeyError:
            raise ValueError("The preview changed. Reopen the image and try again.") from None

    def known_chat_turn(self, url, last):
        """Only leave drafts on a known, idle GCX conversation at its saved turn."""
        if not url or not last:
            return False
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM chats WHERE url=? AND last=? AND pending=0",
                              (url,last)).fetchone() is not None

    def chat_target(self, job):
        if not job:
            return "", ""
        with closing(self.connect()) as db:
            row = db.execute("SELECT url,last FROM chats WHERE workspace=? AND job=? AND pending=0",
                             (self.key,job)).fetchone()
        if not row:
            raise ValueError("This conversation changed. Start a new chat.")
        return row[0] or "",row[1]

    def startup_chat_target(self, job=""):
        """Match the UI's selected or most recent chat, never an older fallback."""
        with closing(self.connect()) as db:
            row=db.execute("""SELECT c.url,c.last,c.pending FROM events e
                JOIN chats c ON e.workspace=c.workspace AND e.job=c.job
                WHERE e.workspace=? AND (?='' OR e.job=?)
                ORDER BY e.id DESC LIMIT 1""",(self.key,job,job)).fetchone()
        if row and row[0] and row[1] and not row[2]:
            return row[0],row[1]

    def first_turn(self, job):
        with closing(self.connect()) as db:
            row=db.execute("SELECT home,url,query_id FROM first_turns WHERE workspace=? AND job=?",
                           (self.key,job)).fetchone()
        return FirstTurn(*row) if row else None

    def remember_first_turn(self, job, receipt):
        """Only the active unbound send can add evidence. Never advance its cursor here."""
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if receipt.chat and db.execute("""SELECT 1 FROM chats WHERE url=?
                    UNION ALL SELECT 1 FROM projects WHERE chat=?""",
                    (receipt.chat,receipt.chat.rsplit("/",1)[-1])).fetchone():
                raise ValueError("This conversation changed. Start a new chat.")
            saved=db.execute("""INSERT INTO first_turns(workspace,job,home,url,query_id)
                SELECT workspace,job,?,?,? FROM chats
                WHERE workspace=? AND job=? AND pending=1 AND url IS NULL
                ON CONFLICT(workspace,job) DO UPDATE SET url=excluded.url,query_id=excluded.query_id
                WHERE first_turns.home=excluded.home AND first_turns.url=''""",
                (receipt.home,receipt.chat,receipt.query_id,self.key,job))
            if saved.rowcount!=1:
                raise ValueError("This conversation changed. Review it before trying again.")
            db.commit()

    def begin_chat(self, job, text):
        """A plain message has no task, permission, plan or Codex session."""
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if not job:
                job = "chat-"+secrets.token_hex(8)
                db.execute("INSERT INTO chats(workspace,job) VALUES(?,?)",(self.key,job))
            row = db.execute("SELECT url,last,pending FROM chats WHERE workspace=? AND job=?",
                             (self.key,job)).fetchone()
            if not row or row[2]:
                raise ValueError("This conversation changed. Start a new chat.")
            db.execute("DELETE FROM first_turns WHERE workspace=? AND job=?",(self.key,job))
            db.execute("UPDATE chats SET pending=1 WHERE workspace=? AND job=?",(self.key,job))
            db.execute("INSERT INTO events(workspace,at,job,author,message) VALUES(?,?,?,?,?)",
                       (self.key,stamp(),job,"控制台",text))
            db.commit()
            return job,row[0] or "",row[1]

    def begin_chat_recheck(self, job, latest, *, retry=False):
        """A re-read or explicit pre-send retry uses only the stored question."""
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT url,last,pending FROM chats WHERE workspace=? AND job=?",
                             (self.key,job)).fetchone()
            event = db.execute("""SELECT id,author FROM events WHERE workspace=? AND job=?
                                  ORDER BY id DESC LIMIT 1""",(self.key,job)).fetchone()
            question = db.execute("""SELECT author,message,id FROM events WHERE workspace=? AND job=?
                                      AND author!='需检查' ORDER BY id DESC LIMIT 1""",(self.key,job)).fetchone()
            if (not row or row[2] or type(latest) is not int or event!=(latest,"需检查")
                    or not question or question[0]!="控制台"):
                raise ValueError("This conversation changed. Review it before trying again.")
            if retry:
                reason=""
                attempts=db.execute("""SELECT message,trace FROM events
                    LEFT JOIN chat_activity ON event_id=id
                    WHERE workspace=? AND job=? AND id>? ORDER BY id""",(self.key,job,question[2]))
                for message,trace in attempts:
                    reason=unsent_chat(json.loads(trace) if trace else [],message,reason)
                if not reason:
                    raise ValueError("This conversation changed. Review it before trying again.")
                db.execute("DELETE FROM first_turns WHERE workspace=? AND job=?",(self.key,job))
            db.execute("UPDATE chats SET pending=1 WHERE workspace=? AND job=?",(self.key,job))
            db.commit()
            return row[0] or "",row[1],question[1]

    def finish_chat(self, job, result=None, error="", *, trace=None):
        images=()
        text=""
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            if result:
                url,last,text = result[:3]
                if len(result)==4:
                    images=result[3]
                if db.execute("SELECT 1 FROM projects WHERE chat=?",(url.rsplit("/",1)[-1],)).fetchone():
                    raise ValueError("This conversation changed. Start a new chat.")
                receipt=db.execute("SELECT home,url FROM first_turns WHERE workspace=? AND job=?",
                                   (self.key,job)).fetchone()
                if receipt and (urlsplit(url).path.rsplit("/",1)[0]!=receipt[0]
                                or (receipt[1] and receipt[1]!=url)):
                    raise ValueError("This conversation changed. Start a new chat.")
                saved = db.execute("""UPDATE chats SET url=?,last=? WHERE workspace=? AND job=?
                                      AND (url IS NULL OR url=?) AND last!=?""",
                                   (url,last,self.key,job,url,last))
                if not last or saved.rowcount!=1:
                    raise ValueError("This conversation changed. Start a new chat.")
                db.execute("DELETE FROM first_turns WHERE workspace=? AND job=?",(self.key,job))
            changed = db.execute("UPDATE chats SET pending=0 WHERE workspace=? AND job=? AND pending=1",
                                 (self.key,job))
            if changed.rowcount!=1:
                raise ValueError("This conversation changed. Start a new chat.")
            author = "Gemini · 对话" if text or images else "需检查"
            if error in {"Chat stopped.","Gemini response stopped."} and not (text or images):
                author = "系统"
            event = db.execute("INSERT INTO events(workspace,at,job,author,message) VALUES(?,?,?,?,?)",
                               (self.key,stamp(),job,author,text if text or images else error))
            for index,(kind,data) in enumerate(images):
                db.execute("INSERT INTO chat_images VALUES(?,?,?,?)",(event.lastrowid,index,kind,data))
            if trace:
                db.execute("INSERT INTO chat_activity VALUES(?,?)",(event.lastrowid,json.dumps(trace)))
            db.commit()
            return event.lastrowid

    def recover_chats(self):
        with closing(self.connect()) as db:
            pending = db.execute("SELECT job FROM chats WHERE workspace=? AND pending=1",(self.key,)).fetchall()
        for (job,) in pending:
            self.finish_chat(job,error="Chat interrupted. Check Gemini. Nothing was resent.")

    def read(self):
        with closing(self.connect()) as db:
            return self.load(db)

    def withdraw_instruction(self, job, event_id):
        # Serialize with the router's claim, before the desktop send starts.
        # Keep the event ID occupied so a delayed second click cannot match a
        # later instruction with identical text. Never restore an old approval.
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            s = self.load(db)
            if not job or s["job"] != job or type(event_id) is not int:
                raise ValueError("This task changed. Check its current state before continuing.")
            pending = s.get("pending_instructions", [])
            rows = db.execute("""SELECT id,at,job,author,message FROM events
                WHERE workspace=? AND job=? AND author='用户指令' ORDER BY id DESC LIMIT ?""",
                (self.key, job, len(pending))).fetchall()
            ids = pending_instruction_ids(s, rows[::-1])
            if len(ids) != len(pending) or event_id not in ids:
                raise ValueError("This instruction is no longer pending and cannot be withdrawn.")
            text = pending.pop(ids.index(event_id))
            if not pending:
                s.pop("pending_instructions")
                s.pop("instruction_after", None)
            db.execute("UPDATE events SET author='系统', message='已撤回补充指令。' WHERE workspace=? AND job=? AND id=?",
                       (self.key, job, event_id))
            db.execute("UPDATE projects SET data=? WHERE workspace=?", (json.dumps(s, ensure_ascii=False), self.key))
            db.commit()
        return text

    def delete_thread(self, workspace, job, latest):
        """Remove only the confirmed revision of one local conversation."""
        changed = "This conversation changed. Review it before deleting."
        if not isinstance(job,str) or not job or type(latest) is not int:
            raise ValueError(changed)
        key = os.path.normcase(workspace)
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM projects WHERE workspace=?", (key,)).fetchone()
            last = db.execute("SELECT max(id) FROM events WHERE workspace=? AND job=?",
                              (key,job)).fetchone()[0]
            if not row or last!=latest:
                raise ValueError(changed)
            if db.execute("SELECT 1 FROM chats WHERE workspace=? AND job=? AND pending=1",
                          (key,job)).fetchone():
                raise ValueError("Finish or stop this task before deleting the conversation.")
            s = json.loads(row[0])
            knowledge.migrate(s)
            changed_memory = knowledge.remove_job(s,job)
            if changed_memory:
                db.execute("UPDATE projects SET data=? WHERE workspace=?", (json.dumps(s,ensure_ascii=False),key))
            target_state = s
            if s["job"]==job:
                if s["phase"] not in FINAL or queue_ready(s):
                    raise ValueError("Finish or stop this task before deleting the conversation.")
                idle = _idle_project(s)
                target_state = idle
                db.execute("UPDATE projects SET data=? WHERE workspace=?",
                           (json.dumps(idle,ensure_ascii=False),key))
                for token in self._batches(s) - self._batches(idle):
                    db.execute("DELETE FROM visual_batches WHERE workspace=? AND batch=?", (key,token))
            if self._memory_fts and changed_memory:
                self._sync_memory_fts(db, target_state, key)
            # Foreign keys also remove the corresponding model and output metadata.
            db.execute("DELETE FROM events WHERE workspace=? AND job=?", (key,job))
            db.execute("DELETE FROM chats WHERE workspace=? AND job=?", (key,job))
            db.commit()

    def clear_project_history(self, workspace, count, latest_job, latest):
        """Clear the confirmed sidebar history atomically, keeping project memory."""
        changed = "Project history changed. Review the chat count and try again."
        if (type(count) is not int or count < 1 or type(latest) is not int
                or not isinstance(latest_job,str) or not latest_job):
            raise ValueError(changed)
        key = os.path.normcase(workspace)
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT data FROM projects WHERE workspace=?", (key,)).fetchone()
            # Match the full sidebar scope, even when the webview only loaded one
            # page. The job also matters because SQLite can reuse a deleted id.
            newest = db.execute("""SELECT job,id FROM events WHERE workspace=? AND job!=''
                                   ORDER BY id DESC LIMIT 1""", (key,)).fetchone()
            total = db.execute("SELECT count(DISTINCT job) FROM events WHERE workspace=? AND job!=''",
                               (key,)).fetchone()[0]
            if not row or newest!=(latest_job,latest) or total!=count:
                raise ValueError(changed)
            s = json.loads(row[0])
            if (s["phase"] not in FINAL or s.get("queue") or
                    db.execute("SELECT 1 FROM chats WHERE workspace=? AND pending=1", (key,)).fetchone()):
                raise ValueError("Finish or stop active chats and tasks and empty the queue before clearing history.")
            # No per-job memory removal here. Shared summaries outlive the transcript.
            idle = _idle_project(s)
            db.execute("UPDATE projects SET data=? WHERE workspace=?",
                       (json.dumps(idle,ensure_ascii=False),key))
            db.execute("DELETE FROM visual_batches WHERE workspace=?", (key,))
            db.execute("DELETE FROM events WHERE workspace=? AND job!=''", (key,))
            db.execute("DELETE FROM chats WHERE workspace=?", (key,))
            db.commit()

    def output_snapshots(self, job):
        with closing(self.connect()) as db:
            rows = db.execute("""SELECT event_id,files FROM execution_outputs
                JOIN events ON events.id=event_id WHERE workspace=? AND job=?""",(self.key,job))
            return {event_id:json.loads(files) for event_id,files in rows}

    def read_projects(self, projects):
        """Take a single SQLite snapshot of only the open projects in this console."""
        keys = tuple(projects)
        if not keys:
            return {}
        params = ",".join("?" for _ in keys)
        with closing(self.connect()) as db:
            rows = db.execute(f"SELECT workspace,data FROM projects WHERE workspace IN ({params})",keys)
            return {key:json.loads(raw) for key,raw in rows}

    def events(self, count=50, *, with_models=False, job=None, before=None, include_from=None):
        """Limit the view, never delete older turns or their attachments on append."""
        query = "SELECT id,at,job,author,message FROM events"
        if with_models:
            query = """SELECT id,at,job,author,COALESCE(chat_layouts.body,message),model,effort,trace,
                (SELECT count(*) FROM chat_images WHERE event_id=events.id) FROM events
                LEFT JOIN execution_models ON execution_models.event_id=id
                LEFT JOIN chat_layouts ON chat_layouts.event_id=id
                LEFT JOIN chat_activity ON chat_activity.event_id=id"""
        query += " WHERE workspace=?"
        params = [self.key]
        if job is not None:
            query += " AND job=?"
            params.append(job)
        if before is not None:
            query += " AND id<?"
            params.append(before)
        # Once the user expands history, keep the first loaded event in view
        # as live replies arrive. One extra row tells the UI if there is more.
        limit = "?"
        params.append(count)
        if include_from is not None:
            limit = "max(?,(SELECT count(*)+1 FROM events WHERE workspace=? AND id>=?))"
            params.extend((self.key,include_from))
        with closing(self.connect()) as db:
            return db.execute(query+" ORDER BY id DESC LIMIT "+limit,params).fetchall()[::-1]

    def chat_images(self, job, focus, limit, budget):
        """Keep large attachments off the state polling path. Load complete turns only."""
        with closing(self.connect()) as db:
            rows=db.execute("""SELECT e.id, count(*),sum(length(i.content)) FROM events e
                JOIN chat_images i ON i.event_id=e.id WHERE e.workspace=? AND e.job=?
                GROUP BY e.id ORDER BY e.id=? DESC,e.id DESC""",(self.key,job,focus)).fetchall()
            for event,count,size in rows:
                if count>limit or size>budget:
                    continue
                limit-=count
                budget-=size
                yield from db.execute("""SELECT i.event_id,i.position,i.kind,i.content FROM chat_images i
                    JOIN events e ON i.event_id=e.id WHERE e.workspace=? AND e.job=? AND e.id=?
                    ORDER BY i.position""",(self.key,job,event))

    def recent_projects(self, limit=24):
        """Return the workspace list without loading other projects' messages."""
        with closing(self.connect()) as db:
            return db.execute("""
                SELECT workspace, COALESCE(json_extract(data,'$.display_path'),workspace)
                FROM projects ORDER BY workspace=? DESC,
                json_extract(data,'$.opened_at') DESC, rowid DESC LIMIT ?
            """, (self.key, limit)).fetchall()

    def sidebar_chats(self):
        """Index ordinary Gemini chats independently of the recent-project and event limits."""
        # Both lookups use by_thread. Do not load replies, Gemini URLs, attachments
        # or work context into the cross-project list.
        with closing(self.connect()) as db:
            rows = db.execute("""
                SELECT COALESCE(json_extract(p.data,'$.display_path'),p.workspace),
                       c.job,c.pending,first.id,last.id,last.at,
                       CASE WHEN first.author='控制台' THEN substr(first.message,1,80) ELSE '' END
                FROM chats c JOIN projects p ON p.workspace=c.workspace
                JOIN events first ON first.id=(SELECT min(id) FROM events
                    WHERE workspace=c.workspace AND job=c.job)
                JOIN events last ON last.id=(SELECT max(id) FROM events
                    WHERE workspace=c.workspace AND job=c.job)
                WHERE c.job GLOB 'chat-*' ORDER BY last.id DESC""")
            return [dict(path=path,job=job,pending=bool(pending),first=first,latest=latest,at=at,
                         title=" ".join(title.split())) for path,job,pending,first,latest,at,title in rows]

    def has_chat(self, workspace, job):
        """Only a saved chat may navigate outside the recent projects list."""
        if not isinstance(job,str) or not job.startswith("chat-"):
            return False
        with closing(self.connect()) as db:
            return db.execute("SELECT 1 FROM chats WHERE workspace=? AND job=?",
                              (os.path.normcase(workspace),job)).fetchone() is not None

    def sidebar_threads(self, paths):
        """Only short task titles for the rail. Never use a reply or report as a title."""
        keys = {os.path.normcase(path):path for path in paths}
        if not keys:
            return {}
        params = ",".join("?" for _ in keys)
        authors = tuple(SOURCES.values())
        sources = ",".join("?" for _ in authors)
        # Older GCX releases may have trimmed the initial user event.
        # Keep the row navigable in that case, with a generic title.
        with closing(self.connect()) as db:
            rows = db.execute(f"""
                WITH jobs AS (
                    SELECT workspace,job,min(id) AS first_id,max(id) AS last_id
                    FROM events WHERE workspace IN ({params}) AND job!=''
                    GROUP BY workspace,job
                ), ranked AS (
                    SELECT *, count(*) OVER (PARTITION BY workspace) AS total,
                        sum(job NOT GLOB 'chat-*') OVER (PARTITION BY workspace) AS tasks,
                        row_number() OVER (PARTITION BY workspace,job GLOB 'chat-*' ORDER BY last_id DESC) AS position
                    FROM jobs
                )
                SELECT r.workspace,r.job,r.total,r.tasks,r.last_id,
                       CASE WHEN e.author IN ({sources}) THEN substr(e.message,1,80) ELSE '' END
                FROM ranked r JOIN events e ON e.id=r.first_id
                WHERE r.position=1 OR (r.position<=3 AND r.job NOT GLOB 'chat-*') ORDER BY r.last_id DESC
            """, (*keys,*authors)).fetchall()
        result = {}
        for key,job,count,tasks,latest,title in rows:
            # The project-wide clear confirmation still covers both kinds of history.
            info = result.setdefault(keys[key], dict(count=count,workCount=tasks,items=[],
                                                      newest=dict(job=job,latest=latest)))
            if not job.startswith("chat-"):
                info["items"].append(dict(job=job,latest=latest,title=" ".join(title.split())))
        return result

    def link(self, message):
        with self.update() as s:
            s["link"] = message

    def status(self):
        from .instance import is_open
        s = self.read()
        opened = is_open(self)
        return dict(workspace=self.path, state="已暂停" if s["paused"] else LABELS[s["phase"]],
                    proposal_tag=s.get("tag") if s["phase"]=="question" and s.get("proposal") else None,
                    console_open=opened, link=s.get("link","未连接") if opened else "控制台未打开",
                    bound=bool(s["chat"]), permission=permission(s), model=s.get("gemini_model",DEFAULT_MODEL),
                    execution=s.get("execution"),requested_codex=s.get("requested_codex"),codex_model=s.get("codex_model"),
                    task_mode=s.get("task_mode",False), **{k:s[k] for k in (
                        "job", "goal", "source", "phase", "step", "paused", "session",
                        "detail", "summary", "updated")})
