"""Regular Gemini conversations never enter the work protocol."""
from pathlib import Path
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import Mock, patch

from gcx.adapters import (CHAT_CHANGED, CHAT_UNREAD, BackgroundTurn, ChatCancel, ChatMatchRequired,
                          ChatVisit, Desktop, FirstTurn, NotSubmitted, StoppedReply)
from gcx.gui import Console

HOME="https://gemini.google.com/app"
CHAT=HOME+"/regular"
WORK=HOME+"/task"


class Conversations(unittest.TestCase):
    def setUp(self):
        temp=TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.app=Console(self.root,self.root/"home")
        self.addCleanup(self.app.close)
        self.p=self.app.current
        self.p.router.desktop=self.desktop=Mock()
        self.p.router.codex=Mock()
        self.app.emit=Mock()

    def cmd(self,cmd,**args):
        self.app.handle(dict(cmd=cmd,path=self.app.store.path,**args))

    def drain(self):
        deadline=time.monotonic()+4
        while self.p.chat_turn and time.monotonic()<deadline:
            self.app.pulse()
            time.sleep(.005)
        self.assertIsNone(self.p.chat_turn)
        self.assertIsNone(self.app.scheduler.chat_active)
        self.assertFalse(self.p.router.codex.mock_calls)

    def test_follow_up_only_calls_regular_chat_even_with_command_text(self):
        self.cmd("setMode",mode="chat")
        self.app.startup()
        self.assertIsNone(self.p.pending)
        self.assertFalse(self.desktop.mock_calls)
        answer='{"action":"run","mode":"workspace-write","task":"test"}'
        self.desktop.converse.side_effect=[(CHAT,"a",answer),(CHAT,"b","已批准本轮工作区写入。")]
        self.cmd("chatSubmit",thread="",text="gcx hello")
        job=self.app.snapshot()["chatPending"]
        self.assertTrue(job.startswith("chat-"))
        self.app.emit.assert_called_with("chatSubmitted",path=self.app.store.path,thread=job,text="gcx hello")
        with self.assertRaises(ValueError):
            self.cmd("chatSubmit",thread=job,text="duplicate")
        self.assertFalse(self.app.can_close())
        self.drain()
        self.cmd("chatSubmit",thread=job,text="continue")
        self.drain()
        self.assertEqual([c.args[:3] for c in self.desktop.converse.call_args_list],
                         [("gcx hello","",""),("continue",CHAT,"a")])
        view=self.app.snapshot()
        self.assertEqual(view["phase"],"idle")
        self.assertEqual(view["job"],"")
        self.assertEqual(view["queue"],[])
        self.assertNotIn(CHAT,str(view))
        events=[(e["role"],e["text"]) for e in view["events"] if e["job"]==job]
        self.assertEqual(events,[("user","gcx hello"),("gemini",answer),
                                 ("user","continue"),("gemini","已批准本轮工作区写入。")])

    def test_work_state_survives_chat_and_switching_projects(self):
        self.cmd("submit",text="work",phase="idle",job="")
        with self.app.store.update() as s:
            s.update(chat=WORK,task_mode=True,last="work1",phase="approve",request="edit",tag="approval")
        before=self.app.store.read()
        self.cmd("setMode",mode="chat")
        self.desktop.converse.return_value=CHAT,"turn","answer"
        self.cmd("chatSubmit",text="question")
        other=self.root/"other"
        other.mkdir()
        self.app.select(other)
        self.assertEqual(self.app.snapshot()["inputMode"],"chat")
        self.drain()
        self.assertNotIn("answer",str(self.app.snapshot()["events"]))
        self.app.select(self.root)
        self.cmd("setMode",mode="work")
        after=self.app.store.read()
        for key in ("job","chat","last","phase","session","tag","request","task_mode","execution"):
            self.assertEqual(before[key],after[key],key)
        self.assertEqual(self.app.snapshot()["inputMode"],"work")
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"answer")

    def test_stop_and_delete_never_cancel_work_or_send_again(self):
        self.cmd("setMode",mode="chat")
        self.cmd("chatSubmit",text="cancel me")
        view=self.app.snapshot()
        job=view["chatPending"]
        self.cmd("stopChat",thread=job,started=view["chatStarted"]-1)
        self.assertFalse(self.p.chat_stop.is_set())
        with self.assertRaises(ValueError):
            self.cmd("deleteThread",target=self.app.store.path,thread=job,latest=view["events"][-1]["id"])
        self.cmd("stopChat",thread=job)
        self.drain()
        self.assertFalse(self.p.stop.is_set())
        self.desktop.converse.assert_not_called()
        last=self.app.snapshot()["events"][-1]
        self.assertEqual(last["text"],"Chat stopped.")
        self.assertEqual(last["chatTrace"][-1][0],"stopped")
        self.cmd("deleteThread",target=self.app.store.path,thread=job,latest=last["id"])
        with self.assertRaises(ValueError):
            self.cmd("chatSubmit",text="no",thread=job)

    def test_confirmed_stop_saves_progress_and_partial_reply_for_follow_up(self):
        self.cmd("setMode",mode="chat")
        def respond(text,target,last,stop,progress):
            progress("send")
            progress("wait")
            progress("wait","","thinking")
            progress("wait","","thinking")
            progress("wait","","image")
            progress("wait","partial")
            raise StoppedReply((CHAT,"b","partial"))
        self.desktop.converse.side_effect=respond
        self.cmd("chatSubmit",text="hello")
        self.drain()
        snapshot=self.app.snapshot()
        event=snapshot["events"][-1]
        self.assertEqual([e[0] for e in event["chatTrace"]],["queued","send","wait","thinking","image","preview","stopped"])
        self.assertFalse(snapshot["chatTrace"])
        self.assertEqual(event["text"],"partial")
        self.assertEqual(self.app.store.chat_target(event["job"]),(CHAT,"b"))

    def test_stale_work_command_in_chat_is_rejected(self):
        self.cmd("setMode",mode="chat")
        with self.assertRaisesRegex(ValueError,"Switch to Work"):
            self.cmd("submit",phase="idle",job="",text="old message")
        self.assertEqual(self.app.store.read()["phase"],"idle")
        self.assertIsNone(self.p.pending)

    def test_chat_model_pinned_on_submit_and_separate_from_work(self):
        self.cmd("setMode",mode="chat")
        self.cmd("setChatModel",chatModel="Helium")
        self.desktop.converse.return_value=(CHAT,"first","hi")
        self.cmd("chatSubmit",text="question")
        self.cmd("setChatModel",chatModel="Auto")
        self.drain()
        self.assertEqual(self.desktop.converse.call_args.kwargs,{"model":"Helium"})
        self.assertEqual(self.app.snapshot()["chatModel"],"Auto")
        self.assertTrue(self.app.snapshot()["chatLinked"])
        self.assertEqual(self.app.snapshot()["preferredModel"],"Neon")
        with self.assertRaises(ValueError):
            self.cmd("chatSubmit",text="invalid",chatModel="Other")
        self.assertIsNone(self.p.chat_turn)
        self.cmd("setMode",mode="work")
        self.cmd("setMode",mode="chat")
        self.assertEqual(self.app.snapshot()["chatModel"],"Auto")

    def test_chat_status_refresh_never_opens_or_sends(self):
        self.cmd("setMode",mode="chat")
        self.app.startup()
        self.desktop.chat_status.side_effect=[(True,"Helium"),RuntimeError("closed"),(True,"Auto")]
        for online,model in [(True,"Helium"),(False,""),(True,"Auto")]:
            self.app.scheduler.next_chat_check=0
            self.app.pulse()
            self.app.scheduler.chat_check.exception(timeout=2)
            self.app.pulse()
            view=self.app.snapshot()
            self.assertEqual((view["chatLinked"],view["chatLiveModel"]),(online,model))
            self.assertFalse(view["linked"])
        self.assertEqual([c[0] for c in self.desktop.mock_calls],["chat_status"]*3)
        self.assertFalse(self.p.router.codex.mock_calls)

    def test_manual_chat_connection_never_binds_work_or_sends(self):
        self.cmd("setMode",mode="chat")
        self.desktop.connect_chat.return_value=True,"Neon"
        self.cmd("connectChat",thread="")
        self.app.pulse()
        self.p.pending[1].result(timeout=2)
        self.app.pulse()
        self.assertTrue(self.app.snapshot()["chatLinked"])
        self.assertFalse(self.p.linked)
        self.assertEqual(self.app.store.read()["chat"],"")
        self.desktop.connect_chat.assert_called_once_with("","",self.p.chat_stop)
        self.desktop.converse.assert_not_called()

    def test_preference_and_context_survive_restart_without_work_probe(self):
        self.cmd("setMode",mode="chat")
        self.desktop.converse.return_value=(CHAT,"first","hi")
        self.cmd("chatSubmit",text="hello")
        job=self.p.chat_turn[0]
        self.drain()
        self.app.close()
        self.app=Console(self.root,self.root/"home")
        self.addCleanup(self.app.close)
        self.p=self.app.current
        self.p.router.desktop=self.desktop
        self.p.router.codex=Mock()
        self.app.startup()
        self.assertEqual(self.app.snapshot()["inputMode"],"chat")
        self.assertIsNone(self.p.pending)
        self.desktop.converse.return_value=(CHAT,"second","yes")
        self.cmd("chatSubmit",text="again",thread=job)
        self.drain()
        self.assertEqual(self.desktop.converse.call_args.args[:3],("again",CHAT,"first"))

    def test_interruption_is_recovered_without_replay(self):
        store=self.app.store
        job,_,_=store.begin_chat("","once")
        store.recover_chats()
        store.recover_chats()
        events=[e for e in self.app.snapshot()["events"] if e["job"]==job]
        self.assertEqual([e["role"] for e in events],["user","issue"])
        self.assertIn("Nothing was resent",events[-1]["text"])
        self.desktop.converse.assert_not_called()

    def first_turn_desktop(self):
        d=self.p.router.desktop=Desktop.__new__(Desktop)
        d.open_blank=Mock(return_value={"chat":HOME})
        d.call=Mock(return_value={"sent":True})
        d.inspect=Mock(return_value=dict(chat=CHAT,last="answer",title="Greeting",busy=False,taskMode=False))
        d.read=Mock(return_value=dict(d.inspect.return_value,queryId="q1",previousId="",hasPrevious=False,
                                      draft=False,question="hello",response="original reply"))
        self.cmd("setMode",mode="chat")
        return d

    def test_first_image_import_interrupted_then_restored_from_saved_echo_after_restart(self):
        d=self.first_turn_desktop()
        d.read.return_value.update(imageCount=1,response="")
        def interrupt(desktop,msg,stop):
            stop.set()
            raise RuntimeError("Reading stopped.")
        with patch("gcx.adapters.collect_images",side_effect=interrupt):
            self.cmd("chatSubmit",text="hello")
            job=self.p.chat_turn[0]
            self.drain()
        receipt=FirstTurn("/app",CHAT,"q1")
        self.assertEqual(self.app.store.first_turn(job),receipt)
        self.assertEqual(self.app.store.chat_target(job),("",""))
        self.app.close()
        self.app=Console(self.root,self.root/"home")
        self.addCleanup(self.app.close)
        self.p=self.app.current
        self.p.router.desktop=d
        self.p.router.codex=Mock()
        def reread():
            self.cmd("recheckChat",thread=job,latest=self.app.snapshot()["events"][-1]["id"])
            self.drain()
        with patch("gcx.adapters.collect_images",return_value=[("png",b"test image")]) as export:
            for field,other in (("chat",HOME+"/other"),("queryId","other"),("hasPrevious",True)):
                with patch.dict(d.inspect.return_value,{field:other}),patch.dict(d.read.return_value,{field:other}):
                    reread()
                self.assertIsNone(self.app.snapshot()["chatMatch"])
                self.assertEqual(self.app.store.first_turn(job),receipt)
                export.assert_not_called()
            reread()
            export.assert_called_once()
        self.assertEqual(self.app.snapshot()["events"][-1]["imageCount"],1)
        self.assertIsNone(self.app.store.first_turn(job))
        self.assertEqual(self.app.store.chat_target(job),(CHAT,"answer"))
        d.call.assert_called_once_with("send",chat=HOME,after="",body="hello",plain=True)

    def test_ambiguous_first_send_needs_a_scoped_one_time_confirmation(self):
        d=self.first_turn_desktop()
        d.call.side_effect=RuntimeError("unknown delivery")
        self.cmd("chatSubmit",text="hello")
        job=self.p.chat_turn[0]
        self.drain()
        self.assertEqual(self.app.store.first_turn(job),FirstTurn("/app"))
        def reread(**fields):
            self.cmd("recheckChat",thread=job,latest=self.app.snapshot()["events"][-1]["id"],**fields)
            self.drain()
            return self.app.snapshot()["chatMatch"]
        with patch.dict(d.inspect.return_value,chat="https://gemini.google.com/u/2/app/regular"):
            self.assertIsNone(reread())
            d.read.assert_not_called()
        match=reread()
        self.assertEqual((match["thread"],match["title"]),(job,"Greeting"))
        self.assertNotIn("original reply",str(self.app.snapshot()))
        self.assertNotIn(CHAT,str(self.app.snapshot()))
        self.assertEqual(self.app.store.chat_target(job),("",""))
        with self.assertRaises(ValueError):
            reread(match="forged")
        with patch.dict(d.read.return_value,queryId="q2"):
            self.assertIsNone(reread(match=match["token"]))
        self.assertEqual(self.app.store.chat_target(job),("",""))
        other=reread()
        with self.assertRaises(ValueError):
            reread(match=match["token"])
        self.assertIsNone(reread(match=other["token"]))
        self.assertEqual(self.app.store.chat_target(job),(CHAT,"answer"))
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"original reply")
        d.call.assert_called_once()

    def test_first_turn_evidence_cannot_change_or_survive_deletion(self):
        store=self.app.store
        job,_,_=store.begin_chat("","hello")
        store.remember_first_turn(job,FirstTurn("/app"))
        store.remember_first_turn(job,FirstTurn("/app",CHAT,"first"))
        with self.assertRaises(ValueError):
            store.remember_first_turn(job,FirstTurn("/app",WORK,"other"))
        with self.assertRaises(ValueError):
            store.finish_chat(job,(WORK,"other","not my answer"))
        store.recover_chats()
        self.assertEqual(store.first_turn(job),FirstTurn("/app",CHAT,"first"))
        store.delete_thread(store.path,job,store.events()[-1][0])
        self.assertIsNone(store.first_turn(job))

    def test_first_echo_cannot_import_from_a_chat_already_bound_elsewhere(self):
        d=self.first_turn_desktop()
        store=self.app.store
        other,_,_=store.begin_chat("","hello")
        store.finish_chat(other,(CHAT,"old","an earlier result"))
        d.read.return_value["imageCount"]=1
        with patch("gcx.adapters.collect_images") as export:
            self.cmd("chatSubmit",text="hello")
            job=self.p.chat_turn[0]
            self.drain()
            export.assert_not_called()
        self.assertEqual(store.chat_target(other),(CHAT,"old"))
        self.assertEqual(store.chat_target(job),("",""))
        self.assertNotIn("original reply",str(self.app.snapshot()))
        self.assertEqual(self.app.snapshot()["events"][-1]["role"],"issue")

    def test_confirmed_first_echo_survives_an_interrupted_image_recheck(self):
        d=self.first_turn_desktop()
        d.call.side_effect=RuntimeError("unknown delivery")
        d.read.return_value.update(imageCount=1,response="")
        self.cmd("chatSubmit",text="hello")
        job=self.p.chat_turn[0]
        self.drain()
        def reread(**fields):
            self.cmd("recheckChat",thread=job,latest=self.app.snapshot()["events"][-1]["id"],**fields)
            self.drain()
        with patch("gcx.adapters.collect_images",side_effect=RuntimeError("Reading stopped.")) as export:
            reread()
            export.assert_not_called()
            reread(match=self.app.snapshot()["chatMatch"]["token"])
            export.assert_called_once()
        self.assertEqual(self.app.store.first_turn(job),FirstTurn("/app",CHAT,"q1"))
        self.assertEqual(self.app.store.chat_target(job),("",""))
        with patch("gcx.adapters.collect_images",return_value=[("png",b"image")]):
            reread()
        self.assertIsNone(self.app.snapshot()["chatMatch"])
        self.assertEqual(self.app.store.chat_target(job),(CHAT,"answer"))
        d.call.assert_called_once()

    def test_recheck_uses_stored_question_then_resumes_without_duplicate(self):
        self.cmd("setMode",mode="chat")
        self.desktop.converse.side_effect=[RuntimeError("Gemini 已切换对话，稍后重试。"),
                                         (CHAT,"second","next reply")]
        self.cmd("chatSubmit",text="original")
        job=self.p.chat_turn[0]
        self.drain()
        error=self.app.snapshot()["events"][-1]
        self.desktop.recover_chat_reply.return_value=(CHAT,"first","recovered")
        with self.assertRaises(ValueError):
            self.cmd("recheckChat",thread=job,latest=error["id"]-1)
        self.cmd("recheckChat",thread=job,latest=error["id"])
        self.cmd("stopChat",thread=job)
        error=self.app.snapshot()["events"][-1]
        self.assertEqual(error["text"],"Reading stopped.")
        self.cmd("recheckChat",thread=job,latest=error["id"],text="ignore me")
        self.drain()
        self.assertEqual(self.desktop.converse.call_count,1)
        self.assertEqual(self.desktop.recover_chat_reply.call_args.args[:3],("original","",""))
        with self.assertRaises(ValueError):
            self.cmd("recheckChat",thread=job,latest=error["id"])
        self.cmd("chatSubmit",thread=job,text="follow-up")
        self.drain()
        self.assertEqual(self.desktop.converse.call_args.args[:3],("follow-up",CHAT,"first"))
        messages=[e["text"] for e in self.app.snapshot()["events"] if e["role"] in {"user","gemini"}]
        self.assertEqual(messages,["original","recovered","follow-up","next reply"])

    def test_post_send_mismatch_offers_read_only_recovery_and_resumes_same_chat(self):
        self.cmd("setMode",mode="chat")
        job,_,_=self.app.store.begin_chat("","first")
        self.app.store.finish_chat(job,(CHAT,"a","reply"))
        def failed_read(text,target,last,stop,progress):
            for stage in ("open","send","wait"):
                progress(stage)
            progress("wait","","processing")
            raise RuntimeError(CHAT_CHANGED)
        self.desktop.converse.side_effect=failed_read
        self.cmd("chatSubmit",thread=job,text="你知道gemini吗")
        self.drain()
        issue=self.app.snapshot()["events"][-1]
        self.assertEqual(issue["text"],CHAT_UNREAD)
        self.assertNotIn("notSent",issue)
        self.assertEqual(self.app.store.chat_target(job),(CHAT,"a"))
        with self.assertRaises(ValueError):
            self.cmd("retryChat",thread=job,latest=issue["id"])
        self.desktop.recover_chat_reply.return_value=(CHAT,"b","recovered")
        self.cmd("recheckChat",thread=job,latest=issue["id"])
        self.drain()
        self.assertEqual(self.app.store.chat_target(job),(CHAT,"b"))
        self.assertEqual(self.desktop.converse.call_count,1)
        self.assertEqual(self.desktop.recover_chat_reply.call_args.args[:3],("你知道gemini吗",CHAT,"a"))

    def test_retry_only_before_send_reuses_the_original_and_rejects_stale_or_uncertain(self):
        self.cmd("setMode",mode="chat")
        def fail(text,target,last,stop,progress,**opts):
            progress("open")
            raise RuntimeError("Wait for Gemini to finish, then clear the draft and try again.")
        self.desktop.converse.side_effect=fail
        self.cmd("chatSubmit",text="你好")
        job=self.p.chat_turn[0]
        self.drain()
        error=self.app.snapshot()["events"][-1]
        self.assertTrue(error["notSent"])
        def ambiguous(text,target,last,stop,progress,**opts):
            progress("open")
            progress("send")
            raise RuntimeError("delivery unknown")
        self.desktop.converse.side_effect=ambiguous
        self.cmd("retryChat",thread=job,latest=error["id"],text="never send this")
        with self.assertRaises(ValueError):
            self.cmd("retryChat",thread=job,latest=error["id"])
        self.drain()
        self.assertEqual(self.desktop.converse.call_args.args[0],"你好")
        rows=self.app.snapshot()["events"]
        self.assertEqual([r["text"] for r in rows if r["role"]=="user"],["你好"])
        self.assertNotIn("notSent",rows[-1])
        for latest in (error["id"],rows[-1]["id"]):
            with self.assertRaises(ValueError):
                self.cmd("retryChat",thread=job,latest=latest)
        self.assertEqual(self.desktop.converse.call_count,2)
        self.desktop.recover_chat_reply.assert_not_called()

    def test_old_minimized_error_survives_reads_but_not_an_uncertain_submission(self):
        self.cmd("setMode",mode="chat")
        store=self.app.store
        job,_,_=store.begin_chat("","你好")
        store.finish_chat(job,result=(CHAT,"first","old"))
        store.begin_chat(job,"你好")
        reason="Gemini could not open in the background. Nothing was sent."
        store.finish_chat(job,error=reason,trace=[("queued",0),("open",0),("send",0),
                         ("restoreDraft",4),("draftSaved",16),("failed",16)])
        self.desktop.recover_chat_reply.side_effect=RuntimeError("no matching reply")
        for _ in range(2):
            latest=self.app.snapshot()["events"][-1]["id"]
            self.cmd("recheckChat",thread=job,latest=latest)
            self.drain()
            error=self.app.snapshot()["events"][-1]
            self.assertTrue(error["notSent"])
            self.assertEqual(error["text"],reason)
        with self.assertRaises(ValueError):
            self.cmd("retryChat",thread=job,latest=latest)
        self.desktop.converse.side_effect=RuntimeError("unknown delivery")
        self.cmd("retryChat",thread=job,latest=error["id"])
        self.drain()
        self.assertEqual(self.desktop.converse.call_args.args[:3],("你好",CHAT,"first"))
        self.cmd("recheckChat",thread=job,latest=self.app.snapshot()["events"][-1]["id"])
        self.drain()
        last=self.app.snapshot()["events"][-1]
        self.assertNotIn("notSent",last)
        with self.assertRaises(ValueError):
            self.cmd("retryChat",thread=job,latest=last["id"])
        self.desktop.converse.assert_called_once()

    def test_native_pre_submit_confirmation_persists_after_draft_restore(self):
        self.cmd("setMode",mode="chat")
        def fail(text,target,last,stop,progress,**opts):
            for stage in ("open","send","restoreDraft","draftRestored"):
                progress(stage)
            raise NotSubmitted("window not ready")
        self.desktop.converse.side_effect=fail
        self.cmd("chatSubmit",text="hello")
        self.drain()
        error=self.app.snapshot()["events"][-1]
        self.assertTrue(error["notSent"])
        self.assertEqual([x[0] for x in error["chatTrace"]][-2:],["notSent","failed"])
        self.desktop.converse.side_effect=[(CHAT,"second","hi")]
        self.cmd("retryChat",thread=error["job"],latest=error["id"])
        self.drain()
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"hi")

    def test_only_idle_saved_turn_owns_a_navigation_draft(self):
        store=self.app.store
        job,_,_=store.begin_chat("","hello")
        store.finish_chat(job,result=(CHAT,"a","answer"))
        self.assertTrue(store.known_chat_turn(CHAT,"a"))
        self.assertFalse(store.known_chat_turn(CHAT,"b"))
        self.assertFalse(store.known_chat_turn(WORK,"a"))
        store.begin_chat(job,"pending")
        self.assertFalse(store.known_chat_turn(CHAT,"a"))

    def test_reject_cross_project_thread_and_work_job(self):
        self.cmd("setMode",mode="chat")
        self.desktop.converse.return_value=CHAT,"turn","ok"
        self.cmd("chatSubmit",text="once")
        job=self.p.chat_turn[0]
        self.drain()
        other=self.root/"other"
        other.mkdir()
        self.app.select(other)
        for thread in (job,"work-job"):
            with self.assertRaises(ValueError):
                self.cmd("chatSubmit",thread=thread,text="never")
        self.assertEqual(self.desktop.converse.call_count,1)


