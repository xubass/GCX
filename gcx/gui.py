"""GCX desktop controller. Browser content only sees the selected project's view."""
from __future__ import annotations

import os
import secrets
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path

from .adapters import ChatCancel, ChatMatchRequired, Codex, DATA, DEFAULT_MODEL, Desktop, NotSubmitted, ROOT, StoppedReply, check_chat_model, require_task
from .adapters import (GeminiBusy, NOT_TASK, SAVED_CHAT_MISSING, TASK_ATTACHMENTS, TASK_DRAFT,
                       USAGE_OPEN, task_chat_url, transient_desktop_error)
from .codex_model import cli_default, session_model
from .execution import model_catalog
from .instance import ProjectLock
from .maintenance import Maintenance
from . import installation, knowledge, onboarding, progress, rules, storage, updater, vision, viewports
from .outputs import MAX_FILES, open_output, original_prompt, public_result, task_files
from .presentation import as_events, english
from .previews import task_images
from .router import (Router, MAX_STEPS, can_recheck, can_submit_report, check_instruction_size,
                     interpret, pending_report_draft, recheck, step_limit, submit_report, task_prompt)
from .scheduler import Scheduler
from .shell import main_loop
from .usage import UsageMonitor
from .state import (FINAL, HISTORY_PAGE, STEERABLE, WITHDRAW_SECONDS, Store, add_instruction, can_steer, clean, control,
                    enqueue, pending_instruction_ids, permission, queue_followup, queue_ready, start_next, stamp)


def project_name(path):
    return Path(path).name or Path(path).drive or str(path)


RECONNECT_FAILED = "Gemini could not reconnect. Your task is saved. Check Gemini and reconnect."
REPLY_DISCONNECTED = "Gemini is not responding. GCX kept the original request. Reconnect to continue reading."
WATCH_INTERVAL = 5


