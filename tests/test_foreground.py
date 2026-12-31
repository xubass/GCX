"""No real windows or model traffic. Check passive send and renderer cleanup."""
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import Mock, patch

from gcx.adapters import BackgroundTurn, ChatReader, DeliveryPending, Desktop, EditorNotReady, NotSubmitted, build
from gcx.shell import build_shell


class ForegroundTests(TestCase):
    def setUp(self):
        self.desktop = Desktop.__new__(Desktop)
        self.desktop.binary = "fake.exe"
        self.desktop.call = Mock()
        timer = patch("gcx.adapters.time.sleep")
        timer.start()
        self.addCleanup(timer.stop)

    def test_regular_send_uses_no_focus_handshake(self):
        self.desktop.call.return_value={"sent":True}
        self.desktop.send("chat","id","hello")
        self.desktop.call.assert_called_once_with("send",chat="chat",after="id",body="hello",model="Neon")
        self.assertIsNone(self.desktop._paint)

    def test_reader_only_requests_fresh_observations_of_one_chat(self):
        chat="https://gemini.google.com/app/test"
        stream="".join(json.dumps(dict(chat=chat,last=item))+"\n" for item in ("one","two"))
        proc=Mock(stdin=io.StringIO(),stdout=io.StringIO(stream))
        with patch("gcx.adapters.subprocess.Popen",return_value=proc) as create:
            reader=ChatReader("fake.exe",chat)
            self.assertEqual(reader.read()["last"],"one")
            self.assertEqual(reader.read()["last"],"two")
            self.assertEqual(proc.stdin.getvalue(),chat+"\nread\nread\n")
            self.assertEqual(create.call_args.args[0],["fake.exe","--observe"])
            reader.close()
            self.assertTrue(proc.stdin.closed)
            proc.kill.assert_not_called()

    def test_reader_change_and_expiry_never_send(self):
        del self.desktop.call
        self.desktop._reuse_reads=True
        a="https://gemini.google.com/app/a"
        b="https://gemini.google.com/app/b"
        first,second=Mock(),Mock()
        first.chat=a
        first.proc.poll.return_value=None
        first.read.return_value=dict(chat=a)
        second.chat=b
        second.read.side_effect=EOFError()
        with patch("gcx.adapters.ChatReader",side_effect=[first,second]) as create, \
                patch("gcx.adapters.run_json",return_value=dict(chat=b)) as fallback:
            self.assertEqual(self.desktop.read(a)["chat"],a)
            self.assertEqual(self.desktop.read(b)["chat"],b)
            first.close.assert_called_once()
            second.close.assert_called_once()
            self.assertEqual(create.call_count,2)
            self.assertEqual(json.loads(fallback.call_args.args[1]),dict(op="read",chat=b))

    def test_reader_rejects_different_conversation(self):
        proc=Mock(stdin=io.StringIO(),stdout=io.StringIO('{"chat":"other"}\n'))
        with patch("gcx.adapters.subprocess.Popen",return_value=proc):
            reader=ChatReader("fake.exe","https://gemini.google.com/app/a")
            with self.assertRaisesRegex(RuntimeError,"切回"):
                reader.read()
            reader.close()

    def test_progress_does_not_force_refresh_and_guard_is_not_restarted(self):
        p=self.desktop
        p._background=BackgroundTurn("chat","old","[GCX/x] test")
        p._paint=Mock(stdin=io.StringIO())
        p._paint.poll.return_value=None
        self.addCleanup(p.close)
        view=dict(chat="chat",last="new",question="[GCX/x] test",busy=True,
                  draft=False,minimized=True,response="partial")
        p.call.return_value=view
        p.read("chat")
        self.assertFalse(p.wake_reply(view,view["question"]))
        self.assertEqual(p._paint.stdin.getvalue(),"")
        p._next_frame=0
        p.read("chat")
        self.assertEqual(p._paint.stdin.getvalue(),"refresh\n")
        self.assertEqual([c.args[0] for c in p.call.call_args_list],["read","read"])

    def test_error_releases_without_retry(self):
        self.desktop.call.side_effect=TimeoutError("uncertain")
        with self.assertRaises(TimeoutError):
            self.desktop.send("chat","id","hello")
        self.desktop.call.assert_called_once()

    def helper(self, response):
        del self.desktop.call
        proc=Mock(stdout=io.StringIO(response),stdin=io.StringIO())
        popen=patch("gcx.adapters.subprocess.Popen",return_value=proc)
        create=popen.start()
        self.addCleanup(popen.stop)
        self.addCleanup(self.desktop.close)
        return proc,create

    def test_background_pipe_lifetime_and_single_line_encoding(self):
        proc,create=self.helper('{"sent":true,"background":true}\n')
        self.desktop.send("chat","id","hello\n你好")
        self.assertEqual(create.call_args.args[0],["fake.exe","--turn"])
        body=proc.stdin.getvalue()
        payload, refresh = body.splitlines()
        self.assertEqual(json.loads(payload)["body"],"hello\n你好")
        self.assertEqual(refresh,"refresh")
        self.desktop._refresh_frame()
        self.assertEqual(proc.stdin.getvalue(),body)
        proc.wait.assert_not_called()
        self.desktop.close()
        self.desktop.close()
        self.assertTrue(proc.stdin.closed)
        proc.wait.assert_called_once()
        proc.kill.assert_not_called()

    def test_normal_send_releases_helper_immediately(self):
        proc,create=self.helper('{"sent":true,"background":false}\n')
        self.desktop.send("chat","id","hello")
        create.assert_called_once()
        self.assertTrue(proc.stdin.closed)
        self.assertIsNone(self.desktop._paint)

    def test_minimized_send_waits_for_a_delayed_answer_with_read_only_refresh(self):
        proc,create=self.helper('{"sent":true,"verify":true,"background":true}\n')
        prompt="[GCX/test] 核对这条消息"
        old=dict(chat="chat",last="old",question="previous",draft=True,busy=False,response="")
        thinking=dict(chat="chat",last="",question=prompt,draft=False,busy=True,response="")
        ready=dict(thinking,last="next",busy=False,response="READY")
        with patch("gcx.adapters.run_json",side_effect=[old,thinking,thinking,ready,ready]) as read:
            self.desktop.send("chat","old",prompt)
            self.desktop._next_frame=0
            self.assertTrue(self.desktop.read("chat")["busy"])
            self.assertEqual(self.desktop.read("chat"),ready)
            self.assertFalse(proc.stdin.closed)
            body,*commands=proc.stdin.getvalue().splitlines()
            self.assertEqual(json.loads(body),dict(op="send",chat="chat",after="old",body=prompt,model="Neon"))
            self.assertEqual(commands,["refresh","refresh"])
            self.assertEqual(self.desktop.read("chat"),ready)
            self.assertTrue(proc.stdin.closed)
            self.assertEqual([json.loads(c.args[1])["op"] for c in read.call_args_list],["read"]*5)
        create.assert_called_once()

    def test_minimized_pending_turn_keeps_guard_until_the_late_reply(self):
        proc,create=self.helper('{"sent":true,"verify":true,"background":true}\n')
        with patch("gcx.adapters.run_json",return_value=dict(chat="chat",last="old",question="earlier")):
            with self.assertRaises(DeliveryPending):
                self.desktop.send("chat","old","[GCX/test] check")
        self.assertFalse(proc.stdin.closed)
        ready=dict(chat="chat",last="new",question="[GCX/test] check",response="reply",busy=False,draft=False)
        with patch("gcx.adapters.run_json",return_value=ready):
            self.desktop.read("chat")
            self.assertFalse(proc.stdin.closed)
            self.desktop.read("chat")
        create.assert_called_once()
        self.assertTrue(proc.stdin.closed)
        self.assertIsNone(self.desktop._background)

    def test_lost_delivery_response_never_retries_or_kills(self):
        proc,create=self.helper("")
        proc.wait.side_effect=subprocess.TimeoutExpired("adapter",3)
        with self.assertRaisesRegex(RuntimeError,"not confirmed"):
            self.desktop.send("chat","id","hello")
        self.assertTrue(proc.stdin.closed)
        proc.kill.assert_not_called()
        create.assert_called_once()

    def test_only_an_upload_requests_foreground_for_its_waiting_worker(self):
        normal,create=self.helper('{"sent":true,"background":false}\n')
        upload=Mock(pid=951,stdin=io.StringIO(),stdout=io.StringIO('{"sent":true,"background":false}\n'))
        create.side_effect=[normal,upload]
        callback=self.desktop._allow_upload=Mock(side_effect=lambda pid:self.assertEqual(upload.stdin.getvalue(),""))
        args=("https://gemini.google.com/app/test","last","[GCX/0123456789abcdef] receipt")
        self.desktop.send(*args)
        callback.assert_not_called()
        self.desktop.send(*args,pictures=[b"jpg"])
        callback.assert_called_once_with(951)

    def test_confirm_only_after_observing_our_question(self):
        prompt="[GCX/123] check the version"
        self.desktop.call.side_effect=[
            {"sent":True,"verify":True},
            RuntimeError("stale"),
            dict(chat="chat",last="id",question="old"),
            dict(chat="chat",last="",question=prompt,busy=True)]
        self.desktop.send("chat","id",prompt)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],
                         ["send","read","read","read"])

    def test_fast_reader_allows_late_confirmation_without_a_second_send(self):
        self.desktop._reuse_reads=True
        prompt="[GCX/test] check"
        old=dict(chat="chat",last="old",question="earlier")
        echo=dict(chat="chat",last="",question=prompt,busy=True)
        self.desktop.call.side_effect=[dict(sent=True,verify=True),old,old,old,old,echo]
        with patch("gcx.adapters.time.monotonic",side_effect=[100,102.65]), \
                patch("gcx.adapters.time.sleep") as sleep:
            self.desktop.send("chat","old",prompt)
        self.assertAlmostEqual(sleep.call_args.args[0],0.7)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["send"]+["read"]*5)

    def test_stalled_echo_repaints_only_the_unchanged_origin_and_never_resends(self):
        chat="https://gemini.google.com/app/project"
        body="[GCX/0123456789abcdef] 你是本地项目的规划和验收者。"
        old=dict(chat=chat,last="answer",queryId="q1",taskMode=True,temporary=False,
                 question="earlier",busy=False,draft=True)
        for change in ({},dict(last="another"),dict(queryId="q2"),dict(temporary=True),
                       dict(busy=True),dict(taskMode=False)):
            self.desktop.call.reset_mock()
            self.desktop.call.side_effect=[dict(sent=True,verify=True,echoQuery="q1")]+[
                dict(old,**change)]*4+[RuntimeError("renderer did not refresh")]
            with self.assertRaises(DeliveryPending):
                self.desktop.send(chat,"answer",body,reuse_report=True)
            expected=["send"]+["read"]*4+([] if change else ["wake_echo"])
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],expected)
            if not change:
                self.desktop.call.assert_called_with("wake_echo",chat=chat,after="answer",queryId="q1",body=body)

    def test_repaint_after_invoke_is_observation_and_needs_two_stable_samples(self):
        chat="https://gemini.google.com/app/project"
        body="[GCX/0123456789abcdef] 你是本地项目的规划和验收者。"
        old=dict(chat=chat,last="answer",queryId="q1",taskMode=True,temporary=False,
                 question="earlier",busy=False,draft=False)
        new=dict(old,last="new",queryId="q2",question=body,response='{"gcx":"0123456789abcdef","action":"done","text":"ok"}')
        self.desktop.call.side_effect=[dict(sent=True,verify=True,echoQuery="q1")]+[old]*4+[
            dict(restored=True,background=True),new,new]
        with self.assertRaises(DeliveryPending):
            self.desktop.send(chat,"answer",body)
        self.assertEqual(self.desktop.read(chat),new)
        self.assertTrue(self.desktop._background)
        self.assertEqual(self.desktop.read(chat),new)
        self.assertIsNone(self.desktop._background)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],
                         ["send"]+["read"]*4+["wake_echo","read","read"])

    def test_unconfirmed_click_does_not_repeat(self):
        for changed in ("chat","other"):
            with self.subTest(chat=changed):
                self.desktop.call.reset_mock()
                self.desktop.call.side_effect=[{"sent":True,"verify":True}]+[
                    dict(chat=changed,last="next",question="other message")]*4
                with self.assertRaisesRegex(RuntimeError,"not confirmed"):
                    self.desktop.send("chat","id","[GCX/123] check")
                self.assertEqual(sum(c.args[0]=="send" for c in self.desktop.call.call_args_list),1)

    @skipUnless(os.name=="nt","Requires .NET Framework on Windows")
    def test_compiled_delivery_recoverable_and_ambiguous_failures(self):
        compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/"check.exe"
            subprocess.run([compiler,"/nologo","/platform:x64","/codepage:65001",f"/out:{exe}",
                            Path(__file__).with_name("DeliveryChecks.cs")],check=True)
            subprocess.run([exe,build()],check=True)

    def test_failure_to_protect_window_closes_pipe(self):
        proc,create=self.helper('{"error":"Gemini could not open in the background. Nothing was sent."}\n')
        with self.assertRaisesRegex(RuntimeError,"Nothing was sent"):
            self.desktop.send("chat","id","hello")
        self.assertTrue(proc.stdin.closed)
        create.assert_called_once()

    def test_confirmed_pre_submit_failure_has_its_own_type_and_never_replays(self):
        proc,create=self.helper('{"error":"window unavailable","beforeSend":true}\n')
        with self.assertRaises(NotSubmitted):
            self.desktop.send("chat","id","hello",plain=True)
        self.assertTrue(proc.stdin.closed)
        create.assert_called_once()

    def test_stale_editor_before_any_input_can_prepare_once_at_same_cursor(self):
        chat="https://gemini.google.com/app/project"
        text="[GCX/0123456789abcdef] test"
        view=dict(chat=chat,last="id",question="old",busy=False,draft=False,taskMode=True)
        call=self.desktop.call
        call.side_effect=[EditorNotReady(),view,{"sent":True}]
        self.desktop.send(chat,"id",text,model="Carbon")
        self.assertEqual([c.args[0] for c in call.call_args_list],["send","read","send"])
        self.assertEqual(call.call_args_list[0],call.call_args_list[2])
        self.assertEqual(call.call_args_list[2].kwargs["model"],"Carbon")
        for change in (dict(draft=True),dict(busy=True),dict(last="moved"),dict(chat="other"),
                       dict(taskMode=False),dict(temporary=True),dict(question=text),dict(queryId="x-undefined")):
            with self.subTest(change=change), self.assertRaises(EditorNotReady):
                call.reset_mock()
                call.side_effect=[EditorNotReady(),dict(view,**change)]
                self.desktop.send(chat,"id",text)
            self.assertEqual(call.call_count,2)
        call.reset_mock()
        call.side_effect=[EditorNotReady(),view,EditorNotReady()]
        with self.assertRaises(EditorNotReady):
            self.desktop.send(chat,"id",text)
        self.assertEqual(call.call_count,3)

    def test_native_send_evidence_limits_preparation_retry_to_before_write(self):
        _,create=self.helper("")
        for before,write,stale,plain,expected in (
                (True,True,True,False,EditorNotReady),(True,False,True,False,NotSubmitted),
                (True,True,False,False,NotSubmitted),(False,False,True,False,DeliveryPending),
                (True,True,True,True,EditorNotReady)):
            data=dict(error="editor stale",beforeSend=before,beforeWrite=write,stale=stale)
            create.reset_mock()
            create.return_value=Mock(stdout=io.StringIO(json.dumps(data)),stdin=io.StringIO())
            with self.assertRaises(expected) as raised:
                self.desktop.send("chat","id","hello",plain=plain)
            self.assertIs(type(raised.exception),expected)
            create.assert_called_once()

    def test_reuse_report_is_text_only_and_cannot_fall_back_to_writing(self):
        chat="https://gemini.google.com/app/project"
        text="[GCX/0123456789abcdef] receipt"
        for extra in (dict(plain=True),dict(pictures=[b"test"]),dict(preserve_draft=True)):
            with self.assertRaises(NotSubmitted):
                self.desktop.send(chat,"id",text,reuse_report=True,**extra)
        self.desktop.call.assert_not_called()
        self.desktop.call.side_effect=EditorNotReady()
        with self.assertRaises(EditorNotReady):
            self.desktop.send(chat,"id",text,reuse_report=True)
        self.desktop.call.assert_called_once_with("send",chat=chat,after="id",body=text,model="Neon",reuseReport=True)

    def test_invoke_error_is_not_evidence_of_a_failed_send(self):
        proc,create=self.helper('{"error":"uncertain","beforeSend":false}\n')
        with self.assertRaises(RuntimeError) as result:
            self.desktop.send("chat","id","hello",plain=True)
        self.assertNotIsInstance(result.exception,NotSubmitted)
        create.assert_called_once()

    @skipUnless(os.name=="nt","Requires .NET Framework on Windows")
    def test_native_no_focus_and_multimonitor_positioning(self):
        # Load only the compiled decision method, never show or drive a window.
        shell=build_shell()
        compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(tmp)/"test.exe"
            subprocess.run([compiler,"/nologo","/platform:x64",f"/out:{exe}",
                            Path(__file__).with_name("FocusChecks.cs")],check=True)
            subprocess.run([exe,build(),shell],check=True)

    def test_minimized_window_waits_for_two_stable_samples(self):
        reply = dict(chat="chat",last="next",question="hello",response="text",busy=False,draft=False)
        self.desktop.call.side_effect=[
            {"sent":True,"background":True},
            dict(reply,busy=True),dict(reply,response="partial"),reply,reply,
            reply,
        ]
        self.desktop.send("chat","id","hello")
        for _ in range(3):
            self.desktop.read("chat")
        self.assertTrue(self.desktop._background)
        self.assertEqual(self.desktop.read("chat"),reply)
        self.desktop.call.assert_called_with("read",chat="chat")
        self.assertIsNone(self.desktop._background)
        self.assertEqual(self.desktop.read("chat"),reply)
        self.assertEqual(self.desktop.call.call_count,6)

    def test_drafts_and_chat_changes_release_window_without_another_action(self):
        reply = dict(chat="chat",last="next",question="hello",response="text",busy=False,draft=False)
        for change in ({"draft":True},{"chat":"other"},{"question":"not my turn"}):
            with self.subTest(change=change):
                self.desktop.call.reset_mock()
                self.desktop.call.side_effect=[{"sent":True,"background":True},
                                               dict(reply,**change),dict(reply,**change)]
                self.desktop.send("chat","id","hello")
                self.desktop.read("chat")
                self.desktop.read("chat")
                self.assertIsNone(self.desktop._background)
                self.assertEqual(self.desktop.call.call_count,3)
