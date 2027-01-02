"""Exercise UI actions against disposable local state, with no external model calls."""
from __future__ import annotations

import sqlite3
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from gcx.gui import Console
from gcx import knowledge, progress
from gcx.instance import FileLock
from gcx.router import request, task_prompt
from gcx.state import log, enqueue, queue_followup, start_next, Store


class ConsoleTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.work = self.root / "Local 项目"
        self.work.mkdir()
        self.app = Console(self.work, self.root / "data")
        self.addCleanup(self.app.close)
        self.notices = []
        self.app.emit = lambda kind, **data: self.notices.append((kind,data))

    def action(self, cmd, **fields):
        s = self.app.snapshot()
        if cmd=="reply":
            fields={"step":s["step"],"tag":s["tag"],**fields}
        self.app.handle({**{k:s[k] for k in ("path","job","phase")},"cmd":cmd,**fields})

    def finish(self):
        for _ in range(200):
            if self.app.pulse():
                return
            time.sleep(.01)
        self.fail("Worker did not finish")

    def test_task_instructions_are_scoped_to_the_current_job_only(self):
        self.action("submit",text="Original task",model="Helium",permission="read")
        self.action("queue",text="Separate task",permission="task")
        before=self.app.snapshot()
        self.assertTrue(before["canSteer"])
        self.action("steer",text="保留标题",model="Carbon",permission="task")
        after=self.app.snapshot()
        for key in ("queue","job","permission","goal","model","execution","taskSince","phase"):
            self.assertEqual(before[key],after[key],key)
        self.assertEqual(after["pendingInstructions"],1)
        self.assertEqual(after["events"][-1]["kind"],"Task instruction")
        self.assertEqual(after["events"][-1]["role"],"user")
        self.assertIn(("instructionAdded",dict(path=after["path"],job=after["job"],text="保留标题")),self.notices)
        for attempt in (dict(job="other"),dict(path="other"),dict(phase="held"),dict(text=" "),
                        dict(text=None),dict(text="A"*2801),dict(text="\u0001"*2100)):
            with self.assertRaises(ValueError):
                self.action("steer",**{"text":"Wrong",**attempt})
        self.action("setMode",mode="chat")
        with self.assertRaises(ValueError):
            self.action("steer",text="Wrong")
        self.action("setMode",mode="work")
        self.assertEqual(self.app.store.read()["pending_instructions"],["保留标题"])
        self.action("cancel")
        self.assertFalse(self.app.snapshot()["canSteer"])
        self.action("startNext",id=after["queue"][0]["id"])
        with self.assertRaises(ValueError):
            self.action("steer",job=after["job"],text="Wrong")
        self.assertEqual(self.app.snapshot()["pendingInstructions"],0)

    def test_withdraw_targets_one_pending_event_and_preserves_the_job_and_queue(self):
        self.action("submit",text="当前任务",permission="read")
        self.action("queue",text="下一项",permission="task")
        with self.app.store.update() as s:
            s.update(phase="running",step=1,session="cx-1")
        for text in ("保留标题","只改图标","保留标题"):
            self.action("steer",text=text)
        before=self.app.snapshot()
        first,middle,last=before["pendingInstructionIds"]
        self.assertEqual([e["id"] for e in before["events"] if e["kind"]=="Task instruction"],
                         [first,middle,last])
        for args in (dict(job="other"),dict(path="elsewhere"),dict(id=before["events"][0]["id"]),
                     dict(id=True),dict(id=str(first))):
            with self.assertRaises(ValueError):
                self.action("withdrawInstruction",**{"id":first,**args})
        self.action("setMode",mode="chat")
        with self.assertRaises(ValueError):
            self.action("withdrawInstruction",id=first)
        self.action("setMode",mode="work")
        self.action("withdrawInstruction",id=first)
        after=self.app.snapshot()
        self.assertEqual(after["pendingInstructionIds"],[middle,last])
        self.assertEqual(after["pendingInstructions"],2)
        self.assertEqual(self.app.store.read()["pending_instructions"],["只改图标","保留标题"])
        self.assertIn(("instructionWithdrawn",dict(path=before["path"],job=before["job"],id=first,text="保留标题")),self.notices)
        for key in ("goal","phase","phaseSince","taskSince","step","session","queue","permission"):
            self.assertEqual(before[key],after[key],key)
        self.action("withdrawInstruction",id=last)
        self.action("steer",text="保留标题")
        with self.assertRaises(ValueError):
            self.action("withdrawInstruction",id=last)
        self.assertEqual(self.app.store.read()["pending_instructions"],["只改图标","保留标题"])
        self.action("cancel")
        self.assertEqual(self.app.snapshot()["pendingInstructionIds"],[])
        with self.assertRaises(ValueError):
            self.action("withdrawInstruction",id=middle)

    def test_withdrawal_does_not_grant_a_discarded_edit_or_change_the_timer(self):
        self.action("submit",text="写入前确认",permission="ask")
        with self.app.store.update() as s:
            s.update(phase="approve",tag="old",request="原申请",mode="workspace-write")
        self.action("steer",text="已批准本轮工作区写入。")
        snapshot=self.app.snapshot()
        event=snapshot["events"][-1]
        self.assertEqual((event["role"],event["kind"]),("user","Task instruction"))
        self.assertEqual(snapshot["pendingInstructionIds"],[event["id"]])
        self.action("withdrawInstruction",id=event["id"],phase="approve")
        after=self.app.snapshot()
        self.assertEqual(after["phase"],"report")
        self.assertEqual(after["taskSince"],snapshot["taskSince"])
        self.assertFalse(after["pendingInstructionIds"])
        self.assertNotIn("approval",self.app.store.read())
        with self.assertRaises(ValueError):
            self.action("approve",tag="old",phase="approve")

    def test_steer_never_replies_approves_or_resumes_stopping_work(self):
        self.action("submit",text="Task")
        for phase,flags in (("question",{}),("held",{}),("done",{}),("error",{}),("cancelled",{}),
                            ("running",{"cancel_after":True}),("waiting",{"rechecking":True}),
                            ("report",{"review_only":True})):
            with self.app.store.update() as s:
                s.update(phase=phase,cancel_after=False,rechecking=False,review_only=False)
                s.update(flags)
            with self.assertRaises(ValueError):
                self.action("steer",phase="waiting",text="Wrong")
            self.assertEqual(self.app.store.read()["phase"],phase)
            self.assertFalse(self.app.snapshot()["canSteer"])

    def test_queue_models_and_project_preference_are_distinct(self):
        self.action("submit",text="one",model="Helium",permission="read")
        self.action("queue",text="two",model="Neon",permission="task")
        self.action("queue",text="three",model="Carbon",permission="ask")
        v=self.app.snapshot()
        self.assertEqual((v["model"],v["preferredModel"]),("Helium","Carbon"))
        self.assertEqual([item["model"] for item in v["queue"]],["Neon","Carbon"])
        self.action("cancel")
        self.action("startNext",id=v["queue"][0]["id"])
        v=self.app.snapshot()
        self.assertEqual((v["model"],v["permission"],v["preferredModel"]),("Neon","task","Carbon"))
        with self.assertRaises(ValueError):
            self.action("queue",text="ignored",model="Unknown")
        self.assertEqual(len(self.app.snapshot()["queue"]),1)

    def test_recheck_from_console_targets_only_the_unconfirmed_task(self):
        from gcx.adapters import UNCONFIRMED
        from gcx.router import fail
        self.action("submit",text="test")
        with self.app.store.update() as s:
            s.update(chat="bound",asked="[GCX/abc] hello",tag="abc",last="new")
            fail(s,UNCONFIRMED)
        self.assertTrue(self.app.snapshot()["canRecheck"])
        with self.assertRaises(ValueError):
            self.action("recheck",tag="abc")
        self.app.current.linked=True
        with self.assertRaises(ValueError):
            self.action("recheck",tag="wrong")
        self.action("recheck",tag="abc")
        snap=self.app.snapshot()
        self.assertTrue(snap["confirming"])
        self.assertFalse(snap["canRecheck"])
        self.assertEqual(snap["phase"],"waiting")
        with self.assertRaises(ValueError):
            self.action("recheck",tag="abc")

    def test_partial_or_unmatched_reply_never_accelerates_acceptance(self):
        p=self.app.current
        self.action("submit",text="hello")
        with p.store.update() as state:
            state.update(phase="waiting",deadline=time.time()+300,asked="current",tag="abc")
        valid='{"gcx":"abc","action":"done","text":"ok"}'
        for q,reply in (("current",valid[:-1]),("other",valid),("current",valid.replace("abc","xyz"))):
            p.router.seen=("one",q,reply)
            self.assertGreaterEqual(p.poll_delay("正在核对新消息"),1.4)
        self.assertLess(p.poll_delay("Gemini 正在回答"),.6)
        with p.store.update() as state:
            state["deadline"]=time.time()+200
        self.assertGreaterEqual(p.poll_delay("Gemini 正在回答"),1.4)

    def test_cancel_and_disconnect_release_the_background_window(self):
        app=self.app
        self.action("submit",text="check")
        app.router.desktop=Mock()
        with app.store.update() as state:
            state.update(phase="waiting")
        self.action("cancel")
        app.scheduler.desktop.submit(lambda:None).result(timeout=2)
        app.router.desktop.close.assert_called_once()
        app.current.linked=True
        self.action("disconnect")
        app.scheduler.desktop.submit(lambda:None).result(timeout=2)
        self.assertEqual(app.router.desktop.close.call_count,2)
        app.router.desktop.send.assert_not_called()

    def test_quota_poll_waits_for_gemini_connection_handshake(self):
        app=self.app
        codex=threading.Event()
        gemini=threading.Event()
        def read_gemini():
            lease=FileLock(app.home/"gemini-desktop.lock")
            try:
                if lease.acquire():
                    gemini.set()
                return dict(status="closed")
            finally:
                lease.close()
        app.usage.readers=dict(gemini=Mock(side_effect=read_gemini),
                               codex=lambda:codex.set() or dict(status="missing"))
        app.usage.automatic=True
        pending=Future()
        app.current.pending=("connectChat",pending)
        app.scheduler.owner=app.current
        self.assertTrue(app.scheduler.client.acquire())
        app.pulse()
        self.assertTrue(codex.wait(2))
        self.assertNotIn("gemini",app.usage.snapshot())
        pending.set_result((True,"Neon"))
        self.assertTrue(app.pulse())
        self.assertIsNone(app.current.pending)
        self.assertNotIn("gemini",app.usage.snapshot())
        app.pulse()
        self.assertTrue(gemini.wait(2))
        app.usage.readers["gemini"].assert_called_once_with()
        self.assertTrue(app.snapshot()["chatLinked"])

    def test_local_preview_only_on_explicit_request_for_held_step(self):
        self.action("submit",text="check")
        with self.app.store.update() as state:
            state.update(phase="running", step=1)
        rejected = "password=private-local-only"
        self.app.router.finish(state, result={"codex_response":rejected})
        view = self.app.snapshot()
        self.assertTrue(view["previewAvailable"])
        self.assertEqual(view["events"][-1]["role"],"issue")
        self.assertNotIn(rejected, str(view)+str(self.app.store.read())+str(self.notices))
        with self.assertRaises(ValueError):
            self.action("previewReport",step=2)
        self.action("previewReport",step=1)
        self.assertEqual(self.notices[-1],("localReport",dict(job=view["job"],step=1,text=rejected)))
        with self.assertRaises(ValueError):
            self.action("reply",text="输出了吗")
        self.assertEqual(self.app.snapshot()["phase"],"held")
        self.action("reply",text="已核验结果")
        self.assertFalse(self.app.snapshot()["previewAvailable"])
        with self.assertRaises(ValueError):
            self.action("previewReport",step=1)
        self.assertNotIn(rejected,str(self.app.snapshot())+str(self.app.store.read()))

    def test_sidebar_only_lists_recent_task_titles_and_retained_count(self):
        for i in range(5):
            self.action("submit",text=f"Task {i}\n"+"z"*90+"private tail")
            with self.app.store.update() as state:
                log(state,"Codex","private report")
                log(state,"用户补充","private follow-up")
            self.action("cancel")
        self.action("folder",path=str(self.root))
        self.action("submit",text="Second project")
        paths=[p["path"] for p in self.app.snapshot()["projects"]]
        cards=self.app.store.sidebar_threads(paths)
        self.assertEqual(cards[str(self.work)]["count"],5)
        tasks=cards[str(self.work)]["items"]
        self.assertEqual([item["title"][:6] for item in tasks],["Task 4","Task 3","Task 2"])
        self.assertEqual(cards[str(self.root)]["count"],1)
        self.assertNotIn("private",str(cards))
        self.assertEqual(self.app.store.sidebar_threads([str(self.root)]).keys(),{str(self.root)})
        self.assertEqual(self.app.store.sidebar_threads([]),{})

    def test_sidebar_does_not_use_report_when_first_event_was_trimmed(self):
        # Simulate an old database whose original question is already gone.
        with self.app.store.update() as state:
            state.update(job="legacy",phase="done")
            log(state,"Codex","private report")
        task=self.app.store.sidebar_threads([str(self.work)])[str(self.work)]["items"][0]
        self.assertEqual(task["title"],"")

    def test_gemini_index_keeps_one_title_per_conversation_and_separates_work(self):
        store=self.app.store
        for i in range(5):
            with store.update() as state:
                enqueue(state,f"work {i}","console")
                state["phase"]="done"
        for i in range(4):
            job,_,_=store.begin_chat("",f"first\nquestion {i}")
            store.finish_chat(job,(f"https://gemini.google.com/app/private{i}","one","private answer"))
        self.assertEqual(store.begin_chat(job,"private follow-up")[2],"one")
        chats=store.sidebar_chats()
        self.assertEqual([c["title"] for c in chats],[f"first question {i}" for i in reversed(range(4))])
        self.assertTrue(chats[0]["pending"])
        self.assertNotIn("private",str(chats))
        self.assertNotIn("work 4",str(chats))
        store.finish_chat(job,("https://gemini.google.com/app/private3","two","another reply"))
        self.assertFalse(store.sidebar_chats()[0]["pending"])
        card=store.sidebar_threads([store.path])[store.path]
        self.assertEqual([row["title"] for row in card["items"]],["work 4","work 3","work 2"])
        self.assertEqual((card["count"],card["workCount"],card["newest"]["job"]),(9,5,job))
        self.action("deleteThread",target=store.path,thread=job,latest=card["newest"]["latest"])
        self.assertEqual(len(store.sidebar_chats()),3)
        self.assertEqual(store.sidebar_threads([store.path])[store.path]["workCount"],5)

    def test_chat_beyond_recent_projects_and_events_reopens_only_its_own_history(self):
        other=Store(self.root,self.app.home)
        with other.update() as state:
            state.update(display_path=other.path,opened_at="2000")
        chat,_,_=other.begin_chat("","first question")
        other.finish_chat(chat,("https://gemini.google.com/app/original","saved","first answer"))
        with other.update() as state:
            state.update(job=chat,phase="done")
            for i in range(201):
                log(state,"Gemini · 对话",f"earlier {i}")
            enqueue(state,"other work","console")
            for i in range(222):
                log(state,"系统",f"later {i}")
            state["phase"]="done"
        for i in range(24):
            folder=self.root/str(i)
            folder.mkdir()
            with Store(folder,self.app.home).update() as state:
                state.update(display_path=str(folder),opened_at="2026")
        self.assertNotIn(other.path,[p["path"] for p in self.app.snapshot()["projects"]])
        self.assertEqual(self.app.store.sidebar_chats()[0]["path"],other.path)
        with self.assertRaises(ValueError):
            self.action("project",target=other.path,thread="chat-wrong",mode="chat")
        self.action("project",target=other.path,thread=chat,mode="chat")
        self.assertEqual(self.app.store.chat_target(chat),("https://gemini.google.com/app/original","saved"))
        before=self.app.snapshot()
        self.assertEqual(len([r for r in before["events"] if r["job"]==chat]),200)
        with self.assertRaises(ValueError):
            self.action("loadChatHistory",thread=before["job"])
        self.action("loadChatHistory",thread=chat)
        after=self.app.snapshot()
        self.assertEqual(after["historyBefore"],before["historyBefore"])
        self.assertEqual(after["events"][0]["text"],"first question")
        self.assertEqual(len(after["events"]),403)
        self.assertEqual(len({e["id"] for e in after["events"]}),403)

    def test_history_is_paged_per_project_and_survives_arriving_events(self):
        self.action("submit",text="original request")
        with self.app.store.update() as state:
            for n in range(400):
                log(state,"系统",f"progress {n}")
        snap=self.app.snapshot()
        self.assertEqual(len(snap["events"]),200)
        first=snap["historyBefore"]
        self.assertEqual(first,snap["events"][0]["id"])
        self.action("loadOlder",before=first)
        snap=self.app.snapshot()
        self.assertEqual(len(snap["events"]),400)
        second=snap["historyBefore"]
        self.assertLess(second,first)
        self.action("loadOlder",before=first)
        with self.app.store.update() as state:
            log(state,"系统","late reply")
        self.assertEqual(self.app.snapshot()["historyBefore"],second)
        self.action("loadOlder",before=second)
        snap=self.app.snapshot()
        self.assertIsNone(snap["historyBefore"])
        self.assertEqual(len(snap["events"]),402)
        self.assertEqual(snap["events"][0]["text"],"original request")
        self.assertEqual(len({e["id"] for e in snap["events"]}),402)
        self.app.select(self.root)
        self.assertFalse(self.app.snapshot()["events"])
        with self.assertRaisesRegex(ValueError,"selected project"):
            self.action("loadOlder",before=second,path=str(self.work))

    def test_opening_sidebar_thread_outside_recent_history_keeps_the_correct_project_and_cursor(self):
        store=self.app.store
        job,_,_=store.begin_chat("","earlier request")
        store.finish_chat(job,("https://gemini.google.com/app/old","reply","earlier answer"))
        self.action("submit",text="new thread")
        with store.update() as state:
            for n in range(398):
                log(state,"系统",n)
        cursor=self.app.snapshot()["historyBefore"]
        self.app.select(self.root)
        self.action("project",target=store.path,thread=job,mode="chat")
        snap=self.app.snapshot()
        self.assertEqual(snap["historyBefore"],cursor)
        self.assertEqual([e["text"] for e in snap["events"] if e["job"]==job],
                         ["earlier request","earlier answer"])
        self.action("loadOlder",before=cursor)
        snap=self.app.snapshot()
        self.assertEqual([e["text"] for e in snap["events"] if e["job"]==job],
                         ["earlier request","earlier answer"])
        self.action("loadOlder",before=snap["historyBefore"])
        records=self.app.snapshot()["events"]
        self.assertEqual(len(records),401)
        self.assertEqual(len({e["id"] for e in records}),401)

    def test_delete_last_chat_clears_local_data_but_keeps_project_files_and_binding(self):
        file=self.work/"example.html"
        file.write_text("keep me")
        self.action("submit",text="private request",model="Helium",execution={"strategy":"deep"})
        store=self.app.store
        with store.update() as s:
            s.update(phase="done",summary="private result",session="thread",chat="https://gemini.google.com/app/old",
                     title="Gemini",last="cursor",task_mode=True,link="Connected",asked="request",tag="test",
                     codex_model={"name":"test","effort":"low"},_outputs=[["example.html","add",[1,2,3,4]]])
            log(s,"Codex","private result")
        last,_,job,*_=store.events()[-1]
        self.assertTrue(store.output_snapshots(job))
        self.app.file_page=self.app.image_page={"job":job}
        self.app.current.linked=True
        self.action("deleteThread",target=store.path,thread=job,latest=last)
        self.assertFalse(store.events())
        self.assertEqual(store.sidebar_threads([store.path]),{})
        self.assertFalse(store.output_snapshots(job))
        self.assertIsNone(self.app.file_page)
        self.assertIsNone(self.app.image_page)
        db=store.connect()
        try:
            for table in ("execution_models","execution_outputs"):
                self.assertFalse(db.execute(f"SELECT * FROM {table}").fetchall())
        finally:
            db.close()
        remaining=store.read()
        self.assertEqual((remaining["phase"],remaining["job"],remaining["last"]),("idle","","cursor"))
        self.assertEqual(remaining["chat"],"https://gemini.google.com/app/old")
        self.assertEqual(remaining["preferred_execution"]["strategy"],"deep")
        self.assertEqual(remaining["preferred_model"],"Helium")
        self.assertTrue(self.app.snapshot()["linked"])
        self.assertNotIn("private",str(remaining))
        self.assertNotIn("asked",remaining)
        self.assertEqual(file.read_text(),"keep me")
        self.action("submit",text="next")

    def test_delete_one_of_two_identical_titles_in_another_project_without_switching(self):
        other=Store(self.root,self.app.home)
        for _ in range(2):
            with other.update() as s:
                enqueue(s,"same","console")
                s["phase"]="done"
        self.action("submit",text="same")
        before=self.app.snapshot()
        rows=other.events()
        target=next(p["path"] for p in before["projects"] if not p["current"])
        self.action("deleteThread",target=target,thread=rows[0][2],latest=rows[0][0])
        self.assertEqual(other.events(),rows[1:])
        self.assertEqual(other.read()["job"],rows[1][2])
        self.assertEqual(self.app.snapshot(),before)
        self.assertEqual(len(self.app.projects),1)
        self.assertEqual(self.app.store.sidebar_threads([other.path])[other.path]["count"],1)

    def test_delete_rejects_busy_changed_or_unknown_conversations_and_keeps_queue(self):
        self.action("submit",text="busy")
        self.action("queue",text="queued")
        store=self.app.store
        first,_,job,*_=store.events()[-1]
        args=dict(target=store.path,thread=job,latest=first)
        for invalid in (dict(target=str(self.root)),dict(path="else"),dict(thread=""),dict(latest=True)):
            with self.assertRaises(ValueError):
                self.action("deleteThread",**{**args,**invalid})
        with self.assertRaisesRegex(ValueError,"Finish or stop"):
            self.action("deleteThread",**args)
        with store.update() as s:
            s["phase"]="done"
        with self.assertRaisesRegex(ValueError,"Finish or stop"):
            self.action("deleteThread",**args)
        with store.update() as s:
            s["phase"]="cancelled"
            log(s,"系统","cancelled")
        with self.assertRaisesRegex(ValueError,"changed"):
            self.action("deleteThread",**args)
        self.assertEqual(len(store.events()),2)
        args["latest"]=store.events()[-1][0]
        self.action("deleteThread",**args)
        self.assertFalse(self.app.snapshot()["queueReady"])
        self.action("startNext",id=store.read()["queue"][0]["id"])
        self.assertEqual(store.read()["goal"],"queued")

    def history_request(self,store):
        card=store.sidebar_threads([store.path])[store.path]
        newest=card["newest"]
        return dict(target=store.path,count=card["count"],latestJob=newest["job"],latest=newest["latest"])

    def test_clear_history_covers_unloaded_conversations_and_retains_project_memory(self):
        store=self.app.store
        file=self.work/"index.html"
        file.write_text("keep me")
        chat,_,_=store.begin_chat("","old chat")
        event=store.finish_chat(chat,("https://gemini.google.com/app/photo","image","old reply",[("png",b"image")]),
                                trace=[["queued",0]])
        with closing(store.connect()) as db:
            db.execute("INSERT INTO chat_layouts VALUES(?,?)",(event,"formatted reply"))
        with store.update() as s:
            for i in range(5):
                enqueue(s,f"completed {i}","console")
                s["phase"]="done"
            for i in range(201):
                log(s,"系统",str(i))
            s.update(chat="https://gemini.google.com/app/project",last="cursor",task_mode=True,
                     preferred_mode="work",session="old session",summary="old response",asked="old request",
                     notebook_version=7,auto_notes={"progress":dict(job=s["job"],source="review",text="已完成首页",at="t")},
                     codex_model={"name":"test","effort":"low"},_outputs=[["index.html","add",[1,2,3,4]]],
                     _batch=("old",[b"image"]))
            log(s,"Codex","report")
        before=store.read()
        request=self.history_request(store)
        self.assertEqual(request["count"],6)
        self.assertTrue(self.app.snapshot()["historyBefore"])
        p=self.app.current
        p.history_from=event
        p.history_thread=chat
        p.chat_match=({"thread":chat},None)
        self.app.file_page={"job":before["job"]}
        self.app.image_page={"job":chat}
        image,files=Future(),Future()
        self.app.image_request=(p,chat,1,image)
        self.app.file_request=(p,before["job"],2,files)
        self.action("clearProjectHistory",**request)
        self.assertEqual(self.notices[-1],("historyCleared",dict(path=store.path)))
        self.assertEqual((p.history_from,p.history_before,p.history_thread,p.chat_match),(None,None,"",None))
        self.assertTrue(image.cancelled() and files.cancelled())
        self.assertIsNone(self.app.file_page)
        self.assertIsNone(self.app.image_page)
        self.assertFalse(store.sidebar_threads([store.path]))
        self.assertFalse(self.app.snapshot()["events"])
        with closing(store.connect()) as db:
            for table in ("events","chats","first_turns","chat_images","chat_layouts","chat_activity",
                          "execution_models","execution_outputs","visual_batches"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0,table)
            self.assertFalse(db.execute("PRAGMA foreign_key_check").fetchall())
        after=store.read()
        self.assertEqual((after["job"],after["phase"],after["session"],after["summary"]),("","idle","",""))
        self.assertNotIn("asked",after)
        for field in ("chat","last","task_mode","preferred_mode","display_path","notebook_version","auto_notes"):
            self.assertEqual(after[field],before[field],field)
        self.assertEqual(file.read_text(),"keep me")
        self.action("submit",text="继续")
        self.assertEqual(store.read()["auto_context"]["progress"],"已完成首页")

    def test_clear_history_targets_other_project_only_and_rejects_stale_requests(self):
        self.action("submit",text="keep active")
        before=self.app.snapshot()
        other=Store(self.root,self.app.home)
        with other.update() as s:
            enqueue(s,"old","console")
            s.update(phase="done",display_path=other.path)
            enqueue(s,"new","console")
            s["phase"]="done"
        request=self.history_request(other)
        for invalid in (dict(target="unknown"),dict(path="else"),dict(count=True),dict(latest=True),
                        dict(latestJob="wrong"),dict(count=1),dict(latest=0)):
            with self.assertRaises(ValueError):
                self.action("clearProjectHistory",**{**request,**invalid})
        oldest=other.events()[0]
        other.delete_thread(other.path,oldest[2],oldest[0])
        with self.assertRaisesRegex(ValueError,"changed"):
            self.action("clearProjectHistory",**request)
        request=self.history_request(other)
        with other.update() as s:
            log(s,"系统","late result")
        with self.assertRaisesRegex(ValueError,"changed"):
            self.action("clearProjectHistory",**request)
        self.assertEqual(other.events()[-1][-1],"late result")
        self.action("clearProjectHistory",**self.history_request(other))
        self.assertFalse(other.events())
        self.assertEqual(other.read()["phase"],"idle")
        self.assertEqual(len(self.app.projects),1)
        self.assertEqual(self.app.snapshot()["events"],before["events"])
        self.assertTrue(self.app.snapshot()["active"])

    def test_clear_history_rejects_activity_and_rolls_back_all_tables_on_failure(self):
        store=self.app.store
        self.action("submit",text="running")
        def blocked():
            events,state=store.events(),store.read()
            with self.assertRaisesRegex(ValueError,"Finish or stop"):
                self.action("clearProjectHistory",**self.history_request(store))
            self.assertEqual((store.events(),store.read()),(events,state))
        blocked()
        self.action("queue",text="waiting")
        self.action("cancel")
        blocked()
        self.action("unqueue",id=store.read()["queue"][0]["id"])
        chat,_,_=store.begin_chat("","pending")
        blocked()
        store.finish_chat(chat,("https://gemini.google.com/app/other","turn","answer"))
        events,state=store.events(),store.read()
        with closing(store.connect()) as db:
            db.execute("""CREATE TRIGGER fail_clear BEFORE DELETE ON chats
                          BEGIN SELECT RAISE(ABORT,'simulated failure'); END""")
        with self.assertRaisesRegex(sqlite3.IntegrityError,"simulated failure"):
            self.action("clearProjectHistory",**self.history_request(store))
        self.assertEqual((store.events(),store.read()),(events,state))
        self.assertEqual(store.chat_target(chat)[1],"turn")

    def test_project_switch_keeps_data_separate(self):
        self.action("submit",text="First task <script>")
        self.action("cancel")
        self.action("folder",path=str(self.root))
        s = self.app.snapshot()
        self.assertFalse(s["events"])
        self.assertEqual(len(s["projects"]),2)
        self.assertNotIn("First task",str(s["projects"]))
        self.action("project",target=str(self.work))
        rows=self.app.snapshot()["events"]
        self.assertEqual(rows[0]["text"],"First task <script>")
        self.assertEqual(rows[-1]["text"],"Cancelled. Existing edits are preserved.")

    def test_open_project_folder_does_not_switch_or_change_task(self):
        other=self.root / "History & 资料"
        other.mkdir()
        history=Console(other,self.root / "data")
        history.close()
        self.action("submit",text="still here")
        self.app.current.linked=True
        before=self.app.snapshot()
        with patch("gcx.gui.os.startfile",create=True) as launch:
            for target in (self.work,other):
                self.action("openProjectFolder",target=str(target))
                launch.assert_called_once_with(str(target),"open")
                launch.reset_mock()
            launch.side_effect=OSError("unavailable")
            with self.assertRaisesRegex(ValueError,"File Explorer"):
                self.action("openProjectFolder",target=str(other))
        self.assertEqual(self.app.snapshot(),before)

    def test_open_folder_only_accepts_known_existing_project_directories(self):
        self.action("picked",path=str(self.root))
        with patch("gcx.gui.os.startfile",create=True) as launch:
            for target in (str(self.root),str(self.root/"data"),"https://example.org",[],None):
                with self.assertRaisesRegex(ValueError,"from the list"):
                    self.action("openProjectFolder",target=target)
            with self.assertRaisesRegex(ValueError,"project changed"):
                self.action("openProjectFolder",path=str(self.root),target=str(self.work))
            self.work.rmdir()
            with self.assertRaisesRegex(ValueError,"no longer available"):
                self.action("openProjectFolder",target=str(self.work))
            self.work.touch()
            with self.assertRaisesRegex(ValueError,"no longer available"):
                self.action("openProjectFolder",target=str(self.work))
            launch.assert_not_called()

    def test_reply_is_bound_to_the_displayed_question_or_report(self):
        self.action("submit",text="original")
        for phase in ("question","held"):
            with self.app.store.update() as s:
                s.update(phase=phase,tag="current",step=2)
            before=self.app.store.read()
            for stale in (dict(tag="previous"),dict(tag=None),dict(step=1),dict(step=None)):
                with self.assertRaisesRegex(ValueError,"task changed"):
                    self.action("reply",text="stale",**stale)
                self.assertEqual(self.app.store.read(),before)
            self.action("reply",text="verified")
            self.assertEqual(self.app.store.read()["payload"],"verified")

    def test_permissions_survive_replies_but_reset_on_submit(self):
        self.action("submit",text="allowed",permission="task")
        self.assertEqual(self.app.snapshot()["permission"],"task")
        with self.app.store.update() as s:
            s.update(phase="question")
        self.action("reply",text="reply",permission="read")
        self.assertEqual(self.app.snapshot()["permission"],"task")
        self.action("cancel")
        self.action("submit",text="default")
        self.assertEqual(self.app.snapshot()["permission"],"ask")
        self.action("cancel")
        self.action("submit",text="only read",permission="read")
        self.assertEqual(self.app.snapshot()["permission"],"read")
        self.action("folder",path=str(self.root))
        self.assertEqual(self.app.snapshot()["permission"],"ask")
        self.action("project",target=str(self.work))
        self.assertEqual(self.app.snapshot()["permission"],"read")

    def test_native_picker_stages_only_the_last_folder_until_selection(self):
        second=self.root / "Project B"
        second.mkdir()
        before=self.app.snapshot()
        self.app.handle(dict(cmd="picked",path=str(second)))
        self.assertEqual(self.notices[-1],("picked",dict(target=str(second))))
        self.assertEqual(self.app.snapshot(),before)
        with self.assertRaisesRegex(ValueError,"from the list"):
            self.action("project",target=str(self.root))
        self.app.handle(dict(cmd="picked",path=str(self.root)))
        with self.assertRaisesRegex(ValueError,"from the list"):
            self.action("project",target=str(second))
        self.action("project",target=str(self.root))
        self.assertEqual(self.app.snapshot()["path"],str(self.root))
        self.assertIsNone(self.app.picked)

    def test_switch_preserves_both_project_and_connection(self):
        self.action("submit",text="keep this queued")
        original=self.app.current
        original.linked=True
        self.app.handle(dict(cmd="picked",path=str(self.root)))
        self.action("project",target=str(self.root))
        self.assertTrue(original.linked)
        self.assertFalse(self.app.snapshot()["linked"])
        self.assertFalse(self.app.snapshot()["events"])
        self.action("project",target=str(self.work))
        self.assertIs(self.app.current,original)
        self.assertEqual(self.app.snapshot()["goal"],"keep this queued")
        self.assertEqual(self.app.snapshot()["phase"],"queued")

    def test_switch_is_immediate_and_inflight_tick_returns_to_original(self):
        original=self.app.current
        original.linked=True
        self.app.handle(dict(cmd="picked",path=str(self.root)))
        future=Future()
        original.pending=("tick",future)
        self.action("project",target=str(self.root))
        self.assertEqual(self.app.store.path,str(self.root))
        self.assertTrue(original.linked)
        self.assertFalse(self.app.pulse())
        future.set_result("已同步")
        self.app.pulse()
        self.assertEqual(original.store.read()["link"],"已同步")
        self.assertFalse(self.app.current.linked)
        self.assertIsNone(original.pending)

    def test_old_action_from_another_project_cannot_cancel_new_work(self):
        self.action("submit",text="original")
        old=self.app.snapshot()
        self.app.handle(dict(cmd="picked",path=str(self.root)))
        self.action("project",target=str(self.root))
        self.action("submit",text="new")
        with self.assertRaisesRegex(ValueError,"project changed"):
            self.app.handle(dict(cmd="cancel",path=old["path"],job=old["job"],phase=old["phase"]))
        self.assertEqual(self.app.store.read()["phase"],"queued")
        self.assertEqual(self.app.store.read()["goal"],"new")

    def test_missing_target_keeps_current_connection(self):
        target=self.root/"gone"
        target.mkdir()
        self.app.handle(dict(cmd="picked",path=str(target)))
        self.app.current.linked=True
        target.rmdir()
        with self.assertRaisesRegex(ValueError,"no longer available"):
            self.action("project",target=str(target),disconnect=True)
        self.assertEqual(self.app.store.path,str(self.work))
        self.assertTrue(self.app.current.linked)

    def test_followups_keep_order_and_independent_permissions(self):
        app=self.app
        app.router.desktop=Mock()
        view=dict(taskMode=True,chat="chat",last="old",title="test",question="prev",response="ok",busy=False,draft=False)
        app.router.desktop.read.return_value=view
        app.router.bind(view)
        self.action("submit",text="current",permission="task")
        with app.store.update() as s:
            s.update(phase="running",step=1,mode="read")
        self.action("queue",text="first",permission="read")
        self.action("queue",text="second")
        self.action("queue",text="remove me")
        self.assertEqual(len(app.snapshot()["queue"]),3)
        self.action("unqueue",id=app.snapshot()["queue"][-1]["id"])
        self.assertEqual([q["text"] for q in app.snapshot()["queue"]],["first","second"])
        self.assertEqual(app.snapshot()["goal"],"current")
        self.assertEqual(app.snapshot()["permission"],"task")
        app.router.finish(s,result={"codex_response":"local result"})
        self.assertEqual(app.snapshot()["payloadSource"],"codex")
        app.router.tick()
        body=app.router.desktop.send.call_args.args[-1]
        self.assertNotIn("first",body)
        self.assertNotIn("second",body)
        self.assertEqual(app.snapshot()["phase"],"waiting")
        for text,access in (("first","read"),("second","ask")):
            with app.store.update() as state:
                state.update(phase="done",summary="ok")
            self.assertTrue(app.snapshot()["queueReady"])
            app.router.tick()
            self.assertEqual(app.snapshot()["goal"],text)
            self.assertEqual(app.snapshot()["permission"],access)
            self.assertEqual(app.snapshot()["phase"],"queued")
        self.assertFalse(app.snapshot()["queue"])
        app.router.desktop.send.assert_called_once()

    def test_pause_racing_with_completion_only_holds_its_own_queue(self):
        self.action("submit",text="current")
        self.action("queue",text="next",permission="task")
        with self.app.store.update() as s:
            s.update(phase="done")
        with self.assertRaises(ValueError):
            self.action("pause",phase="waiting",job="old")
        self.assertTrue(self.app.snapshot()["queueReady"])
        self.action("pause",phase="waiting")
        self.assertFalse(self.app.snapshot()["queueReady"])
        self.action("startNext",id=s["queue"][0]["id"])
        self.assertEqual(self.app.store.read()["goal"],"next")

    def test_cancelling_or_failed_task_holds_queue_until_explicit_start(self):
        for phase in ("cancelled","error"):
            with self.subTest(phase=phase):
                self.action("submit",text="old")
                self.action("queue",text="next")
                if phase=="cancelled":
                    self.action("cancel")
                else:
                    with self.app.store.update() as s:
                        s.update(phase="error")
                self.assertFalse(self.app.snapshot()["queueReady"])
                item=self.app.snapshot()["queue"][0]
                with self.assertRaises(ValueError):
                    self.action("startNext",id="wrong")
                self.action("startNext",id=item["id"])
                self.assertEqual(self.app.snapshot()["goal"],"next")
                self.assertEqual(self.app.snapshot()["permission"],"ask")
                self.action("cancel")

    def test_queued_message_is_not_a_reply_or_an_approval_on_phase_change(self):
        self.action("submit",text="work")
        job=self.app.snapshot()["job"]
        with self.app.store.update() as s:
            s.update(phase="question",request="Which option?")
        self.action("queue",phase="waiting",text="future",permission="task")
        self.assertEqual(self.app.snapshot()["phase"],"question")
        self.assertEqual(self.app.snapshot()["permission"],"ask")
        self.assertEqual(self.app.snapshot()["job"],job)
        self.assertEqual(self.app.snapshot()["queue"][0]["text"],"future")
        with self.assertRaises(ValueError):
            self.action("queue",text="wrong",job="unknown")
        with self.assertRaises(ValueError):
            self.action("queue",text="wrong",permission="invalid")
        self.action("folder",path=str(self.root))
        self.assertFalse(self.app.snapshot()["queue"])
        self.action("project",target=str(self.work))
        self.assertEqual(self.app.snapshot()["queue"][0]["text"],"future")

    def test_offline_queue_and_stale_actions(self):
        self.action("submit",text="one")
        state=self.app.snapshot()
        self.assertEqual(state["phase"],"queued")
        self.assertFalse(state["linked"])
        self.action("pause")
        self.assertTrue(self.app.snapshot()["paused"])
        self.action("resume")
        self.action("cancel")
        self.action("submit",text="two")
        with self.assertRaises(ValueError):
            self.action("cancel",job=state["job"])
        self.assertEqual(self.app.snapshot()["phase"],"queued")

    def test_connection_requires_confirmation_and_stays_scoped(self):
        view = dict(taskMode=True,title="Test chat",chat="https://gemini.google.com/app/abc",
                    blank=False,last="first",draft=False,busy=False)
        with patch("gcx.gui.Desktop") as desktop:
            desktop.return_value.inspect.return_value=view
            desktop.return_value.bind.return_value=view
            self.action("inspect")
            self.finish()
            self.assertFalse(self.app.current.linked)
            desktop.return_value.bind.assert_not_called()
            with self.assertRaises(ValueError):
                self.action("bind",token="wrong")
            self.action("bind",token=self.notices[-1][1]["token"])
            self.finish()
            self.assertTrue(self.app.current.linked)
            with self.assertRaises(ValueError):
                self.action("folder",path=str(self.root))
            self.action("disconnect")
            self.assertFalse(self.app.current.linked)
            desktop.return_value.send.assert_not_called()

    def test_approval_is_bound_to_current_turn(self):
        with self.app.store.update() as s:
            enqueue(s,"sample","console")
            s.update(phase="approve",tag="turn-2",request="Edit one file.")
            log(s,"Gemini · 申请写入",s["request"])
        self.assertEqual(self.app.snapshot()["events"][-1]["kind"],"Edit request")
        with self.assertRaises(ValueError):
            self.action("approve",tag="turn-1")
        self.assertEqual(self.app.snapshot()["phase"],"approve")
        self.action("approve",tag="turn-2")
        self.assertEqual(self.app.snapshot()["phase"],"run")

    def external(self, **fields):
        data=dict(workspace=str(self.work),last_sender="codex",updated_at="2027-01-01T00:00:00+00:00",
                  recent_history=[dict(action="push",sender="codex",summary="已接入支付接口")],
                  git_snapshot="private git",codex_session_id="private session",latest_summary="已接入支付接口")
        return {**data,**fields}

    def sync_local(self):
        for _ in range(150):
            self.app.sync_progress(self.app.states())
            if not self.app.current.sync_read:
                return self.app.store.read()
            time.sleep(.01)
        self.fail("Local sync timed out")

    def test_automatic_progress_is_project_scoped_and_does_not_consume_pending_work(self):
        data=self.external(latest_summary="已接入支付接口\n新增需求：支持退款",goal="发布",commander_note="迁移数据库")
        self.app.router.codex.pull=Mock(return_value=data)
        self.action("setProgressSync",enabled=True)
        self.assertTrue(self.app.snapshot()["syncProgress"])
        self.action("submit",text="检查现状",permission="read")
        s=self.sync_local()
        self.assertEqual(s["external_progress"]["text"],"开发进度  已接入支付接口")
        self.assertEqual((s["goal"],s["permission"],s["session"]),("检查现状","read",""))
        for prompt in (request(s,"abc"),task_prompt(dict(s,request="检查现状",mode="read"))):
            self.assertEqual(prompt.count("已接入支付接口"),1)
            for part in ("支持退款","迁移数据库","private session"):
                self.assertNotIn(part,prompt)
        s["phase"]="done"
        knowledge.release(s)
        self.assertEqual(progress.preview(data,s)["fields"]["开发进度"],"新增需求：支持退款")
        self.assertFalse(s.get("progress_used"))
        self.assertEqual(len(s["progress_lines"]),1)
        self.app.select(self.root)
        self.assertFalse(self.app.snapshot()["syncProgress"])

    def test_sync_is_quiet_optional_and_skippable(self):
        self.app.router.codex.pull=Mock(return_value=self.external())
        self.action("setProgressSync",enabled=True)
        self.sync_local()
        self.finish()
        self.assertIsNone(self.app.snapshot()["progressHint"])
        self.action("import")
        self.finish()
        preview=self.notices[-1][1]
        self.assertTrue(preview["automatic"])
        self.action("dismissProgress",id=preview["id"])
        self.action("submit",text="检查")
        self.assertNotIn("external_progress",self.sync_local())
        self.action("cancel")
        self.action("setProgressSync",enabled=False)
        self.app.router.codex.pull.reset_mock()
        self.action("submit",text="检查")
        self.assertNotIn("external_progress",self.sync_local())
        self.app.router.codex.pull.assert_not_called()

    def test_auto_sync_does_not_replace_manual_review_or_keep_revoked_facts(self):
        self.action("setProgressSync",enabled=True)
        self.app.router.codex.pull=Mock(return_value=self.external())
        self.action("submit",text="检查")
        self.assertIn("external_progress",self.sync_local())
        self.action("setProgressSync",enabled=False)
        state=self.app.store.read()
        for key in ("external_progress","pending_progress_lines","progress_id"):
            self.assertNotIn(key,state)
        self.action("cancel")
        self.action("setProgressSync",enabled=True)
        self.action("import")
        self.finish()
        item=self.notices[-1][1]
        self.app.router.codex.pull=Mock(return_value=self.external(latest_summary="已完成其他修改"))
        self.action("submit",text="只看之前的进展",externalProgress=item["id"])
        self.assertEqual(self.sync_local()["external_progress"]["text"],"开发进度  已接入支付接口")
        self.app.router.codex.pull.assert_not_called()

    def test_automatic_progress_fails_closed_and_rechecks_queue(self):
        for data in [self.external(recent_history=[]),self.external(latest_summary="已完成接口。请上传文件"),
                     self.external(latest_summary="已完成自测，下一步删除旧记录"),
                     self.external(latest_summary="新增需求：添加支付接口")]:
            self.assertIsNone(progress.automatic(progress.preview(data,{})))
        self.action("setProgressSync",enabled=True)
        self.app.router.codex.pull=Mock(side_effect=RuntimeError("offline"))
        self.action("submit",text="继续")
        self.assertNotIn("external_progress",self.sync_local())
        self.action("queue",text="后续")
        self.action("cancel")
        self.app.router.codex.pull=Mock(return_value=self.external())
        self.action("startNext",id=self.app.snapshot()["queue"][0]["id"])
        self.assertIn("external_progress",self.sync_local())
        self.action("cancel")
        self.assertNotIn("progress_lines",self.app.store.read())

    def test_external_progress_is_reviewed_local_context_not_a_goal_or_grant(self):
        self.app.router.codex.call=Mock(return_value=self.external())
        self.action("checkProgress")
        self.finish()
        hint=self.app.snapshot()["progressHint"]
        self.assertEqual(hint["source"],"Codex")
        self.assertNotIn("已接入支付接口",str(hint))
        self.assertEqual(self.notices,[])
        self.assertEqual(self.app.snapshot()["events"],[])
        with self.assertRaisesRegex(ValueError,"review"):
            self.action("submit",text="检查",externalProgress=hint["id"])
        self.action("import")
        self.finish()
        kind,item=self.notices[-1]
        self.assertEqual(kind,"progressPreview")
        self.assertNotIn("private",str(item))
        self.assertEqual(self.app.snapshot()["phase"],"idle")
        self.assertFalse(self.app.store.read().get("external_progress"))
        self.action("submit",text="检查",collaborate=True,permission="read",externalProgress=item["id"])
        s=self.app.store.read()
        self.assertEqual((s["goal"],s["session"],s["permission"]),("检查","","read"))
        self.assertNotIn("已接入支付接口",str(self.app.snapshot()["events"]))
        for prompt in (request(s,"abc"),task_prompt(dict(s,request="检查",mode="read"))):
            self.assertEqual(prompt.count("已接入支付接口"),1)
            self.assertIn("仅作本次项目背景",prompt)
            self.assertNotIn("private",prompt)
        self.assertFalse(s.get("auto_notes"))
        self.action("cancel")
        self.assertNotIn("external_progress",self.app.store.read())
        self.assertNotIn("progress_used",self.app.store.read())
        self.action("submit",text="新任务")
        self.assertNotIn("已接入支付接口",request(self.app.store.read(),"abc"))

    def test_progress_filters_own_receipts_and_recalled_facts(self):
        data=self.external(recent_history=[dict(action="dispatch(workspace-write,GCX-aabbcc-1)",sender="codex")])
        with self.assertRaisesRegex(ValueError,"already"):
            progress.preview(data,{})
        state=dict(auto_notes={"progress":dict(text="已接入支付接口",job="a",source="review")},
                   checkpoints=[dict(checkpoint="首页布局完成")],notes={"architecture":"本地存储"})
        with self.assertRaisesRegex(ValueError,"already"):
            progress.preview(self.external(),state)
        data=self.external(latest_summary="开发进度：已接入支付接口。\n首页布局完成\n- 本地存储\n移动端未验证")
        item=progress.preview(data,state)
        self.assertEqual(item["fields"],{"开发进度":"移动端未验证"})
        progress.attach(state,item)
        state["phase"]="done"
        knowledge.release(state)
        with self.assertRaisesRegex(ValueError,"already"):
            progress.preview(data,state)
        self.assertFalse(progress.preview(self.external(recent_history=[]),{})["suggest"])
        with self.assertRaisesRegex(ValueError,"private"):
            progress.preview(self.external(latest_summary="api_key=not-for-sharing"),{})

    def test_external_lines_follow_completed_imports_only(self):
        state = {}
        def review(text):
            return progress.preview(self.external(latest_summary=text), state)
        original = "夜场封顶 73 元\n普通场不封顶"
        progress.attach(state, review(original))
        state["phase"] = "cancelled"
        knowledge.release(state)
        self.assertNotIn("progress_lines", state)
        self.assertNotIn("pending_progress_lines", state)
        progress.attach(state, review(original))
        state["phase"] = "done"
        knowledge.release(state)
        self.assertEqual(len(state["progress_lines"]), 2)
        item = review("普通场不封顶\n新建议\n- 夜场封顶 73 元")
        self.assertEqual(item["fields"], {"开发进度":"新建议"})
        self.assertEqual(review("夜场封顶 74 元\n普通场不封顶")["fields"], {"开发进度":"夜场封顶 74 元"})
        state.pop("progress_lines")
        self.assertEqual(review(original+"\n新建议")["fields"], {"开发进度":"新建议"})

    def test_ignored_progress_stays_manual_and_project_scoped(self):
        self.app.router.codex.call=Mock(return_value=self.external())
        self.action("checkProgress")
        self.finish()
        token=self.app.snapshot()["progressHint"]["id"]
        self.action("dismissProgress",id=token)
        self.action("checkProgress")
        self.finish()
        self.assertIsNone(self.app.snapshot()["progressHint"])
        self.action("import")
        self.finish()
        self.assertEqual(self.notices[-1][0],"progressPreview")
        self.app.select(self.root)
        self.assertIsNone(self.app.snapshot()["progressHint"])
        with self.assertRaisesRegex(ValueError,"review"):
            self.action("submit",text="另一项目",externalProgress=token)

    def test_queued_progress_is_filtered_again_when_the_task_starts(self):
        state=self.app.store.read()
        enqueue(state,"第一项","console")
        item=progress.preview(self.external(latest_summary="已接入支付接口\n移动端未验证"),state)
        queue_followup(state,"第二项",workflow={"external_progress":item})
        self.assertNotIn("external_progress",state)
        state.update(phase="done",notes={"progress":"已接入支付接口"})
        start_next(state)
        self.assertEqual(state["goal"],"第二项")
        self.assertEqual(state["external_progress"]["text"],"开发进度  移动端未验证")
        self.assertEqual(request(state,"abc").count("已接入支付接口"),1)

    def test_old_external_progress_and_disabled_memory_do_not_prompt(self):
        state=dict(auto_notes={"progress":dict(text="新版本",job="b",source="review",at="2027-01-02T00:00:01Z")})
        self.assertFalse(progress.preview(self.external(),state)["suggest"])
        self.app.router.codex.call=Mock(return_value=self.external())
        with self.app.store.update() as current:
            current["use_memory"]=False
        self.action("checkProgress")
        self.app.router.codex.call.assert_not_called()
        self.action("import")
        self.finish()
        self.assertEqual(self.notices[-1][0],"progressPreview")
        self.assertIsNone(self.app.snapshot()["progressHint"])

    def test_cannot_bind_with_unsent_draft(self):
        with patch("gcx.gui.Desktop") as desktop:
            desktop.return_value.inspect.return_value={"busy":False,"draft":True}
            self.action("inspect")
            self.finish()
            self.assertIn("clear the draft",self.app.snapshot()["error"])
            self.assertIsNone(self.app.current.candidate)
            self.assertFalse(self.app.current.linked)


if __name__=="__main__":
    unittest.main()