class Project:
    """All mutable task state belongs to this workspace, never to the selected tab."""
    def __init__(self, store, scheduler, emit, automatic, selected=lambda:True):
        self.store, self.scheduler, self.emit = store, scheduler, emit
        self.automatic = automatic
        self.selected = selected
        self.lock = ProjectLock(store)
        self.router = Router(store, None, Codex(store.path))
        self.name = project_name(store.path)
        self.pending = self.candidate = self.operation = None
        self.linked = self.importing = self.verified = False
        self.progress_hint = self.progress_preview = None
        self.progress_read = None
        self.sync_read = self.synced_job = None
        self.restore = False
        self.await_status = 0
        self.started = False
        self.connect_step = self.error = ""
        self.connect_request = None
        self.note = "Disconnected"
        self.stop = threading.Event()
        self.chat_stop = ChatCancel()
        self.chat_started = 0
        self.chat_trace = ()
        self.chat_turn = None
        self.chat_match = None
        self.history_from = self.history_before = None
        self.history_thread = ""
        self.chat_history_limit = HISTORY_PAGE
        self.chat_stage = ""
        self.chat_preview = ""
        self.chat_mode = False
        self.next_tick = 0
        self.poll_key = None
        self.disconnected_by_user = False
        self.watch_reason = ""
        self.next_watch = 0
        self.recheck_after_connect = None
        self.reset_recovery()
        self.model_key = self.model_lookup = None
        self.model_retry = 0

    def open(self):
        if not self.lock.acquire():
            raise ValueError("GCX is already open for this project. Switch to its window.")
        try:
            self.lock.mark("open")
            self.router.recover()
            self.store.recover_chats()
            self.chat_mode = self.store.read().get("preferred_mode")=="chat"
            self.store.link("未连接")
        except Exception:
            self.lock.close()
            raise

    def defer(self, kind, operation, *args):
        # Do not enqueue into the desktop executor until the current Gemini
        # response has been consumed. A queued connection can still be cancelled.
        self.operation = partial(operation, *args)
        self.pending = (kind, None)

    def reset_recovery(self):
        self.busy_until = self.retry_at = self.recovery_attempt = 0
        self.recovery_reason = ""

    def watch_after_failure(self, action, exc):
        """After active retries, yield the desktop and watch for a safe return."""
        if (action not in {"tick","reconnect"} or self.disconnected_by_user or not self.automatic()
                or self.chat_mode or self.router.desktop is None):
            return
        state = self.store.read()
        if not state.get("task_mode") or not task_chat_url(state["chat"]) or not state["last"]:
            return
        reason = str(exc)
        if reason in (TASK_DRAFT,TASK_ATTACHMENTS):
            self.watch_reason = "attachments" if reason==TASK_ATTACHMENTS else "draft"
        elif reason in (SAVED_CHAT_MISSING,NOT_TASK,USAGE_OPEN,"请在 Gemini 切回本项目绑定的对话。",
                         "请切回项目绑定的 Gemini 会话。","已切换会话，未接收消息。"):
            self.watch_reason = "chat"
        elif isinstance(exc,GeminiBusy) or transient_desktop_error(exc):
            self.watch_reason = "connection"
        else:
            return
        self.next_watch = time.monotonic()+WATCH_INTERVAL

    def can_watch(self, state):
        return bool(self.watch_reason and self.automatic() and self.selected() and not self.disconnected_by_user
                and not self.scheduler.stopping
                and not self.linked and not self.chat_mode and not self.pending and not self.importing
                and not self.candidate and not self.chat_turn and not state["paused"]
                and state.get("task_mode") and task_chat_url(state["chat"]) and state["last"])

    def same_watch(self, state):
        live = self.store.read()
        return self.can_watch(live) and all(live.get(k)==state.get(k) for k in ("job","phase","chat","last","tag"))

    def check_saved(self, state):
        # Two separate samples, with the desktop lease released between
        # them, keep a transient new-chat frame from causing a navigation.
        def restore(source):
            if self.watch_reason==source and self.same_watch(state):
                return self.router.desktop.restore_idle(state["chat"],source)
        return self.router.observe_saved(state,restore)

    def finish_watch(self, state, future):
        self.next_watch = time.monotonic()+WATCH_INTERVAL
        if not self.same_watch(state):
            return
        if future.exception() is not None:
            self.watch_reason = "connection"
            return
        try:
            reason, view = future.result()
            if reason:
                if reason in ("home","usage") and self.watch_reason!=reason:
                    self.next_watch = time.monotonic()+1
                self.watch_reason = reason
                return
            self.connect(view)
            self.stop.clear()
        except (RuntimeError, ValueError, OSError):
            self.watch_reason = "connection"

    def recover_connection(self, action, exc):
        """Reattach an observer, never replay a message, probe or Codex call."""
        if self.stop.is_set() or self.disconnected_by_user or not self.automatic():
            return False
        busy = isinstance(exc, GeminiBusy)
        if not busy and not transient_desktop_error(exc):
            return False
        s = self.store.read()
        # New-project connection may only restart before preparing its probe.
        opening = action=="autoConnect" and self.connect_step in {"open","new"}
        if not opening and (action not in {"tick","reconnect"} or not s["chat"]):
            return False
        idle = action=="tick" and s["phase"] in FINAL
        if action=="tick":
            if not self.linked:
                return False
            if idle:
                if not s.get("task_mode") or not task_chat_url(s["chat"]):
                    return False
            elif s["phase"] not in {"queued","report","waiting"}:
                return False
        if s["paused"] or (self.chat_mode and s["phase"] in FINAL):
            return False
        now = time.monotonic()
        # A busy client in another project must not keep the shared worker.
        self.busy_until = self.busy_until or now + (45 if busy else 90)
        if now>=self.busy_until or self.recovery_attempt>=8:
            return False
        self.recovery_attempt += 1
        reading = s["phase"]=="waiting" or bool(self.recheck_after_connect)
        self.recovery_reason = "busy" if busy else "reply" if reading else "connection"
        if idle:
            self.recovery_reason = "idle"
        self.error = ""
        self.note = ("Waiting for Gemini to finish the previous task." if busy else "Reconnecting to Gemini…")
        self.store.link(self.note)
        delay = (1,2,4,8,12,15,15,15)[self.recovery_attempt-1]
        self.retry_at = self.next_tick = now + delay
        if opening:
            self.defer("autoConnect",self.auto_connect)
        elif action=="reconnect":
            self.defer("reconnect",self.reconnect,s["chat"])
        else:
            # Leave idle retries to the scheduler's selected-project scan.
            # A transient read error alone must never navigate a live client.
            if not idle:
                self.restore = True
            self.router.seen = None
        return True

    def tick(self, chat, admitted):
        if self.stop.is_set():
            return "已断开"
        if self.recovery_reason=="idle" and not self.restore:
            self.restore = self._desktop().exited()
        if self.restore:
            view = self.reconnect(chat)
            if self.stop.is_set():
                return "已断开"
            if not view or view["chat"]!=chat:
                raise RuntimeError("Open the saved project chat in Gemini and retry.")
            self.restore = False
            if self.recovery_reason=="idle":
                # As on startup, skip commands already present at reconnection.
                # Resume normal polling only after this read-only handshake.
                self.router.bind(view)
                return "已连接"
        result = self.router.tick(self.stop, desktop_only=True, admitted=admitted)
        if result=="Gemini 正在回答" and not self.await_status:
            state = self.store.read()
            if (state["phase"] in {"queued","report"} and state["job"]==admitted
                    and not state["paused"]):
                raise GeminiBusy()
        return result

    def suspend_idle_retry(self, selected):
        """Release an inactive observer. Selecting Work again can reconnect it."""
        if self.recovery_reason!="idle" or self.pending or (selected and not self.chat_mode):
            return False
        if self.store.read()["phase"] not in FINAL:
            return False
        self.reset_recovery()
        self.started = selected
        self.linked = self.verified = False
        self.note = "Disconnected"
        self.store.link("未连接")
        return True

    def startup(self, *, open_chat=False):
        """Connect once per project activation. A manual disconnect stays in effect."""
        self.started = True
        state = self.store.read()
        if self.chat_mode and state["phase"] in FINAL and not state.get("queue"):
            if open_chat and not self.pending and not self.chat_turn:
                self.chat_stop.clear()
                self.defer("connectChat",self.startup_chat)
            return
        if state["chat"]:
            self.handle(dict(cmd="reconnect",path=self.store.path))
            if open_chat and state.get("task_mode"):
                self.connect_request = dict(idle_only=True)
        elif state["phase"] in FINAL | {"queued"}:
            self.handle(dict(cmd="autoConnect",path=self.store.path,job=state["job"],phase=state["phase"]))
        else:
            self.error = "Open the previously linked chat in Gemini to resume the current task."

    def execution_model(self, s, pool):
        """Look up a running step off the UI thread. Never reuse another step's result."""
        running = s["phase"]=="running"
        failed = s["phase"]=="error" and s["detail"].startswith("/cx 调用失败")
        if s.get("codex_model") or not (running or failed or s.get("session")):
            return s.get("codex_model")
        key = (s["job"], s["step"], s.get("session"), running, failed)
        now = time.monotonic()
        if self.model_key==key:
            if not self.model_lookup.done():
                return None
            model = None if self.model_lookup.exception() else self.model_lookup.result()
            if model or now < self.model_retry:
                return model
        elif self.model_lookup:
            self.model_lookup.cancel()
        start = s.get("codex_started",s.get("updated")) if running or failed else ""
        if failed and not s.get("codex_started"):
            # Older /cx errors have no returned thread ID. Use the recorded
            # dispatch interval, never the most recent thread for a directory.
            start = next((at for _,at,job,who,text in reversed(self.store.events(-1,job=s["job"]))
                          if job==s["job"] and who=="系统" and text.startswith(f"第 {s['step']} 步已交给 /cx")), "")
            if not start:
                return None
        prompt = task_prompt(s) if start and not s.get("session") and s.get("request") and s.get("mode") else ""
        def lookup():
            original = ""
            if failed and prompt and s.get("mode")=="workspace-write":
                original = original_prompt(self.store.path,s["goal"],s["request"],start,s["updated"])
            return session_model(self.store.path,s.get("session"),started=start,
                                 prompt=original or prompt,ended=s["updated"] if failed else "")
        self.model_lookup = pool.submit(lookup)
        self.model_key, self.model_retry = key, now+(3 if running else 60)
        return None

    def snapshot(self, s, model=None):
        rows = self.store.events(HISTORY_PAGE+1,with_models=True,include_from=self.history_from)
        more = len(rows)>HISTORY_PAGE and (self.history_from is None or rows[0][0]<self.history_from)
        if more:
            rows = rows[1:]
        self.history_before = rows[0][0] if more else None
        if more:
            # A single long conversation can fill the page. A sidebar link
            # from another project must still open the requested thread.
            focus = {self.history_thread}
            if s["phase"] not in FINAL or can_recheck(s) or can_submit_report(s):
                focus.add(s["job"])
            # Keep a linked thread visible even if a later page ends halfway
            # through it. Only merge events older than the contiguous window.
            missing = focus - {row[2] for row in rows[-HISTORY_PAGE:]} - {""}
            if self.history_thread.startswith("chat-"):
                # The latest page may contain just the last reply of a chat.
                # Page that conversation without loading unrelated project events.
                missing.add(self.history_thread)
            for job in missing:
                limit = self.chat_history_limit if job.startswith("chat-") else HISTORY_PAGE
                linked = self.store.events(limit,with_models=True,job=job)
                rows.extend(row for row in linked if row[0]<self.history_before)
            if missing:
                rows.sort(key=lambda row:row[0])
        records = list(as_events(rows))
        started = s.get("task_started") or next((e["at"] for e in records if e["job"]==s["job"]), "")
        failed = s["phase"]=="error" and s["detail"].startswith("/cx 调用失败")
        if model and s["phase"]!="running" and (failed or s.get("payload_source")=="codex"):
            # The last session ID is also available in projects from older GCX releases.
            role = "issue" if failed else "codex"
            last = next((e for e in reversed(records) if e["job"]==s["job"] and e["role"]==role),None)
            if last:
                last.setdefault("codexModel",model)
        busy = self.pending[0] if self.pending and self.pending[0] not in {"tick","codex"} else ""
        return dict(path=self.store.path,name=self.name,events=records,historyBefore=self.history_before,
                    planning=s.get("planning",False),proposal=s["phase"]=="question" and bool(s.get("proposal")),
                    visual=s.get("visual",False),
                    visualBatch=s.get("review_images",{}).get("batch"),
                    sendingPictures=s["phase"]=="sending" and bool(s.get("outgoing")),
                    inputMode="chat" if self.chat_mode else "work",
                    chatLinked=self.scheduler.chat_linked or self.chat_stage=="wait",
                    chatLiveModel=self.scheduler.live_chat_model,
                    chatModel=s.get("chat_model",""),
                    chatPending=self.chat_turn[0] if self.chat_turn else "",chatStage=self.chat_stage,
                    chatMatch=self.chat_match[0] if self.chat_match else None,
                    chatReading=bool(self.chat_turn and self.chat_turn[4]),
                    chatPreview=self.chat_preview,chatStarted=self.chat_started,chatTrace=self.chat_trace,
                    chatStopping=bool(self.chat_turn and self.chat_stop.is_set()),
                    linked=self.linked,connection=self.note,chat=s.get("title",""),savedChat=bool(s["chat"]),
                    busy=busy,connectStep=self.connect_step,verified=self.verified,
                    taskMode=self.linked and s.get("task_mode",False),model=s.get("gemini_model",DEFAULT_MODEL),
                    preferredModel=s.get("preferred_model",DEFAULT_MODEL),
                    execution=s.get("execution"),preferredExecution=s.get("preferred_execution"),
                    requestedCodex=s.get("requested_codex"),
                    importing=self.importing, error=self.error,
                    syncProgress=s.get("sync_progress",False), memoryEnabled=s.get("use_memory",True),
                    ruleBridge=s.get("rule_bridge",True), ruleFiles=rules.files(self.store.path),
                    progressHint=self.progress_hint if not self.chat_mode and s["phase"] in FINAL else None,
                    previewAvailable=bool(self.router.local_preview(s)),
                    maxSteps=step_limit(s) if s["phase"] not in FINAL else MAX_STEPS,
                    active=s["phase"] not in FINAL,permission=permission(s),
                    phaseSince=(s.get("codex_started") if s["phase"]=="running" else None) or s.get("updated",""),
                    taskSince=started,codexModel=model,
                    confirming=bool(s.get("confirm_until")), canRecheck=can_recheck(s),
                    canSubmitReport=can_submit_report(s),
                    rechecking=bool(s.get("rechecking")),
                    recovering=bool(self.recovery_reason), recoveryReason=self.recovery_reason,
                    watchReason=self.watch_reason if self.can_watch(s) else "",
                    recoveryAttempt=self.recovery_attempt,
                    canSteer=can_steer(s), pendingInstructions=len(s.get("pending_instructions", [])),
                    pendingInstructionIds=pending_instruction_ids(s, rows),
                    queue=[{k:v for k,v in item.items() if k!="workflow"} for item in s.get("queue",[])],
                    queueReady=queue_ready(s),payloadSource=s.get("payload_source",""),
                    **{key:s.get(key) for key in ("job","phase","goal","paused","step","session",
                                                  "cancel_after","request","tag","source")})

    def check_task(self, args, s):
        if args.get("job") != s["job"] or args.get("phase") != s["phase"]:
            raise ValueError("This task changed. Check its current state before continuing.")

    def disconnect(self):
        self.stop.set()
        self.disconnected_by_user = True
        self.watch_reason = ""
        self.recheck_after_connect = None
        self.reset_recovery()
        self.await_status = 0
        self.release_window()
        self.linked = self.verified = False
        self.candidate = None
        self.error = ""
        self.note = "Disconnected"
        self.store.link("已断开")

    def release_window(self):
        self.scheduler.release_window(self.router.desktop)

    def handle(self, args):
        cmd = args["cmd"]
        if args.get("path") != self.store.path:
            raise ValueError("The selected project changed. Please check the folder.")
        if cmd=="setProgressSync":
            with self.store.update() as s:
                if type(args.get("enabled")) is not bool or not s.get("use_memory",True):
                    raise ValueError(progress.STALE)
                s["sync_progress"] = args["enabled"]
                if not args["enabled"]:
                    knowledge.revoke_auto_progress(s)
            self.progress_hint = None
            return
        if cmd=="setRuleBridge":
            with self.store.update() as s:
                if type(args.get("enabled")) is not bool:
                    raise ValueError("Choose whether to bridge project rules.")
                s["rule_bridge"] = args["enabled"]
            return
        if cmd=="confirmVisual":
            # The previous UI promised to keep even the receipt local until
            # approval. Honor that once, including interrupted manual previews.
            with self.store.update() as s:
                self.check_task(args,s)
                if (self.chat_mode or s["phase"]!="visual" or s["paused"] or not s.get("payload")
                        or s.get("payload_source") not in ("codex","manual") or not s.get("tag")
                        or args.get("tag")!=s["tag"] or args.get("batch")!=s.get("review_images",{}).get("batch")
                        or args.get("positions")!=[] or args.get("images",[])!=[]):
                    raise ValueError(vision.STALE)
                s.pop("review_images",None)
                s.pop("visual_note",None)
                s["phase"]="report"
            self.next_tick=0
            return
        if cmd=="loadOlder":
            before=args.get("before")
            if type(before) is int and before==self.history_before:
                older=self.store.events(HISTORY_PAGE,before=before)
                if older:
                    self.history_from=older[0][0]
                self.history_before=None
            return
        if cmd=="loadChatHistory":
            thread=args.get("thread")
            if not self.store.has_chat(self.store.path,thread):
                raise ValueError("This conversation changed. Review it before trying again.")
            if self.history_thread!=thread:
                self.history_thread=thread
                self.chat_history_limit=HISTORY_PAGE
            self.chat_history_limit+=HISTORY_PAGE
            return
        if cmd=="setMode":
            mode=args.get("mode")
            if mode not in ("chat","work"):
                raise ValueError("Unknown action.")
            with self.store.update() as state:
                state["preferred_mode"]=mode
            self.chat_mode=mode=="chat"
            if self.chat_mode:
                self.scheduler.next_chat_check=0
            if (not self.chat_mode and self.automatic() and self.started and not self.pending
                    and not self.linked and not self.disconnected_by_user and not self.stop.is_set()):
                self.startup()
            return
        if cmd=="setChatModel":
            if not self.chat_mode:
                raise ValueError("This conversation changed. Review it before trying again.")
            model=check_chat_model(args.get("chatModel"))
            with self.store.update() as state:
                state["chat_model"]=model
            return
        if cmd=="connectChat":
            thread=args.get("thread","")
            if not self.chat_mode or self.chat_turn or self.pending or not isinstance(thread,str):
                raise ValueError("Wait for the current connection check to finish.")
            target,last=self.store.chat_target(thread)
            self.started=True
            self.chat_stop.clear()
            self.defer("connectChat",self.connect_chat,target,last)
            return
        if cmd in {"chatSubmit","recheckChat","retryChat"}:
            thread=args.get("thread","")
            if not self.chat_mode or self.chat_turn or not isinstance(thread,str):
                raise ValueError("This conversation changed. Start a new chat.")
            reread=cmd=="recheckChat"
            confirmed=None
            if "match" in args:
                if not reread or not self.chat_match:
                    raise ValueError("This conversation changed. Review it before trying again.")
                match,confirmed=self.chat_match
                if (thread!=match["thread"] or args.get("latest")!=match["latest"]
                        or args["match"]!=match["token"]):
                    raise ValueError("This conversation changed. Review it before trying again.")
            if reread or cmd=="retryChat":
                model="" if reread else check_chat_model(self.store.read().get("chat_model",""))
                job=thread
                target,last,text=self.store.begin_chat_recheck(job,args.get("latest"),retry=not reread)
            else:
                model=check_chat_model(args["chatModel"] if "chatModel" in args else self.store.read().get("chat_model",""))
                text=clean(args["text"])
                job,target,last=self.store.begin_chat(thread,text)
            self.chat_stop=ChatCancel()
            self.chat_started=time.time_ns()//1_000_000
            self.chat_clock=time.monotonic()
            self.chat_trace=(("queued",0),)
            self.chat_stage="queued"
            self.chat_preview=""
            self.chat_match=None
            self.chat_turn=(job,target,last,text,reread,model,confirmed)
            if cmd=="chatSubmit":
                self.emit("chatSubmitted",path=self.store.path,thread=job,text=args["text"])
            return
        if cmd=="stopChat":
            if (self.chat_turn and self.chat_turn[0]==args.get("thread")
                    and args.get("started",self.chat_started)==self.chat_started):
                self.chat_stop.manual=True
                self.chat_stop.set()
                if not self.scheduler.chat_active or self.scheduler.chat_active[0] is not self:
                    self._chat_error("Chat stopped.")
                    self._clear_chat()
            return
        if self.chat_mode and cmd in {"submit","queue","steer","withdrawInstruction","reply","approve","startNext","submitReport"}:
            raise ValueError("Switch to Work to manage tasks.")
        if cmd=="withdrawInstruction":
            text = self.store.withdraw_instruction(args.get("job"), args.get("id"))
            self.emit("instructionWithdrawn", path=self.store.path, job=args["job"], id=args["id"], text=text)
            return
        if cmd=="stopConnect" and (self.recovery_reason or self.watch_reason) and not (self.pending and self.pending[0] in {"autoConnect","reconnect"}):
            self.disconnect()
            return
        if self.pending and self.pending[0] in {"autoConnect","reconnect"}:
            if cmd=="stopConnect":
                self.disconnected_by_user = True
                self.recheck_after_connect = None
                self.stop.set()
                self.connect_step="stopping"
                return
            if cmd not in {"submit","queue","steer","unqueue","cancel","pause","resume","clearError"}:
                raise ValueError("Wait for the current connection check to finish.")
        if cmd == "stopConnect":
            return
        if cmd=="submitReport":
            if self.candidate or self.importing or (self.pending and self.pending[0]!="tick"):
                raise ValueError("Wait for the current connection check to finish.")
            with self.store.update() as s:
                self.check_task(args,s)
                if not task_chat_url(s["chat"]):
                    raise ValueError("Open the saved project chat in Gemini and retry.")
                submit_report(s,args["job"],args.get("tag"))
            if not self.linked and not self.pending:
                self.handle(dict(cmd="reconnect",path=self.store.path))
            self.next_tick=0
            return
        if cmd=="recheck":
            if not self.linked or self.stop.is_set():
                s = self.store.read()
                self.check_task(args,s)
                if (not can_recheck(s) or args.get("tag")!=s.get("tag")
                        or not task_chat_url(s["chat"]) or not s.get("task_mode")):
                    raise ValueError("Reconnect Gemini to continue.")
                self.handle(dict(cmd="reconnect",path=self.store.path))
                self.recheck_after_connect = (s["job"],s["tag"],s["chat"])
                return
            with self.store.update() as s:
                self.check_task(args,s)
                recheck(s,args["job"],args.get("tag"))
            self.next_tick = 0
            return
        if cmd in {"submit","queue","steer","unqueue","startNext","reply","approve","pause","resume","cancel"}:
            if cmd in ("submit","queue"):
                pictures=vision.references(args.get("images",[]))
            with self.store.update() as s:
                # A phase change during typing cannot turn a follow-up into
                # an answer or into permission to edit the current project.
                if cmd=="unqueue":
                    s["queue"]=[item for item in s.get("queue",[]) if item["id"]!=args.get("id")]
                    if not s["queue"]:
                        s.pop("queue_after",None)
                    return
                if cmd=="steer":
                    # A task may advance from planning to execution while the
                    # message travels. Never redirect a note to a new task.
                    if not s["job"] or args.get("job")!=s["job"] or args.get("phase") not in STEERABLE:
                        raise ValueError("This task changed. Check its current state before continuing.")
                elif cmd=="queue" and args.get("job")==s["job"]:
                    if s["phase"] in {"error","cancelled"} and not s.get("queue"):
                        self.check_task(args,s)
                elif cmd=="pause" and args.get("job")==s["job"] and queue_ready(s):
                    # The worker finished between pressing Pause and handling it.
                    control(s,"pause",expected=args["job"])
                    return
                else:
                    self.check_task(args,s)
                if cmd=="steer":
                    add_instruction(s,args.get("text"))
                    s["instruction_after"] = time.time() + WITHDRAW_SECONDS
                elif cmd in {"queue","submit"}:
                    model = args.get("model",DEFAULT_MODEL)
                    execution = args.get("execution")
                    access = args.get("permission","ask")
                    # Only planning needs a client capable of displaying acceptance criteria.
                    capable = args.get("collaborate") is True
                    workflow = dict(planning=capable or s.get("autoplan",False),
                                    visual=args.get("visual") is True and access!="read")
                    if "externalProgress" in args:
                        item = self.progress_preview
                        if not item or item["id"]!=args["externalProgress"] or item["id"] in s.get("progress_used",[]):
                            raise ValueError(progress.STALE)
                        workflow["external_progress"] = item
                    if workflow["visual"]:
                        workflow["visual_target"]=viewports.validate(args.get("visualTarget","auto"))
                    if pictures:
                        workflow["references"]=vision.batch(s,pictures,["参考图 "+str(i+1) for i in range(len(pictures))])
                    if cmd=="queue":
                        queue_followup(s,args["text"],access,model=model,execution=execution,workflow=workflow)
                    else:
                        enqueue(s,args["text"],"console",access=access,model=model,execution=execution,workflow=workflow)
                    if "externalProgress" in args and s.get("external_progress"):
                        check_instruction_size(s)
                    s["preferred_model"] = model
                    s["preferred_execution"] = s["queue"][-1]["execution"] if cmd=="queue" and s.get("queue") else s["execution"]
                elif cmd=="startNext":
                    start_next(s,confirmed=args.get("id",""))
                else:
                    # Two questions can share both the job and phase. A delayed
                    # reply must still belong to the displayed prompt/step.
                    if cmd=="reply" and (args.get("tag")!=s.get("tag")
                            or type(args.get("step")) is not int or args["step"]!=s["step"]):
                        raise ValueError("This task changed. Check its current state before continuing.")
                    if cmd=="approve" and (not s.get("tag") or s["tag"]!=args.get("tag")):
                        raise ValueError("The request changed. Review the latest edit before approving.")
                    control(s,cmd,args.get("text",""),expected=args["job"],
                            confirm_plan=args.get("confirmPlan",False))
                if cmd in {"steer","reply"}:
                    check_instruction_size(s)
            if cmd=="cancel":
                self.watch_reason = ""
                self.await_status = 0
                self.recheck_after_connect = None
                if self.recovery_reason:
                    self.stop.set()
                    self.linked = self.verified = False
                    self.reset_recovery()
                self.release_window()
            if cmd in {"submit","steer","reply","startNext","resume"}:
                self.next_tick = 0
            if cmd=="steer":
                self.emit("instructionAdded",path=self.store.path,job=s["job"],text=args["text"])
            if cmd in ("submit","reply","queue"):
                if cmd!="reply":
                    self.progress_hint = self.progress_preview = None
                    self.importing = False
                extra = dict(taskSubmitted=True,path=self.store.path) if cmd!="reply" and (capable or pictures or args.get("visual") or "externalProgress" in args) else {}
                self.emit("submitted",job=s["job"],text=args["text"],**extra)
            if self.pending and self.pending[0]=="autoConnect":
                self.connect_request.update(job=s["job"],phase=s["phase"])
        elif cmd == "previewReport":
            state = self.store.read()
            self.check_task(args,state)
            preview = self.router.local_preview(state)
            if not preview or args.get("step") != state["step"]:
                raise ValueError("This task changed. Check its current state before continuing.")
            self.emit("localReport",job=state["job"],step=state["step"],text=preview)
        elif cmd in {"inspect","autoConnect","reconnect"}:
            if self.pending or self.linked or self.candidate or self.importing:
                raise ValueError("Wait for the current connection check to finish.")
            self.error = ""
            self.watch_reason = ""
            self.started = True
            self.disconnected_by_user = False
            self.reset_recovery()
            self.stop.clear()
            if cmd=="reconnect":
                chat = self.store.read()["chat"]
                if not chat:
                    raise ValueError("Open the saved project chat in Gemini and retry.")
                self.connect_step = "restore"
                self.defer(cmd,self.reconnect,chat)
            elif cmd=="autoConnect":
                state = self.store.read()
                self.check_task(args,state)
                if state["phase"] not in FINAL | {"queued"}:
                    raise ValueError("Open the previously linked chat in Gemini to resume the current task.")
                self.connect_step = "open"
                self.connect_request = dict(job=state["job"],phase=state["phase"])
                self.defer(cmd,self.auto_connect)
            else:
                self.defer(cmd,self.inspect)
        elif cmd == "discard":
            self.candidate = None
        elif cmd == "bind":
            if not self.candidate or self.candidate[0]!=args.get("token") or self.pending:
                raise ValueError("Check the Gemini chat again before connecting.")
            view = self.candidate[1]
            self.candidate = None
            self.defer("bind",self.router.desktop.bind,view,self.stop)
        elif cmd == "disconnect":
            self.disconnect()
        elif cmd == "clearError":
            self.error = ""
        else:
            raise ValueError("Unknown action.")

    def inspect_chat_status(self):
        return self._desktop().chat_status()

    def startup_chat(self):
        saved=self.store.startup_chat_target(self.history_thread)
        if saved:
            return self._desktop().startup_chat(self.chat_stop,saved=saved)
        return self._desktop().startup_chat(self.chat_stop)

    def connect_chat(self,target,last):
        return self._desktop().connect_chat(target,last,self.chat_stop)

    def _trace_end(self, kind):
        return (*self.chat_trace,(kind,int(time.monotonic()-self.chat_clock)))

    def _chat_error(self, message):
        stopped=self.chat_stop.is_set()
        if stopped and self.chat_turn[4]:
            # A cancelled re-read must still be eligible for a future read.
            message="Reading stopped."
        self.store.finish_chat(self.chat_turn[0],error=message,
                               trace=self._trace_end("stopped" if stopped else "failed"))

    def _clear_chat(self):
        self.chat_turn=None
        self.chat_started=0
        self.chat_trace=()
        self.chat_stage=self.chat_preview=""

    def converse(self):
        job,target,last,text,reread,model,confirmed=self.chat_turn
        def progress(stage,preview="",activity="",*,receipt=None):
            nonlocal confirmed
            if receipt:
                self.store.remember_first_turn(job,receipt)
            elif confirmed and stage=="wait":
                # The adapter rechecked the same candidate after confirmation.
                # Keep that evidence even if image import is then interrupted.
                self.store.remember_first_turn(job,confirmed)
                confirmed=None
            if self.chat_stop.is_set():
                return
            self.chat_stage=stage
            kind=activity or ("preview" if preview else stage)
            if kind!=self.chat_trace[-1][0]:
                self.chat_trace=self._trace_end(kind)[-40:]
            if preview:
                self.chat_preview=preview
            self.scheduler.wake()
        if self.chat_stop.is_set():
            raise RuntimeError("Chat stopped.")
        if reread:
            progress("read")
            receipt=confirmed or (self.store.first_turn(job) if not target else None)
            return self._desktop().recover_chat_reply(text,target,last,self.chat_stop,progress=progress,
                                                      **({"receipt":receipt} if receipt else {}))
        return self._desktop().converse(text,target,last,self.chat_stop,progress,**({"model":model} if model else {}))

    def finish_chat(self, future):
        job,_,_,_,_,model,_=self.chat_turn
        try:
            try:
                result=future.result()
            except StoppedReply as stopped:
                self.store.finish_chat(job,result=stopped.result,error=str(stopped),trace=self._trace_end("stopped"))
            else:
                self.store.finish_chat(job,result=result,trace=self._trace_end("done"))
            self.scheduler.chat_status(True,model or self.scheduler.live_chat_model)
        except ChatMatchRequired as exc:
            if self.chat_stop.is_set():
                self._chat_error("Reading stopped.")
            else:
                latest=self.store.finish_chat(job,error=str(exc),trace=self._trace_end("failed"))
                # The WebView can approve this one observation, never supply
                # a destination URL or a replacement question of its own.
                match=dict(thread=job,latest=latest,token=secrets.token_hex(16),
                           title=exc.title[:120],reference=exc.turn.chat.rsplit("/",1)[-1][-8:])
                self.chat_match=(match,exc.turn)
        except Exception as exc:
            if not self.chat_stop.is_set():
                self.scheduler.chat_status(False)
                if isinstance(exc,NotSubmitted):
                    self.chat_trace=self._trace_end("notSent")
            self._chat_error(english(exc)[:500])
        finally:
            self.scheduler.next_chat_check=0
            self._clear_chat()

    def _desktop(self):
        if self.router.desktop is None:
            self.router.desktop = Desktop(reuse_reads=True,known_chat_turn=self.store.known_chat_turn,
                                          allow_upload=lambda pid:self.emit("allowUpload",pid=pid))
        return self.router.desktop

    def auto_connect(self):
        def progress(step):
            if not self.stop.is_set():
                self.connect_step = step
        desktop = self._desktop()
        previous=(self.connect_request or {}).get("previous")
        if previous:
            return desktop.auto_connect(self.stop,progress,previous=previous)
        return desktop.auto_connect(self.stop,progress)

    def reconnect(self, chat):
        state = self.store.read()
        options = {"idle_only":True} if (self.connect_request or {}).get("idle_only") else {}
        draft = pending_report_draft(state)
        if draft and state["chat"]==chat:
            return self._desktop().reconnect(chat,self.stop,report_draft=(state["last"],draft),**options)
        asked = state.get("asked","") if (state["phase"]=="waiting" or can_recheck(state)) else ""
        return self._desktop().reconnect(chat,self.stop,asked=asked,**options)

    def resume_test(self, tag):
        state = self.store.read()
        if self.pending or self.linked or self.candidate or state["phase"] not in FINAL:
            raise ValueError("Finish or cancel the current task first.")
        self.connect_step = "wait"
        self.connect_request = dict(job=state["job"],phase=state["phase"])
        self.defer("autoConnect",self._desktop().verify_existing,tag)

    def resume_chat(self):
        """Opt in at startup only. An existing link must match without any send or navigation."""
        if self.linked or self.pending or self.candidate:
            raise ValueError("Wait for the current connection check to finish.")
        view = self.inspect()
        self.connect(view, resume=True)

    def connect(self, view, *, resume=False, verified=False):
        self.router.bind(view, resume=resume)
        self.watch_reason = self.error = ""
        self.verified = verified or view.get("verified") is True
        self.linked = True
        self.restore = False
        self.note = "Connected"
        self.store.link("已连接")
        self.next_tick = 0
        self.emit("toast",message="Gemini connected and tested" if self.verified else "Gemini connected")

    def inspect(self):
        view = self._desktop().inspect()
        current = self.store.read()
        if view.get("temporary"):
            raise ValueError("请关闭临时聊天模式并新建任务。")
        if view.get("hasAttachments"):
            raise ValueError(TASK_ATTACHMENTS)
        if view["draft"]:
            raise ValueError(TASK_DRAFT)
        if view["busy"]:
            raise ValueError(str(GeminiBusy()))
        if not view["blank"]:
            require_task(view)
        if current["chat"] and current["chat"] != view["chat"] and current["phase"] not in FINAL | {"queued"}:
            raise ValueError("Open the previously linked chat in Gemini to resume the current task.")
        return view

    def poll_delay(self, result):
        """Only accelerate a pending turn. Keep idle and partial-message checks conservative."""
        if result in {"任务已更新","已同步"}:
            return 0
        if result=="已提交给 Gemini":
            return 0.3
        if result=="正在确认发送":
            return 0.6
        if result in {"正在核对新消息","Gemini 正在回答","已连接"}:
            state=self.store.read()
            if state["phase"]=="waiting" and not state["paused"]:
                if result=="正在核对新消息":
                    sample=self.router.seen
                    if sample and sample[1].split()==state["asked"].split():
                        try:
                            interpret(sample[2],state["tag"])
                        except ValueError:
                            pass
                        else:
                            # Still require another fresh, identical scan before accepting.
                            return 0.20
                elif state.get("deadline",0)-time.time()>270:
                    return 0.48
        return 1.45

    def poll(self):
        if not self.pending:
            return False
        action, future = self.pending
        if future is None:
            if self.stop.is_set() and action in {"autoConnect","reconnect"}:
                self.reset_recovery()
                self.pending = self.operation = self.connect_request = None
                self.connect_step = ""
                self.emit("toast",message="Connection cancelled. The previous binding was kept.")
                return True
            return False
        if not future.done():
            return False
        self.pending = self.operation = None
        self.next_tick = 0
        try:
            # A sidebar selection can change the mode while the startup
            # Chat check is still pending. setMode could not queue Work then.
            # Only create a new task chat if work was actually submitted.
            if (action=="connectChat" and not self.chat_mode and self.started and self.automatic()
                    and not self.linked and not self.stop.is_set() and not self.disconnected_by_user):
                state=self.store.read()
                if ((state.get("task_mode") and state.get("chat"))
                        or (state["phase"]=="queued" and not state["paused"])):
                    self.scheduler.chat_status(False)
                    self.startup()
                    return True
            result = future.result()
            self.reset_recovery()
            if action=="connectChat":
                self.scheduler.chat_status(*result)
                if not self.scheduler.chat_linked:
                    raise RuntimeError("Gemini Chat mode could not be verified. Nothing was sent.")
                self.emit("toast",message="Gemini connected")
            elif action=="inspect":
                token = secrets.token_hex(12)
                self.candidate = (token,result)
                self.emit("confirm",token=token,title=result["title"],blank=result["blank"])
            elif action in {"bind","autoConnect","reconnect"}:
                if not self.stop.is_set() and result:
                    if action=="autoConnect":
                        self.check_task(self.connect_request,self.store.read())
                    if action=="reconnect":
                        state=self.store.read()
                        if result["chat"] != state["chat"]:
                            raise ValueError("Open the saved project chat in Gemini and retry.")
                        # An exact pre-upgrade binding can move once. Never replace
                        # an in-flight round or a previously verified task thread.
                        if (result.get("taskMode") is False and not state.get("task_mode")
                                and state["phase"] in FINAL | {"queued"} and not state["paused"]):
                            self.handle(dict(cmd="autoConnect",path=self.store.path,
                                             job=state["job"],phase=state["phase"]))
                            self.connect_request["previous"]=(result["chat"],result["last"])
                            return True
                    self.connect(result,verified=action=="autoConnect")
                    if action=="reconnect" and self.recheck_after_connect:
                        job, tag, chat = self.recheck_after_connect
                        with self.store.update() as s:
                            if s["chat"]!=chat:
                                raise ValueError("Open the saved project chat in Gemini and retry.")
                            recheck(s,job,tag)
            elif self.linked:
                if action=="tick":
                    self.next_tick = time.monotonic()+self.poll_delay(result)
                    if result=="已回传状态":
                        self.await_status = time.monotonic()+300
                    elif result in {"已同步","已连接"}:
                        self.await_status = 0
                    elif result=="Gemini 中有草稿，暂缓发送":
                        raise RuntimeError(TASK_DRAFT)
                    elif self.await_status and time.monotonic()>=self.await_status:
                        raise RuntimeError("Gemini timed out. Check the chat before retrying.")
                    if result in {"等待检查","发送待检查"}:
                        self.release_window()
                self.error = ""
                self.note = english(result)
                self.store.link(result)
        except Exception as e:
            if action=="connectChat":
                self.scheduler.chat_status(False)
                self.emit("error",message=english(e))
                return True
            if action in {"reconnect","autoConnect","tick","bind"}:
                self.release_window()
            if self.recover_connection(action,e):
                return True
            reason = str(e)
            if reason==TASK_DRAFT and can_submit_report(self.store.read()):
                reason = "Use Submit report to check the saved receipt. GCX will leave any different draft untouched."
            if self.recovery_reason and transient_desktop_error(e):
                reason = REPLY_DISCONNECTED if self.recovery_reason=="reply" else RECONNECT_FAILED
            self.reset_recovery()
            if action in {"autoConnect","reconnect"} and self.stop.is_set():
                return True
            if action=="tick":
                if not self.linked:
                    return True
                self.await_status = 0
                self.linked = False
                self.stop.set()
            self.watch_after_failure(action,e)
            self.error = english(reason)
            self.store.link(reason[:120])
        finally:
            if action in {"autoConnect","reconnect"} and not self.pending:
                self.recheck_after_connect = None
                self.connect_step = ""
                self.connect_request = None
                if self.stop.is_set():
                    self.release_window()
                    self.emit("toast",message="Connection cancelled. The previous binding was kept.")
        return True


