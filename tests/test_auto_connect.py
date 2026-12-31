"""Exercise one-click Gemini connection without touching the user's Gemini client."""
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from gcx.adapters import Desktop, DeliveryPending, PROBE, UNCONFIRMED, USAGE_OPEN, WindowLoading, probe_matches
from gcx.gui import Console
from gcx.shell import main_loop
from gcx.state import enqueue


def screen(suffix="", **extra):
    view=dict(chat="https://gemini.google.com/app"+suffix,title="Gemini",taskMode=bool(suffix),model="Neon",
              blank=not suffix,draft=False,busy=False,temporary=False,last="m1" if suffix else "")
    return {**view,**extra}


class DesktopTests(unittest.TestCase):
    def setUp(self):
        self.stop=Mock()
        self.stop.wait.return_value=False
        self.stop.is_set.return_value=False
        self.desktop=Desktop.__new__(Desktop)
        self.desktop.call=Mock(return_value={"opened":True})
        self.desktop.send=Mock()
        self.desktop.read=Mock(side_effect=lambda chat:dict(
            chat=chat,last="m1",question=self.desktop.send.call_args.args[-1],response="READY 01ab"))
        self.stages=[]
        patcher=patch("gcx.adapters.secrets.token_hex",return_value="01ab")
        patcher.start()
        self.addCleanup(patcher.stop)

    def connect(self,*views):
        self.desktop.inspect=Mock(side_effect=views)
        return self.desktop.auto_connect(self.stop,self.stages.append)

    def test_idle_restore_uses_guarded_navigation_only(self):
        chat=screen("/saved")["chat"]
        self.desktop.inspect=Mock(return_value=screen("/saved"))
        with patch("gcx.adapters.time.sleep"):
            self.assertEqual(self.desktop.restore_idle(chat,"home")["chat"],chat)
            self.desktop.call.assert_called_once_with("restore_chat",chat=screen()["chat"],after="",
                                                     target=chat,work=True,idleHome=True)
            self.desktop.call.reset_mock()
            self.desktop.call.return_value={"opened":False,"occupied":True}
            self.assertIsNone(self.desktop.restore_idle(chat,"usage"))
            self.desktop.call.assert_called_once_with("resume_usage",target=chat,work=True)
            self.assertIsNone(self.desktop.restore_idle("https://example.org/app/no","home"))
            self.assertIsNone(self.desktop.restore_idle(chat,"chat"))
            self.desktop.call.assert_called_once()
            self.desktop.send.assert_not_called()

    def test_background_startup_does_not_take_over_another_chat(self):
        chat=screen("/saved")["chat"]
        for origin in (screen("/personal",foreground=False),screen(foreground=True,editorEnabled=True),
                       screen(foreground=False,editorEnabled=True,draft=True)):
            self.desktop.inspect=Mock(return_value=origin)
            self.desktop.call.reset_mock()
            with self.assertRaises(RuntimeError):
                self.desktop.reconnect(chat,self.stop,idle_only=True)
            self.desktop.call.assert_called_once_with("open")
        self.desktop.send.assert_not_called()

    def test_only_confirmed_process_exit_allows_idle_restart(self):
        self.desktop.call.side_effect=[{"running":True},{},{"running":False}]
        self.assertFalse(self.desktop.exited())
        self.assertFalse(self.desktop.exited())
        self.assertTrue(self.desktop.exited())
        self.assertEqual([c.args for c in self.desktop.call.call_args_list],[("client_status",)]*3)

    def test_startup_reuses_minimized_chat_without_any_writes(self):
        saved=screen("/old",minimized=True)
        self.desktop.inspect=Mock(side_effect=[RuntimeError("发现可用对话数 0"),saved])
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.desktop.call.assert_called_once_with("open")
        self.desktop.read.assert_called_once_with(saved["chat"])
        self.desktop.send.assert_not_called()

    def test_minimized_saved_thread_waits_for_a_frame_without_navigation(self):
        saved=screen("/old",minimized=True)
        empty=screen("/old",minimized=True,blank=True,last="")
        self.desktop.inspect=Mock(side_effect=[empty,empty,saved])
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","refresh_saved"])
        self.desktop.send.assert_not_called()
        self.desktop.call.reset_mock()
        self.desktop.inspect=Mock(return_value=dict(empty,draft=True))
        with self.assertRaises(RuntimeError):
            self.desktop.reconnect(saved["chat"],self.stop)
        self.desktop.call.assert_called_once_with("open")

    def test_reconnect_observes_only_the_verified_busy_turn(self):
        asked="[GCX/a13] original"
        saved=screen("/old",minimized=True,busy=True,last="")
        self.desktop.inspect=Mock(return_value=saved)
        turn=dict(saved,question=asked,response="",queryId="q1")
        self.desktop.read=Mock(return_value=turn)
        with patch.object(self.desktop,"_wait_for_window",return_value=saved) as wait:
            self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop,asked=asked),turn)
            wait.assert_called_once_with(self.stop)
        self.desktop.call.assert_called_once_with("open")
        for changed in (dict(question=asked+"!"),dict(draft=True),dict(temporary=True),
                        dict(chat="other"),dict(taskMode=False)):
            self.desktop.read.return_value=dict(turn,**changed)
            with patch.object(self.desktop,"_wait_for_window",side_effect=[saved,None]) as wait:
                self.assertIsNone(self.desktop.reconnect(saved["chat"],self.stop,asked=asked))
                self.assertEqual(wait.call_count,2)
        self.desktop.send.assert_not_called()

    def test_busy_draft_and_attachments_have_distinct_guidance(self):
        with self.assertRaisesRegex(RuntimeError,"still replying"):
            Desktop._ready(screen("/old",busy=True))
        with self.assertRaisesRegex(RuntimeError,"unsent draft"):
            Desktop._ready(screen("/old",draft=True))
        with self.assertRaisesRegex(RuntimeError,"unsent attachments"):
            Desktop._ready(screen("/old",draft=True,hasAttachments=True))

    def test_reconnect_can_only_observe_an_exact_pending_work_receipt(self):
        text="[GCX/0123456789abcdef] receipt"
        view=screen("/old",draft=True)
        self.desktop.inspect=Mock(return_value=view)
        self.desktop.call.side_effect=lambda op,**kw: {"matches":op=="check_task_draft" and kw==dict(
            chat=view["chat"],after=view["last"],body=text)}
        target=view["chat"]
        self.assertEqual(self.desktop.reconnect(target,self.stop,report_draft=("m1",text)),view)
        for change in (dict(),dict(report_draft=("m1",text+"!")),dict(report_draft=("other",text)),
                       dict(work=False,report_draft=("m1",text))):
            with self.assertRaisesRegex(RuntimeError,"unsent draft"):
                self.desktop.reconnect(target,self.stop,**change)
        self.assertEqual({c.args[0] for c in self.desktop.call.call_args_list},{"open","check_task_draft"})
        self.desktop.send.assert_not_called()

    def test_minimized_answer_before_question_needs_a_frame_before_restore(self):
        loading=screen("/old",minimized=True,taskMode=False,hasQuery=False)
        ready=dict(loading,hasQuery=True,minimized=False)
        self.desktop.inspect=Mock(side_effect=[loading,loading,ready])
        self.desktop.read=Mock(return_value=ready)
        self.assertEqual(self.desktop.reconnect(loading["chat"],self.stop),ready)
        self.desktop.call.assert_called_with("refresh_saved",chat=loading["chat"],plain=True,after="m1")
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_startup_can_restore_saved_chat_from_home_or_another_chat(self):
        saved=screen("/old")
        for current in [screen(),screen("/other")]:
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(side_effect=[current,current,screen("/old",last=""),saved])
            self.desktop.read=Mock(return_value=saved)
            self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
            self.desktop.call.assert_called_with("restore_chat",chat=current["chat"],
                                                 after=current["last"],target=saved["chat"],work=True)
            self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_launch_waits_for_sidebar_without_a_second_navigation(self):
        saved=screen("/old")
        self.desktop.inspect=Mock(side_effect=[screen(),screen(),saved])
        self.desktop.read=Mock(return_value=saved)
        self.desktop.call.side_effect=[{"launched":True},{"opened":False,"loading":True},{"opened":True}]
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","restore_chat","restore_chat"])
        self.desktop.send.assert_not_called()

    def test_work_switch_waits_for_original_frame_before_retrying_the_link(self):
        source=screen("/source",last="before",hasQuery=True)
        target=screen("/project",last="after",hasQuery=True)
        pending=dict(opened=False,loading=True,sourcePending=True)
        self.desktop.call.side_effect=[{},pending,{"opened":True}]
        self.desktop.inspect=Mock(side_effect=[source,dict(source,last="",hasQuery=False),
            source,dict(source,pendingHint=True,draft=True),source,source,
            source,dict(target,last="before"),target,target])
        self.desktop.read=Mock(return_value=target)
        self.assertEqual(self.desktop.reconnect(target["chat"],self.stop),target)
        calls=self.desktop.call.call_args_list
        self.assertEqual([op.args[0] for op in calls],["open","restore_chat","restore_chat"])
        self.assertEqual(calls[1],calls[2])
        self.assertEqual(calls[1].kwargs,dict(chat=source["chat"],after="before",
                         target=target["chat"],work=True))
        self.desktop.read.assert_called_once_with(target["chat"])
        self.desktop.send.assert_not_called()

    def test_work_switch_does_not_pin_an_empty_history_during_repaint(self):
        source=screen("/previous",last="a",hasQuery=True)
        target=screen("/saved",last="b")
        self.desktop.inspect=Mock(side_effect=[dict(source,blank=True,last="",hasQuery=False),
            dict(source,pendingHint=True,draft=True),source,target])
        self.desktop.read=Mock(return_value=target)
        self.assertEqual(self.desktop.reconnect(target["chat"],self.stop),target)
        self.desktop.call.assert_called_with("restore_chat",chat=source["chat"],after="a",
                                             target=target["chat"],work=True)
        self.desktop.send.assert_not_called()

    def test_work_switch_accepts_completed_tasks_without_visible_query_nodes(self):
        source=screen("/source",last="a",hasQuery=False,hasAnswer=True)
        saved=screen("/saved",last="b",hasQuery=False,hasAnswer=True)
        self.desktop.inspect=Mock(side_effect=[source,source,source,saved,saved])
        self.desktop.call.side_effect=[{},dict(opened=False,loading=True,sourcePending=True),{"opened":True}]
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual(self.desktop.call.call_args_list[1],self.desktop.call.call_args_list[2])
        self.desktop.read.assert_called_once_with(saved["chat"])
        self.desktop.send.assert_not_called()

    def test_work_switch_repaints_covered_source_and_pins_restored_answer(self):
        source=screen("/previous",last="old",hasQuery=False,hasAnswer=True,foreground=False)
        empty=dict(source,blank=True,last="",hasAnswer=False,minimized=False)
        target=screen("/project",last="saved",hasQuery=False)
        self.desktop.inspect=Mock(side_effect=[empty,empty,source,target,target])
        self.desktop.read=Mock(return_value=target)
        self.assertEqual(self.desktop.reconnect(target["chat"],self.stop),target)
        calls=self.desktop.call.call_args_list
        self.assertEqual([c.args[0] for c in calls],["open","refresh_saved","restore_chat"])
        self.assertEqual(calls[1].kwargs,dict(chat=source["chat"],work=True))
        self.assertEqual(calls[2].kwargs,dict(chat=source["chat"],after="old",target=target["chat"],work=True))
        self.desktop.send.assert_not_called()

    def test_work_switch_repaint_never_leaves_draft_or_different_origin(self):
        empty=screen("/previous",blank=True,last="",hasQuery=False,foreground=False)
        target=screen("/project")
        for change in (screen("/third"),screen("/previous",draft=True),screen("/previous",temporary=True)):
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(side_effect=[empty,change])
            with self.subTest(change=change),self.assertRaises(RuntimeError):
                self.desktop.reconnect(target["chat"],self.stop)
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","refresh_saved"])
        self.desktop.send.assert_not_called()

    def test_work_switch_repaints_covered_target_but_never_foreground_or_cloaked(self):
        target=screen("/project",hasQuery=False,hasAnswer=True)
        for foreground,cloaked in [(False,False),(True,False),(False,True)]:
            self.desktop.call.reset_mock()
            empty=dict(target,blank=True,last="",foreground=foreground,cloaked=cloaked,hasAnswer=False)
            self.desktop.inspect=Mock(side_effect=[empty,target])
            self.desktop.read=Mock(return_value=target)
            self.assertEqual(self.desktop.reconnect(target["chat"],self.stop),target)
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],
                             ["open"] if foreground or cloaked else ["open","refresh_saved"])
        self.desktop.send.assert_not_called()

    def test_work_switch_aborts_on_real_change_during_recheck(self):
        source=screen("/source",last="a")
        target=screen("/saved")
        for changed in (dict(source,draft=True),dict(source,temporary=True),dict(source,busy=True),
                        dict(source,last="new"),screen("/third"),dict(source,chat="https://gemini.google.com/u/2/app/source")):
            self.desktop.call.reset_mock()
            self.desktop.call.side_effect=[{},dict(opened=False,loading=True,sourcePending=True)]
            self.desktop.inspect=Mock(side_effect=[source,source,changed])
            with self.subTest(changed=changed),self.assertRaises(RuntimeError):
                self.desktop.reconnect(target["chat"],self.stop)
            self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.read.assert_not_called()
        self.desktop.send.assert_not_called()

    def test_work_switch_cannot_repeat_an_ambiguous_invocation(self):
        self.desktop.inspect=Mock(return_value=screen("/source"))
        self.desktop.call.side_effect=[{},RuntimeError("The Gemini chat changed or has a draft. Nothing was sent.")]
        with self.assertRaisesRegex(RuntimeError,"changed or has a draft"):
            self.desktop.reconnect(screen("/saved")["chat"],self.stop)
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_work_switch_handles_spontaneous_target_and_cancellation_during_recheck(self):
        source=screen("/previous")
        saved=screen("/saved")
        self.desktop.call.side_effect=[{},dict(opened=False,loading=True,sourcePending=True)]
        self.desktop.inspect=Mock(side_effect=[source,source,saved])
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.call.reset_mock()
        self.desktop.call.side_effect=[{},dict(opened=False,loading=True,sourcePending=True)]
        self.desktop.inspect.side_effect=[source,source]
        self.stop.wait.side_effect=[False,False,True]
        self.assertIsNone(self.desktop.reconnect(saved["chat"],self.stop))
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_client_can_finish_restoring_chat_before_navigation(self):
        saved=screen("/old")
        self.desktop.inspect=Mock(side_effect=[screen(),saved])
        self.desktop.read=Mock(return_value=saved)
        self.desktop.call.side_effect=[{"launched":True},{"opened":False,"loading":True}]
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_cold_start_waits_for_late_sidebar_and_observes_the_only_click(self):
        saved=screen("/old")
        home=screen(last="")
        loading={"opened":False,"loading":True}
        self.desktop.call.side_effect=[{"launched":True}, *([loading]*8), {"opened":True}]
        self.desktop.inspect=Mock(side_effect=[home, RuntimeError("发现可用对话数 0"),
            RuntimeError("Gemini 已切换对话，稍后重试。"), *([home]*8), home, home, saved])
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],
                         ["open"]+["restore_chat"]*9)
        self.desktop.read.assert_called_once_with(saved["chat"])
        self.desktop.send.assert_not_called()

    def test_sidebar_timeout_cancellation_and_changed_source_do_not_navigate(self):
        saved=screen("/old")
        for changed in (screen(draft=True),screen("/different"),screen(last="changed"),
                        screen(busy=True),screen(temporary=True)):
            self.desktop.call.reset_mock()
            self.desktop.call.side_effect=[{"launched":True},{"loading":True}]
            self.desktop.inspect=Mock(side_effect=[screen()]+[changed]*9)
            with self.subTest(changed=changed),self.assertRaises(RuntimeError):
                self.desktop.reconnect(saved["chat"],self.stop)
            self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.inspect.side_effect=[screen()]
        self.desktop.call.side_effect=[{"launched":True}]
        with patch("gcx.adapters.SIDEBAR_TIMEOUT",0),self.assertRaisesRegex(RuntimeError,"saved project"):
            self.desktop.reconnect(saved["chat"],self.stop)
        self.desktop.inspect.side_effect=[screen()]
        self.desktop.call.side_effect=[{"launched":True},{"loading":True}]
        self.stop.wait.side_effect=[False,True]
        self.assertIsNone(self.desktop.reconnect(saved["chat"],self.stop))
        self.desktop.read.assert_not_called()
        self.desktop.send.assert_not_called()

    def test_chat_startup_reuses_live_chat_and_never_probes(self):
        for view in (screen(chatSelected=True,editorEnabled=True),screen("/chat",taskMode=False,
                       editorEnabled=True,draft=True)):
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(return_value=view)
            self.assertEqual(self.desktop.startup_chat(self.stop),(True,"Neon"))
            self.desktop.call.assert_called_once_with("open")
        self.desktop.inspect=Mock(return_value=screen("/task",draft=True))
        with self.assertRaisesRegex(RuntimeError,"draft"):
            self.desktop.startup_chat(self.stop)
        self.desktop.send.assert_not_called()

    def test_startup_can_leave_limits_once_for_the_saved_chat_only(self):
        saved=screen("/chat",taskMode=False,editorEnabled=True)
        binding=(saved["chat"],saved["last"])
        self.desktop.inspect=Mock(side_effect=[RuntimeError(USAGE_OPEN),RuntimeError(USAGE_OPEN),
                                               dict(saved,hasQuery=False),saved])
        self.assertEqual(self.desktop.startup_chat(self.stop,saved=binding),(True,"Neon"))
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","resume_usage"])
        self.desktop.call.assert_called_with("resume_usage",target=saved["chat"])
        self.desktop.send.assert_not_called()
        self.desktop.call.reset_mock()
        self.desktop.inspect=Mock(return_value=screen("/different",taskMode=False,editorEnabled=True))
        self.assertEqual(self.desktop.startup_chat(self.stop,saved=binding),(True,"Neon"))
        self.desktop.call.assert_called_once_with("open")

    def test_usage_page_is_preserved_on_idle_check_missing_binding_and_unsafe_return(self):
        self.desktop.inspect=Mock(side_effect=RuntimeError(USAGE_OPEN))
        with self.assertRaisesRegex(RuntimeError,"usage limits"):
            self.desktop.chat_status()
        self.desktop.call.assert_not_called()
        with self.assertRaisesRegex(RuntimeError,"usage limits"):
            self.desktop.startup_chat(self.stop)
        self.desktop.call.assert_called_once_with("open")
        self.desktop.call.reset_mock()
        self.desktop.call.return_value={"opened":False}
        with self.assertRaisesRegex(RuntimeError,"usage limits"):
            self.desktop.startup_chat(self.stop,saved=(screen("/chat")["chat"],"m1"))
        self.assertEqual(self.desktop.call.call_count,2)
        self.desktop.send.assert_not_called()

    def test_work_can_recover_a_covered_limits_page_but_waits_for_foreground_use(self):
        saved=screen("/old")
        self.desktop.inspect=Mock(side_effect=[RuntimeError(USAGE_OPEN),RuntimeError(USAGE_OPEN),saved])
        self.desktop.call.side_effect=[{},dict(opened=False,occupied=True),{},dict(opened=True)]
        with self.assertRaises(WindowLoading):
            self.desktop.reconnect(saved["chat"],self.stop)
        self.desktop.read.assert_not_called()
        self.desktop.read.side_effect=[saved]
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.desktop.call.assert_called_with("resume_usage",target=saved["chat"],work=True)
        self.desktop.send.assert_not_called()

    def test_changed_turn_after_limits_never_creates_a_chat_or_sends(self):
        saved=screen("/chat",taskMode=False,editorEnabled=True)
        for changed in (dict(saved,last="different"),dict(saved,taskMode=True),screen("/other")):
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(side_effect=[RuntimeError(USAGE_OPEN),changed])
            with self.assertRaises(RuntimeError):
                self.desktop.startup_chat(self.stop,saved=(saved["chat"],saved["last"]))
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","resume_usage"])
        self.desktop.send.assert_not_called()

    def test_chat_startup_opens_once_and_waits_for_the_new_chat_link(self):
        task=screen("/work")
        ready=screen(chatSelected=True,editorEnabled=True)
        self.desktop.inspect=Mock(side_effect=[task,task,screen(),ready])
        self.desktop.call.side_effect=[{"launched":True},{"opened":False,"loading":True},
                                       {"opened":True},{"ready":True}]
        self.assertEqual(self.desktop.startup_chat(self.stop),(True,"Neon"))
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],
                         ["open","new_chat","new_chat","prepare_chat"])
        self.desktop.call.assert_called_with("prepare_chat",chat=ready["chat"],after="",plain=True)
        self.desktop.send.assert_not_called()

    def test_ambiguous_navigation_never_retries_or_probes(self):
        for outcome in ({"opened":False},RuntimeError("lost result")):
            self.desktop.call.reset_mock()
            self.desktop.call.side_effect=[{"launched":True},outcome]
            with self.assertRaises(RuntimeError):
                self.connect(screen("/other"))
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","new_chat"])
        self.desktop.send.assert_not_called()

    def test_launch_waits_read_only_for_transient_home_and_task_draft(self):
        saved=screen("/old",minimized=True)
        empty=screen("/old",blank=True,last="",draft=True)
        self.desktop.read=Mock(return_value=saved)
        for views,nav in [
            ([screen(draft=True),empty,saved],None),
            ([screen(),screen(draft=True),saved],{"loading":True}),
            ([screen(),empty,saved],{"opened":True}),
        ]:
            self.desktop.call.reset_mock()
            self.desktop.call.side_effect=[{"launched":True},nav]
            self.desktop.inspect=Mock(side_effect=views)
            self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
            actions=["open","restore_chat"] if nav else ["open"]
            self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],actions)
        self.desktop.send.assert_not_called()

    def test_launch_cannot_clear_persistent_draft_or_switch_away_from_changed_chat(self):
        saved=screen("/old")
        self.desktop.call.return_value={"launched":True}
        for views in [[screen(draft=True)]*9,[screen(draft=True),screen("/unrelated")],
                      [screen(draft=True),dict(saved,draft=True)]]:
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(side_effect=views)
            with self.assertRaises(RuntimeError):
                self.desktop.reconnect(saved["chat"],self.stop)
            self.desktop.call.assert_called_once_with("open")
        self.desktop.read.assert_not_called()
        self.desktop.send.assert_not_called()

    def test_transient_provider_failures_only_retry_read_operations(self):
        client=Desktop.__new__(Desktop)
        client.binary="fake"
        for op in ("read","inspect","send","open","restore_chat","new_chat","wake_reply"):
            transport = "gcx.adapters.run_json" if op in {"read","inspect","open"} else "gcx.adapters.Desktop._start_turn"
            with self.subTest(op=op),patch("gcx.adapters.time.sleep"),patch(transport,
                    side_effect=[RuntimeError("0x80040201"),{"ok":True}]) as call:
                if op in ("inspect","read"):
                    self.assertEqual(client.call(op),{"ok":True})
                    self.assertEqual(call.call_count,2)
                else:
                    with self.assertRaises(RuntimeError):
                        client.call(op)
                    call.assert_called_once()

    def test_never_navigate_from_draft_generation_temporary_or_another_account(self):
        for current in [screen("/other",draft=True),screen("/other",busy=True),screen(temporary=True),
                        screen(chat="https://gemini.google.com/u/1/app/old")]:
            self.desktop.call.reset_mock()
            self.desktop.inspect=Mock(return_value=current)
            with self.subTest(view=current),self.assertRaises(RuntimeError):
                self.desktop.reconnect(screen("/old")["chat"],self.stop)
            self.desktop.call.assert_called_once_with("open")
        self.desktop.send.assert_not_called()

    def test_restore_cannot_create_or_rebind_a_different_chat(self):
        saved=screen("/old")
        for target in ["https://example.org/app/old",screen()["chat"],saved["chat"]+"?q=1"]:
            with self.assertRaises(RuntimeError):
                self.desktop.reconnect(target,self.stop)
        self.desktop.call.assert_not_called()
        self.desktop.inspect=Mock(side_effect=[screen(),screen("/wrong")])
        with self.assertRaises(RuntimeError):
            self.desktop.reconnect(saved["chat"],self.stop)
        for changed in [screen("/old",last="m2"),screen("/wrong"),screen("/old",draft=True)]:
            self.desktop.inspect=Mock(return_value=saved)
            self.desktop.read=Mock(return_value=changed)
            with self.assertRaises(RuntimeError):
                self.desktop.reconnect(saved["chat"],self.stop)
        self.desktop.send.assert_not_called()

    def test_startup_waits_for_rendering_and_can_be_cancelled(self):
        saved=screen("/old")
        self.desktop.inspect=Mock(side_effect=[screen("/old",busy=True),saved])
        self.desktop.read=Mock(return_value=saved)
        self.assertEqual(self.desktop.reconnect(saved["chat"],self.stop),saved)
        self.desktop.call.reset_mock()
        self.stop.is_set.return_value=True
        self.assertIsNone(self.desktop.reconnect(saved["chat"],self.stop))
        self.desktop.call.assert_not_called()
        self.desktop.send.assert_not_called()

    def test_new_chat_only_one_probe_after_navigation_and_loading(self):
        old=screen("/old")
        result=self.connect(RuntimeError("发现可用对话数 0"),old,old,screen(),screen(),
                            screen(),screen("/new",busy=True),screen("/new"))
        self.assertEqual(result["chat"],screen("/new")["chat"])
        self.assertEqual(self.stages,["open","new","send","wait"])
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","new_chat"])
        self.desktop.send.assert_called_once_with(screen()["chat"],"","GCX 连接测试，请只回复 READY 01ab")

    def test_launch_into_empty_chat_does_not_create_another(self):
        self.connect(screen(),screen(),screen("/new"))
        self.desktop.call.assert_called_once_with("open")
        self.desktop.send.assert_called_once()

    def test_empty_shell_is_warmed_once_only_on_cold_launch(self):
        loading=RuntimeError("发现可用对话数 0")
        self.connect(*([loading]*7),screen(),screen(),screen("/new"))
        self.assertEqual([c.args[0] for c in self.desktop.call.call_args_list],["open","warm_start"])
        self.desktop.send.assert_called_once()
        self.desktop.call.reset_mock()
        saved=screen("/old")
        self.desktop.inspect=Mock(side_effect=[loading]*6+[saved])
        self.assertEqual(self.desktop._wait_for_window(self.stop,target=saved["chat"]),saved)
        self.desktop.call.assert_not_called()

    def test_covered_navigation_holds_background_until_same_destination_twice(self):
        stale=screen("/target",last="previous")
        ready=screen("/target",last="new")
        self.desktop._paint=Mock()
        self.desktop.inspect=Mock(side_effect=[stale,ready,ready])
        self.assertEqual(self.desktop._wait_for_window(self.stop,screen("/old")["chat"],
                         target=ready["chat"],allow_busy=True),ready)
        self.assertEqual(self.desktop.inspect.call_count,3)
        self.desktop.call.assert_not_called()
        self.desktop.close()

    def test_probe_survives_lost_ack_and_transient_reads_without_second_send(self):
        self.desktop.send.side_effect=DeliveryPending(UNCONFIRMED)
        ready=screen("/new",question=PROBE+"01ab",response="READY 01ab")
        self.desktop.read.side_effect=[WindowLoading("loading"),ready]
        result=self.connect(screen(),screen(),RuntimeError("发现可用对话数 0"),ready,ready)
        self.assertEqual(result["chat"],ready["chat"])
        self.desktop.send.assert_called_once()
        self.assertEqual(self.stages,["open","new","send","wait"])

    def test_minimized_probe_only_refreshes_its_own_busy_question(self):
        tag="0123456789abcdef"
        asked=PROBE+tag
        busy=screen("/new",busy=True,question=asked,response="",minimized=True,queryId="q2")
        ready=dict(busy,busy=False,response="READY "+tag)
        self.desktop.inspect=Mock(side_effect=[busy,busy,ready])
        self.desktop.read.side_effect=[busy,busy,ready]
        self.desktop.call.return_value={"restored":True}
        for change in (dict(queryId=""),dict(queryId="q-undefined"),dict(taskMode=False),dict(draft=True),
                       dict(temporary=True),dict(question=asked+"!"),dict(busy=False)):
            self.assertFalse(self.desktop.wake_reply(dict(busy,**change),asked))
        self.assertEqual(self.desktop.wait_for_reply(screen(),tag,self.stop),ready)
        self.desktop.call.assert_called_once_with("wake_reply",chat=busy["chat"],body=asked,queryId="q2")
        self.desktop.send.assert_not_called()

    def test_repaint_holds_guard_for_prefix_and_previous_complete_frame(self):
        asked="[GCX/0123456789abcdef] plan"
        for text,stale in (('{"g',False),('{"gcx":"previous"}',True)):
            desktop=Desktop.__new__(Desktop)
            old=screen("/old",question=asked,response=text,minimized=True,staleReply=stale)
            ready=dict(old,last="next",response='{"gcx":"0123456789abcdef","action":"done","text":"ok"}')
            desktop.call=Mock(side_effect=[dict(restored=True),old,old,ready,ready])
            self.assertTrue(desktop.wake_reply(old,asked))
            for _ in range(3):
                desktop.read(old["chat"])
                self.assertIsNotNone(desktop._background)
            desktop.read(old["chat"])
            self.assertIsNone(desktop._background)

    def test_wake_is_once_per_matching_turn_and_reminimizes_after_stable_reply(self):
        desktop=Desktop.__new__(Desktop)
        asked="[GCX/123] question"
        waiting=screen("/old",busy=True,minimized=True,question=asked,last="",response="")
        for change in (dict(draft=True),dict(minimized=False),dict(busy=False),dict(question="else")):
            self.assertFalse(desktop.wake_reply({**waiting,**change},asked))
        ready=screen("/old",question=asked,response="ok")
        desktop.call=Mock(side_effect=[dict(restored=True,background=True),ready,ready])
        self.assertTrue(desktop.wake_reply(waiting,asked))
        self.assertFalse(desktop.wake_reply(waiting,asked))
        desktop.read(ready["chat"])
        self.assertTrue(desktop._background)
        desktop.read(ready["chat"])
        self.assertIsNone(desktop._background)
        self.assertEqual([c.args[0] for c in desktop.call.call_args_list],
                         ["wake_reply","read","read"])

    def test_stopped_spinner_does_not_release_a_clipped_review(self):
        desktop=Desktop.__new__(Desktop)
        asked="[GCX/123] review"
        raw='{"gcx":\n"123",\n"action":"done","text":"partial'
        clipped=screen("/old",busy=False,minimized=True,question=asked,last="id",response=raw)
        full=dict(clipped,response=raw+' reply"}')
        desktop.call=Mock(side_effect=[dict(restored=True,background=True),clipped,clipped,full,full])
        for change in (dict(draft=True),dict(question="other"),dict(response=raw.replace("123","321")),
                       dict(response=full["response"]),dict(minimized=False)):
            self.assertFalse(desktop.wake_reply({**clipped,**change},asked))
        self.assertTrue(desktop.wake_reply(clipped,asked))
        desktop.call.assert_called_once_with("wake_reply",chat=clipped["chat"],body=asked,after="id")
        self.assertFalse(desktop.wake_reply(clipped,asked))
        for _ in range(3):
            desktop.read(clipped["chat"])
            self.assertIsNotNone(desktop._background)
        desktop.read(clipped["chat"])
        self.assertIsNone(desktop._background)

    def test_no_navigation_or_send_with_draft_busy_or_temporary(self):
        for key in ("draft","busy","temporary"):
            with self.subTest(key=key),self.assertRaises(RuntimeError):
                self.connect(screen("/old",**{key:True}))
        self.assertTrue(all(c.args[0]=="open" for c in self.desktop.call.call_args_list))
        self.desktop.send.assert_not_called()

    def test_abort_if_window_changes_before_send(self):
        with self.assertRaises(RuntimeError):
            self.connect(screen("/old"),screen("/another"))
        with self.assertRaises(RuntimeError):
            self.connect(screen(),screen(draft=True))
        with self.assertRaises(RuntimeError):
            self.connect(screen("/old"),screen(),screen("/old"))
        self.desktop.send.assert_not_called()

    def test_wrong_ack_or_wrong_question_cannot_bind(self):
        for change in ({"response":"READY 01ab EXTRA"},{"response":"READY 1234"},
                       {"question":"different"},{"last":"m2"},{"chat":screen("/other")["chat"]}):
            response=dict(question="GCX 连接测试，请只回复 READY 01ab",response="READY 01ab")
            self.desktop.read=Mock(return_value={**response,**change})
            self.desktop.send.reset_mock()
            with self.subTest(change=change),self.assertRaises(RuntimeError):
                self.connect(screen(),screen(),screen("/new"))
            self.desktop.send.assert_called_once()

    def test_recheck_issued_code_without_another_message(self):
        tag="abcd0123456789ef"
        view=screen("/new",hasAnswer=True)
        msg=dict(chat=view["chat"],last="m1",busy=False,draft=False,
                 question="GCX 连接测试，请只回复 READY "+tag,response="READY "+tag)
        self.assertTrue(probe_matches(view,msg,tag))
        self.assertFalse(probe_matches(view,msg,"0011223344556677"))
        self.assertFalse(probe_matches(view,{**msg,"question":""},tag))
        self.desktop.inspect=Mock(return_value=view)
        self.desktop.read=Mock(return_value=msg)
        self.assertTrue(self.desktop.bind(view,self.stop)["verified"])
        self.desktop.send.assert_not_called()

    def test_manual_chat_cannot_change_between_check_and_binding(self):
        view=screen("/new",hasAnswer=True)
        self.desktop.inspect=Mock(return_value=view)
        self.desktop.read=Mock(return_value=dict(chat=view["chat"],last="m2",busy=False,draft=False))
        with self.assertRaisesRegex(RuntimeError,"changed"):
            self.desktop.bind(view,self.stop)
        self.desktop.send.assert_not_called()

    def test_legacy_upgrade_aborts_if_the_checked_thread_changes(self):
        for screen_after in (screen("/elsewhere"),screen("/old",last="later")):
            self.desktop.inspect=Mock(return_value=screen_after)
            self.desktop.call.reset_mock()
            with self.assertRaisesRegex(RuntimeError,"changed"):
                self.desktop.auto_connect(self.stop,self.stages.append,previous=(screen("/old")["chat"],"m1"))
            self.desktop.call.assert_called_once_with("open")
            self.desktop.send.assert_not_called()

    def test_regular_chat_cannot_be_bound_or_prove_a_task_connection(self):
        tag="aabbccddeeff0011"
        view=screen("/normal",taskMode=False)
        self.desktop.inspect=Mock(return_value=view)
        self.desktop.read=Mock(return_value=dict(**view,question="GCX 连接测试，请只回复 READY "+tag,
                                                response="READY "+tag))
        for attempt in (lambda:self.desktop.bind(view,self.stop),
                        lambda:self.desktop.verify_existing(tag),
                        lambda:self.desktop.wait_for_reply(screen(),tag,self.stop)):
            with self.assertRaisesRegex(RuntimeError,"task thread"):
                attempt()
        self.desktop.send.assert_not_called()

    def test_missing_task_or_model_stops_connection_without_chat_fallback(self):
        for reason in ("Gemini Task mode is unavailable.","The selected Gemini model is unavailable."):
            self.desktop.send.reset_mock()
            self.desktop.send.side_effect=RuntimeError(reason)
            with self.assertRaisesRegex(RuntimeError,"unavailable"):
                self.connect(screen(),screen())
            self.desktop.send.assert_called_once()

    def test_recovery_is_read_only_and_checks_the_issued_code(self):
        view=screen("/resume",hasAnswer=True)
        self.desktop.inspect=Mock(return_value=view)
        tag="1234567890abcdef"
        msg=dict(chat=view["chat"],last=view["last"],busy=False,draft=False,
                 question="GCX 连接测试，请只回复 READY "+tag,response="READY "+tag)
        self.desktop.read=Mock(return_value=msg)
        self.assertEqual(self.desktop.verify_existing(tag),view)
        with self.assertRaisesRegex(RuntimeError,"matching test code"):
            self.desktop.verify_existing("aaaaaaaaaaaaaaaa")
        self.desktop.inspect.return_value=screen()
        with self.assertRaises(RuntimeError):
            self.desktop.verify_existing(tag)
        self.desktop.send.assert_not_called()
        self.desktop.call.assert_not_called()

    def test_uncertain_send_does_not_retry(self):
        self.desktop.send.side_effect=RuntimeError("unknown")
        with self.assertRaisesRegex(RuntimeError,"Delivery"):
            self.connect(screen(),screen())
        self.desktop.send.assert_called_once()

    def test_empty_heading_during_render_waits_for_complete_pair(self):
        tag="0123456789abcdef"
        msg=dict(question="GCX 连接测试，请只回复 READY "+tag,response="READY "+tag)
        self.desktop.inspect=Mock(return_value=screen("/ready"))
        self.desktop.read=Mock(side_effect=[{**msg,"question":""},msg])
        result=self.desktop.wait_for_reply(screen(),tag,self.stop)
        self.assertEqual(result["chat"],screen("/ready")["chat"])
        self.desktop.send.assert_not_called()

    def test_cancel_before_send(self):
        self.stop.wait.side_effect=[False,True]
        self.assertIsNone(self.connect(screen(),screen()))
        self.desktop.send.assert_not_called()


class AutoConnectControllerTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.console=Console(tmp.name,Path(tmp.name)/"data")
        self.addCleanup(self.console.close)
        self.console.router.bind(screen("/old"))
        self.before=self.console.store.read()
        desktop=patch("gcx.gui.Desktop")
        self.client=desktop.start().return_value
        self.addCleanup(desktop.stop)

    def action(self,cmd):
        app=self.console
        s=app.store.read()
        app.handle(dict(cmd=cmd,path=app.store.path,phase=s["phase"],job=s["job"]))

    def finish(self):
        for _ in range(150):
            if self.console.pulse():
                return
            time.sleep(.01)
        self.fail("Timed out waiting for mock desktop")

    def test_legacy_binding_is_replaced_only_after_task_probe(self):
        with self.console.store.update() as s:
            s.pop("task_mode")
            enqueue(s,"queued goal","console",model="Helium")
        self.client.reconnect.return_value=screen("/old",taskMode=False)
        self.client.auto_connect.return_value=screen("/task")
        self.console.startup()
        self.finish()
        self.assertEqual(self.console.snapshot()["busy"],"autoConnect")
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.finish()
        self.assertTrue(self.console.snapshot()["taskMode"])
        self.assertEqual(self.client.auto_connect.call_args.kwargs["previous"],(self.before["chat"],"m1"))
        s=self.console.store.read()
        self.assertEqual(s["chat"],screen("/task")["chat"])
        self.assertEqual((s["phase"],s["gemini_model"]),("queued","Helium"))
        self.client.send.assert_not_called()

    def test_legacy_upgrade_failure_preserves_the_original_binding(self):
        with self.console.store.update() as s:
            s.pop("task_mode")
        self.client.reconnect.return_value=screen("/old",taskMode=False)
        self.client.auto_connect.side_effect=RuntimeError("unavailable")
        self.console.startup()
        self.finish()
        self.finish()
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.assertFalse(self.console.current.linked)
        self.assertEqual(self.console.current.error,"unavailable")
        self.client.send.assert_not_called()

    def test_lost_task_marker_or_live_round_must_not_create_a_different_chat(self):
        self.client.reconnect.return_value=screen("/old",taskMode=False)
        for active in (False,True):
            if active:
                with self.console.store.update() as s:
                    s.pop("task_mode")
                    enqueue(s,"existing","console")
                    s.update(phase="waiting",asked="pending",tag="abc")
            self.console.startup()
            self.finish()
            self.assertFalse(self.console.current.linked)
            self.client.auto_connect.assert_not_called()
            self.client.send.assert_not_called()

    def test_startup_after_failure_does_not_retry_old_task_or_offline_commands(self):
        with self.console.store.update() as s:
            enqueue(s,"查看codex版本","console")
            s["phase"]="error"
        history=self.console.store.events()
        self.client.reconnect.return_value=screen("/old",last="new")
        self.console.startup()
        self.assertEqual(self.console.snapshot()["busy"],"reconnect")
        self.finish()
        self.assertTrue(self.console.current.linked)
        self.assertEqual(self.console.store.read()["last"],"new")
        self.assertEqual(self.console.store.read()["phase"],"error")
        self.assertEqual(self.console.store.events(),history)
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()
        self.action("disconnect")
        self.console.pulse()
        self.assertFalse(self.console.current.linked)
        self.client.reconnect.assert_called_once()

    def test_desktop_ready_starts_once_even_when_webview_reloads(self):
        app=self.console
        app.automatic=True
        host=Mock(stderr=io.StringIO())
        host.poll.return_value=None
        host.wait.return_value=0
        host.stdout=io.StringIO('{"cmd":"ready"}\n{"cmd":"ready"}\n')
        self.client.reconnect.return_value=screen("/old")
        with patch("gcx.shell.build_shell",return_value="mock.exe"),patch("gcx.shell.subprocess.Popen",return_value=host):
            main_loop(app)
        if app.current.pending and app.current.pending[0]=="reconnect":
            self.finish()
        self.client.reconnect.assert_called_once()
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()
        self.assertTrue(app.current.linked)

    def test_launch_preference_off_skips_connection_even_after_page_reload(self):
        app=self.console
        app.automatic=True
        host=Mock(stderr=io.StringIO())
        host.poll.return_value=None
        host.wait.return_value=0
        host.stdout=io.StringIO('{"cmd":"ready","autoConnect":false}\n{"cmd":"ready","autoConnect":true}\n')
        with patch("gcx.shell.build_shell",return_value="mock.exe"),patch("gcx.shell.subprocess.Popen",return_value=host):
            main_loop(app)
        self.assertIsNone(app.current.pending)
        self.assertFalse(app.current.linked)
        self.assertFalse(self.client.mock_calls)
        self.client.reconnect.return_value=screen("/old")
        self.action("reconnect")
        self.finish()
        self.assertTrue(app.current.linked)
        self.assertTrue(app.current.started)

    def test_saved_approval_survives_automatic_restore_from_home(self):
        app=self.console
        app.automatic=True
        with app.store.update() as s:
            enqueue(s,"Prepare the change","console")
            s.update(phase="approve",request="Edit one file.",tag="turn-2")
        before=app.store.read()
        desktop=app.router.desktop=Desktop.__new__(Desktop)
        desktop.call=Mock(side_effect=[{"launched":True},{"loading":True},{"opened":True}])
        desktop.send=Mock()
        home=screen(foreground=False,editorEnabled=True)
        desktop.inspect=Mock(side_effect=[home,home,screen("/old")])
        desktop.read=Mock(return_value=screen("/old"))
        app.router.codex.dispatch=Mock()
        app.startup()
        self.finish()
        self.assertTrue(app.current.linked)
        after=app.store.read()
        for key in ("job","phase","request","tag","chat","last"):
            self.assertEqual(after[key],before[key])
        desktop.read.assert_called_once_with(before["chat"])
        self.assertTrue(desktop.call.call_args.kwargs["idleHome"])
        desktop.send.assert_not_called()
        app.router.codex.dispatch.assert_not_called()

    def test_chat_mode_automatic_startup_does_not_run_the_saved_work_task(self):
        app=self.console
        app.automatic=True
        app.handle(dict(cmd="setMode",path=app.store.path,mode="chat"))
        self.client.startup_chat.return_value=(True,"Neon")
        app.startup()
        self.finish()
        self.client.startup_chat.assert_called_once_with(app.current.chat_stop)
        self.assertTrue(app.snapshot()["chatLinked"])
        self.client.reconnect.assert_not_called()
        self.client.send.assert_not_called()
        self.assertEqual(app.store.read()["chat"],self.before["chat"])

    def test_chat_startup_supplies_only_the_latest_project_chat_for_limits_recovery(self):
        app=self.console
        app.automatic=True
        app.handle(dict(cmd="setMode",path=app.store.path,mode="chat"))
        first=app.store.begin_chat("","first")[0]
        first_url=screen("/first")["chat"]
        app.store.finish_chat(first,(first_url,"one","first answer"))
        second=app.store.begin_chat("","second")[0]
        self.assertIsNone(app.store.startup_chat_target())
        self.assertEqual(app.store.startup_chat_target(first),(first_url,"one"))
        self.assertIsNone(app.store.startup_chat_target("unknown"))
        url=screen("/second")["chat"]
        app.store.finish_chat(second,(url,"two","second answer"))
        self.client.startup_chat.return_value=(True,"Neon")
        app.startup()
        self.finish()
        self.client.startup_chat.assert_called_once_with(app.current.chat_stop,saved=(url,"two"))
        self.assertTrue(app.snapshot()["chatLinked"])
        self.client.send.assert_not_called()

    def test_selecting_work_during_chat_startup_restores_only_the_saved_task(self):
        app=self.console
        app.automatic=True
        app.handle(dict(cmd="setMode",path=app.store.path,mode="chat"))
        self.client.startup_chat.return_value=(True,"Neon")
        self.client.reconnect.return_value=screen("/old")
        app.startup()
        app.pulse()
        self.assertEqual(app.current.pending[0],"connectChat")
        app.handle(dict(cmd="setMode",path=app.store.path,mode="work"))
        self.finish()
        self.assertEqual(app.current.pending[0],"reconnect")
        self.finish()
        self.assertTrue(app.snapshot()["linked"])
        self.client.reconnect.assert_called_once_with(self.before["chat"],app.current.stop,asked="")
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()

    def test_manual_disconnect_during_chat_startup_stays_disconnected(self):
        app=self.console
        app.automatic=True
        app.handle(dict(cmd="setMode",path=app.store.path,mode="chat"))
        self.client.startup_chat.return_value=(True,"Neon")
        app.startup()
        self.action("disconnect")
        app.handle(dict(cmd="setMode",path=app.store.path,mode="work"))
        self.finish()
        self.assertIsNone(app.current.pending)
        self.assertFalse(app.snapshot()["linked"])
        self.client.reconnect.assert_not_called()
        self.client.auto_connect.assert_not_called()

    def test_history_titles_are_reused_until_a_database_commit(self):
        app=self.console
        app.automatic=False
        host=Mock(stderr=io.StringIO())
        host.poll.return_value=None
        host.wait.return_value=0
        submit=dict(cmd="submit",job="",phase="idle",path=app.store.path,text="new task")
        host.stdout=io.StringIO("".join(json.dumps(cmd)+"\n" for cmd in
                                       (dict(cmd="ready"),dict(cmd="ready"),submit,dict(cmd="ready"))))
        with patch("gcx.shell.build_shell",return_value="mock.exe"), \
             patch("gcx.shell.subprocess.Popen",return_value=host), \
             patch.object(app,"pulse",return_value=False), \
             patch.object(app.store,"sidebar_threads",wraps=app.store.sidebar_threads) as sidebar:
            main_loop(app)
        self.assertEqual(sidebar.call_count,2)
        latest=json.loads(host.stdin.write.call_args.args[0])
        self.assertEqual(latest["threads"][app.store.path]["items"][0]["title"],"new task")

    def test_original_waiting_round_can_resume_after_launch(self):
        with self.console.store.update() as s:
            enqueue(s,"example","console")
            s.update(phase="waiting",asked="previous",tag="abc")
        self.client.reconnect.return_value=screen("/old",last="m2")
        self.console.startup()
        self.finish()
        self.assertTrue(self.console.current.linked)
        self.assertEqual(self.console.store.read()["last"],"m1")
        self.assertEqual(self.console.store.read()["phase"],"waiting")
        self.client.send.assert_not_called()

    def test_cancel_and_unexpected_chat_cannot_start_queued_work(self):
        self.client.reconnect.return_value=screen("/wrong")
        self.console.startup()
        self.finish()
        self.assertFalse(self.console.current.linked)
        self.assertTrue(self.console.current.error)
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.client.reconnect.return_value=screen("/old")
        self.action("reconnect")
        self.action("stopConnect")
        self.finish()
        self.assertFalse(self.console.current.linked)
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()

    def test_task_submitted_during_startup_runs_once_after_reconnect(self):
        app=self.console
        self.client.reconnect.return_value=screen("/old")
        self.client.read.return_value=screen("/old",question="previous",response="previous")
        app.startup()
        app.handle(dict(cmd="submit",text="查看codex版本",permission="read",
                        path=app.store.path,phase="idle",job=""))
        self.assertEqual(app.store.read()["phase"],"queued")
        self.client.send.assert_not_called()
        self.finish()
        self.finish()
        self.assertEqual(app.store.read()["phase"],"waiting")
        self.assertEqual(app.store.read()["permission"],"read")
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_called_once()

    def test_first_work_task_during_chat_startup_connects_once(self):
        app=self.console
        app.automatic=True
        with app.store.update() as s:
            s.update(chat="",last="",task_mode=False)
        app.handle(dict(cmd="setMode",path=app.store.path,mode="chat"))
        self.client.startup_chat.return_value=(True,"Neon")
        self.client.auto_connect.return_value=screen("/new")
        self.client.read.return_value=screen("/new",question="test",response="ready")
        app.startup()
        app.handle(dict(cmd="setMode",path=app.store.path,mode="work"))
        app.handle(dict(cmd="submit",text="check",permission="read",path=app.store.path,phase="idle",job=""))
        self.finish()
        self.assertEqual(app.current.pending[0],"autoConnect")
        self.finish()
        self.finish()
        self.assertEqual(app.store.read()["phase"],"waiting")
        self.client.auto_connect.assert_called_once()
        self.client.send.assert_called_once()

    def test_disconnect_and_disabled_auto_connect_keep_new_work_local(self):
        app=self.console
        app.automatic=False
        app.handle(dict(cmd="submit",text="check",permission="read",path=app.store.path,phase="idle",job=""))
        self.assertIsNone(app.current.pending)
        self.action("cancel")
        app.automatic=True
        self.action("disconnect")
        s=app.store.read()
        app.handle(dict(cmd="submit",text="next",path=app.store.path,phase=s["phase"],job=s["job"]))
        self.assertFalse(app.snapshot()["autoConnectEnabled"])
        self.assertEqual(app.store.read()["phase"],"queued")
        self.assertIsNone(app.current.pending)
        self.client.reconnect.assert_not_called()
        self.client.send.assert_not_called()

    def test_offline_recheck_reconnects_only_to_original_turn_and_preserves_permission(self):
        app=self.console
        tag="0123456789abcdef"
        asked=f"[GCX/{tag}] plan"
        with app.store.update() as s:
            enqueue(s,"check","console")
            s.update(phase="error",tag=tag,asked=asked,detail=UNCONFIRMED)
        self.client.reconnect.return_value=screen("/old",last="m2")
        self.client.read.return_value=screen("/old",last="m2",question=asked,
            response=json.dumps(dict(gcx=tag,action="edit",text="edit request")))
        app.handle(dict(cmd="recheck",path=app.store.path,job=s["job"],phase="error",tag=tag))
        self.finish()
        self.assertTrue(app.store.read()["rechecking"])
        self.assertIsNone(app.current.recheck_after_connect)
        self.finish()
        self.finish()
        self.assertEqual(app.store.read()["phase"],"approve")
        self.client.reconnect.assert_called_once_with(self.before["chat"],app.current.stop,asked=asked)
        self.client.send.assert_not_called()

    def test_work_startup_retries_loading_but_never_repeats_a_probe(self):
        app=self.console
        app.automatic=True
        def attempt(stop,progress):
            progress("open" if self.client.auto_connect.call_count==1 else "wait")
            raise WindowLoading("not ready")
        self.client.auto_connect.side_effect=attempt
        self.action("autoConnect")
        self.finish()
        self.assertTrue(app.snapshot()["recovering"])
        app.current.retry_at=0
        self.finish()
        self.assertFalse(app.snapshot()["recovering"])
        self.assertIsNone(app.current.pending)
        self.assertTrue(app.current.error)
        self.assertEqual(self.client.auto_connect.call_count,2)

    def test_entire_reconnected_console_task_from_submit_to_final_answer(self):
        app=self.console
        view=screen("/old")
        self.client.reconnect.return_value=view
        current=screen("/old",question="last",response="ok")
        self.client.read.side_effect=lambda chat: current.copy()
        report="命令行 codex --version：codex-cli 0.177.3\nWindows 桌面应用：26.1218.6710.0"
        app.router.codex=Mock()
        app.router.codex.dispatch.return_value={"codex_response":report}
        def respond(chat,after,text,*,model):
            self.assertEqual(model,"Neon")
            self.assertEqual((chat,after),(current["chat"],current["last"]))
            n=self.client.send.call_count
            self.assertLessEqual(n,2)
            response={"gcx":app.store.read()["tag"],"action":"read" if n==1 else "done",
                      "text":"检查版本" if n==1 else report}
            current.update(question=text,last="reply"+str(n),response=json.dumps(response,ensure_ascii=False))
        self.client.send.side_effect=respond
        app.startup()
        self.finish()
        app.handle(dict(cmd="submit",text="核对项目需要的工具版本",permission="read",
                        path=app.store.path,phase="idle",job=""))
        for _ in range(12):
            app.current.next_tick=0
            self.finish()
            if app.store.read()["phase"]=="done":
                break
        self.assertEqual(app.store.read()["summary"],report)
        self.assertEqual(self.client.send.call_count,2)
        app.router.codex.dispatch.assert_called_once()
        self.assertEqual(app.router.codex.dispatch.call_args.args[0],"read")
        self.assertEqual(app.snapshot()["maxSteps"],6)

    def test_project_change_first_connect_then_reuse(self):
        app=self.console
        app.automatic=True
        self.client.auto_connect.return_value=screen("/fresh")
        other=Path(app.store.path)/"other"
        other.mkdir()
        app.select(other)
        self.assertEqual(app.snapshot()["busy"],"autoConnect")
        app.handle(dict(cmd="submit",text="new goal",path=app.store.path,phase="idle",job=""))
        self.finish()
        self.assertTrue(app.current.linked)
        self.assertEqual(app.store.read()["phase"],"queued")
        self.client.reconnect.return_value=screen("/old")
        app.select(other.parent)
        self.finish()
        self.assertTrue(app.current.linked)
        self.assertEqual(app.store.read()["chat"],self.before["chat"])
        self.client.reconnect.assert_called_once()
        self.client.auto_connect.assert_called_once()
        self.client.send.assert_not_called()

    def test_success_links_only_after_matching_test_and_skips_the_probe(self):
        self.client.auto_connect.return_value=screen("/new")
        self.action("autoConnect")
        with self.assertRaises(ValueError):
            self.action("autoConnect")
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.finish()
        s=self.console.snapshot()
        self.assertTrue(s["linked"] and s["verified"])
        self.assertEqual(s["phase"],"idle")
        self.assertEqual(self.console.store.read()["chat"],screen("/new")["chat"])
        self.assertEqual(self.console.store.read()["last"],"m1")
        self.assertFalse(s["events"])
        self.client.auto_connect.assert_called_once()
        self.client.send.assert_not_called()

    def test_existing_binding_survives_timeout(self):
        self.client.auto_connect.side_effect=RuntimeError("timeout")
        self.action("autoConnect")
        self.finish()
        self.assertFalse(self.console.current.linked)
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.assertEqual(self.console.snapshot()["error"],"timeout")

    def test_recovery_links_and_records_the_verified_message_without_dispatch(self):
        tag="1234567890abcdef"
        self.client.verify_existing.return_value=screen("/recovered",last="m2")
        self.console.current.resume_test(tag)
        self.finish()
        view=self.console.snapshot()
        self.assertTrue(view["linked"] and view["verified"])
        self.assertEqual(self.console.store.read()["last"],"m2")
        self.assertEqual(self.console.store.read()["chat"],screen("/recovered")["chat"])
        self.assertFalse(view["events"])
        self.client.verify_existing.assert_called_once_with(tag)
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()

    def test_resume_chat_inspects_the_existing_turn_only(self):
        for view in (screen(),screen("/new"),screen("/old",last="m2"),
                     screen("/old",draft=True),screen("/old",busy=True)):
            with self.subTest(view=view), self.assertRaises(ValueError):
                self.client.inspect.return_value=view
                self.console.current.resume_chat()
            self.assertFalse(self.console.current.linked)
            self.assertEqual(self.console.store.read()["chat"],self.before["chat"])
        self.client.inspect.return_value=screen("/old")
        self.console.current.resume_chat()
        self.assertTrue(self.console.current.linked)
        self.assertFalse(self.console.current.verified)
        self.assertEqual(self.console.store.read()["last"],self.before["last"])
        self.client.bind.assert_not_called()
        self.client.auto_connect.assert_not_called()
        self.client.send.assert_not_called()

    def test_resume_chat_will_not_start_a_pending_job(self):
        with self.console.store.update() as s:
            enqueue(s,"pending","cli")
        self.client.inspect.return_value=screen("/old")
        with self.assertRaises(ValueError):
            self.console.current.resume_chat()
        self.assertFalse(self.console.current.linked)
        self.assertEqual(self.console.store.read()["phase"],"queued")
        self.client.send.assert_not_called()

    def test_cancellation_ignores_late_reply(self):
        block=threading.Event()
        def late(stop,progress):
            progress("wait")
            block.wait(.5)
            return screen("/new")
        self.client.auto_connect.side_effect=late
        self.action("autoConnect")
        self.action("stopConnect")
        block.set()
        self.finish()
        self.assertFalse(self.console.current.linked)
        self.assertEqual(self.console.store.read()["chat"],self.before["chat"])

    def test_active_round_must_reconnect_original_chat(self):
        with self.console.store.update() as s:
            enqueue(s,"Continue","console")
            s["phase"]="waiting"
        with self.assertRaisesRegex(ValueError,"previously linked"):
            self.action("autoConnect")
        self.client.auto_connect.assert_not_called()
