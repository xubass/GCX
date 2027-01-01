"""Offline checks for the desktop UI's localized copy and Windows icons."""
import json
import re
import shutil
import struct
import subprocess
import unittest
from html.parser import HTMLParser
from pathlib import Path

from gcx.presentation import AUTHORS, MESSAGES, english

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"


class Template(HTMLParser):
    def __init__(self):
        super().__init__()
        self.labels = set()

    def handle_data(self, text):
        if text.strip() and text.strip() not in {"GCX", "Gemini", "Ctrl N", "Ctrl K"}:
            self.labels.add(text.strip())

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in {"aria-label", "title", "placeholder", "data-prompt"}:
                self.labels.add(value)


class DesktopAssets(unittest.TestCase):
    def test_timeout_is_not_a_resend_prompt(self):
        for original in ("等待 Gemini 回答超过 5 分钟，未自动重发。", "等待 Gemini 超时，未自动重发。请查看桌面对话。"):
            self.assertEqual(english(original), "Gemini timed out. GCX did not resend the request.")

    @unittest.skipUnless(shutil.which("node"), "Node is required to check the JS catalog")
    def test_ui_translations(self):
        # Execute the same catalog as the WebView. No browser or network is needed.
        script = """
        const assert = require('node:assert/strict');
        const vm = require('node:vm');
        const code = require('node:fs').readFileSync('ui/i18n.js','utf8');
        function load(value) {
            const ctx = {localStorage:{getItem:key=>key==='gcxLanguage'?value:null}};
            return vm.runInNewContext(code+'\\n;({zhCN, language, t, statusText})',ctx);
        }
        const zh = load(null), en = load('en');
        assert.equal(zh.language, 'zh-CN');
        assert.equal(en.language, 'en');
        assert.equal(zh.t('Search in {name}', {name:'New task'}),'在 New task 中搜索');
        assert.equal(en.t('Search in {name}', {name:'项目'}),'Search in 项目');
        assert.equal(zh.statusText('Step 4 sent to Codex for read-only.'),'第 4 步已交给 Codex 只读检查。');
        assert.equal(zh.statusText('Step 5 sent to Codex for workspace edits.'),'第 5 步已交给 Codex 修改工作区。');
        assert.equal(zh.statusText('unknown status'),'unknown status');
        for (const label of Object.keys(zh.zhCN)) assert.equal(en.t(label),label);
        process.stdout.write(JSON.stringify(zh.zhCN));
        """
        catalog = json.loads(subprocess.check_output(["node", "-e", script], cwd=ROOT))
        template = Template()
        template.feed((UI / "index.html").read_text(encoding="utf-8"))
        required = template.labels | set(MESSAGES.values()) | {english("未知状态")}
        upload = (ROOT / "desktop/Upload.cs").read_text(encoding="utf-8")
        required.update(re.findall(r'const string Upload\w+="([^"]+)"', upload))
        required.update(kind for _, _, kind in AUTHORS.values() if kind and kind != "Antigravity")
        app = "\n".join((UI / file).read_text(encoding="utf-8") for file in ("app.js","replies.js","history.js","usage.js","settings.js","updates.js","local-update.js","onboarding.js","collaboration.js","chats.js"))
        required.update(re.findall(r'\bt\("([^"]+)"', app))
        self.assertEqual(required - catalog.keys(), set())
        for key, localized in catalog.items():
            self.assertRegex(localized, r"[\u4e00-\u9fff]", key)
            self.assertCountEqual(re.findall(r"{\w+}", key), re.findall(r"{\w+}", localized), key)

    def test_launcher_icon_sizes(self):
        icon = (UI / "gcx.ico").read_bytes()
        reserved, kind, count = struct.unpack_from("<HHH", icon)
        self.assertEqual((reserved, kind), (0, 1))
        embedded = (ROOT / "GCX.exe").read_bytes()
        sizes = set()
        for index in range(count):
            width, height, _, _, _, depth, length, offset = struct.unpack_from(
                "<BBBBHHII", icon, 6 + index * 16)
            self.assertEqual(width, height)
            self.assertEqual(depth, 32)
            size = width or 256
            frame = icon[offset:offset + length]
            self.assertTrue(frame.startswith(b"\x89PNG\r\n\x1a\n"))
            self.assertEqual(struct.unpack_from(">II", frame, 16), (size, size))
            self.assertTrue(frame in embedded, f"Rebuild GCX.exe to include the {size}px icon")
            sizes.add(size)
        self.assertTrue({16, 20, 24, 32, 40, 48, 64, 96, 128, 256} <= sizes)


if __name__ == "__main__":
    unittest.main()