class Console:
    """Keep live projects resident. Selection affects only the WebView and its messages."""
    error_text = staticmethod(english)

    def __init__(self, workspace, home=DATA):
        self.home = Path(home)
        self.release = installation.Release()
        self.maintenance = Maintenance(self)
        self.updates = updater.Checker(self.home, self.release.version or updater.source_version(ROOT))
        self.projects = {}
        self.current = None
        self.picked = None
        self.storage_candidate = self.storage_change = None
        self.storage_notice = os.environ.pop("GCX_STORAGE_NOTICE","")
        self.automatic = False
        self.usage = UsageMonitor()
        self.scheduler = Scheduler(self.home)
        self.local_pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="gcx-local")
        self.codex_default = cli_default()
        self.codex_models = model_catalog()
        self.check_default = time.monotonic()+15
        self.image_request = None
        self.image_page = None
        self.file_request = self.file_page = None
        self.initial_task = None
        self.emit = lambda *args, **kwargs: None
        self.installed = onboarding.runtime_present()
        self.setup = onboarding.Setup()
        self.select(workspace)

    @property
    def store(self):
        return self.current.store

    @property
    def router(self):
        return self.current.router

    def select(self, workspace, mode=None):
        path = Path(workspace).resolve(strict=True)
        if not path.is_dir():
            raise ValueError("Choose an existing project folder.")
        store = Store(path,self.home)
        if self.current and store.key == self.store.key:
            return
        if self.current and (self.current.candidate or self.current.importing or
                             (self.current.pending and self.current.pending[0] in {"inspect","bind"})):
            raise ValueError("Wait for the current connection check to finish.")
        project = self.projects.get(store.key)
        fresh = project is None
        if fresh:
            def emit(kind, **payload):
                if self.current is project:
                    self.emit(kind, **payload)
            project = Project(store, self.scheduler, emit, lambda: self.automatic, lambda: self.current is project)
            project.open()
        try:
            with store.update() as s:
                s.update(display_path=store.path,opened_at=stamp())
                if mode is None and self.current and self.current.chat_mode and "preferred_mode" not in s:
                    mode="chat"
                if mode in ("work","chat"):
                    s["preferred_mode"]=mode
                    project.chat_mode=mode=="chat"
            (self.home/"recent.txt").write_text(store.path,encoding="utf-8")
        except Exception:
            if fresh:
                project.lock.close()
            raise
        self.projects[store.key] = self.current = project
        self.progress_scan = None
        self.image_page = None
        self.file_page = None
        if self.file_request:
            self.file_request[-1].cancel()
            self.file_request = None
        self.picked = None
        if self.automatic and not project.disconnected_by_user and not self.maintenance.restored:
            # Clicking the project name carries no explicit mode. A saved
            # work binding still needs to recover after a failed switch.
            bound_work = not project.chat_mode and s.get("task_mode") and task_chat_url(s["chat"])
            if not project.started or ((mode=="work" or bound_work)
                    and not project.linked and not project.pending):
                project.startup()
            elif (bound_work and project.linked and not project.pending and not project.recovery_reason
                    and s["phase"] in FINAL and not s["paused"] and not s.get("queue")):
                # A resident binding says nothing about the visible desktop.
                # Use the selected-project observer so a faster subsequent
                # selection can supersede this one without background clicks.
                project.restore = True
                project.next_tick = 0
                project.recovery_reason = "idle"
                project.note = "Reconnecting to Gemini…"
                project.store.link(project.note)

    def startup(self):
        if self.maintenance.restored:
            return
        self.current.startup(open_chat=self.automatic and not self.current.started)

    def storage_command(self,cmd,args):
        home = self.home
        if cmd=="storageOpen":
            os.startfile(home,"open")
            return
        if cmd in ("storagePicked","storageDefault","storageCache"):
            self.storage_candidate = None
            target = None
            if cmd!="storageCache":
                target = storage.destination(home,args["path"] if cmd=="storagePicked" else storage.root_path())
            token = secrets.token_hex(16)
            self.storage_candidate = (token,target)
            self.emit("storageConfirm",token=token,target=str(target) if target else "",source=str(home))
            return
        if cmd=="storageCommit":
            candidate,self.storage_candidate = self.storage_candidate,None
            if not candidate or args.get("token")!=candidate[0]:
                raise ValueError(storage.CHANGED)
            storage.check_idle(home)
            if any(p.chat_turn or p.importing or p.candidate for p in self.projects.values()):
                raise ValueError(storage.BUSY)
            if not self.can_close():
                raise ValueError(storage.BUSY)
            self.storage_change=candidate
            return
        if cmd=="storageLimit":
            storage.set_limit(home,args.get("limit"))
        if cmd=="storageBackup":
            storage.snapshot(home)
        if cmd=="storageCompact":
            if (self.maintenance.worker or self.maintenance.backup or self.setup.action or self.storage_change or
                    any(p.chat_turn or p.pending or p.importing or p.candidate for p in self.projects.values())):
                raise ValueError(storage.COMPACT_BUSY)
            # Serialize with new work on the controller, as for a manual backup.
            # The native window runs separately and keeps processing UI events.
            try:
                freed = storage.compact(home)
            except Exception:
                # The settings page disables its controls while compacting.
                # Refresh it before the normal error notification so a busy
                # or low-space result does not leave the page stuck disabled.
                try:
                    self.emit("storageInfo",**storage.info(home),saved=False)
                finally:
                    raise
            self.emit("storageInfo",**storage.info(home),freed=freed)
            return
        self.emit("storageInfo",**storage.info(home),saved=cmd!="storageInfo")

    def handle(self, args):
        cmd = args["cmd"]
        if cmd == "maintenance":
            self.maintenance.handle(args)
            return
        if self.maintenance.restart:
            return
        if cmd in ("import", "checkProgress", "dismissProgress"):
            self.external_progress(args)
            return
        if cmd == "setup":
            if args.get("path") != self.store.path:
                raise ValueError("The selected project changed. Please check the folder.")
            if args.get("action") in ("enter", "later"):
                if self.setup.phase == "welcome":
                    self.setup.finish(self, args["action"] == "enter")
            else:
                self.setup.request(self, args.get("action"), args.get("component", ""))
        elif cmd in ("storageInfo","storageOpen","storagePicked","storageDefault","storageCache",
                   "storageLimit","storageBackup","storageCompact","storageCommit"):
            self.storage_command(cmd,args)
        elif cmd=="checkUpdate":
            self.updates.start(manual=args.get("manual") is True)
        elif cmd=="refreshUsage":
            self.usage.refresh(manual=True)
        elif cmd=="autoUsage":
            self.usage.automatic = args.get("enabled") is True
        elif cmd=="taskFiles":
            job,request = args.get("job"),args.get("request")
            if (args.get("path")!=self.store.path or not isinstance(job,str)
                    or not job or type(request) is not int):
                return
            if self.file_request:
                self.file_request[-1].cancel()
                self.file_request = None
            self.file_page = None
            watch = self.router.live_outputs
            if watch and watch.job==job and watch.files:
                self.publish_files(job,request,dict(files=watch.files,status="writing",reviewed=False))
                return
            future = self.local_pool.submit(task_files,self.store,job)
            self.file_request = self.current,job,request,future
            future.add_done_callback(lambda _: self.scheduler.wake())
        elif cmd=="openOutput":
            page,index = self.file_page,args.get("index")
            status = "stale"
            if (page and args.get("path")==self.store.path and args.get("job")==page["job"]
                    and type(args.get("request")) is int and args["request"]==page["request"]
                    and type(index) is int and 0<=index<len(page["files"])
                    and args.get("action") in ("open","folder")):
                status = open_output(self.store.path,page["files"][index],args["action"]=="folder")
            self.emit("outputResult",status=status)
        elif cmd=="taskImages":
            # A historical thread has a different job from the live one. The
            # controller looks up the references itself in the selected store.
            job, request = args.get("job"), args.get("request")
            if (args.get("path")!=self.store.path or not isinstance(job,str)
                    or not job or type(request) is not int):
                return
            if self.image_request:
                self.image_request[-1].cancel()
            self.image_page = None
            focus=args.get("event")
            future = self.local_pool.submit(task_images,self.store,job,*([focus] if type(focus) is int else []))
            self.image_request = self.current,job,request,future
            future.add_done_callback(lambda _: self.scheduler.wake())
        elif cmd in ("saveImage","useAsset"):
            # The renderer selects an item, never the source bytes or destination.
            # Save exactly what was displayed, even if a later task rewrote the file.
            page = self.image_page
            index = args.get("index")
            if (not page or args.get("path")!=self.store.path or args.get("job")!=page["job"]
                    or type(args.get("request")) is not int or args["request"]!=page["request"]
                    or type(index) is not int or not 0<=index<len(page["images"])):
                self.emit("imageSaveResult",status="stale")
                return
            item = page["images"][index]
            if cmd=="useAsset":
                if (not page["job"].startswith("chat-") or not self.current.chat_mode or
                        self.store.read()["phase"] not in FINAL):
                    raise ValueError("Finish the current task before adding context.")
                try:
                    name=vision.import_asset(self.store.path,item)
                except OSError:
                    raise ValueError("Could not add the image. Check for an existing file or a read-only folder.") from None
                self.emit("assetAdded",path=self.store.path,job=page["job"],name=name)
                return
            self.emit("saveImage",name=Path(item["name"]).name,src=item["src"],
                      chinese=args.get("language")=="zh-CN")
        elif cmd=="parallelLimit":
            self.scheduler.set_limit(args.get("count"))
        elif cmd=="picked":
            # The native folder dialog is the only source of a new path.
            path = Path(args["path"]).resolve(strict=True)
            if not path.is_dir():
                raise ValueError("Choose an existing project folder.")
            self.picked = str(path) if path!=Path(self.store.path) else self.store.path
            self.emit("picked",target=self.picked)
        elif cmd=="folder":
            if self.current.linked:
                raise ValueError("Choose a folder from the list or the folder picker.")
            self.select(args["path"])
        elif cmd in {"project","openProjectFolder","deleteThread","clearProjectHistory"}:
            if args.get("path")!=self.store.path:
                raise ValueError("The selected project changed. Please check the folder.")
            target = args.get("target")
            known = {p.store.path for p in self.projects.values()}
            known.update(path for _,path in self.store.recent_projects())
            if cmd=="project" and self.picked:
                known.add(self.picked)
            if (cmd in {"project","deleteThread"} and isinstance(target,str)
                    and target not in known and self.store.has_chat(target,args.get("thread"))):
                known.add(target)
            if not isinstance(target,str) or not target or target not in known:
                raise ValueError("Choose a folder from the list or the folder picker.")
            if cmd in {"deleteThread","clearProjectHistory"}:
                clear_all = cmd=="clearProjectHistory"
                project = self.projects.get(os.path.normcase(target))
                job = args.get("thread")
                if clear_all:
                    if project and (project.chat_turn or project.recheck_after_connect):
                        raise ValueError("Finish or stop active chats and tasks and empty the queue before clearing history.")
                    self.store.clear_project_history(target,args.get("count"),args.get("latestJob"),args.get("latest"))
                    if project:
                        project.history_from = project.history_before = None
                    if self.initial_task and self.initial_task[0]==target:
                        self.initial_task = None
                else:
                    self.store.delete_thread(target,job,args.get("latest"))
                if project and (clear_all or project.history_thread==job):
                    project.history_thread = ""
                    project.chat_history_limit = HISTORY_PAGE
                if project and project.chat_match and (clear_all or project.chat_match[0]["thread"]==job):
                    project.chat_match = None
                if target==self.store.path:
                    if self.file_page and (clear_all or self.file_page["job"]==job):
                        self.file_page = None
                    if self.image_page and (clear_all or self.image_page["job"]==job):
                        self.image_page = None
                if self.file_request and self.file_request[0] is project and (clear_all or self.file_request[1]==job):
                    self.file_request[-1].cancel()
                    self.file_request = None
                if self.image_request and self.image_request[0] is project and (clear_all or self.image_request[1]==job):
                    self.image_request[-1].cancel()
                    self.image_request = None
                if clear_all:
                    self.emit("historyCleared",path=target)
                else:
                    self.emit("toast",message="Conversation deleted from GCX.")
                return
            if not Path(target).is_dir():
                raise ValueError("The selected folder is no longer available.")
            if cmd=="openProjectFolder":
                try:
                    os.startfile(target,"open")
                except OSError:
                    raise ValueError("Could not open this folder in File Explorer.") from None
            else:
                thread=args.get("thread")
                if (isinstance(thread,str) and thread.startswith("chat-")
                        and not self.store.has_chat(target,thread)):
                    raise ValueError("This conversation changed. Review it before trying again.")
                self.select(target,args.get("mode"))
                if self.current.history_thread!=thread:
                    self.current.chat_history_limit=HISTORY_PAGE
                self.current.history_thread=thread if isinstance(thread,str) else ""
        else:
            self.current.handle(args)
            # An idle read may have failed while the user was composing.
            # A newly submitted work task should not stay silently offline.
            p = self.current
            if (cmd in {"submit","queue","steer","reply","approve","startNext","resume","confirmVisual"}
                    and self.automatic and not p.disconnected_by_user and not p.chat_mode
                    and not p.linked and not p.pending and not p.importing and not p.candidate):
                state = p.store.read()
                if not state["paused"] and state["phase"] in {"queued","report","waiting","run"}:
                    p.startup()

    def states(self):
        rows = self.store.read_projects(self.projects)
        return {p:rows[key] for key,p in self.projects.items()}

    def external_progress(self, args):
        """Only a click can request a preview. Background reads never occupy a task slot."""
        p = self.current
        manual = args["cmd"]=="import"
        if args.get("path")!=p.store.path or p.chat_mode:
            if manual:
                raise ValueError(progress.STALE)
            return
        state = p.store.read()
        if state["phase"] not in FINAL or args.get("job")!=state["job"]:
            if manual:
                raise ValueError("Finish the current task before adding context.")
            return
        if args["cmd"]=="dismissProgress":
            if any(item and args.get("id")==item["id"] for item in (p.progress_hint,p.progress_preview)):
                with p.store.update() as s:
                    s["progress_dismissed"] = args["id"]
                p.progress_hint = p.progress_preview = None
            return
        if not manual and (not state.get("use_memory", True) or state.get("sync_progress") is False):
            p.progress_hint = None
            return
        if manual:
            p.importing = True
        if not p.progress_read:
            future = self.local_pool.submit(p.router.codex.pull)
            p.progress_read = state["job"], future
            future.add_done_callback(lambda _: self.scheduler.wake())

    def poll_progress(self, p):
        if not p.progress_read or not p.progress_read[1].done():
            return False
        job, future = p.progress_read
        manual = p.importing
        p.progress_read = None
        p.importing = False
        p.progress_hint = None
        if p is not self.current or p.chat_mode:
            return False
        state = p.store.read()
        if state["job"]!=job or state["phase"] not in FINAL:
            # An idle scan that lost a race with a task/recheck changed no UI.
            # Do not postpone scheduling the next desktop read for this result.
            return manual
        try:
            item = progress.preview(future.result(), state)
        except Exception as exc:
            if manual:
                message = str(exc) if str(exc) in (progress.EMPTY,progress.KNOWN,progress.UNSAFE) else "Could not read external progress for this project."
                p.emit("toast", message=message)
            return True
        auto = progress.automatic(item) if state.get("sync_progress") else None
        if (item["suggest"] and state.get("use_memory", True) and state.get("sync_progress") is not False
                and (not auto or auto["partial"])):
            p.progress_hint = {key:item[key] for key in ("id","source","at")}
        if manual:
            p.progress_preview = item
            p.emit("progressPreview", path=p.store.path, job=job, id=item["id"], source=item["source"],
                   at=item["at"], text=progress.describe(item["fields"]),
                   automatic=bool(auto and state.get("use_memory",True)))
        return True

    @staticmethod
    def needs_progress(s):
        return (s["phase"]=="queued" and s.get("auto_progress") and s.get("sync_progress")
                and s.get("remember") and s.get("use_memory",True) and not s.get("external_progress")
                and not s.get("step") and not s.get("paused"))

    def sync_progress(self, states):
        """Check Work projects locally. Re-read on task start, including queued work."""
        current = self.current
        state = states[current]
        if current.chat_mode or current.recheck_after_connect or state["phase"] not in FINAL:
            self.progress_scan = None
        elif current.started or state.get("sync_progress"):
            key = (current, state["job"], state.get("sync_progress"), state.get("use_memory",True))
            if self.progress_scan!=key:
                self.progress_scan = key
                self.external_progress(dict(cmd="checkProgress", path=current.store.path, job=state["job"]))

        for p,s in states.items():
            if not self.needs_progress(s) or s["job"]==p.synced_job:
                if p.sync_read:
                    p.sync_read[1].cancel()
                    p.sync_read = None
                continue
            if not p.sync_read or p.sync_read[0]!=s["job"]:
                future = self.local_pool.submit(p.router.codex.pull)
                p.sync_read = s["job"], future, time.monotonic()+4
                future.add_done_callback(lambda _: self.scheduler.wake())
            job, future, deadline = p.sync_read
            if not future.done() and time.monotonic()<deadline:
                continue
            p.sync_read = None
            p.synced_job = job
            if not future.done():
                future.cancel()
                continue
            try:
                data = future.result()
            except Exception:
                # Optional local context must never prevent a task from starting.
                continue
            with p.store.update() as live:
                if live["job"]!=job or not self.needs_progress(live):
                    continue
                try:
                    item = progress.automatic(progress.preview(data,live))
                    if item:
                        candidate = dict(live)
                        progress.attach(candidate,item)
                        check_instruction_size(candidate)
                        live.update(candidate)
                        states[p] = live
                except (ValueError,TypeError,AttributeError,KeyError):
                    continue

    def snapshot(self):
        states = self.states()
        if time.monotonic()>=self.check_default:
            self.codex_default = cli_default()
            self.codex_models = model_catalog()
            self.check_default = time.monotonic()+15
        models = {p:p.execution_model(s,self.local_pool) for p,s in states.items() if p is self.current or s["phase"]=="running"}
        result = self.current.snapshot(states[self.current],models[self.current])
        result["setup"] = self.setup.snapshot()
        if self.storage_notice:
            result["storageNotice"]=self.storage_notice
            self.storage_notice=""
        if self.release.version:
            result["release"] = self.maintenance.view()
        elif self.updates.version:
            result["release"] = dict(version=self.updates.version, source=True)
        result["autoConnectEnabled"] = self.automatic and not self.current.disconnected_by_user
        watch = self.router.live_outputs
        if (watch and result["phase"]=="running" and watch.job==result["job"]
                and watch.step==result["step"]):
            watch.poll(self.local_pool)
            result["outputRevision"] = watch.revision if watch.files else 0
            if len(watch.before)==1:
                result["expectedFile"] = next(iter(watch.before))
        if self.initial_task and self.initial_task[0]==self.store.path:
            result["initialTask"] = self.initial_task[1]
        projects = []
        recent = dict(self.store.recent_projects())
        recent.update((key,p.store.path) for key,p in self.projects.items())
        for key,path in recent.items():
            p = self.projects.get(key)
            item = dict(path=path,name=project_name(path),current=p is self.current)
            if p:
                s = states[p]
                owner = self.scheduler.owner
                waiting = bool(p.recovery_reason=="busy" or (p.pending and p.pending[1] is None and not p.recovery_reason)
                               or (p in self.scheduler.admitted and owner and owner is not p
                                   and s["phase"] in {"queued","report"}))
                item.update(waitingDesktop=waiting,
                            restartActive=bool(p.chat_turn or queue_ready(s) or s["phase"] in {"running","sending"}
                                               or (s["phase"] not in FINAL and not s["paused"])),
                            waitingForProject=owner.name if waiting and owner and owner is not p else "")
                if p is self.current:
                    result.update(waitingDesktop=waiting, waitingForProject=item["waitingForProject"])
                item.update(phase=s["phase"], paused=s["paused"], linked=p.linked, connection=p.note,
                            recovering=bool(p.recovery_reason),
                            workJob=s["job"],chatPending=p.chat_turn[0] if p.chat_turn else "",
                            taskSince=s.get("task_started",""),codexModel=models.get(p) if s["phase"]=="running" else None,
                            active=s["phase"] not in FINAL, attention=bool(p.error),
                            connecting=bool(p.pending and p.pending[0] in {"autoConnect","reconnect"}),
                            executing=p in self.scheduler.admitted, queued=p in self.scheduler.waiting,
                            queueCount=len(s.get("queue",[])))
            projects.append(item)
        projects.sort(key=lambda x: (not x["current"],not x.get("active"),not x.get("attention")))
        result.update(projects=projects, usage=self.usage.snapshot(), installed=self.installed,codexDefault=self.codex_default,codexModels=self.codex_models,
                      concurrency=self.scheduler.limit, inUse=len(self.scheduler.admitted),
                      autoConcurrency=self.scheduler.tuner.status if self.scheduler.tuner else None,
                      codexRunning=sum(s["phase"]=="running" for s in states.values()),
                      waitingSlot=self.current in self.scheduler.waiting,
                      nested=self.current in self.scheduler.waiting and self.scheduler.overlaps(self.current),
                      backgroundActive=sum(p is not self.current and s["phase"] not in FINAL
                                           for p,s in states.items()))
        return result

    def publish_files(self, job, request, result):
        self.file_page = dict(job=job,request=request,files=result["files"])
        self.emit("taskFiles",path=self.store.path,job=job,request=request,limit=MAX_FILES,**public_result(result))

    def pulse(self):
        setup_changed = self.setup.poll(self)
        build_changed = self.maintenance.poll_build()
        update = self.updates.poll()
        if update:
            if not self.release.version and update.get("version"):
                update["downloadUrl"] = updater.download_url(update["version"])
            self.emit("updateResult", **update)
        if self.file_request and self.file_request[-1].done():
            project,job,request,future = self.file_request
            self.file_request = None
            if project is self.current:
                result = dict(files=[],status="unknown",reviewed=False) if future.exception() else future.result()
                self.publish_files(job,request,result)
        if self.image_request and self.image_request[-1].done():
            project,job,request,future = self.image_request
            self.image_request = None
            if project is self.current:
                images = [] if future.exception() else future.result()
                self.image_page = dict(path=self.store.path,job=job,request=request,images=images)
                self.emit("taskImages",**self.image_page)
        changed = False
        for p in self.projects.values():
            if self.poll_progress(p):
                changed = True
            if p.poll():
                changed = True
            if p.suspend_idle_retry(p is self.current):
                changed = True
        if self.maintenance.restart:
            return self.maintenance.advance() or changed
        if not changed:
            states = self.states()
            self.sync_progress(states)
            self.scheduler.schedule(self.current,states)
        # Give connections and messages priority. Codex quota is independent.
        if self.setup.phase not in ("checking", "welcome"):
            self.usage.refresh(desktop_busy=bool(self.current.watch_reason and not self.current.chat_mode)
                               or self.scheduler.desktop_busy(self.projects.values()))
        return changed or setup_changed or build_changed

    def can_close(self):
        if (self.setup.action == "install" or self.maintenance.worker
                or (self.maintenance.restart and not self.maintenance.relaunch)):
            return False
        if any(p.chat_turn or s["phase"] in {"running","sending"} or (p.pending and p.pending[0] in {"bind","codex"})
               for p,s in self.states().items()):
            return False
        self.scheduler.stopping = True
        for p in self.projects.values():
            p.lock.mark("closing")
            p.stop.set()
        return True

    def close(self):
        self.local_pool.shutdown(wait=False,cancel_futures=True)
        for p in self.projects.values():
            p.stop.set()
            p.chat_stop.set()
        try:
            self.scheduler.close(self.projects.values())
        finally:
            for p in self.projects.values():
                p.lock.close()


