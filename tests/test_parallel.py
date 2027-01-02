"""Offline project scheduling checks. Real SQLite, threads and /cx arguments, no model traffic."""
import json
import subprocess
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from gcx import adapters
from gcx.gui import Console
from gcx.instance import is_open
from gcx.state import Store


class FakeGemini:
    """One desktop with a single visible chat and a delayed response to every message."""

    def __init__(self):
        self.views = {}
        self.names = {}
        self.visible = self.busy = self.draft = None
        self.sent = []
        self.models = []
        self.navigation = []
        self.errors = []
        self.frozen = False
        self.hold = threading.Event()
        self.hold.set()
        self.entered = threading.Event()
        self.answer = {}

    def add(self, name):
        chat = "https://gemini.google.com/app/"+name
        self.views[chat] = dict(chat=chat, taskMode=True, last="initial-"+name, title=name, busy=False,
                                draft=False, question="previous", response="previous")
        self.names[chat] = name
        return self.views[chat].copy()

    def inspect(self):
        return self.views[self.visible].copy()

    def check(self, ok):
        if not ok:
            self.errors.append("wrong chat, duplicate request, or overlapping turns")
            raise AssertionError(self.errors[-1])

    def reconnect(self, chat, stopped, *, asked="", report_draft=None):
        if self.draft:
            raise RuntimeError("Wait for Gemini to finish, then clear the draft and try again.")
        self.check(self.busy is None or self.busy==chat)
        self.navigation.append(chat)
        self.visible = chat
        return self.views[chat].copy()

    def read(self, chat):
        self.check(chat==self.visible)
        if self.busy==chat:
            if self.frozen:
                return dict(self.views[chat], busy=True)
            self.busy=None
        return self.views[chat].copy()

    def send(self, chat, after, text, *, model="Neon"):
        self.entered.set()
        if not self.hold.wait(8):
            raise RuntimeError("test stalled")
        self.check(self.visible==chat and self.views[chat]["last"]==after and self.busy is None)
        self.busy=chat
        name=self.names[chat]
        step=sum(c==chat for c,_ in self.sent)
        self.sent.append((chat,text))
        self.models.append((chat,model))
        tag=text.split("]",1)[0].split("/")[1]
        action=self.answer.get(name,"done" if step else "read")
        result={"gcx":tag,"action":action,"text":name+"-"+action}
        self.views[chat].update(last=tag,question=text,response=json.dumps(result))

    def close(self):
        pass


class ParallelTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.home=self.root/"data"
        self.screen=FakeGemini()
        self.patcher=patch("gcx.gui.Desktop",return_value=self.screen)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.paths={}
        self.app=Console(self.folder("alpha"),self.home)
        self.addCleanup(self.app.close)
        self.addCleanup(self.screen.hold.set)
        self.app.automatic=True
        self.app.startup()
        self.until(lambda:self.app.current.linked)

    def folder(self,name):
        if name not in self.paths:
            path=self.root/name
            path.mkdir(parents=True)
            with Store(path,self.home).update() as s:
                s.update(self.screen.add(path.name))
                # These temporary projects have no live external handoff. Avoid
                # launching a real bridge reader during unrelated scheduler tests.
                s["sync_progress"]=False
            self.paths[name]=path
        return self.paths[name]

    def select(self,name):
        target=str(self.folder(name))
        self.app.handle(dict(cmd="picked",path=target))
        self.act("project",target=target)
        return self.app.current

    def act(self,cmd,**args):
        s=self.app.store.read()
        self.app.handle(dict(cmd=cmd,path=self.app.store.path,job=s["job"],phase=s["phase"],**args))

    def start(self, name, *, fake=True, model="Neon"):
        p=self.select(name)
        if fake:
            p.router.codex=Mock()
            p.router.codex.dispatch.return_value=dict(codex_session_id="thread-"+name,
                                                      codex_response="report-"+name)
        self.act("submit",text="goal-"+name,permission="read",model=model)
        return p

    def test_progress_scan_precedes_first_send_without_holding_a_slot(self):
        p=self.app.current
        release=threading.Event()
        self.addCleanup(release.set)
        def read():
            release.wait(5)
            return dict(last_sender="codex",updated_at="2027-01-01T00:00:00Z",
                        recent_history=[dict(sender="codex",action="push")],
                        latest_summary="已完成收据验证\n新增需求：导出收据")
        p.router.codex=Mock()
        p.router.codex.pull.side_effect=read
        p.router.codex.dispatch.return_value=dict(codex_session_id="thread",codex_response="checked")
        self.act("setProgressSync",enabled=True)
        self.act("submit",text="检查项目",permission="read")
        self.until(lambda:p.sync_read is not None)
        self.assertNotIn(p,self.app.scheduler.admitted)
        self.assertFalse(self.screen.sent)
        release.set()
        self.until(lambda:p.store.read()["phase"]=="done")
        first=self.screen.sent[0][1]
        self.assertEqual(first.count("已完成收据验证"),1)
        self.assertNotIn("导出收据",first)
        self.assertEqual(len(p.store.read()["progress_lines"]),1)
        self.assertNotIn("external_progress",p.store.read())

    def until(self,condition,seconds=6):
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            for p in self.app.projects.values():
                p.next_tick=0
            self.app.pulse()
            if condition():
                self.assertFalse(self.screen.errors)
                return
            time.sleep(.006)
        self.fail(str([(p.name,p.store.read()["phase"],p.error,p.pending and p.pending[0])
                       for p in self.app.projects.values()])+str(self.screen.errors))

    def test_chat_during_codex_then_restore_work_before_review(self):
        release = threading.Event()
        self.addCleanup(release.set)
        def execute(*args,**kwargs):
            if not release.wait(6):
                raise RuntimeError("timed out in simulated work")
            return dict(codex_session_id="only-work",codex_response="finished")
        def converse(text,target,last,stopped,progress):
            self.screen.check(not self.screen.busy and not target and not last)
            self.screen.visible="https://gemini.google.com/app/regular"
            return self.screen.visible,"turn","regular reply"
        self.screen.converse=Mock(side_effect=converse)
        p=self.start("alpha")
        p.router.codex.dispatch.side_effect=execute
        self.until(lambda:p.store.read()["phase"]=="running")
        task=p.store.read()["chat"]
        self.act("setMode",mode="chat")
        self.act("chatSubmit",text="hello")
        self.until(lambda:not p.chat_turn)
        self.assertEqual(p.store.read()["phase"],"running")
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"regular reply")
        self.assertEqual(self.screen.visible,"https://gemini.google.com/app/regular")
        release.set()
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(self.app.snapshot()["inputMode"],"chat")
        self.assertEqual(self.screen.visible,task)
        self.assertEqual([url for url,_ in self.screen.sent],[task,task])
        self.assertEqual(self.screen.converse.call_count,1)
        self.assertEqual(p.router.codex.dispatch.call_count,1)

    def test_pending_echo_keeps_the_desktop_on_the_original_project(self):
        send=self.screen.send
        self.screen.answer.update(alpha="done",beta="done")
        def delayed(*args,**kwargs):
            send(*args,**kwargs)
            if len(self.screen.sent)==1:
                raise adapters.DeliveryPending(adapters.UNCONFIRMED)
        self.screen.send=delayed
        first=self.start("alpha")
        self.until(lambda:self.app.snapshot()["confirming"])
        other=self.start("beta")
        self.until(lambda:other.store.read()["phase"]=="done" and first.store.read()["phase"]=="done")
        self.assertEqual([c for c,_ in self.screen.sent],[first.store.read()["chat"],other.store.read()["chat"]])
        first.router.codex.dispatch.assert_not_called()
        other.router.codex.dispatch.assert_not_called()

    def test_model_is_pinned_for_each_planning_and_review_turn(self):
        first=self.start("alpha",model="Helium")
        self.act("queue",text="use another model",model="Carbon")
        other=self.start("beta")
        self.until(lambda:other.store.read()["phase"]=="done" and first.store.read()["phase"]=="done"
                   and first.store.read()["goal"]=="use another model")
        def choices(project):
            return [m for chat,m in self.screen.models if chat==project.store.read()["chat"]]
        self.assertEqual(choices(first),["Helium","Helium","Carbon"])
        self.assertEqual(choices(other),["Neon","Neon"])

    def test_ready_work_ignores_previous_idle_scan_delay_even_for_cli(self):
        from gcx.state import enqueue
        p=self.app.current
        self.until(lambda:p.pending is None and self.app.scheduler.owner is None)
        p.next_tick=time.monotonic()+60
        p.poll_key=("", "idle")
        self.screen.answer[p.name]="done"
        with p.store.update() as s:
            enqueue(s,"hello","cli")
        self.app.pulse()
        self.assertIsNotNone(p.pending)
        self.assertEqual(p.pending[0],"tick")
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),1)

    def test_withdrawal_window_does_not_block_another_project(self):
        p=self.app.current
        self.app.scheduler.set_limit(1)
        self.until(lambda:p.pending is None and self.app.scheduler.owner is None)
        self.screen.answer[p.name]="done"
        self.act("submit",text="hello")
        self.act("steer",text="wait before sending")
        event=self.app.snapshot()["pendingInstructionIds"][0]
        self.app.pulse()
        self.assertIsNone(p.pending)
        self.assertEqual(p.store.read()["phase"],"queued")
        other=self.start("other")
        self.until(lambda:other.store.read()["phase"]=="waiting")
        self.assertEqual(p.store.read()["phase"],"queued")
        self.select(p.name)
        self.act("withdrawInstruction",id=event)
        self.assertNotIn("instruction_after",p.store.read())
        self.until(lambda:p.store.read()["phase"]=="done")
        sent=[text for chat,text in self.screen.sent if chat==p.store.read()["chat"]]
        self.assertEqual(len(sent),1)
        self.assertNotIn("wait before sending",sent[0])

    def test_turn_speedup_keeps_two_identical_samples(self):
        p=self.app.current
        p.next_tick=time.monotonic()+60
        self.screen.answer[p.name]="done"
        self.act("submit",text="hello")
        self.assertEqual(p.next_tick,0)
        self.until(lambda:p.store.read()["phase"]=="waiting" and p.pending is None)
        self.assertLess(p.next_tick-time.monotonic(),.5)
        self.until(lambda:p.router.seen is not None and p.pending is None)
        self.assertEqual(p.store.read()["phase"],"waiting")
        self.assertLess(p.next_tick-time.monotonic(),.4)
        current=self.screen.views[p.store.read()["chat"]]
        msg=json.loads(current["response"])
        msg["text"]="revised"
        current["response"]=json.dumps(msg)
        self.until(lambda:p.pending is None and p.router.seen[2]==current["response"])
        self.assertEqual(p.store.read()["phase"],"waiting")
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(p.store.read()["summary"],"revised")
        self.assertEqual(len(self.screen.sent),1)

    def test_three_concurrent_fourth_waits_switch_results_and_queues_are_independent(self):
        starts,release={},{}
        calls=[]
        def run(name, mode, prompt, label, *, session, **execution):
            calls.append((name,mode,prompt,label,session))
            starts[name].set()
            if not release[name].wait(9):
                raise RuntimeError("test stalled")
            return dict(codex_session_id="thread-"+name,codex_response="report-"+name)
        projects=[]
        names=("alpha","beta","gamma","delta")
        for name in names:
            starts[name],release[name]=threading.Event(),threading.Event()
            self.addCleanup(release[name].set)
            p=self.start(name)
            p.router.codex.dispatch.side_effect=lambda *a,n=name,**kw:run(n,*a,**kw)
            projects.append(p)
        self.until(lambda:all(starts[name].is_set() for name in names[:3]))
        self.assertFalse(starts["delta"].is_set())
        view=self.app.snapshot()
        self.assertEqual((view["inUse"],view["codexRunning"],view["concurrency"]),(3,3,3))
        self.assertTrue(view["waitingSlot"])
        self.assertEqual(len(self.screen.sent),3)
        self.assertTrue(all(is_open(p.store) for p in projects))
        self.assertFalse(self.app.can_close())
        self.select("alpha")
        self.act("queue",text="local follow-up",permission="ask")
        self.select("beta")
        self.assertFalse(self.app.snapshot()["queue"])
        self.assertEqual(self.app.snapshot()["phase"],"running")
        self.assertNotIn("goal-alpha",json.dumps(self.app.snapshot()))
        self.select("alpha")
        self.act("unqueue",id=self.app.snapshot()["queue"][0]["id"])
        self.select("gamma")
        release["beta"].set()
        self.until(starts["delta"].is_set)
        self.assertEqual(projects[1].store.read()["phase"],"done")
        self.assertEqual(self.app.current,projects[2])
        for event in release.values():
            event.set()
        self.until(lambda:all(p.store.read()["phase"]=="done" for p in projects))
        self.assertEqual(len(calls),4)
        self.assertEqual(len(self.screen.sent),8)
        for p in projects:
            s=p.store.read()
            self.assertEqual((s["session"],s["summary"]),("thread-"+p.name,p.name+"-done"))
            op=next(c for c in calls if c[0]==p.name)
            self.assertEqual((op[1],op[4]),("read",""))
            self.assertIn("goal-"+p.name,op[2])
            rows=[text for chat,text in self.screen.sent if chat==s["chat"]]
            self.assertEqual(len(rows),2)
            self.assertIn("report-"+p.name,rows[-1])
            self.assertTrue(all("goal-"+p.name in row for row in rows))
            for other in set(names)-{p.name}:
                self.assertNotIn("report-"+other,rows[-1])

    def test_switch_while_sending_does_not_steal_the_previous_gemini_reply(self):
        self.screen.hold.clear()
        first=self.start("alpha")
        self.until(self.screen.entered.is_set)
        second=self.start("beta")
        self.assertEqual(self.app.current,second)
        self.assertEqual(first.store.read()["phase"],"sending")
        self.assertTrue(self.app.snapshot()["waitingDesktop"])
        snap=self.app.snapshot()
        self.assertEqual(snap["waitingForProject"],first.name)
        self.assertEqual(next(p for p in snap["projects"] if p["current"])["waitingForProject"],first.name)
        self.screen.frozen=True
        self.screen.hold.set()
        self.until(lambda:first.store.read()["phase"]=="waiting")
        for _ in range(8):
            self.app.pulse()
            time.sleep(.005)
        self.assertEqual(self.screen.visible,first.store.read()["chat"])
        self.assertEqual(len(self.screen.sent),1)
        self.screen.frozen=False
        self.until(lambda:all(p.store.read()["phase"]=="done" for p in (first,second)))

    def test_busy_before_navigation_defers_connection_and_sends_once(self):
        reconnect=self.screen.reconnect
        self.screen.reconnect=Mock(side_effect=adapters.GeminiBusy())
        second=self.start("beta")
        self.until(lambda:bool(second.retry_at))
        snap=self.app.snapshot()
        self.assertTrue(snap["waitingDesktop"])
        self.assertFalse(snap["error"])
        self.assertEqual(snap["phase"],"queued")
        self.assertFalse(self.screen.sent)
        self.screen.reconnect=reconnect
        second.retry_at=0
        self.until(lambda:second.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2) # request and report
        second.router.codex.dispatch.assert_called_once()

    def test_transient_failure_during_plan_and_review_only_restores_observer(self):
        read=self.screen.read
        interrupted=set()
        def flaky(chat):
            count=len(self.screen.sent)
            if count and count not in interrupted:
                interrupted.add(count)
                raise subprocess.TimeoutExpired("read",20)
            return read(chat)
        self.screen.read=flaky
        p=self.start("alpha")
        for count in (1,2):
            self.until(lambda:len(interrupted)==count and p.recovery_reason=="reply")
            self.assertFalse(p.error)
            self.assertEqual(len(self.screen.sent),count)
            self.assertEqual(p.store.read()["phase"],"waiting")
            self.assertTrue(self.app.snapshot()["recovering"])
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        self.assertEqual(self.screen.navigation.count(self.screen.visible),3)
        self.assertFalse(self.app.snapshot()["recovering"])
        p.router.codex.dispatch.assert_called_once()

    def interrupt_idle_read(self):
        p=self.app.current
        self.until(lambda:not p.pending and not self.app.scheduler.owner)
        self.screen.exited=Mock(return_value=True)
        with patch.object(self.screen,"read",side_effect=RuntimeError("发现可用对话数 0")):
            self.until(lambda:bool(p.error or p.recovery_reason))
        return p

    def test_exit_after_completion_restores_same_task_without_replay(self):
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="done")
        before=p.store.read()
        history=p.store.events()
        sent=self.screen.sent.copy()
        self.interrupt_idle_read()
        self.assertEqual(p.recovery_reason,"idle")
        self.assertGreater(p.retry_at,time.monotonic())
        self.screen.visible=None
        self.until(lambda:not p.recovery_reason)
        self.assertTrue(p.linked)
        self.assertEqual(self.screen.visible,before["chat"])
        self.screen.exited.assert_called_once()
        self.assertEqual(p.store.events(),history)
        after=p.store.read()
        for key in ("job","phase","step","chat","last","queue"):
            self.assertEqual(after.get(key),before.get(key))
        self.assertEqual(self.screen.sent,sent)
        p.router.codex.dispatch.assert_called_once()

    def test_idle_reconnect_skips_commands_already_visible_on_reopen(self):
        p=self.interrupt_idle_read()
        chat=p.store.read()["chat"]
        self.screen.views[chat].update(last="offline",question="gcx offline command")
        self.until(lambda:p.store.read()["last"]=="offline" and not p.pending)
        self.assertEqual(p.store.read()["phase"],"idle")
        self.assertFalse(self.screen.sent)
        self.assertFalse(p.store.events())

    def test_temporarily_unreadable_live_desktop_is_not_navigated(self):
        p=self.interrupt_idle_read()
        self.screen.exited.return_value=False
        before=self.screen.navigation.copy()
        self.until(lambda:not p.recovery_reason)
        self.assertTrue(p.linked)
        self.screen.exited.assert_called_once()
        self.assertEqual(self.screen.navigation,before)
        self.assertFalse(self.screen.sent)

    def test_idle_exit_respects_disabled_auto_connect(self):
        self.app.automatic=False
        p=self.interrupt_idle_read()
        self.assertFalse(p.recovery_reason)
        self.assertFalse(p.linked)
        self.screen.exited.assert_not_called()

    def test_manual_stop_during_idle_retry_stays_disconnected(self):
        p=self.interrupt_idle_read()
        self.act("stopConnect")
        self.until(lambda:not self.app.scheduler.owner)
        self.assertFalse(p.linked or p.recovery_reason)
        self.assertTrue(p.disconnected_by_user)
        self.screen.exited.assert_not_called()

    def test_chat_mode_suspends_idle_relaunch_until_work_is_selected(self):
        p=self.interrupt_idle_read()
        self.act("setMode",mode="chat")
        self.app.scheduler.next_chat_check=time.monotonic()+30
        self.app.pulse()
        self.assertFalse(p.linked or p.recovery_reason)
        self.screen.exited.assert_not_called()
        self.act("setMode",mode="work")
        self.until(lambda:p.linked)
        self.assertFalse(self.screen.sent)

    def test_idle_reconnect_rejects_a_different_conversation(self):
        p=self.interrupt_idle_read()
        before=p.store.read()
        self.screen.reconnect=Mock(return_value=self.screen.add("other"))
        self.until(lambda:bool(p.error))
        self.assertFalse(p.linked or p.recovery_reason)
        self.assertEqual(p.store.read()["chat"],before["chat"])
        self.assertEqual(p.store.read()["last"],before["last"])
        self.assertFalse(self.screen.sent)

    def test_exit_during_codex_resumes_only_the_pending_report(self):
        read=self.screen.read
        def missing_window(chat):
            if self.screen.visible is None:
                raise RuntimeError("发现可用对话数 0")
            return read(chat)
        def execute(*args,**kwargs):
            self.screen.visible=None
            return dict(codex_session_id="original",codex_response="report")
        self.screen.read=missing_window
        p=self.start("alpha")
        p.router.codex.dispatch.side_effect=execute
        self.until(lambda:p.recovery_reason=="connection")
        self.assertEqual(p.store.read()["phase"],"report")
        self.assertEqual(len(self.screen.sent),1)
        p.retry_at=0
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def test_switch_during_idle_retry_only_restores_selected_project(self):
        first=self.interrupt_idle_read()
        self.screen.visible=None
        nav=len(self.screen.navigation)
        second=self.select("beta")
        self.until(lambda:second.linked and not self.app.scheduler.owner)
        self.assertEqual(self.screen.navigation[nav:],[second.store.read()["chat"]])
        self.assertFalse(first.recovery_reason)
        self.assertFalse(self.screen.sent)
        self.select("alpha")
        self.until(lambda:first.linked and self.screen.visible==first.store.read()["chat"])
        self.assertFalse(self.screen.sent)

    def test_project_name_retries_saved_work_after_blocked_switch(self):
        first=self.app.current
        second=self.select("beta")
        self.until(lambda:second.linked and not self.app.scheduler.owner)
        self.screen.draft=True
        self.select("alpha")
        self.assertTrue(self.app.snapshot()["recovering"])
        self.until(lambda:bool(first.error))
        self.assertEqual(self.screen.visible,second.store.read()["chat"])
        self.screen.draft=False
        self.select("beta")
        self.until(lambda:second.linked and not second.recovery_reason and not self.app.scheduler.owner)
        self.select("alpha")
        self.until(lambda:first.linked and not first.pending)
        self.assertEqual(self.screen.visible,first.store.read()["chat"])
        self.assertFalse(self.screen.sent or first.error)
        self.act("disconnect")
        self.select("beta")
        self.select("alpha")
        self.app.pulse()
        self.assertFalse(first.pending or first.linked or first.recovery_reason)

    def test_resident_work_switches_always_verify_destination_and_skip_old_commands(self):
        first=self.app.current
        second=self.select("beta")
        self.until(lambda:second.linked and not self.app.scheduler.owner)
        for p in (first,second,first,second):
            chat=p.store.read()["chat"]
            self.screen.views[chat].update(last="latest-"+p.name,question="gcx old command")
            self.select(p.name)
            self.assertTrue(self.app.snapshot()["recovering"])
            self.until(lambda:not p.recovery_reason and not self.app.scheduler.owner)
            self.assertTrue(p.linked)
            self.assertEqual(self.screen.visible,chat)
            self.assertEqual(p.store.read()["last"],"latest-"+p.name)
            self.assertEqual(p.store.read()["phase"],"idle")
        self.assertFalse(self.screen.sent)

    def test_unsent_report_button_completes_original_job_without_rerunning(self):
        send=self.screen.send
        blocked=[]
        def send_once(chat,after,text,**kwargs):
            if self.screen.sent and not blocked:
                blocked.append(text)
                raise adapters.NotSubmitted("The Gemini chat changed or has a draft. Nothing was sent.")
            send(chat,after,text,**kwargs)
        self.screen.send=send_once
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="error" and not p.pending)
        state=self.app.snapshot()
        self.assertTrue(state["canSubmitReport"])
        self.assertFalse(state["canRecheck"])
        self.act("disconnect")
        self.act("submitReport",tag=state["tag"])
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(p.store.read()["job"],state["job"])
        self.assertEqual(len(self.screen.sent),2)
        self.assertIn('"剩余次数":0',self.screen.sent[-1][1])
        p.router.codex.dispatch.assert_called_once()

    def test_submit_stranded_receipt_through_reconnect_and_review(self):
        send=self.screen.send
        blocked=[]
        def interrupt(chat,after,text,**kwargs):
            if self.screen.sent and not blocked:
                self.screen.views[chat]["draft"]=True
                self.screen.draft=True
                blocked.append((chat,after,text))
                raise adapters.NotSubmitted("Gemini could not open in the background. Nothing was sent.")
            send(chat,after,text,**kwargs)
        self.screen.send=interrupt
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="error" and not p.pending)
        self.act("disconnect")
        state=p.store.read()
        self.assertTrue(self.app.snapshot()["canSubmitReport"])
        desktop=adapters.Desktop.__new__(adapters.Desktop)
        desktop.inspect=lambda:self.screen.views[self.screen.visible].copy()
        def operation(op,**data):
            if op=="open":
                return {"opened":True}
            self.assertEqual((data["chat"],data["after"],data["body"]),blocked[0])
            if op=="check_task_draft":
                return {"matches":True}
            self.assertEqual(op,"send")
            self.assertTrue(data["reuseReport"])
            self.assertNotIn("pictures",data)
            self.screen.draft=False
            self.screen.views[data["chat"]]["draft"]=False
            send(data["chat"],data["after"],data["body"])
            return {"sent":True}
        desktop.call=Mock(side_effect=operation)
        desktop.read=self.screen.read
        p.router.desktop=desktop
        self.act("submitReport",tag=state["tag"])
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual([op.args[0] for op in desktop.call.call_args_list].count("send"),1)
        self.assertEqual(len(self.screen.sent),2)
        self.assertEqual(p.store.read()["job"],state["job"])
        p.router.codex.dispatch.assert_called_once()

    def test_already_linked_busy_client_waits_and_uses_original_queue_once(self):
        p=self.start("alpha")
        chat=self.screen.visible
        self.screen.views[chat]["busy"]=True
        self.until(lambda:p.recovery_reason=="busy")
        self.assertFalse(self.screen.sent)
        self.screen.views[chat]["busy"]=False
        p.retry_at=0
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def test_stop_while_reconnecting_releases_client_without_resend(self):
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="waiting" and not p.pending)
        self.screen.read=Mock(side_effect=adapters.WindowLoading())
        self.until(lambda:p.recovery_reason=="reply")
        self.act("stopConnect")
        self.until(lambda:self.app.scheduler.owner is None)
        self.assertFalse(p.linked)
        self.assertFalse(p.recovery_reason)
        self.assertEqual(len(self.screen.sent),1)
        self.assertEqual(p.store.read()["phase"],"waiting")
        p.router.codex.dispatch.assert_not_called()

    def test_draft_during_wait_preserves_the_turn_and_allows_manual_reconnect(self):
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="waiting" and not p.pending)
        chat=self.screen.visible
        self.screen.views[chat]["draft"]=True
        self.until(lambda:bool(p.error))
        self.assertFalse(p.recovery_reason)
        self.assertEqual(p.store.read()["phase"],"waiting")
        self.assertTrue(self.screen.views[chat]["draft"])
        self.assertEqual(len(self.screen.sent),1)
        self.screen.views[chat]["draft"]=False
        self.act("reconnect")
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def check_once(self, p):
        p.next_watch=0
        self.until(lambda:self.app.scheduler.work_check is not None)
        self.until(lambda:self.app.scheduler.work_check is None)

    def test_idle_home_recovers_after_attachment_only_for_original_project(self):
        p=self.start("alpha")
        chat=self.screen.visible
        self.screen.views[chat].update(hasAttachments=True,draft=True)
        self.until(lambda:p.watch_reason=="attachments")
        self.screen.views[chat].update(hasAttachments=False,draft=False)
        home=dict(chat=chat.rsplit("/",1)[0],last="",foreground=False,blank=True,
                  draft=False,busy=False,editorEnabled=True,taskMode=False)
        self.screen.inspect=Mock(return_value=home)
        self.screen.restore_idle=Mock(return_value=self.screen.views[chat].copy())
        for extra in (dict(chat="https://gemini.google.com/app/another"),dict(chat="https://gemini.google.com/u/2/app"),
                      dict(foreground=True),dict(temporary=True),dict(busy=True),dict(hasAttachments=True),
                      dict(hasQuery=True),dict(hasAnswer=True),dict(draft=True),dict(cloaked=True),dict(editorEnabled=False)):
            self.screen.inspect.return_value=dict(home,**extra)
            self.check_once(p)
            self.assertFalse(p.linked)
            self.screen.restore_idle.assert_not_called()
        self.screen.inspect.return_value=home
        self.check_once(p)
        self.assertEqual(p.watch_reason,"home")
        self.screen.restore_idle.assert_not_called()
        self.assertTrue(self.app.scheduler.client.handle is None)
        self.check_once(p)
        self.assertTrue(p.linked)
        self.screen.restore_idle.assert_called_once_with(chat,"home")
        self.until(lambda:p.store.read()["phase"]=="done")
        p.router.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.sent),2)

    def test_limits_recovery_on_completed_task_never_executes_another_step(self):
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="done")
        original=p.store.read()
        chat=original["chat"]
        with patch.object(self.screen,"read",side_effect=RuntimeError(adapters.USAGE_OPEN)):
            self.until(lambda:bool(p.watch_reason))
        self.screen.restore_idle=Mock(return_value=self.screen.views[chat].copy())
        with patch.object(self.screen,"inspect",side_effect=RuntimeError(adapters.USAGE_OPEN)):
            self.check_once(p)
            self.assertEqual(p.watch_reason,"usage")
            self.screen.restore_idle.assert_not_called()
            self.check_once(p)
        self.screen.restore_idle.assert_called_once_with(chat,"usage")
        self.assertTrue(p.linked)
        self.assertEqual(p.store.read()["phase"],"done")
        self.assertEqual(p.store.read()["last"],original["last"])
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def test_attachment_block_on_receipt_watches_until_clear_and_finishes_once(self):
        p=self.start("alpha")
        chat=p.store.read()["chat"]
        def leave_attachment(*args,**kwargs):
            self.screen.views[chat].update(draft=True,hasAttachments=True)
            return dict(codex_session_id="first",codex_response="saved receipt")
        p.router.codex.dispatch.side_effect=leave_attachment
        self.until(lambda:p.watch_reason=="attachments")
        saved=p.store.read()
        self.assertEqual(saved["phase"],"report")
        self.assertEqual(self.app.snapshot()["watchReason"],"attachments")
        self.assertFalse(p.linked)
        self.assertGreater(p.next_watch,time.monotonic())
        navigation=self.screen.navigation.copy()
        self.check_once(p)
        self.assertIsNone(self.app.scheduler.client.handle)
        self.assertFalse(self.app.scheduler.admitted)
        self.assertTrue(self.screen.views[chat]["hasAttachments"])
        self.screen.views[chat].update(hasAttachments=False)
        self.check_once(p)
        self.assertEqual(self.app.snapshot()["watchReason"],"draft")
        self.assertEqual(len(self.screen.sent),1)
        self.screen.views[chat].update(draft=False)
        self.check_once(p)
        self.assertTrue(p.linked)
        self.assertFalse(p.error or p.watch_reason or p.stop.is_set())
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(p.store.read()["job"],saved["job"])
        self.assertEqual(p.store.read()["session"],"first")
        self.assertEqual(self.screen.navigation,navigation)
        self.assertEqual(len(self.screen.sent),2)
        self.assertIn("saved receipt",self.screen.sent[-1][1])
        p.router.codex.dispatch.assert_called_once()

    def test_reconnect_failure_only_observes_original_idle_turn_after_user_clears_draft(self):
        p=self.start("alpha")
        chat=self.screen.visible
        self.screen.views[chat]["draft"]=True
        self.until(lambda:bool(p.error))
        with patch.object(self.screen,"reconnect",side_effect=RuntimeError(adapters.TASK_DRAFT)):
            self.act("reconnect")
            self.until(lambda:p.watch_reason=="draft")
        self.screen.views[chat]["draft"]=False
        original=self.screen.views[chat].copy()
        for change in (dict(taskMode=False),dict(temporary=True),dict(chat="other"),dict(busy=True),
                       dict(editorEnabled=False),dict(last="another"),dict(hasAttachments=True)):
            self.screen.views[chat]=dict(original,**change)
            self.check_once(p)
            self.assertFalse(p.linked,change)
            self.assertEqual(p.store.read()["last"],original["last"])
        self.screen.views[chat]=original
        with patch.object(self.screen,"inspect",side_effect=subprocess.TimeoutExpired("inspect",10)):
            self.check_once(p)
            self.assertEqual(p.watch_reason,"connection")
        with patch.object(self.screen,"read",return_value=dict(original,draft=True)):
            self.check_once(p)
        self.assertFalse(self.screen.sent)
        self.check_once(p)
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def test_watch_after_draft_only_recovers_waiting_echo_without_resending(self):
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="waiting" and not p.pending)
        chat=self.screen.visible
        self.screen.views[chat]["draft"]=True
        self.until(lambda:p.watch_reason=="draft")
        self.screen.views[chat].update(draft=False,question="gcx another task")
        self.check_once(p)
        self.assertEqual(p.watch_reason,"changed")
        self.assertFalse(p.linked)
        self.assertEqual(len(self.screen.sent),1)
        self.screen.views[chat]["question"]=self.screen.sent[0][1]
        self.check_once(p)
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual(len(self.screen.sent),2)
        p.router.codex.dispatch.assert_called_once()

    def test_passive_check_respects_pause_stop_and_late_completion(self):
        p=self.start("alpha")
        self.screen.views[self.screen.visible]["draft"]=True
        self.until(lambda:bool(p.watch_reason))
        self.act("pause")
        p.next_watch=0
        self.app.pulse()
        self.assertIsNone(self.app.scheduler.work_check)
        self.assertFalse(self.app.snapshot()["watchReason"])
        with patch.object(self.screen,"reconnect",side_effect=RuntimeError(adapters.TASK_DRAFT)):
            self.act("resume")
            self.until(lambda:p.watch_reason=="draft")
        self.screen.views[self.screen.visible]["draft"]=False
        p.next_watch=0
        self.until(lambda:self.app.scheduler.work_check is not None)
        self.act("stopConnect")
        self.until(lambda:self.app.scheduler.work_check is None)
        self.assertTrue(p.disconnected_by_user)
        self.assertFalse(p.linked or p.watch_reason or self.screen.sent)
        self.assertFalse(self.app.snapshot()["autoConnectEnabled"])
        p.router.codex.dispatch.assert_not_called()

    def test_disabled_auto_connect_never_watches_a_draft(self):
        p=self.start("alpha")
        self.app.automatic=False
        self.screen.views[self.screen.visible]["draft"]=True
        self.until(lambda:bool(p.error))
        self.assertFalse(p.watch_reason or p.linked)
        self.assertFalse(self.screen.sent)

    def test_busy_before_navigation_expires_without_consuming_task(self):
        self.screen.reconnect=Mock(side_effect=adapters.GeminiBusy())
        p=self.start("beta")
        self.until(lambda:bool(p.retry_at))
        p.busy_until=time.monotonic()-1
        p.retry_at=0
        self.until(lambda:bool(p.error))
        self.assertIn("still replying",p.error)
        self.assertFalse(self.app.snapshot()["waitingDesktop"])
        self.assertEqual(p.store.read()["phase"],"queued")
        self.assertFalse(self.screen.sent)
        p.router.codex.dispatch.assert_not_called()

    def test_cancel_deferred_connection_clears_wait_indicator(self):
        self.screen.reconnect=Mock(side_effect=adapters.GeminiBusy())
        p=self.start("beta")
        self.until(lambda:bool(p.retry_at))
        self.act("stopConnect")
        self.until(lambda:not p.pending)
        self.assertFalse(self.app.snapshot()["waitingDesktop"])
        self.assertFalse(self.screen.sent)
        self.assertEqual(p.store.read()["phase"],"queued")

    def test_cancel_one_running_task_keeps_the_other_alive(self):
        waiting=threading.Event()
        self.addCleanup(waiting.set)
        a=self.start("alpha")
        b=self.start("beta")
        a.router.codex.dispatch.side_effect=lambda *args,**kwargs: (
            waiting.wait(7) and dict(codex_response="must never be reported"))
        self.until(lambda:a.store.read()["phase"]=="running")
        self.select("alpha")
        self.act("cancel")
        self.select("beta")
        self.until(lambda:b.store.read()["phase"]=="done")
        self.assertTrue(a.store.read()["cancel_after"])
        waiting.set()
        self.until(lambda:a.store.read()["phase"]=="cancelled")
        self.assertEqual([c for c,_ in self.screen.sent].count(a.store.read()["chat"]),1)
        self.assertEqual(b.store.read()["summary"],"beta-done")

    def test_approval_pause_and_draft_do_not_grant_writes_to_another_project(self):
        self.screen.answer["alpha"]="edit"
        self.act("submit",text="goal-alpha",permission="ask")
        a=self.app.current
        a.router.codex=Mock()
        self.until(lambda:a.store.read()["phase"]=="approve")
        self.act("pause")
        b=self.start("beta")
        self.until(lambda:b.store.read()["phase"]=="done")
        self.assertEqual(a.store.read()["phase"],"approve")
        a.router.codex.dispatch.assert_not_called()
        self.assertEqual(b.router.codex.dispatch.call_args.args[0],"read")
        self.screen.draft=True
        c=self.start("gamma")
        self.until(lambda:bool(c.error))
        self.assertEqual(c.store.read()["phase"],"queued")
        c.router.codex.dispatch.assert_not_called()
        self.assertEqual(len(self.screen.sent),3)
        self.assertEqual(self.app.snapshot()["inUse"],0)

    def test_background_failure_and_nested_project_release_capacity(self):
        a=self.start("alpha")
        entered=threading.Event()
        gate=threading.Event()
        self.addCleanup(gate.set)
        def fail(*args, **kwargs):
            entered.set()
            gate.wait(6)
            raise RuntimeError("test failure")
        a.router.codex.dispatch.side_effect=fail
        self.until(entered.is_set)
        b=self.start("alpha/sub")
        self.until(lambda:b.linked)
        self.app.pulse()
        self.assertTrue(self.app.snapshot()["nested"])
        b.router.codex.dispatch.assert_not_called()
        gate.set()
        self.until(lambda:b.store.read()["phase"]=="done")
        self.assertEqual(a.store.read()["phase"],"error")
        self.assertEqual(b.store.read()["summary"],"sub-done")

    def test_ten_workers_and_custom_limit_share_real_project_slots(self):
        release = threading.Event()
        self.addCleanup(release.set)
        def execute(*args, **kwargs):
            if not release.wait(25):
                raise RuntimeError("test stalled")
            return dict(codex_response="ready")
        self.act("parallelLimit", count=10)
        projects = [self.start("worker"+str(n)) for n in range(12)]
        for p in projects:
            p.router.codex.dispatch.side_effect = execute
        def started(n):
            return sum(p.router.codex.dispatch.called for p in projects)==n
        self.until(lambda:started(10), seconds=16)
        self.assertEqual(self.app.snapshot()["inUse"], 10)
        self.assertEqual(len(self.app.scheduler.waiting), 2)
        self.act("parallelLimit", count=11)
        self.until(lambda:started(11))
        self.assertFalse(projects[-1].router.codex.dispatch.called)
        self.act("parallelLimit", count=32)
        self.until(lambda:started(12))
        self.assertEqual(self.app.snapshot()["concurrency"], 32)
        self.act("parallelLimit", count="auto")
        self.app.pulse()
        view = self.app.snapshot()
        self.assertLessEqual(view["concurrency"], 3)
        self.assertIn("cpu", view["autoConcurrency"])
        self.assertEqual(view["inUse"], 12)
        self.act("parallelLimit", count=3)
        self.assertIsNone(self.app.snapshot()["autoConcurrency"])
        release.set()
        self.until(lambda:all(p.store.read()["phase"]=="done" for p in projects),seconds=16)
        self.assertTrue(all(p.router.codex.dispatch.call_count==1 for p in projects))

    def test_lowering_limit_never_interrupts_running_projects(self):
        a,b,c=[self.start(n) for n in ("alpha","beta","gamma")]
        unblock=threading.Event()
        self.addCleanup(unblock.set)
        def hold(*args,**kwargs):
            unblock.wait(8)
            return dict(codex_response="ready")
        a.router.codex.dispatch.side_effect=b.router.codex.dispatch.side_effect=hold
        for bad in (0,-1,True,"1",None,33,1.5,"AUTO"):
            with self.assertRaises(ValueError):
                self.act("parallelLimit",count=bad)
        self.act("parallelLimit",count=2)
        self.until(lambda:self.app.snapshot()["codexRunning"]==2)
        self.act("parallelLimit",count=1)
        self.app.pulse()
        self.assertEqual(self.app.snapshot()["inUse"],2)
        self.assertEqual(self.app.snapshot()["concurrency"],1)
        self.assertTrue(self.app.snapshot()["waitingSlot"])
        c.router.codex.dispatch.assert_not_called()
        unblock.set()
        self.until(lambda:c.store.read()["phase"]=="done")
        self.assertTrue(all(p.store.read()["phase"]=="done" for p in (a,b)))

    def test_two_console_windows_share_one_gemini_turn_and_never_swap_results(self):
        second=Console(self.folder("beta"),self.home)
        self.addCleanup(second.close)
        a=self.start("alpha")
        second.automatic=True
        b=second.current
        b.router.codex=Mock()
        b.router.codex.dispatch.return_value=dict(codex_response="beta result")
        self.screen.frozen=True
        self.until(lambda:a.store.read()["phase"]=="waiting")
        second.startup()
        state=second.store.read()
        second.handle(dict(cmd="submit",path=second.store.path,job=state["job"],phase=state["phase"],
                           text="goal-beta",permission="read"))
        for _ in range(3):
            second.pulse()
            self.assertIsNone(b.pending[1])
        self.screen.frozen=False
        def done():
            b.next_tick=0
            second.pulse()
            return all(p.store.read()["phase"]=="done" for p in (a,b))
        self.until(done)
        for p in (a,b):
            self.assertEqual(p.store.read()["summary"],p.name+"-done")
            p.router.codex.dispatch.assert_called_once()
            self.assertFalse(p.error)

    def test_slot_leases_work_across_consoles_and_ignore_stale_names(self):
        consoles=[self.app]
        for name in ("alpha/sub","beta","gamma","delta"):
            c=Console(self.folder(name),self.home)
            consoles.append(c)
            self.addCleanup(c.close)
        for c in consoles:
            c.current.linked=True
            s=c.store.read()
            c.handle(dict(cmd="submit",path=c.store.path,job=s["job"],phase=s["phase"],
                          text="local only",permission="read"))
            c.scheduler.admit(c.states())
        self.assertEqual([c.snapshot()["inUse"] for c in consoles],[1,0,1,1,0])
        self.assertTrue(consoles[1].snapshot()["nested"])
        self.act("cancel")
        self.app.scheduler.admit(self.app.states())
        child=consoles[1]
        child.scheduler.admit(child.states())
        self.assertEqual(child.snapshot()["inUse"],1)
        self.assertFalse(child.snapshot()["nested"])

    def test_same_project_reuses_only_the_current_job_session(self):
        p=self.start("alpha")
        self.act("queue",text="next goal",permission="read")
        self.screen.answer["alpha"]="read"
        calls=[]
        def execute(mode,prompt,label,*,session,**execution):
            calls.append((label,session))
            if len(calls)==2:
                self.screen.answer["alpha"]="done"
            return dict(codex_session_id="session-"+str(len(calls)),codex_response="report")
        p.router.codex.dispatch.side_effect=execute
        first=p.store.read()["job"]
        self.until(lambda:p.store.read()["job"]!=first)
        self.screen.answer["alpha"]="read"
        self.until(lambda:len(calls)==3)
        self.screen.answer["alpha"]="done"
        self.until(lambda:p.store.read()["phase"]=="done")
        self.assertEqual([x[1] for x in calls],["","session-1",""])
        self.assertEqual([x[0] for x in calls[:2]],[f"GCX-{first}-1",f"GCX-{first}-2"])
        self.assertEqual(p.store.read()["session"],"session-3")

    def test_pausing_an_unanswered_turn_cannot_hold_the_desktop_forever(self):
        self.screen.frozen=True
        p=self.start("alpha")
        self.until(lambda:p.store.read()["phase"]=="waiting")
        self.act("pause")
        with p.store.update() as s:
            s["deadline"]=1
        self.until(lambda:p.store.read()["phase"]=="error")
        self.screen.frozen=False
        self.screen.busy=None
        b=self.start("beta")
        self.until(lambda:b.store.read()["phase"]=="done")
        p.router.codex.dispatch.assert_not_called()
        self.assertEqual(sum(chat==p.store.read()["chat"] for chat,_ in self.screen.sent),1)

    def test_loop_never_resends_when_same_chat_has_a_user_draft(self):
        p=self.start("alpha")
        self.screen.views[self.screen.visible]["draft"]=True
        self.until(lambda:bool(p.error))
        self.assertFalse(p.linked)
        self.assertEqual(p.store.read()["phase"],"queued")
        self.assertEqual(self.screen.sent,[])
        self.assertTrue(self.screen.views[self.screen.visible]["draft"])

    def test_local_pending_step_is_not_dispatched_after_a_stale_approval(self):
        p=self.start("alpha")
        with p.store.update() as state:
            state.update(phase="run",mode="read",tag="first")
        old=p.store.read()
        with p.store.update() as state:
            state.update(tag="changed")
        self.assertEqual(p.router.run_step(old,p.stop),"任务已更新")
        p.router.codex.dispatch.assert_not_called()

    @unittest.skipUnless(adapters.CX.is_file(), "Requires the installed /cx bridge")
    def test_three_real_bridge_processes_in_distinct_workspaces_with_offline_codex(self):
        # Use the installed bridge with a disposable home and fake runner. Each
        # process must actually be alive when the other two reach the barrier.
        wrapper=self.root/"bridge_entry.py"
        runner=self.root/"offline_runner.py"
        wrapper.write_text(
            "from pathlib import Path\nimport sys\n"
            f"sys.path.insert(0,{str(adapters.CX.parent)!r})\n"
            "import bridge\n"
            "d=Path(__file__).parent\n"
            "bridge.BRIDGE_DIR=d/'bridge'\nbridge.CODEX_DIR=d/'empty'\n"
            "bridge.DELEGATE_SCRIPT=d/'offline_runner.py'\n"
            "if sys.argv[1]=='dispatch':\n"
            " assert sys.argv[2:4]==['','low']\n"
            " del sys.argv[2:4]\n"
            "if sys.argv[1]=='dispatch':assert '--new-session' in sys.argv\n"
            "raise SystemExit(bridge.main())\n",encoding="utf8")
        runner.write_text(
            "from pathlib import Path\nimport json,os,sys,time\n"
            "def arg(key):return sys.argv[sys.argv.index(key)+1]\n"
            "d=Path(__file__).parent\np=Path(arg('--workspace'))\n"
            "assert p.parent==d and 'goal-'+p.name in arg('--prompt')\n"
            "assert arg('--runner')=='codex' and arg('--mode')=='read' and '--session' not in sys.argv\n"
            "(d/(p.name+'.ready')).write_text(str(os.getpid()))\n"
            "for _ in range(800):\n"
            " if (d/(p.name+'.go')).exists():break\n"
            " time.sleep(.02)\n"
            "else:raise RuntimeError('barrier timed out')\n"
            "print(json.dumps(dict(status='completed',exit_code=0,session_id='cx-'+p.name,"
            "response='checked-'+p.name)))\n",encoding="utf8")
        names=["alpha","beta","gamma","delta"]
        with patch.object(adapters,"CX",wrapper),patch.object(adapters,"DISPATCH",wrapper),patch.object(adapters,"DELEGATE",runner):
            try:
                projects=[self.start(n,fake=False) for n in names]
                self.until(lambda:len(list(self.root.glob("*.ready")))==3,12)
                pids={(self.root/(n+".ready")).read_text() for n in names[:3]}
                self.assertEqual(len(pids),3)
                self.assertFalse((self.root/"delta.ready").exists())
                self.assertEqual(self.app.snapshot()["codexRunning"],3)
                self.select("beta")
                (self.root/"gamma.go").touch()
                self.until(lambda:(self.root/"delta.ready").exists(),12)
                self.assertEqual(projects[2].store.read()["phase"],"done")
            finally:
                for n in names:
                    (self.root/(n+".go")).touch()
            self.until(lambda:all(p.store.read()["phase"]=="done" for p in projects),12)
            for p in projects:
                self.assertEqual(p.store.read()["session"],"cx-"+p.name)
                self.assertEqual(p.router.codex.pull()["latest_summary"],"checked-"+p.name)

    def test_task_session_is_reused_only_within_one_job_and_wrong_report_is_rejected(self):
        p=self.app.current
        response=dict(exit_code=0,mode="read",workspace=p.store.path,codex_response="ok",
                      milestone="first",codex_session_id="my-session")
        with patch.object(p.router.codex,"call",return_value=response) as call:
            p.router.codex.dispatch("read","check","first",session="")
            self.assertIn("--new-session",call.call_args.args)
            response["milestone"]="second"
            p.router.codex.dispatch("read","more","second",session="my-session")
            args=call.call_args.args
            self.assertEqual(args[args.index("--session")+1],"my-session")
            with self.assertRaises(RuntimeError):
                p.router.codex.dispatch("read","more","wrong",session="my-session")
            response["workspace"]=str(self.root)
            with self.assertRaises(RuntimeError):
                p.router.codex.dispatch("read","more","second",session="my-session")
