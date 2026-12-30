"""Offline chat attachment tests. Never start a real download."""
import base64
from contextlib import closing
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import threading
import time
import unittest
from unittest.mock import Mock,patch

from PIL import Image
from gcx.adapters import BackgroundTurn,Desktop
from gcx.chat_images import collect_images,wait_image,candidates
from gcx.gui import Console
from gcx.previews import task_images
from gcx.state import Store, enqueue, log
from gcx.presentation import as_event

CHAT="https://gemini.google.com/app/image-test"


class Pictures(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        out=io.BytesIO()
        Image.new("RGB",(160,90)).save(out,"JPEG")
        self.data=out.getvalue()
        self.msg=dict(chat=CHAT,last="r",queryId="q",previousId="a",question="dog",response="你也可以：",
                      draft=False,busy=False,taskMode=False,temporary=False,imageCount=1,hasPrevious=True)
        self.stop=threading.Event()
        self.path=self.root/"aa111111-ff22-1234-5577-0123456789af.tmp"
        self.box=dict(downloaded=True,width=160,height=90)

    def test_image_only_and_suggestion_heading_on_real_read_path(self):
        for text in ("","你也可以：","Here is the image."):
            d=Desktop.__new__(Desktop)
            d._reuse_reads=True
            msg=dict(self.msg,response=text)
            d.read=Mock(return_value=msg)
            progress=Mock()
            with patch("gcx.adapters.collect_images",return_value=[("jpeg",self.data)]) as export:
                value=d._wait_chat_reply("dog",CHAT,"a",self.stop,progress=progress)
            self.assertEqual(value,(CHAT,"r",text if text.startswith("Here") else "",[("jpeg",self.data)]))
            export.assert_called_once()
            self.assertEqual(d.read.call_count,2)
            self.assertEqual(progress.call_args.args,("wait","","importImage"))

    def test_suggestion_heading_cannot_finish_before_the_image_card_renders(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.call=Mock(return_value={"restored":True})
        heading=dict(self.msg,imageCount=0,minimized=True)
        d.read=Mock(side_effect=[heading,heading,heading,self.msg,self.msg])
        progress=Mock()
        with patch("gcx.adapters.collect_images",return_value=[("jpeg",self.data)]) as export:
            reply=d._wait_chat_reply("dog",CHAT,"a",self.stop,progress=progress)
        self.assertEqual(reply,(CHAT,"r","",[("jpeg",self.data)]))
        d.call.assert_called_once_with("wake_reply",chat=CHAT,body="dog",queryId="q",after="a",plain=True)
        export.assert_called_once()
        progress.assert_called_once_with("wait","","importImage")

    def test_download_during_menu_load_is_not_accepted_as_the_new_image(self):
        d=Mock()
        def download(*args,**kwargs):
            self.path.write_bytes(self.data)
            return dict(self.box,invokedMs=time.time_ns()//1_000_000+500)
        d.call.side_effect=download
        d.read.return_value=self.msg
        with patch("gcx.chat_images.downloads",return_value=self.root),self.assertRaises(RuntimeError):
            collect_images(d,self.msg,self.stop)
        d.call.assert_called_once()
        d.read.assert_not_called()

    def test_changed_history_never_exports(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.read=Mock(return_value=dict(self.msg,previousId="other"))
        with patch("gcx.adapters.collect_images") as export, self.assertRaises(RuntimeError):
            d._wait_chat_reply("dog",CHAT,"a",self.stop)
        export.assert_not_called()

    def test_followup_image_keeps_background_reader_with_a_new_draft(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d._background=BackgroundTurn(CHAT,"a","生成一个小猫的图片",plain=True)
        d._refresh_frame=Mock()
        d.close=Mock()
        msg=dict(self.msg,draft=True,question=d._background.question,
                 response="你的图片已准备就绪。\n你也可以：")
        replies=iter([dict(msg,busy=True,imageCount=0,response=""),
                      dict(msg,imageCount=0),dict(msg,imageCount=0),msg,msg,msg])
        def adapter(op,**kwargs):
            if op=="read":
                return next(replies)
            if op=="export_image":
                self.assertEqual(kwargs["previousId"],"a")
                self.path.write_bytes(self.data)
                return self.box
            self.fail(op)
        d.call=Mock(side_effect=adapter)
        with patch("gcx.chat_images.downloads",return_value=self.root):
            reply=d._wait_chat_reply(msg["question"],CHAT,"a",self.stop,home="/app")
        self.assertEqual(reply,(CHAT,"r","你的图片已准备就绪。",[("jpeg",self.data)]))
        self.assertEqual([c.args[0] for c in d.call.call_args_list],["read"]*5+["export_image","read"])
        d.close.assert_not_called()

    def test_recheck_matching_image_with_draft_only_refreshes_and_reads(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.call=Mock(return_value={"restored":True})
        msg=dict(self.msg,draft=True)
        d.read=Mock(side_effect=[dict(msg,minimized=True),msg,msg])
        with patch("gcx.adapters.collect_images",return_value=[("jpeg",self.data)]) as export:
            reply=d.recover_chat_reply("dog",CHAT,"a",self.stop)
        self.assertEqual(reply[3],[("jpeg",self.data)])
        d.call.assert_called_once_with("wake_reply",chat=CHAT,body="dog",queryId="q",after="a",plain=True)
        export.assert_called_once()

    def test_stop_image_import_and_reread_after_image_only_turn(self):
        app=Console(self.root,self.root/"state")
        self.addCleanup(app.close)
        def cmd(action,**args):
            app.handle(dict(cmd=action,path=app.store.path,**args))
        cmd("setMode",mode="chat")
        store=app.store
        previous="generated-user-query-content-1"
        job,_,_=store.begin_chat("","cat")
        store.finish_chat(job,(CHAT,previous,"",[("jpeg",self.data)]))
        msg=dict(self.msg,previousId=previous,queryId="user-query-content-2",
                 last="generated-user-query-content-2",response="")
        d=app.router.desktop=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d._resume_chat=Mock(return_value=dict(chat=CHAT,last=previous,taskMode=False,busy=False,draft=False))
        d.read=Mock(return_value=msg)
        exporting=threading.Event()
        def adapter(op,**args):
            if op=="send":
                self.assertEqual(args["after"],previous)
                return {"sent":True}
            self.assertEqual(op,"export_image")
            self.assertEqual((args["previousId"],args["after"]),(previous,msg["last"]))
            if attempt==2:
                self.path.write_bytes(self.data)
            exporting.set()
            return self.box
        d.call=Mock(side_effect=adapter)
        cmd("chatSubmit",thread=job,text=msg["question"])
        with patch("gcx.chat_images.downloads",return_value=self.root):
            for attempt in range(3):
                exporting.clear()
                app.pulse()
                self.assertTrue(exporting.wait(3))
                if attempt<2:
                    cmd("stopChat",thread=job)
                app.scheduler.chat_active[1].exception(timeout=3)
                app.pulse()
                event=app.snapshot()["events"][-1]
                if attempt<2:
                    self.assertEqual((event["role"],event["text"]),("issue","Reading stopped."))
                    self.assertEqual([e[0] for e in event["chatTrace"]][-2:],["importImage","stopped"])
                    self.assertNotIn("notSent",event)
                    self.assertEqual(store.chat_target(job),(CHAT,previous))
                    with self.assertRaises(ValueError):
                        cmd("retryChat",thread=job,latest=event["id"])
                    cmd("recheckChat",thread=job,latest=event["id"])
        self.assertEqual((event["role"],event["imageCount"]),("gemini",1))
        self.assertEqual(store.chat_target(job),(CHAT,msg["last"]))
        self.assertEqual([c.args[0] for c in d.call.call_args_list],["send"]+["export_image"]*3)

    def test_draft_does_not_allow_cross_turn_recovery_or_sending(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.call=Mock()
        msg=dict(self.msg,draft=True,minimized=True)
        for change in (dict(previousId="x"),dict(queryId=""),dict(question="other"),dict(temporary=True)):
            d.read=Mock(return_value=dict(msg,**change))
            with self.assertRaises(RuntimeError),patch("gcx.adapters.collect_images") as export:
                d.recover_chat_reply("dog",CHAT,"a",self.stop)
            export.assert_not_called()
        d._resume_chat=Mock(return_value=msg)
        with self.assertRaisesRegex(RuntimeError,"draft"):
            d.converse("new turn",CHAT,"r",self.stop,Mock())
        d.call.assert_not_called()

    def test_minimized_matching_reply_gets_one_refresh_without_resending(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.call=Mock(return_value={"restored":True})
        d.read=Mock(side_effect=[dict(self.msg,minimized=True,busy=True,response="",last="",imageCount=0),
                                 self.msg,self.msg])
        with patch("gcx.adapters.collect_images",return_value=[("jpeg",self.data)]):
            d._wait_chat_reply("dog",CHAT,"a",self.stop)
        d.call.assert_called_once_with("wake_reply",chat=CHAT,body="dog",queryId="q",after="a",plain=True)

    def test_reread_waits_for_missing_question_on_saved_chat_only(self):
        d=Desktop.__new__(Desktop)
        d._reuse_reads=True
        d.call=Mock(return_value={"restored":True})
        partial=dict(self.msg,queryId="",question="",previousId="",imageCount=0,minimized=True)
        d.read=Mock(side_effect=[partial,partial,self.msg,self.msg])
        with patch("gcx.adapters.collect_images",return_value=[("jpeg",self.data)]) as export:
            reply=d.recover_chat_reply("dog",CHAT,"a",self.stop)
        self.assertEqual(reply,(CHAT,"r","",[("jpeg",self.data)]))
        d.call.assert_called_once_with("refresh_saved",chat=CHAT,plain=True,after="r")
        export.assert_called_once()

    def test_export_integrity_and_chat_storage(self):
        d=Mock()
        def download(*args,**kwargs):
            self.path.write_bytes(self.data)
            return self.box
        d.call.side_effect=download
        d.read.return_value=self.msg
        with patch("gcx.chat_images.downloads",return_value=self.root):
            images=collect_images(d,self.msg,self.stop)
        self.assertEqual(images,[("jpeg",self.data)])
        d.call.assert_called_once_with("export_image",chat=CHAT,body="dog",after="r",previousId="a",queryId="q",plain=True,imageIndex=0)
        store=Store(self.root,self.root/"state")
        with store.update() as state:
            state["preferred_mode"]="chat"
        job,_,_=store.begin_chat("","dog")
        store.finish_chat(job,(CHAT,"r","",images))
        result=as_event(store.events(with_models=True)[-1])
        self.assertEqual((result["role"],result["imageCount"],result["text"]),("gemini",1,""))
        self.path.unlink()
        saved=task_images(Store(self.root,self.root/"state"),job)
        self.assertEqual(base64.b64decode(saved[0]["src"].split(",")[1]),self.data)
        self.assertEqual(saved[0]["event"],result["id"])
        other=self.root/"other"
        other.mkdir()
        self.assertFalse(task_images(Store(other,self.root/"state"),job))
        store.delete_thread(store.path,job,result["id"])
        with closing(store.connect()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM chat_images").fetchone()[0],0)

    def test_old_image_and_chat_binding_survive_200_newer_events_until_explicit_deletion(self):
        store=Store(self.root,self.root/"state")
        job,_,_=store.begin_chat("","dog")
        latest=store.finish_chat(job,(CHAT,"img","",[("jpeg",self.data)]))
        with store.update() as state:
            enqueue(state,"other task","console")
            for n in range(201):
                log(state,"系统",n)
        reopened=Store(self.root,self.root/"state")
        self.assertFalse(any(row[2]==job for row in reopened.events(200)))
        self.assertEqual(reopened.chat_target(job),(CHAT,"img"))
        self.assertEqual(task_images(reopened,job)[0]["event"],latest)
        self.assertEqual(reopened.begin_chat(job,"again"),(job,CHAT,"img"))
        newer=reopened.finish_chat(job,(CHAT,"two","a reply"))
        with self.assertRaises(ValueError):
            reopened.delete_thread(reopened.path,job,latest)
        reopened.delete_thread(reopened.path,job,newer)
        self.assertFalse(task_images(reopened,job))
        with self.assertRaises(ValueError):
            reopened.chat_target(job)

    def test_menu_load_retry_is_limited_and_scoped_to_original_reply(self):
        d=Mock()
        pending={"downloaded":False,"retryable":True}
        d.call.side_effect=[pending,self.box]
        d.read.return_value=self.msg
        with patch("gcx.chat_images.downloads",return_value=self.root), \
                patch("gcx.chat_images.wait_image",return_value=("jpeg",self.data)) as wait, \
                patch.object(self.stop,"wait",return_value=False):
            self.assertEqual(collect_images(d,self.msg,self.stop),[("jpeg",self.data)])
            self.assertEqual(d.call.call_count,2)
            self.assertEqual(d.call.call_args_list[0],d.call.call_args_list[1])
            self.assertEqual(d.call.call_args.args,("export_image",))
            d._refresh_frame.assert_called_once_with(initial=True)
            self.assertEqual(d.read.call_count,2)
            wait.assert_called_once()
            d.call.reset_mock()
            d.call.side_effect=[pending,pending,self.box]
            with self.assertRaises(RuntimeError):
                collect_images(d,self.msg,self.stop)
            self.assertEqual(d.call.call_count,2)
            wait.assert_called_once()

    def test_never_retries_uncertain_or_completed_download(self):
        for result in (RuntimeError("unknown"),{},{"downloaded":False},{"retryable":True},self.box):
            d=Mock()
            d.call.side_effect=[result]
            with self.subTest(result=result), patch("gcx.chat_images.downloads",return_value=self.root), \
                    patch("gcx.chat_images.wait_image",side_effect=TimeoutError()) as wait, \
                    self.assertRaises(RuntimeError):
                collect_images(d,self.msg,self.stop)
            self.assertEqual(d.call.call_count,1)
            self.assertEqual(wait.call_count,int(result==self.box))
            d._refresh_frame.assert_not_called()

    def test_cancel_or_turn_change_during_menu_load_prevents_retry(self):
        for cancelled in (False,True):
            d=Mock()
            d.call.return_value={"downloaded":False,"retryable":True}
            d.read.return_value=dict(self.msg,queryId="new")
            with patch("gcx.chat_images.downloads",return_value=self.root), \
                    patch.object(self.stop,"wait",return_value=cancelled),self.assertRaises(RuntimeError):
                collect_images(d,self.msg,self.stop)
            self.assertEqual(d.call.call_count,1)
            self.assertEqual(d.read.call_count,int(not cancelled))

    def test_existing_ambiguous_and_mismatched_files_are_rejected(self):
        self.path.write_bytes(self.data)
        with self.assertRaises(RuntimeError):
            wait_image(self.root,candidates(self.root),time.time_ns(),self.box,9000,self.stop,timeout=.3)
        with self.assertRaises(ValueError):
            wait_image(self.root,set(),0,dict(width=90,height=160),9000,self.stop,timeout=1)
        (self.root/"Gemini_Generated_Image_abc.jpg").write_bytes(self.data)
        with self.assertRaises(ValueError):
            wait_image(self.root,set(),0,self.box,9000,self.stop,timeout=1)

    def test_no_files_from_another_turn(self):
        d=Mock()
        d.read.return_value=dict(self.msg,queryId="switched")
        d.call.side_effect=lambda *a,**kw: self.path.write_bytes(self.data) and self.box
        with patch("gcx.chat_images.downloads",return_value=self.root),self.assertRaises(RuntimeError):
            collect_images(d,self.msg,self.stop)
        self.assertEqual(d.call.call_count,1)