def run(workspace=None, *, verify_test=None, resume_chat=False, show_task=None):
    with storage.access(DATA):
        console = _run(workspace, verify_test, resume_chat, show_task)
    if console.maintenance.relaunch:
        # The next version must acquire the project locks and the WebView profile itself.
        console.maintenance.launch()
        return
    if console.storage_change:
        # The native window, WebView profile, SQLite observer and project locks
        # must all be released before the storage root can change.
        target=console.storage_change[1]
        try:
            if target is None:
                storage.clear_cache(DATA)
                notice="GCX cache cleared."
            else:
                storage.migrate(DATA,target)
                notice="GCX data moved and verified."
        except Exception as exc:
            notice="error:"+str(exc)
        subprocess.Popen([sys.executable,"-B","-X","utf8",ROOT/"console.pyw",console.store.path],
                         cwd=ROOT,env=dict(os.environ,GCX_STORAGE_NOTICE=notice),
                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def _run(workspace, verify_test, resume_chat, show_task):
    if not workspace:
        recent = DATA/"recent.txt"
        path = Path(recent.read_text(encoding="utf-8")) if recent.is_file() else None
        if path and path.is_dir():
            workspace = path
        elif (ROOT/"release.json").is_file():
            workspace = Path.home()/"GCX Projects"
            workspace.mkdir(exist_ok=True)
        else:
            workspace = ROOT
    start_in_tray = os.environ.pop("GCX_START_IN_TRAY", "") == "1"
    console = Console(workspace)
    console.start_in_tray = start_in_tray
    try:
        console.maintenance.restore(os.environ.pop("GCX_REOPEN", ""))
        if show_task:
            console.initial_task = (console.store.path,show_task)
            console.current.history_thread = show_task
        if verify_test is not None:
            console.current.resume_test(verify_test)
        elif resume_chat:
            try:
                console.current.resume_chat()
            except Exception as exc:
                console.current.error = english(exc)
        else:
            console.automatic = True
        main_loop(console)
    finally:
        console.close()
    return console
