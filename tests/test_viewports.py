"""Visual scope selection is local, bounded and independent of the Gemini client."""
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

from gcx import viewports, vision


class Viewports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.file("index.html", '<meta name="viewport" content="width=device-width">')
        self.file("m/index.html", "<h1>Phone</h1>")
        self.file("style.css", "@media screen and (max-width:48rem){.columns{display:block}}")
        self.file("shop.html", '<link href="style.css?v=1" rel="stylesheet">')
        picture = io.BytesIO()
        Image.new("RGB",(36,60),"red").save(picture,"PNG")
        self.png = picture.getvalue()
        (self.root/"review.png").write_bytes(self.png)
        self.render = patch("gcx.vision.capture", side_effect=lambda root,page,mode:
                            [k.encode() for k in viewports.VIEWS[mode]])
        self.capture = self.render.start()
        self.addCleanup(self.render.stop)

    def file(self, name, text):
        path = self.root/name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text,"utf8")

    def test_scope_from_user_only(self):
        cases = {"后台管理系统电脑版":"desktop", "只做手机端，不需要电脑端":"mobile",
                 "只改手机端，电脑端不动":"mobile", "做手机版，电脑版不用做":"mobile",
                 "只验收手机端的响应式首页":"mobile", "H5 活动页":"mobile",
                 "移动端和PC端":"both", "电脑和手机版":"both",
                 "Build a desktop-only viewer":"desktop", "responsive homepage":"both",
                 "无需适配手机端":"desktop", "纯后端 API":"images", "设计一个商城":"auto",
                 "桌面应用，无需截图":"images", "手机商品介绍":"auto"}
        for text,mode in cases.items():
            with self.subTest(text=text):
                self.assertEqual(viewports.requested(dict(goal=text)),mode)
        s = dict(goal="响应式页面",instructions=["只做手机版","改按钮颜色"],request="桌面端")
        self.assertEqual(viewports.requested(s),"mobile")
        self.assertEqual(viewports.requested(dict(s,visual_target="desktop")),"desktop")

    def test_generic_html_captures_single_view_before_render(self):
        for page,mode in [("index.html","desktop"),("m/index.html","mobile"),("shop.html","both")]:
            with self.subTest(page=page):
                images,labels,note = vision.collect(self.root,"保存路径："+page+"（5319 字节）")
                self.capture.assert_called_once_with(self.root,page,mode)
                self.capture.reset_mock()
                self.assertEqual(len(images),len(viewports.VIEWS[mode]))
                self.assertEqual(labels,[vision.VIEW_LABELS[k] for k in viewports.VIEWS[mode]])
                self.assertFalse(note)

    def test_css_detection_ignores_external_assets_print_and_unrelated_media(self):
        for css,mode in [("@media (width <= 600px){}","both"),("@media (48em < width){}","both"),
                         ("/* @media(max-width:650px){} */","desktop"),
                         ("@media print and (max-width:600px){}","desktop"),
                         ("@media (prefers-reduced-motion: reduce){}","desktop"),
                         ("@media (min-width:1800px){}","desktop")]:
            self.file("check.html","<style>"+css+"</style>")
            self.assertEqual(viewports.detect(self.root,"check.html"),mode)
        self.file("local.html",'<link rel="stylesheet" href="https://example.com/mobile.css">'
                  '<link rel="stylesheet" href="../outside.css"><link rel="stylesheet" href=".hidden.css">'
                  '<link rel="stylesheet" media="print" href="style.css">')
        self.file(".hidden.css","@media(max-width:700px){}")
        self.assertEqual(viewports.detect(self.root,"local.html"),"desktop")

    def test_override_and_report_are_higher_priority_than_css(self):
        report = "验收视图：手机端\n页面入口：shop.html"
        self.assertEqual(vision.collect(self.root,report)[0],[b"mobile"])
        self.assertEqual(vision.collect(self.root,report,"desktop")[0],[b"desktop"])
        self.assertEqual(vision.collect(self.root,report,"images"),([],[],""))
        self.assertEqual(self.capture.call_count,2)

    def test_per_device_entry_points_and_missing_view(self):
        report = "手机端入口：m/index.html\n电脑端入口：index.html"
        self.assertEqual(vision.collect(self.root,report)[0],[b"desktop",b"mobile"])
        self.assertEqual([c.args[1:] for c in self.capture.call_args_list],
                         [("index.html","desktop"),("m/index.html","mobile")])
        self.capture.reset_mock()
        data,_,note = vision.collect(self.root,"保存路径：m/index.html\n手机端入口：m/index.html","desktop")
        self.assertEqual(data,[])
        self.assertIn("missing",note)
        self.capture.assert_not_called()

    def test_codex_capture_wins_and_other_view_only_is_rendered(self):
        report = "保存路径：review.png\n手机端截图：review.png\n页面入口：shop.html"
        image = vision.normalize(self.png)
        self.assertEqual(vision.collect(self.root,report),([image],["手机端"],""))
        self.capture.assert_not_called()
        images,labels,note = vision.collect(self.root,report,"both")
        self.capture.assert_called_once_with(self.root,"shop.html","desktop")
        self.assertEqual(images,[b"desktop",image])
        self.assertEqual(labels,["电脑端 · 1440 × 900","手机端"])
        self.assertEqual(note,"")

    def test_non_ui_and_unlabelled_or_untrusted_paths_never_render(self):
        for report in ("验收视图：无界面\n保存路径：index.html", "保存路径：app.py",
                       "描述中提及 shop.html", "页面入口：../other.html", "电脑端入口：https://example.com/page.html",
                       "手机端截图：index.html", "保存路径：shop.html 后面还有一句话", "页面入口：\nindex.html"):
            self.assertEqual(vision.collect(self.root,report),([],[],""))
        data,labels,_=vision.collect(self.root,"验收视图：仅图片\n保存路径：review.png\n页面入口：index.html")
        self.assertEqual(labels,["review.png"])
        self.assertEqual(data,[vision.normalize(self.png)])
        self.capture.assert_not_called()

    def test_partial_capture_keeps_other_images(self):
        self.capture.side_effect = ValueError("failed")
        data,labels,note=vision.collect(self.root,"页面入口：shop.html\n保存路径：review.png")
        self.assertEqual(labels,["review.png"])
        self.assertEqual(data,[vision.normalize(self.png)])
        self.assertIn("Could not capture",note)
