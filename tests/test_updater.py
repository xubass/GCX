"""Offline GitHub release and controller tests. Never open a real browser or install anything."""
from concurrent.futures import CancelledError, Future
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError
from urllib.request import Request
from zipfile import ZipFile

from gcx import installation, updater
from gcx.gui import Console


def release(version="1.0.35", payload=b"package"):
    name = f"GCX-Setup-{version}.exe"
    return dict(tag_name="v"+version, draft=False, prerelease=False,
                assets=[dict(name=name, state="uploaded", browser_download_url=updater.download_url(version),
                             size=len(payload), digest="sha256:"+hashlib.sha256(payload).hexdigest())],
                body="## GCX\n### 本次更新\n#### 问题修复\n- 修正显示错误。\n"
                     "#### 新增功能\n- **搜索**历史记录。\n#### 体验优化\n- 更快。\n"
                     "### 安装说明\n- 不应显示")


class ReleaseTests(unittest.TestCase):
    def test_compare_numbers_skip_old_and_same_build(self):
        self.assertEqual(updater.parse_release(release("1.0.100"), "1.0.99")["status"], "available")
        for tag in ("1.0.33", "1.0.34", "0.99.999"):
            self.assertEqual(updater.parse_release(release(tag), "1.0.34"), {"status": "current"})
        for tag in ("1.0", "v1.0.035", "v1.0.35-beta", "v1.0.35/xyz", "v9.0.0\n", "v1.0.٣٥", 7, None):
            with self.assertRaises(ValueError):
                updater.parse_release(dict(release(), tag_name=tag), "1.0.34")

    def test_only_complete_stable_official_release(self):
        data = release()
        for extra in (dict(draft=True), dict(prerelease=True), dict(assets=[]), dict(assets=None),
                      dict(draft="false"), dict(tag_name="v1.0.36")):
            with self.assertRaises(ValueError):
                updater.parse_release(dict(data, **extra), "1.0.34")
        original = data["assets"][0]
        with self.assertRaises(ValueError):
            updater.parse_release(dict(data, assets=[original,original]), "1.0.34")
        for changes in (dict(state="new"), dict(name="GCX.exe"), dict(browser_download_url="file:///bad.exe"),
                        dict(size=0), dict(size=True), dict(size=updater.MAX_INSTALLER+1), dict(digest=None),
                        dict(digest="sha256:"+"1"*63), dict(digest="md5:"+"2"*64),
                        dict(browser_download_url=original["browser_download_url"]+"?url=other")):
            with self.assertRaises(ValueError):
                updater.parse_release(dict(data, assets=[dict(original, **changes)]), "1.0.34")

    def test_notes_old_and_new_templates(self):
        notes = updater.parse_release(release(), "1.0.34")["notes"]
        self.assertEqual([n["kind"] for n in notes], ["fixed", "new", "improved"])
        self.assertEqual(notes[1]["text"], "搜索历史记录。")
        text = ("## [下载安装包](https://example.org)\n\n### 本次更新\n\n- 登录引导。\n"
                "- 修复：恢复窗口。\n- 新增 **[目录](https://example.org)**。\n"
                "- <img src=x>\n\n[使用指南](link)\n<details>\n- 隐藏内容")
        self.assertEqual(updater.release_notes(text),[
            dict(kind="change", text="登录引导。"), dict(kind="fixed", text="恢复窗口。"),
            dict(kind="new", text="目录。")])
        self.assertEqual(updater.release_notes("## 下载\n- 安装说明"), [])
        self.assertEqual(len(updater.release_notes("## 本次更新\n" + "- x\n"*100)),30)
        self.assertEqual(updater.parse_release(dict(release(), body=None), "1.0.34")["notes"], [])

    @patch("gcx.updater.build_opener")
    def test_get_has_no_user_data_and_is_bounded(self, opener):
        get = opener.return_value.open
        get.return_value = io.BytesIO(json.dumps(release()).encode())
        self.assertEqual(updater.fetch_release(), release())
        request = get.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.github.com/repos/xubass/GCX/releases/latest")
        self.assertIsNone(request.data)
        self.assertEqual(request.get_method(), "GET")
        self.assertNotIn("Authorization", request.headers)
        self.assertLess(get.call_args.kwargs["timeout"], 15)
        get.return_value = io.BytesIO(b" " * updater.MAX_RESPONSE + b"{}")
        with self.assertRaises(ValueError):
            updater.fetch_release()


class CheckerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.checker = updater.Checker(self.home,"1.0.34")
        fetch = patch("gcx.updater.fetch_release",return_value=release())
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)

    def check(self, manual=False):
        self.checker.start(manual)
        self.checker.pending.result(timeout=3)
        return self.checker.poll()

    def test_restart_finds_release_published_after_recent_check(self):
        self.fetch.return_value = release("1.0.33")
        self.assertEqual(self.check(True)["status"],"current")
        # A 1.0.34 window checked before publication, then restarted a few minutes later.
        self.fetch.return_value = release("1.0.35")
        self.checker = updater.Checker(self.home,"1.0.34")
        self.assertEqual(self.check()["version"],"1.0.35")
        self.assertEqual(self.fetch.call_count,2)
        self.assertEqual(json.loads(self.checker.cache.read_text("utf-8"))["release"]["tag_name"],"v1.0.35")
        self.fetch.return_value = release("1.0.36")
        self.checker = updater.Checker(self.home,"1.0.34")
        self.assertEqual(self.check()["version"],"1.0.36")
        self.fetch.return_value = release("1.0.34")
        self.assertEqual(self.check(True)["status"],"current")
        self.assertEqual(self.fetch.call_count,4)

    def test_offline_fallback_only_uses_a_recent_valid_update(self):
        saved=self.check()
        before=self.checker.cache.read_bytes()
        self.fetch.side_effect=TimeoutError()
        self.checker=updater.Checker(self.home,"1.0.34")
        self.assertEqual(self.check(),dict(saved,cached=True))
        self.assertEqual(self.checker.cache.read_bytes(),before)
        self.assertEqual(self.check(True),dict(status="offline"))
        self.assertFalse(self.checker.available)
        self.checker=updater.Checker(self.home,"1.0.35")
        self.assertEqual(self.check(),dict(status="offline"))
        self.checker=updater.Checker(self.home,"1.0.34")
        with patch("gcx.updater.time.time",return_value=saved["checked"]+12*3600):
            self.assertEqual(self.check(),dict(status="offline"))
        self.checker.cache.write_text("broken",encoding="utf-8")
        self.assertEqual(self.check(),dict(status="offline"))

    def test_invalid_official_release_does_not_fall_back_to_old_update(self):
        self.check()
        self.fetch.return_value=dict(release("1.0.36"),assets=[])
        self.assertEqual(self.check(),dict(status="invalid"))
        self.assertFalse(self.checker.available)

    def test_errors_and_timeout_do_not_block_or_leak_details(self):
        for exc, status in ((TimeoutError("private"), "offline"), (ValueError("private"), "invalid"),
                            (HTTPError("test",403,"private",{},None),"limited")):
            self.fetch.side_effect = exc
            self.assertEqual(self.check(True),dict(status=status))
        self.checker.pending = Future()
        self.checker.deadline = time.monotonic()+20
        self.checker.start(True)
        self.assertIsNone(self.checker.poll())
        self.checker.deadline = 0
        self.assertEqual(self.checker.poll(),dict(status="offline"))
        self.assertIsNone(self.checker.pending)

    def test_only_last_checked_installer_is_available(self):
        with self.assertRaises(updater.UpdateError):
            self.checker.select("1.0.35")
        self.check()
        for value in ("1.0.36","1.0.35/other","https://example.org","",None):
            with self.assertRaises(updater.UpdateError):
                self.checker.select(value)
        self.assertEqual(self.checker.select("1.0.35").asset.version,"1.0.35")
        self.fetch.return_value = release("1.0.34")
        self.check(True)
        with self.assertRaises(updater.UpdateError):
            self.checker.select("1.0.35")

    def test_controller_rejects_download_after_install(self):
        app = Console(self.home,self.home/"data")
        self.addCleanup(app.close)
        self.assertTrue(app.snapshot()["release"]["source"])
        app.release = Mock(version="1.0.34")
        app.release.info.return_value = dict(version="1.0.34",current="1.0.34")
        app.updates = self.checker
        app.emit = Mock()
        app.handle(dict(cmd="checkUpdate",manual=True))
        app.updates.pending.result(timeout=3)
        app.pulse()
        self.assertEqual(app.emit.call_args.args,("updateResult",))
        self.assertEqual(app.emit.call_args.kwargs["version"],"1.0.35")
        app.release.info.return_value["current"]="1.0.35"
        app.handle(dict(cmd="maintenance",action="online",version="1.0.35",url="https://example.org"))
        app.emit.assert_called_with("maintenance",event="failed",message=updater.CHANGED)
        app.release.install_online.assert_not_called()

    def test_cache_cannot_authorize_execution_offline_or_after_asset_replacement(self):
        self.check()
        self.fetch.side_effect=TimeoutError("signed-url")
        self.assertTrue(self.check()["cached"])
        transfer=self.checker.select("1.0.35")
        with patch("gcx.updater.build_opener") as opener:
            with self.assertRaises(updater.UpdateError) as error:
                transfer.fetch("1.0.34",self.home/"setup",Mock())
            self.assertEqual(str(error.exception),updater.OFFLINE)
            self.fetch.side_effect=None
            for data in (release("1.0.36"),release(payload=b"changed"),release("1.0.33")):
                self.fetch.return_value=data
                with self.assertRaises(updater.UpdateError) as error:
                    transfer.fetch("1.0.34",self.home/"setup",Mock())
                self.assertEqual(str(error.exception),updater.CHANGED)
            opener.assert_not_called()


class OnlineInstallTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home=Path(temp.name).resolve()
        self.active=self.home/"active.json"
        self.old=self.home/"versions"/("1.0.37-"+"a"*16)
        self.new=self.home/"versions"/("1.0.38-"+"b"*16)
        for path in (self.old,self.new):
            (path/"runtime").mkdir(parents=True)
            (path/"runtime/pythonw.exe").touch()
            (path/"console.pyw").touch()
            version, prefix=path.name.split("-")
            (path/"release.json").write_text(json.dumps(dict(version=version,sourceHash=prefix*4,schema=1)),"utf-8")
        (self.home/"GCX.exe").touch()
        self.activate(self.old)
        self.install=installation.Release(self.old)
        self.payload=self.package()
        self.steps=[]
        self.start(patch("gcx.installation.DATA",self.home))
        self.run_exe=self.start(patch("gcx.installation.subprocess.run"))
        self.run_exe.return_value.returncode=0
        self.opener=self.start(patch("gcx.updater.build_opener")).return_value.open
        self.latest=self.start(patch("gcx.updater.fetch_release"))

    def start(self, p):
        obj=p.start()
        self.addCleanup(p.stop)
        return obj

    def activate(self,path):
        self.active.write_text(json.dumps({"Current":path.name}),"utf-8")

    def package(self,**extra):
        meta=json.loads((self.new/"release.json").read_bytes())
        output=io.BytesIO()
        with ZipFile(output,"w") as archive:
            archive.writestr("release.json",json.dumps(dict(meta,**extra)))
        return output.getvalue()

    def transfer(self, data=None, response=None, status=200, length=None):
        data=self.payload if data is None else data
        self.latest.return_value=release("1.0.38",data)
        asset=updater._asset(self.latest.return_value,"1.0.37")
        reply=io.BytesIO(data if response is None else response)
        reply.status=status
        reply.headers={} if length is None else {"Content-Length":str(length)}
        self.opener.return_value=reply
        return updater.Download(asset)

    def unchanged(self):
        self.assertEqual(json.loads(self.active.read_bytes())["Current"],self.old.name)
        self.assertFalse(list(self.home.glob(".update-*")))

    def test_fetch_verify_and_run_quiet_only_with_confirmed_version(self):
        def setup(cmd, **options):
            self.assertEqual(cmd[1:],["--quiet","--update-from",self.old.name,self.new.name])
            self.assertEqual(cmd[0].name,"GCX-Setup-1.0.38.exe")
            self.assertEqual(cmd[0].parent.parent,self.home)
            self.assertEqual(cmd[0].read_bytes(),self.payload)
            self.assertEqual(options["cwd"],str(cmd[0].parent))
            self.assertFalse(transfer.cancel())  # Cancellation cannot kill an installation.
            self.activate(self.new)
            return Mock(returncode=0)
        transfer=self.transfer()
        self.run_exe.side_effect=setup
        result=self.install.install_online(transfer,self.steps.append)
        request=self.opener.call_args.args[0]
        self.assertEqual(request.full_url,updater.download_url("1.0.38"))
        self.assertNotIn("Authorization",request.headers)
        self.assertEqual(result,"1.0.38")
        self.assertEqual(self.steps,[("download",result,len(self.payload)),("verify",result),("install",result)])
        self.assertFalse(list(self.home.glob(".update-*")))
        self.run_exe.assert_called_once()

    def test_disallowed_redirects_are_rejected_before_the_request(self):
        policy=updater._AssetRedirect()
        request=Request(updater.download_url("1.0.38"))
        host="release-assets.githubusercontent.com"
        path="/github-production-release-asset/1518261154/file"
        def redirect(url):
            return policy.redirect_request(request,None,302,"",{},url)
        self.assertTrue(redirect("https://"+host+path+"?token=test"))
        for url in ("http://"+host+path,"https://"+host+".example.org"+path,"https://"+host+"@example.org"+path,
                    "https://"+host+path.replace("1518261154","111"),"file:///installer.exe"):
            self.assertIsNone(redirect(url))

    def test_reading_active_pointer_does_not_block_atomic_replacement(self):
        fresh=self.home/"active.json.new"
        fresh.write_text(json.dumps(dict(Current=self.new.name)),"utf-8")
        with installation._read_only(self.active,replaceable=True) as prior:
            if os.name == "nt":
                # Match Windows.cs File.Replace. Path.replace uses MoveFileEx instead.
                import ctypes
                kernel=ctypes.WinDLL("kernel32",use_last_error=True)
                if not kernel.ReplaceFileW(str(self.active),str(fresh),None,0,None,None):
                    raise ctypes.WinError(ctypes.get_last_error())
            else:
                fresh.replace(self.active)
            self.assertEqual(json.load(prior)["Current"],self.old.name)
        self.assertEqual(self.install.target(),self.new.name)

    def test_inaccessible_pointer_is_retried_on_the_next_poll(self):
        with patch("gcx.installation._read_only",side_effect=PermissionError()):
            self.assertNotIn("current",self.install.info())
        with patch("gcx.installation.time.monotonic",return_value=time.monotonic()+.5):
            self.assertEqual(self.install.info()["current"],"1.0.37")

    def test_wrong_size_digest_version_identity_or_trial_never_launches(self):
        for options in (dict(response=self.payload[:-1]),dict(response=self.payload+b"!"),
                        dict(response=b"X"+self.payload[1:]),dict(status=206),dict(length=len(self.payload)+1),
                        dict(data=b"not a zip"),dict(data=self.package(version="1.0.39")),
                        dict(data=self.package(sourceHash="xxx")),dict(data=self.package(trial=True))):
            with self.subTest(options=list(options)):
                with self.assertRaises(updater.UpdateError) as error:
                    self.install.install_online(self.transfer(**options),self.steps.append)
                self.assertEqual(str(error.exception),updater.INVALID)
                self.run_exe.assert_not_called()
                self.unchanged()

    def test_cancel_or_pointer_change_while_verifying(self):
        transfer=self.transfer()
        def cancel(step):
            if step[0]=="verify":
                self.assertTrue(transfer.cancel())
        with self.assertRaises(CancelledError):
            self.install.install_online(transfer,cancel)
        self.unchanged()
        with self.assertRaises(updater.UpdateError):
            self.install.install_online(self.transfer(),lambda step:self.activate(self.new))
        self.run_exe.assert_not_called()
        self.assertFalse(list(self.home.glob(".update-*")))

    def test_nonzero_exit_or_stale_pointer_is_not_ready(self):
        for code in (1,0):
            self.run_exe.return_value.returncode=code
            with self.assertRaises(updater.UpdateError):
                self.install.install_online(self.transfer(),self.steps.append)
            self.unchanged()

    def test_live_remote_transfer_and_local_publish_share_the_same_lock(self):
        with installation._update_lock():
            with self.assertRaises(updater.UpdateError):
                self.install.install_online(self.transfer(),self.steps.append)
        self.opener.assert_not_called()
        self.run_exe.assert_not_called()
        self.unchanged()


if __name__ == "__main__":
    unittest.main()
