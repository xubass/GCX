"""Offline WebView2 lifecycle tests. No desktop navigation or model calls."""
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, call, patch

from gcx.gui import Console
from gcx.instance import ProjectLock, is_open
from gcx.shell import main_loop
from gcx.state import enqueue


READY = '{"cmd":"ready","autoConnect":true,"autoUsage":false}\n'
TRANSIENT = ("GCX_WEBVIEW_START controller 0x80004004\n"
             "Expecting object to be local\nGCX_WEBVIEW_EXIT released\n")


def host(pid, status=75, output="", diagnostic=TRANSIENT):
    process = Mock(pid=pid, stdout=io.StringIO(output), stderr=io.StringIO(diagnostic))
    process.poll.return_value = None
    process.wait.return_value = status
    return process


class StartupTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.console = Console(root.name,Path(root.name)/"data")
        self.addCleanup(self.console.close)
        self.console.automatic = True
        self.console.startup = Mock()
        self.console.pulse = Mock(return_value=False)
        self.log = self.console.home/"window-startup.log"
        for target,value in (("gcx.shell.build_shell",Mock(return_value="GCX.exe")),
                             ("gcx.shell.subprocess.Popen",Mock()),("gcx.shell.time.sleep",Mock())):
            hook=patch(target,value)
            hook.start()
            self.addCleanup(hook.stop)
            if target.endswith("Popen"):
                self.spawn=value
            if target.endswith("sleep"):
                self.sleep=value

    def test_tray_login_waits_for_open_and_quits_before_ready_without_connecting(self):
        self.console.start_in_tray = True
        self.spawn.return_value = host(17, 0, "", "")
        main_loop(self.console)
        self.assertEqual(self.spawn.call_args.args[0][-1], "--tray")
        self.console.startup.assert_not_called()
        self.console.pulse.assert_not_called()

    def test_ready_restores_preset_custom_or_auto_setting(self):
        for value in (1, 3, 10, 17, "auto"):
            msg = json.dumps(dict(cmd="ready",parallelLimit=value,autoConnect=False))+"\n"
            self.spawn.return_value = host(17, 0, msg, "")
            main_loop(self.console)
            self.assertEqual(self.console.scheduler.limit, 3 if value=="auto" else value)
            self.assertEqual(self.console.scheduler.tuner is not None, value=="auto")

    def test_new_profile_checks_environment_only_on_first_ready(self):
        self.console.setup.begin=Mock()
        msg=json.dumps(dict(cmd="ready",checkSetup=True,autoConnect=False))+"\n"
        self.spawn.return_value=host(41,0,msg+msg,"")
        main_loop(self.console)
        self.console.setup.begin.assert_called_once_with(self.console)
        self.console.startup.assert_not_called()
        self.assertFalse(self.console.automatic)

    def test_no_setup_interruption_for_a_live_task(self):
        with self.console.store.update() as state:
            enqueue(state,"queued task","console")
        self.console.setup.begin=Mock()
        self.spawn.return_value=host(42,0,'{"cmd":"ready","checkSetup":true}\n',"")
        main_loop(self.console)
        self.console.setup.begin.assert_not_called()
        self.console.startup.assert_called_once_with()

    @patch("gcx.setup_install.ensure_webview")
    def test_missing_runtime_repairs_once_before_handshake(self,ensure):
        self.spawn.side_effect=[host(43,76,"",""),host(44,0,READY,"")]
        main_loop(self.console)
        ensure.assert_called_once_with("GCX.exe",True)
        self.console.startup.assert_called_once_with()

    def test_exit_while_busy_restores_window_and_warns(self):
        self.console.can_close = Mock(return_value=False)
        window = host(18, 0, READY+'{"cmd":"close"}\n', "")
        self.spawn.return_value = window
        main_loop(self.console)
        lines = [c.args[0] for c in window.stdin.write.call_args_list]
        self.assertTrue(any(line.startswith("!show") for line in lines))
        self.assertTrue(any("finishing a request" in line for line in lines))
        self.assertFalse(any(line.startswith("!close") for line in lines))

    def test_upload_permission_uses_private_pipe_only(self):
        window = host(19, 0, READY+'{"cmd":"allowUpload","pid":456}\n', "")
        self.spawn.return_value = window
        self.console.startup.side_effect = lambda: self.console.emit("allowUpload",pid=123)
        main_loop(self.console)
        lines = [c.args[0] for c in window.stdin.write.call_args_list]
        self.assertEqual([line for line in lines if line.startswith("!allowUpload")],["!allowUpload 123\n"])
        self.assertFalse(any('"type":"allowUpload"' in line for line in lines))

    def test_only_window_restarts_and_second_ready_cannot_restart_gemini(self):
        with self.console.store.update() as s:
            enqueue(s,"private test request","console",access="read")
        old=self.console.store.read()
        first,second=host(10),host(11,0,READY+READY,"GCX_WEBVIEW_EXIT released\n")
        self.spawn.side_effect=[first,second]
        main_loop(self.console)
        self.assertEqual(self.spawn.call_count,2)
        self.assertEqual(*self.spawn.call_args_list)
        first.wait.assert_called_once()
        first.stdin.write.assert_not_called()
        self.console.startup.assert_called_once()
        self.assertEqual(self.console.pulse.call_count,2)
        self.assertEqual(old,self.console.store.read())
        self.assertTrue(is_open(self.console.store))
        log=self.log.read_text(encoding="utf-8")
        self.assertIn("attempt=1 failed controller 0x80004004",log)
        self.assertIn("attempt=2 ready",log)
        self.assertNotIn("private test request",log)
        self.assertNotIn("Expecting object",log)

    def test_no_window_replay_after_any_command_or_user_close(self):
        for message in (READY,'{"cmd":"close"}\n','{"cmd":"theme"}\n'):
            with self.subTest(message=message):
                self.spawn.reset_mock()
                self.spawn.return_value=host(20,output=message)
                with self.assertRaisesRegex(RuntimeError,"Expecting object"):
                    main_loop(self.console)
                self.spawn.assert_called_once()
        self.console.startup.assert_called_once()
        self.sleep.assert_not_called()

    def test_retry_is_bounded_and_does_not_touch_an_inflight_reply(self):
        with self.console.store.update() as s:
            enqueue(s,"already sent","console")
            s.update(phase="waiting",asked="[GCX/0123456789abcdef] test",tag="0123456789abcdef")
        old=self.console.store.read()
        self.spawn.side_effect=[host(i) for i in range(4)]
        with self.assertRaisesRegex(RuntimeError,"controller 0x80004004"):
            main_loop(self.console)
        self.assertEqual(self.spawn.call_count,4)
        self.assertEqual(self.sleep.call_args_list,[call(.4),call(1.2),call(2.5)])
        self.console.startup.assert_not_called()
        self.console.pulse.assert_not_called()
        self.assertEqual(old,self.console.store.read())

    def test_non_transient_failure_or_unknown_exit_is_not_retried(self):
        for code,detail in ((1,"GCX_WEBVIEW_START environment 0x80070005\naccess denied"),
                            (75,"no startup stage"),(1,"renderer stopped")):
            self.spawn.reset_mock()
            self.spawn.return_value=host(30,code,diagnostic=detail)
            with self.assertRaises(RuntimeError):
                main_loop(self.console)
            self.spawn.assert_called_once()
        self.console.startup.assert_not_called()
        self.sleep.assert_not_called()

    def test_active_project_keeps_ownership_but_closing_window_hands_off(self):
        self.assertTrue(is_open(self.console.store))
        self.sleep.assert_not_called()
        self.assertTrue(self.console.can_close())
        previous=self.console.current.lock
        successor=ProjectLock(self.console.store)
        self.addCleanup(successor.close)
        self.sleep.side_effect=lambda _: previous.close()
        self.assertTrue(successor.acquire())
        self.sleep.assert_called_once()
        self.assertIsNone(previous.handle)
