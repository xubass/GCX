"""Offline GitHub release and controller tests. Never open a real browser or install anything."""
from concurrent.futures import Future
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch, Mock
from urllib.error import HTTPError

from gcx import updater
from gcx.gui import Console


def release(version="1.0.35"):
    name = f"GCX-Setup-{version}.exe"
    return dict(tag_name="v"+version, draft=False, prerelease=False,
                assets=[dict(name=name, state="uploaded", browser_download_url=updater.download_url(version))],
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
        for changes in (dict(state="new"), dict(name="GCX.exe"), dict(browser_download_url="file:///bad.exe"),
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

    @patch("gcx.updater.os.startfile",create=True)
    def test_only_last_checked_installer_is_available(self, browser):
        self.assertFalse(self.checker.download("1.0.35"))
        self.check()
        for value in ("1.0.36","1.0.35/other","https://example.org","",None):
            self.assertFalse(self.checker.download(value))
        browser.assert_not_called()
        self.assertTrue(self.checker.download("1.0.35"))
        browser.assert_called_once_with("https://github.com/xubass/GCX/releases/download/v1.0.35/GCX-Setup-1.0.35.exe","open")
        browser.side_effect = OSError()
        self.assertFalse(self.checker.download("1.0.35"))
        self.fetch.return_value = release("1.0.34")
        self.check(True)
        self.assertFalse(self.checker.download("1.0.35"))
        self.assertEqual(browser.call_count,2)

    @patch("gcx.updater.os.startfile",create=True)
    def test_controller_rejects_download_after_install(self, browser):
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
        app.handle(dict(cmd="downloadUpdate",version="1.0.35",url="https://example.org"))
        app.emit.assert_called_with("updateDownload",opened=False)
        browser.assert_not_called()


if __name__ == "__main__":
    unittest.main()
