"""Offline component installation, first-use gate and read-only status probes."""
import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch, call

from gcx import onboarding as ob, setup_install as setup, usage
from gcx.gui import Console


READY = dict(gemini="available", codex="ready", bridge="ready")
EMPTY = dict.fromkeys(READY, "missing")


class FirstUse(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.app = Console(self.root, self.root/"data")
        self.addCleanup(self.app.close)
        self.app.automatic = True
        self.app.startup = Mock()
        self.setup = self.app.setup
        self.check = self.enterContext(patch.object(ob, "check", return_value=READY))
        self.install = self.enterContext(patch.object(ob, "install"))
        self.login = self.enterContext(patch.object(ob, "open_login"))
        self.enterContext(patch.object(ob, "runtime_present", return_value=True))

    def poll(self):
        if self.setup.future:
            self.setup.future.result(timeout=5)
        self.assertTrue(self.setup.poll(self.app))

    def start(self, items):
        self.check.return_value = items
        self.setup.begin(self.app)
        self.assertEqual(self.setup.phase,"checking")
        self.poll()

    def command(self, action, component=""):
        self.app.handle(dict(cmd="setup", path=self.app.store.path, action=action, component=component))

    def test_ready_bypasses_wizard_and_connects_exactly_once(self):
        self.start(READY)
        self.assertEqual(self.app.snapshot()["setup"]["phase"],"done")
        self.command("check")
        self.poll()
        self.command("enter")
        self.app.startup.assert_called_once_with()
        self.install.assert_not_called()
        self.login.assert_not_called()

    def test_auto_connect_preference_is_respected(self):
        self.app.automatic=False
        self.start(dict(READY, gemini="closed"))
        self.assertEqual(self.setup.phase,"done")
        self.app.startup.assert_not_called()

    def test_closed_gemini_uses_existing_connection_and_guides_failed_login(self):
        self.start(dict(READY, gemini="closed"))
        self.assertEqual(self.setup.phase, "connecting")
        self.app.current.pending=("autoConnect",None)
        self.assertFalse(self.setup.poll(self.app))
        self.app.current.pending=None
        self.check.return_value=dict(READY,gemini="login")
        self.poll()
        self.poll()
        self.assertEqual(self.setup.phase,"welcome")
        self.assertEqual(self.setup.items["gemini"],"login")
        self.app.startup.assert_called_once_with()

    def test_skip_never_starts_login_or_test_message(self):
        self.start(dict(READY,gemini="login"))
        self.command("later")
        self.assertEqual(self.setup.phase,"done")
        self.app.startup.assert_not_called()
        self.login.assert_not_called()

    def test_chat_only_does_not_require_codex_or_trigger_work_probe(self):
        self.start(dict(EMPTY,gemini="available"))
        self.assertEqual(self.setup.phase,"welcome")
        self.app.handle(dict(cmd="setMode",mode="chat",path=self.app.store.path))
        del self.app.startup
        self.command("enter")
        self.assertEqual(self.app.store.read()["preferred_mode"],"chat")
        self.assertEqual(self.app.current.pending[0],"connectChat")
        self.install.assert_not_called()

    def test_ready_chat_user_skips_missing_work_components(self):
        self.app.current.chat_mode=True
        self.start(dict(EMPTY,gemini="available"))
        self.assertEqual(self.setup.phase,"done")
        self.app.startup.assert_called_once_with()

    def test_authorization_is_limited_to_missing_items_and_excludes_replays(self):
        self.start(dict(EMPTY,gemini="available"))
        for action,component in (("install","D:/malware.exe"),("login","bridge"),("other","all")):
            with self.assertRaises(ValueError):
                self.command(action,component)
        self.command("install","gemini")
        self.command("login","codex")
        self.install.assert_not_called()
        self.login.assert_not_called()
        self.install.side_effect=[setup.SetupError("install"),None]
        self.command("install","all")
        self.assertFalse(self.app.can_close())
        self.command("install","all")
        self.poll()
        self.poll()
        self.assertEqual(self.install.call_args_list,[call("bridge"),call("codex")])
        self.assertEqual(self.setup.errors,{"bridge":"install"})
        self.assertFalse(self.app.installed)
        self.app.startup.assert_not_called()

    def test_login_and_install_are_rechecked_before_entry(self):
        self.start(dict(READY,codex="missing"))
        self.check.return_value=dict(READY,codex="login")
        self.command("install","codex")
        self.poll()
        self.assertEqual(self.setup.items["codex"],"login")
        self.check.return_value=READY
        self.command("login","codex")
        self.poll()
        self.assertTrue(self.app.installed)
        self.login.assert_called_once_with("codex")
        self.app.startup.assert_not_called()
        self.command("enter")
        self.app.startup.assert_called_once_with()

    def test_changed_project_or_user_action_wins_over_slow_check(self):
        self.setup.begin(self.app)
        self.app.current.started=True
        self.poll()
        self.app.startup.assert_not_called()
        with self.assertRaises(ValueError):
            self.app.handle(dict(cmd="setup",path="elsewhere",action="install",component="all"))


class ComponentTests(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory(prefix="GCX 测试's ")))

    def test_install_only_missing_adapters_with_license_and_no_profile_files(self):
        cx=self.root/".agents/skills/cx/scripts/bridge.py"
        runner=self.root/".agents/skills/oil-delegate/scripts/delegate.py"
        for module in (ob,setup):
            self.enterContext(patch.multiple(module,CX=cx,DELEGATE=runner))
        self.assertEqual(ob.bridge_status(),"missing")
        setup.install("bridge")
        self.assertEqual(ob.bridge_status(),"ready")
        files={p.name for p in self.root.rglob("*") if p.is_file()}
        self.assertEqual(files,{"bridge.py","delegate.py","oil-delegate.LICENSE"})
        cx.write_text("def custom(): pass",encoding="utf8")
        runner.unlink()
        setup.install("bridge")
        self.assertEqual(cx.read_text("utf8"),"def custom(): pass")
        self.assertEqual(ob.bridge_status(),"unknown")

    def test_probe_never_returns_private_account_text(self):
        with patch.object(ob,"codex_executable",return_value=self.root/"codex.exe"), \
                patch.object(ob.subprocess,"run") as run:
            run.return_value=Mock(returncode=0,stdout=b"secret",stderr=b"secret")
            self.assertEqual(ob.codex_status(),"ready")
            self.assertEqual(run.call_args.args[0][1:],["login","status"])
            self.assertEqual(run.call_args.kwargs["stderr"],subprocess.DEVNULL)
            run.return_value.returncode=1
            self.assertEqual(ob.codex_status(),"login")
            run.side_effect=subprocess.TimeoutExpired("codex",8)
            self.assertEqual(ob.codex_status(),"unknown")
        with patch.object(ob,"GEMINI",Path(__file__)),patch.object(ob,"build",return_value="test"), \
                patch.object(ob,"run_json",return_value={"state":"available","url":"private"}) as run:
            self.assertEqual(ob.gemini_status(),"available")
            run.assert_called_once_with(["test"],'{"op":"setup_status"}',timeout=7)

    def test_installer_is_rejected_before_execution_for_wrong_host_or_signature(self):
        for url in ("https://dl.google.com.invalid/GeminiSetup.exe","https://dl.google.com/GeminiSetup.exe"):
            response=io.BytesIO(b"unverified")
            response.url=url
            with patch.object(setup,"urlopen",return_value=response), \
                    patch.object(setup,"verify_publisher",side_effect=setup.SetupError("signature")) as verify, \
                    patch.object(setup.subprocess,"run") as run:
                with self.assertRaises(setup.SetupError):
                    setup.install_signed("gemini")
                self.assertEqual(verify.called,"invalid" not in url)
                run.assert_not_called()

    def test_webview_needs_consent_and_successful_second_probe(self):
        probe=self.enterContext(patch.object(setup.subprocess,"run"))
        install=self.enterContext(patch.object(setup,"install_signed"))
        native=self.enterContext(patch.object(setup.ctypes,"windll",create=True))
        probe.return_value.returncode=1
        with self.assertRaises(RuntimeError):
            setup.ensure_webview("host",False)
        native.user32.MessageBoxW.assert_not_called()
        native.user32.MessageBoxW.return_value=7
        with self.assertRaises(RuntimeError):
            setup.ensure_webview("host",True)
        install.assert_not_called()
        native.user32.MessageBoxW.return_value=6
        probe.side_effect=[Mock(returncode=1),Mock(returncode=0)]
        setup.ensure_webview("host",True)
        install.assert_called_once_with("webview")

    def test_fixed_winget_package_and_no_reinstallation(self):
        with patch.object(setup,"WINGET",Path(__file__)),patch.object(setup.subprocess,"run") as run, \
                patch.object(setup,"codex_executable",side_effect=[None,Path("codex.exe"),Path("codex.exe")]):
            run.return_value.returncode=0
            setup.install("codex")
            setup.install("codex")
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0][1:7],["install","--id","OpenAI.Codex","--exact","--source","winget"])
            with self.assertRaises(ValueError):
                setup.install("webview")

    def test_without_winget_private_package_rejects_links_and_escape_paths(self):
        for name,kind in (("../codex.exe",tarfile.REGTYPE),("bin/codex.exe",tarfile.SYMTYPE)):
            archive=self.root/"test.tgz"
            with tarfile.open(archive,"w:gz") as out:
                file=tarfile.TarInfo("package/vendor/x86_64-pc-windows-msvc/"+name)
                file.type=kind
                out.addfile(file)
            with self.assertRaises(setup.SetupError):
                setup.unpack_codex(archive,self.root/"private")
        self.assertFalse((self.root/"codex.exe").exists())

    def test_fresh_winget_link_works_with_stale_environment(self):
        exe=self.root/"Microsoft/WinGet/Links/codex.exe"
        exe.parent.mkdir(parents=True)
        exe.touch()
        with patch.dict(os.environ,{"LOCALAPPDATA":str(self.root),"PATH":""}):
            self.assertEqual(usage.codex_executable(),exe)
            ob.runtime_present()
            self.assertIn(str(exe.parent),os.get_exec_path())