class ChatAdapter(unittest.TestCase):
    def setUp(self):
        d=self.d=Desktop.__new__(Desktop)
        d.call=Mock(return_value={"sent":True,"verify":True})
        d._refresh_frame=Mock()
        d.close=Mock()
        d.open_blank=Mock(return_value={"chat":HOME})
        d.reconnect=Mock(return_value={"chat":CHAT,"last":"a","taskMode":False})
        d.inspect=Mock(return_value=dict(chat=CHAT,last="b",busy=False,taskMode=False))
        d.read=Mock(return_value=dict(chat=CHAT,last="b",taskMode=False,busy=False,draft=False,hasPrevious=False,
                                      question="hello",queryId="q",response="second"))
        self.stop=Mock()
        self.stop.is_set.return_value=False
        self.stop.wait.side_effect=[False]*5+[True]

    def test_new_message_and_other_thread_leave_then_restore_an_idle_draft(self):
        old=dict(chat=HOME+"/original",last="old",draft=True,plainDraft=True,
                 taskMode=False,busy=False,temporary=False,blank=False)
        blank=dict(old,chat=HOME,last="",draft=False,plainDraft=False,blank=True)
        dest=dict(blank,chat=CHAT,last="a",blank=False)
        answer=dict(dest,last="b",question="你好",queryId="first",response="hi",hasPrevious=False)
        for target,last in (("",""),(CHAT,"a")):
            with self.subTest(target=target):
                answer=dict(answer,previousId=last,hasPrevious=bool(last))
                d=Desktop.__new__(Desktop)
                d._known_chat_turn=Mock(return_value=True)
                d.inspect=Mock(side_effect=[old,dest if target else blank,answer,answer,answer,old])
                d.read=Mock(side_effect=([dest] if target else [])+[answer,answer])
                d.call=Mock(side_effect=[{},{"opened":True},{"sent":True},{"opened":True},{"restored":True}])
                progress=Mock()
                stop=Mock()
                stop.is_set.return_value=stop.wait.return_value=False
                self.assertEqual(d.converse("你好",target,last,stop,progress),(CHAT,"b","hi"))
                calls=d.call.call_args_list
                self.assertEqual([c.args[0] for c in calls],["open","restore_chat" if target else "new_chat",
                                                           "send","restore_chat","restore_draft"])
                self.assertEqual(calls[1].kwargs,dict(chat=old["chat"],after="old",plain=True,
                      preserveDraft=True,**({"target":target} if target else {})))
                self.assertEqual(calls[2].kwargs,dict(chat=target or HOME,after=last,body="你好",plain=True))
                self.assertEqual(calls[3].kwargs,dict(chat=CHAT,after="b",target=old["chat"]))
                self.assertEqual(calls[4].kwargs,dict(chat=old["chat"],plain=True))
                self.assertEqual(progress.call_args.args,("draftRestored",))

    def test_only_plain_managed_draft_can_be_left_in_regular_chat(self):
        old=dict(chat=CHAT,last="old",draft=True,plainDraft=True,taskMode=False,busy=False,temporary=False)
        d=self.d
        for change in (dict(plainDraft=False),dict(taskMode=True),dict(chat=HOME),dict(last=""),
                       dict(temporary=True),dict(busy=True),{}):
            d._known_chat_turn=Mock(return_value=bool(change))
            with self.assertRaises(NotSubmitted):
                d._navigation_draft(dict(old,**change),ChatVisit())
        with self.assertRaises(RuntimeError):
            d._navigation_draft(old,None)
        d.call.assert_not_called()

    def test_never_switch_back_from_a_different_or_changed_destination(self):
        visit=ChatVisit(HOME+"/original","old",CHAT,"b")
        d=self.d
        d._known_chat_turn=Mock(return_value=True)
        for change in (dict(chat=WORK),dict(last="later"),dict(draft=True),dict(busy=True),
                       dict(temporary=True),dict(taskMode=True)):
            d.inspect.return_value=dict(d.read.return_value,**change)
            self.assertFalse(d._return_chat_draft(visit))
        d.call.assert_not_called()

    def test_ambiguous_send_after_switch_cannot_navigate_away_or_retry(self):
        old=dict(chat=CHAT,last="old",draft=True,plainDraft=True,taskMode=False,busy=False,temporary=False)
        blank=dict(old,chat=HOME,last="",blank=True,draft=False)
        d=self.d
        d.open_blank=Desktop.open_blank.__get__(d)
        d._known_chat_turn=Mock(return_value=True)
        d.inspect.side_effect=[old,blank,dict(blank,chat=HOME+"/new",last="other")]
        d.call.side_effect=[{},{"opened":True},RuntimeError("delivery unknown")]
        progress=Mock()
        with self.assertRaisesRegex(RuntimeError,"delivery unknown") as ex:
            d.converse("hello","","",self.stop,progress)
        self.assertNotIsInstance(ex.exception,NotSubmitted)
        self.assertEqual([c.args[0] for c in d.call.call_args_list],["open","new_chat","send"])
        self.assertEqual(progress.call_args.args,("draftSaved",))

    def test_bound_draft_sends_only_prompt_and_restores_after_receiving(self):
        d=self.d
        d._reuse_reads=True
        d.read.return_value.update(previousId="a",hasPrevious=True)
        d.read.side_effect=[dict(d.read.return_value,last="a",draft=True,plainDraft=True,temporary=False,
                                 question="earlier"),d.read.return_value,d.read.return_value,
                            dict(d.read.return_value,previousId="a",draft=True)]
        d.call.side_effect=[{"sent":True},{"restored":True}]
        progress=Mock()
        self.assertEqual(d.converse("hello",CHAT,"a",self.stop,progress),(CHAT,"b","second"))
        self.assertEqual([c.args[0] for c in d.call.call_args_list],["send","restore_draft"])
        self.assertEqual(d.call.call_args_list[0].kwargs,
                         dict(body="hello",chat=CHAT,after="a",plain=True,preserveDraft=True))
        self.assertEqual(progress.call_args.args,("draftRestored",))

    def test_draft_restore_can_reveal_a_longer_answer_without_resubmission(self):
        d=self.d
        d._reuse_reads=True
        msg=dict(d.read.return_value,previousId="a",queryId="new",response="你好！在的，")
        complete=dict(msg,response="你好！在的，有什么需要帮忙的请随时说。",draft=True)
        d.read.side_effect=[dict(msg,last="a",draft=True,plainDraft=True,temporary=False),msg,msg,complete]
        d.call.side_effect=[{"sent":True},{"restored":True}]
        self.assertEqual(d.converse("hello",CHAT,"a",self.stop,Mock()),(CHAT,"b",complete["response"]))
        self.assertEqual([c.args[0] for c in d.call.call_args_list],["send","restore_draft"])
        for change in (dict(last="c"),dict(previousId="z"),dict(busy=True),dict(chat=WORK),
                       dict(response="something else"),dict(question="unrelated"),dict(taskMode=True)):
            self.assertFalse(d._extends_reply(dict(complete,**change),(CHAT,"b",msg["response"]),"hello","a"))

    def test_active_background_guard_refreshes_two_identical_frozen_prefixes(self):
        d=self.d
        d._reuse_reads=True
        d._paint=Mock()
        msg=dict(d.read.return_value,previousId="a",queryId="new",response="你好！在的，")
        complete=dict(msg,response="你好！在的，有什么需要帮忙的请随时说。")
        d.read.side_effect=[msg,msg,complete,complete,complete]
        answer=d._wait_chat_reply("hello",CHAT,"a",self.stop,home="/app")
        self.assertEqual(answer,(CHAT,"b",complete["response"]))
        self.assertEqual(sum(c.kwargs.get("initial",False) for c in d._refresh_frame.call_args_list),2)
        d.call.assert_not_called()

    def test_restores_on_failed_send_without_resubmission_and_reports_pending_backup(self):
        self.d._resume_chat=Mock(return_value=dict(self.d.read.return_value,last="a",draft=True,plainDraft=True))
        self.d.call.side_effect=[RuntimeError("unknown outcome"),{"restored":False}]
        progress=Mock()
        with self.assertRaisesRegex(RuntimeError,"unknown outcome"):
            self.d.converse("hello",CHAT,"a",self.stop,progress)
        self.assertEqual([c.args[0] for c in self.d.call.call_args_list],["send","restore_draft"])
        self.assertEqual(progress.call_args.args,("draftSaved",))

    def test_pending_local_backup_or_non_text_draft_blocks_send(self):
        view=dict(self.d.read.return_value,last="a",draft=True)
        self.d._resume_chat=Mock(side_effect=[dict(view,plainDraft=False),dict(view,draftSaved=True,plainDraft=True)])
        self.d.call.return_value={"restored":False}
        for reason in ("draft","restored"):
            with self.assertRaisesRegex(RuntimeError,reason):
                self.d.converse("hello",CHAT,"a",self.stop,Mock())
        self.d.call.assert_called_once_with("restore_draft",chat=CHAT,plain=True)

    def test_public_progress_only_for_matching_turn_before_body_arrives(self):
        self.d._reuse_reads=True
        progress=Mock()
        msg=dict(self.d.read.return_value,previousId="a",hasPrevious=True)
        pending=dict(msg,busy=True,response="",last="",activity="thinking")
        self.stop.wait.side_effect=[False]*6+[True]
        self.d.read.side_effect=[dict(pending,question="other",activity="search"),dict(pending,activity="processing"),pending,
                                 dict(pending,activity="not-a-status"),msg,msg]
        self.d.converse("hello",CHAT,"a",self.stop,progress)
        self.assertEqual([c.args for c in progress.call_args_list if len(c.args)>1],
                         [("wait","","processing"),("wait","","thinking"),("wait","second")])

    def test_manual_stop_verifies_native_turn_and_stable_partial_reply(self):
        manual=ChatCancel()
        manual.manual=True
        manual.set()
        msg=dict(self.d.read.return_value,queryId="id",previousId="a",response="partial")
        self.d.read.side_effect=[dict(msg,busy=True),msg,msg]
        self.d.call.return_value={"requested":True}
        with self.assertRaises(StoppedReply) as ex:
            self.d._wait_chat_reply("hello",CHAT,"a",manual,home="/app")
        self.assertEqual(ex.exception.result,(CHAT,"b","partial"))
        self.d.call.assert_called_once_with("stop_chat",chat=CHAT,body="hello",after="a",plain=True,queryId="id")

    @patch("gcx.adapters.time.sleep")
    def test_hidden_renderer_refreshes_until_stop_is_confirmed_without_clicking_twice(self,sleep):
        msg=dict(self.d.read.return_value,queryId="id",previousId="",response="")
        busy=dict(msg,busy=True)
        self.d._paint=Mock()
        self.d.read.side_effect=[busy]*6+[msg,msg]
        self.d.call.return_value={"requested":True}
        self.assertEqual(self.d._stop_chat_response(CHAT,"","hello","id"),(CHAT,"b",""))
        self.assertEqual(self.d._refresh_frame.call_count,2)
        self.d.call.assert_called_once_with("stop_chat",chat=CHAT,body="hello",after="",plain=True,queryId="id")

    @patch("gcx.adapters.time.sleep")
    def test_minimized_stale_stop_frame_is_refreshed_only_on_matching_turn(self,sleep):
        msg=dict(self.d.read.return_value,queryId="id",previousId="",response="")
        busy=dict(msg,busy=True,minimized=True)
        self.d.read.side_effect=[busy,busy,msg,msg]
        self.d.call.side_effect=[{"requested":True},{"restored":True}]
        self.assertEqual(self.d._stop_chat_response(CHAT,"","hello","id"),(CHAT,"b",""))
        self.assertEqual([c.args for c in self.d.call.call_args_list],[("stop_chat",),("wake_reply",)])
        self.d.call.assert_called_with("wake_reply",chat=CHAT,body="hello",after="",plain=True,queryId="id")

    @patch("gcx.adapters.time.sleep")
    def test_stop_does_not_claim_success_for_changed_active_or_completed_image_turn(self,sleep):
        msg=dict(self.d.read.return_value,queryId="id",previousId="")
        busy=dict(msg,busy=True)
        for outcome in (busy,dict(busy,minimized=True,queryId="other"),dict(msg,imageCount=1)):
            self.d.call.reset_mock()
            self.d.call.return_value={"requested":True}
            self.d.read.side_effect=[busy]+[outcome]*8
            self.assertIsNone(self.d._stop_chat_response(CHAT,"","hello","id"))
            self.d.call.assert_called_once()

    def test_stop_is_local_during_recheck_shutdown_or_if_target_does_not_match(self):
        stop=ChatCancel()
        stop.set()
        with self.assertRaisesRegex(RuntimeError,"Chat stopped"):
            self.d._wait_chat_reply("hello",CHAT,"a",stop,home="/app")
        stop.manual=True
        with self.assertRaisesRegex(RuntimeError,"Chat stopped"):
            self.d.recover_chat_reply("hello",CHAT,"a",stop)
        self.d.read.assert_not_called()
        msg=dict(self.d.read.return_value,busy=True,queryId="id",previousId="a")
        for change in (dict(chat=WORK),dict(previousId="x"),dict(draft=True),dict(taskMode=True),
                       dict(temporary=True),dict(question="other"),dict(busy=False),dict(queryId="")):
            self.d.read.return_value=dict(msg,**change)
            with self.assertRaisesRegex(RuntimeError,"Gemini may still"):
                self.d._wait_chat_reply("hello",CHAT,"a",stop,home="/app")
        self.d.call.assert_not_called()

    def test_first_turn_and_stable_response(self):
        msg=self.d.read.return_value
        self.d.read.side_effect=[dict(msg,response="sec"),msg,msg]
        result=self.d.converse("hello","","",self.stop,Mock())
        self.assertEqual(result,(CHAT,"b","second"))
        self.assertEqual(self.d.read.call_count,3)
        self.d.call.assert_called_once_with("send",chat=HOME,after="",body="hello",plain=True)
        self.d.close.assert_called_once()

    def test_follow_up_prefers_scoped_reads_and_previews_confirmed_progress(self):
        self.d._reuse_reads=True
        progress=Mock()
        msg=dict(self.d.read.return_value,previousId="a",hasPrevious=True)
        self.d.read.side_effect=[dict(msg,last="a",temporary=False),
                                 dict(msg,busy=True,response="partial"),
                                 msg,msg]
        self.assertEqual(self.d.converse("hello",CHAT,"a",self.stop,progress),(CHAT,"b","second"))
        self.d.reconnect.assert_not_called()
        self.d.inspect.assert_not_called()
        self.d.call.assert_called_once_with("send",chat=CHAT,after="a",body="hello",plain=True)
        self.assertEqual([c.args for c in progress.call_args_list if len(c.args)>1],
                         [("wait","partial"),("wait","second")])
        self.assertLess(sum(c.args[0] for c in self.stop.wait.call_args_list),1)

    def test_preview_does_not_leak_unrelated_or_previous_answer(self):
        self.d._reuse_reads=True
        progress=Mock()
        msg=dict(self.d.read.return_value,previousId="a",hasPrevious=True)
        self.d.read.side_effect=[dict(msg,last="a",temporary=False),
                                 dict(msg,last="a",response="old"),
                                 dict(msg,busy=True,question="different",response="unrelated"),
                                 msg,msg]
        self.d.converse("hello",CHAT,"a",self.stop,progress)
        self.assertEqual([c.args for c in progress.call_args_list if len(c.args)>1],[("wait","second")])

    def test_follow_up_rechecks_mixed_frames_after_processing_without_resending(self):
        self.d._reuse_reads=True
        done=dict(self.d.read.return_value,previousId="a",hasPrevious=True,queryId="user-query-content-3",
                  question="你知道gemini吗",temporary=False)
        pending=dict(done,last="",response="",busy=True,activity="processing")
        for change in (dict(previousId=""),dict(question="你知道ge\nmini吗"),dict(queryId="",draft=True),
                       dict(queryId="user-query-content-undefined"),dict(previousId="older",imageCount=1)):
            with self.subTest(change=change),patch("gcx.adapters.collect_images") as export:
                progress=Mock()
                self.d.call.reset_mock()
                self.d.read.reset_mock()
                self.stop.wait.side_effect=[False]*5+[True]
                mixed=dict(done,response="wrong frame",**change)
                self.d.read.side_effect=[dict(done,last="a",question="earlier"),pending,done,mixed,done,done]
                answer=self.d.converse(done["question"],CHAT,"a",self.stop,progress)
                self.assertEqual(answer,(CHAT,"b","second"))
                self.assertEqual(self.d.read.call_count,6)
                self.assertNotIn("wrong frame",str(progress.mock_calls))
                self.d.call.assert_called_once_with("send",chat=CHAT,after="a",body=done["question"],plain=True)
                export.assert_not_called()

    def test_follow_up_never_accepts_a_different_or_incomplete_turn(self):
        self.d._reuse_reads=True
        current=dict(self.d.read.return_value,previousId="a",hasPrevious=True)
        working=dict(current,last="",response="",busy=True,activity="processing")
        for change in (dict(previousId="other"),dict(question="another"),dict(queryId="other"),
                       dict(queryId=""),dict(queryId="user-query-content-undefined"),dict(previousId="")):
            with self.subTest(change=change):
                progress=Mock()
                wrong=dict(current,response="wrong answer",**change)
                self.stop.wait.side_effect=[False]*9+[True]
                self.d.read.side_effect=[working]+[wrong]*8
                with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
                    self.d._wait_chat_reply("hello",CHAT,"a",self.stop,home="/app",progress=progress)
                self.assertNotIn("wrong answer",str(progress.mock_calls))
                self.d.call.assert_not_called()

    def test_placeholder_query_is_not_pinned_and_reread_requires_the_previous_id(self):
        self.d._reuse_reads=True
        valid=dict(self.d.read.return_value,previousId="a",hasPrevious=True,draft=True)
        pending=dict(valid,last="",queryId="user-query-content-undefined",response="",busy=True)
        missing=dict(valid,response="unverified")
        del missing["previousId"]
        self.d.read.side_effect=[pending,missing,valid,valid]
        progress=Mock()
        self.assertEqual(self.d.recover_chat_reply("hello",CHAT,"a",self.stop,progress),(CHAT,"b","second"))
        progress.assert_called_once_with("wait","second")
        self.d.call.assert_not_called()

    def test_follow_up_rejects_a_real_switch_without_waiting_for_the_chat_to_return(self):
        self.d._reuse_reads=True
        good=dict(self.d.read.return_value,previousId="a",hasPrevious=True)
        for change in (dict(chat=WORK),dict(taskMode=True),dict(temporary=True)):
            with self.subTest(change=change):
                self.d.read.reset_mock()
                self.d.read.side_effect=[dict(good,**change),good,good]
                with self.assertRaises(RuntimeError):
                    self.d._wait_chat_reply("hello",CHAT,"a",self.stop,home="/app")
                self.assertEqual(self.d.read.call_count,1)
                self.d.call.assert_not_called()

    def test_plain_chat_keeps_background_guard_while_rechecking_the_echo(self):
        d=Desktop.__new__(Desktop)
        d._background=BackgroundTurn(CHAT,"a","hello",plain=True)
        d.close=Mock()
        d.call=Mock(return_value=dict(self.d.read.return_value,question="partial",previousId="a"))
        d.read(CHAT)
        d.close.assert_not_called()

    def test_fast_path_checks_temporary_mode_and_url(self):
        self.d._reuse_reads=True
        self.d.read.return_value.update(temporary=True)
        with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
            self.d.recover_chat_reply("hello",CHAT,"a",self.stop)
        self.d.call.assert_not_called()

    def test_native_chat_model_is_sent_explicitly_or_left_alone(self):
        for model in ("Auto","Neon","Helium","Carbon"):
            self.d.send(CHAT,"a","hello",plain=True,model=model)
            self.d.call.assert_called_with("send",chat=CHAT,after="a",body="hello",plain=True,model=model)
        self.d.call.reset_mock()
        with self.assertRaises(ValueError):
            self.d.send(CHAT,"a","hello",model="Auto")
        with self.assertRaises(ValueError):
            self.d.send(CHAT,"a","hello",plain=True,model="Other")
        self.d.call.assert_not_called()

    def test_only_live_regular_chat_is_green(self):
        v=self.d.inspect.return_value
        v.update(editorEnabled=True,model="Neon")
        self.assertEqual(self.d.chat_status(),(True,"Neon"))
        for bad in [dict(temporary=True),dict(taskMode=True),dict(editorEnabled=False),dict(chat=HOME)]:
            self.d.inspect.return_value=dict(v,**bad)
            self.assertEqual(self.d.chat_status(),(False,""))
        self.d.inspect.return_value=dict(v,chat=HOME,chatSelected=True,model="Auto")
        self.assertEqual(self.d.chat_status(),(True,"Auto"))

    def test_follow_up_uses_last_message_with_no_protocol(self):
        self.d.read.return_value.update(previousId="a",hasPrevious=True)
        self.d.converse("hello",CHAT,"a",self.stop,Mock())
        self.d.open_blank.assert_not_called()
        self.d.reconnect.assert_called_once()
        self.assertEqual(self.d.reconnect.call_args.args,(CHAT,self.stop))
        self.d.call.assert_called_once_with("send",chat=CHAT,after="a",body="hello",plain=True)

    def test_newer_or_task_turn_blocks_writing(self):
        for state in [dict(taskMode=True,last="a"),dict(taskMode=False,last="newer")]:
            self.d.reconnect.return_value=dict(state,chat=CHAT)
            with self.assertRaisesRegex(RuntimeError,"changed"):
                self.d.converse("hello",CHAT,"a",self.stop,Mock())
        self.d.call.assert_not_called()

    def test_unrelated_reply_is_not_forwarded_or_retried(self):
        self.d.read.return_value["question"]="unrelated"
        with self.assertRaisesRegex(RuntimeError,"changed"):
            self.d.converse("hello","","",self.stop,Mock())
        self.d.call.assert_called_once()
        self.d.close.assert_called_once()

    def test_transient_navigation_and_read_errors_retry_only_observation(self):
        self.stop.wait.side_effect=[False]*8+[True]
        view=self.d.inspect.return_value
        self.d.inspect.side_effect=[RuntimeError("Gemini 已切换对话，稍后重试。"),
                                    dict(view,chat=HOME),view,view,view,view]
        msg=self.d.read.return_value
        self.d.read.side_effect=[msg,RuntimeError("调用失败"),msg,msg]
        self.assertEqual(self.d.converse("hello","","",self.stop,Mock()),(CHAT,"b","second"))
        self.assertEqual(self.d.read.call_count,4)
        self.d.open_blank.assert_called_once()
        self.d.call.assert_called_once_with("send",chat=HOME,after="",body="hello",plain=True)

    def test_unavailable_window_has_bounded_reads_and_no_extra_send(self):
        self.stop.wait.side_effect=[False]*7+[True]
        self.d.inspect.side_effect=RuntimeError("UIA")
        with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
            self.d.converse("hello","","",self.stop,Mock())
        self.assertEqual(self.d.inspect.call_count,6)
        self.d.call.assert_called_once()

    def test_first_send_cannot_attach_to_an_older_chat_with_identical_text(self):
        self.d.read.return_value["hasPrevious"]=True
        with self.assertRaisesRegex(RuntimeError,"changed"):
            self.d.converse("hello","","",self.stop,Mock())
        self.d.call.assert_called_once()

    def test_no_first_turn_identity_prevents_preview_binding_or_remote_stop(self):
        self.d.read.return_value["queryId"]=""
        progress=Mock()
        with self.assertRaisesRegex(RuntimeError,"changed"):
            self.d.converse("hello","","",self.stop,progress)
        self.assertNotIn("second",str(progress.mock_calls))
        stop=ChatCancel()
        stop.manual=True
        stop.set()
        self.d._stop_chat_response=Mock()
        with self.assertRaisesRegex(RuntimeError,"Gemini may still"):
            self.d._wait_chat_reply("hello","","",stop,home="/app")
        self.d._stop_chat_response.assert_not_called()

    def test_read_only_recovery_never_opens_or_sends(self):
        self.d.read.return_value.update(hasPrevious=False,queryId="qid")
        turn=FirstTurn("/app",CHAT,"qid")
        self.assertEqual(self.d.recover_chat_reply("hello","","",self.stop,receipt=turn),(CHAT,"b","second"))
        self.d.read.return_value.update(previousId="a",hasPrevious=True)
        self.assertEqual(self.d.recover_chat_reply("hello",CHAT,"a",self.stop),(CHAT,"b","second"))
        self.d.call.assert_not_called()
        self.d.reconnect.assert_not_called()
        self.d.open_blank.assert_not_called()
        self.d._refresh_frame.assert_not_called()

    def test_unbound_legacy_first_turn_never_auto_binds_or_previews_a_matching_question(self):
        progress=Mock()
        self.d.read.return_value.update(queryId="legacy",previousId="",imageCount=1)
        with patch("gcx.adapters.collect_images") as export,self.assertRaises(ChatMatchRequired) as match:
            self.d.recover_chat_reply("hello","","",self.stop,progress=progress)
        self.assertEqual(match.exception.turn,FirstTurn("/app",CHAT,"legacy"))
        progress.assert_not_called()
        export.assert_not_called()
        self.d.call.assert_not_called()

    def test_live_first_send_rejects_changed_query_id_even_for_identical_text(self):
        msg=dict(self.d.read.return_value,queryId="q1",previousId="")
        self.d.read.side_effect=[msg,dict(msg,queryId="q2",response="unrelated")]
        progress=Mock()
        with self.assertRaisesRegex(RuntimeError,"changed"):
            self.d.converse("hello","","",self.stop,progress)
        self.assertNotIn("unrelated",str(progress.mock_calls))
        self.d.call.assert_called_once()

    def test_recovery_refuses_unverified_history_wrong_thread_and_stale_turn(self):
        self.d.read.return_value["hasPrevious"]=True
        for target,last in [("",""),(WORK,"a"),(CHAT,"b")]:
            with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
                self.d.recover_chat_reply("hello",target,last,self.stop)
        self.d.read.return_value["hasPrevious"]=False
        with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
            self.d.recover_chat_reply("different","","",self.stop)
        self.d.inspect.return_value["taskMode"]=True
        with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
            self.d.recover_chat_reply("hello","","",self.stop)
        self.d.call.assert_not_called()

    def test_repeated_greeting_repaints_minimized_old_turn_then_requires_new_id(self):
        d=self.d
        d._reuse_reads=True
        old=dict(d.read.return_value,last="a",minimized=True,queryId="old",previousId="prior",response="old")
        new=dict(old,last="b",minimized=False,queryId="new",previousId="a",response="new")
        d.read.side_effect=[old,old,new,new]
        result=d.recover_chat_reply("hello",CHAT,"a",self.stop)
        self.assertEqual(result,(CHAT,"b","new"))
        d.call.assert_called_once_with("wake_reply",chat=CHAT,plain=True,body="hello",queryId="old",after="prior")

    def test_identical_text_from_a_later_unrelated_turn_is_not_a_reply(self):
        self.d._reuse_reads=True
        self.d.read.return_value.update(previousId="other",queryId="newer")
        with self.assertRaisesRegex(RuntimeError,"Nothing was resent"):
            self.d.recover_chat_reply("hello",CHAT,"a",self.stop)
        self.d.call.assert_not_called()

    def test_cold_restore_can_temporarily_lose_controls_without_sending(self):
        screen=dict(chat=HOME,last="",draft=True,busy=False,blank=True)
        ready=dict(screen,chat=CHAT,last="reply",draft=False,blank=False)
        self.d.inspect.side_effect=[RuntimeError("发现可用对话数 0"),RuntimeError("未识别到 Gemini 输入框"),ready]
        self.assertEqual(self.d._settle_restore(screen,CHAT,self.stop),ready)
        self.d.inspect.side_effect=[RuntimeError("发现可用对话数 2")]
        with self.assertRaisesRegex(RuntimeError,"对话数 2"):
            self.d._settle_restore(screen,CHAT,self.stop)
        self.d.call.assert_not_called()

    def test_wait_for_stale_placeholder_without_editing_real_draft(self):
        screen=dict(chat=HOME,last="",draft=True,busy=False,blank=True)
        self.d.open_blank=Desktop.open_blank.__get__(self.d)
        self.d._wait_for_window=Mock(return_value=screen)
        self.d.inspect.return_value=screen
        self.stop.wait.side_effect=None
        self.stop.wait.return_value=False
        with self.assertRaisesRegex(RuntimeError,"draft"):
            self.d.converse("hello","","",self.stop,Mock())
        self.d.call.assert_called_once_with("open")
        self.d.inspect.side_effect=[screen,dict(screen,draft=False)]
        self.assertFalse(self.d.open_blank(self.stop,Mock())["draft"])
