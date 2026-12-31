"""Local-only preview lookup, isolation, and delivery checks."""
import base64
import os
import subprocess
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from gcx.gui import Console
from gcx.outputs import task_files
from gcx.previews import local_image, task_images
from gcx.shell import native_image_message
from gcx.state import log


def check_native_copy(folder, image):
    compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    exe=folder/"download.exe"
    target=folder/"下载 原图.png"
    source=folder/"packet.txt"
    source.write_text(native_image_message("kitten.png",image["src"],True),encoding="utf8")
    tests=Path(__file__).resolve().parent
    subprocess.run([compiler,"/nologo","/platform:x64","/codepage:65001",
                    "/r:System.Windows.Forms.dll","/r:System.Web.Extensions.dll",f"/out:{exe}",
                    tests.parent/"desktop/ImageDownload.cs",tests/"ImageDownloadChecks.cs"],check=True)
    subprocess.run([exe,source,target],check=True,timeout=20)
    return target.read_bytes()


class PreviewTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.work=self.root/"Project 1"
        self.work.mkdir()
        self.app=Console(self.work,self.root/"state")
        self.addCleanup(self.app.close)
        self.png=base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
        (self.work/"kitten.png").write_bytes(self.png)
        self.rows=[]
        self.app.emit=lambda kind,**kw:self.rows.append((kind,kw))

    def record(self,job,author,text):
        with self.app.store.update() as s:
            s.update(job=job,phase="done")
            log(s,author,text)

    @unittest.skipUnless(os.name=="nt","Requires .NET Framework on Windows")
    def test_windows_save_copy_preserves_bytes_and_handles_cancellation(self):
        image=local_image(self.work,"kitten.png",1024)
        self.assertEqual(check_native_copy(self.root,image),self.png)

    def test_history_uses_local_report_once_even_with_multiple_mentions(self):
        self.record("old","Codex","生成了 kitten.png。\n保存路径：.\\kitten.png")
        self.record("old","Gemini · 结论","- 保存路径：./kitten.png\n![kitten](kitten.png)")
        self.record("new","控制台","kitten.png")
        self.record("new","Gemini · 只读","kitten.png")
        self.assertFalse(task_images(self.app.store,"new"))
        self.assertNotIn("data:image",str(self.app.snapshot()))
        self.app.handle(dict(cmd="taskImages",job="old",path=str(self.work),request=3))
        self.app.image_request[-1].result(timeout=5)
        self.app.pulse()
        self.assertEqual(len(self.rows),1)
        kind, data=self.rows[0]
        self.assertEqual((kind,data["request"],data["job"]),("taskImages",3,"old"))
        self.assertEqual(len(data["images"]),1)
        img=data["images"][0]
        self.assertEqual(img["name"],"kitten.png")
        self.assertEqual(base64.b64decode(img["src"].split(",")[1]),self.png)
        self.assertNotIn("data:image",str(self.app.snapshot()))

    def test_native_download_gets_displayed_copy_only(self):
        self.record("image","Codex","kitten.png")
        self.app.handle(dict(cmd="taskImages",job="image",path=str(self.work),request=9))
        self.app.image_request[-1].result(timeout=5)
        self.app.pulse()
        (self.work/"kitten.png").write_bytes(b"changed after preview")
        save=dict(cmd="saveImage",job="image",path=str(self.work),request=9,index=0,language="zh-CN")
        for bad in (dict(index=-1),dict(index=True),dict(index=1),dict(job="other"),
                    dict(path="elsewhere"),dict(request=8)):
            self.app.handle({**save,**bad})
            self.assertEqual(self.rows[-1],("imageSaveResult",{"status":"stale"}))
        self.app.handle(dict(save,name="bad.exe",src="invalid",destination="ignored"))
        event,payload=self.rows[-1]
        self.assertEqual(event,"saveImage")
        self.assertEqual(payload,dict(name="kitten.png",chinese=True,
            src="data:image/png;base64,"+base64.b64encode(self.png).decode("ascii")))
        other=self.root/"another"
        other.mkdir()
        self.app.select(other)
        self.app.handle(dict(save,path=str(other)))
        self.assertEqual(self.rows[-1],("imageSaveResult",{"status":"stale"}))

    def test_read_inventory_is_not_a_gallery_or_file_list_for_a_later_write(self):
        (self.work/"old.html").write_text("old",encoding="utf-8")
        (self.work/"result.png").write_bytes(self.png)
        self.record("build","系统","第 1 步已交给 /cx · read")
        self.record("build","Codex","old.html\nkitten.png")
        self.assertEqual([i["name"] for i in task_images(self.app.store,"build")],["kitten.png"])
        self.record("build","系统","第 2 步已交给 /cx · workspace-write")
        self.record("build","Codex","保存路径：result.png")
        self.assertEqual([i["name"] for i in task_images(self.app.store,"build")],["result.png"])
        self.assertEqual([f["name"] for f in task_files(self.app.store,"build")["files"]],["result.png"])

    def test_nested_unicode_and_quoted_names(self):
        folder=self.work/"素材 文件"
        folder.mkdir()
        (folder/"小猫 01.png").write_bytes(self.png)
        self.record("a","Codex","`素材 文件/小猫 01.png`")
        self.assertEqual(task_images(self.app.store,"a")[0]["name"],"素材 文件/小猫 01.png")
        self.record("b","Codex",r"- 保存路径：.\素材 文件\小猫 01.png")
        self.assertEqual(task_images(self.app.store,"b")[0]["name"],"素材 文件/小猫 01.png")

    def test_stale_selection_is_discarded(self):
        self.record("a","Codex","kitten.png")
        other=self.root/"second"
        other.mkdir()
        self.app.handle(dict(cmd="taskImages",path=str(other),job="a",request=4))
        self.assertIsNone(self.app.image_request)
        self.app.handle(dict(cmd="taskImages",path=str(self.work),job="a",request=5))
        self.app.image_request[-1].result(timeout=5)
        self.app.select(other)
        self.app.pulse()
        self.assertEqual(self.rows,[])

    def test_reject_external_paths_links_and_unsupported_files(self):
        (self.root/"private.png").write_bytes(self.png)
        (self.work/"fake.png").write_bytes(b"<svg onload='bad'>")
        self.record("a","Codex",r"../private.png https://example.org/kitten.png C:\kitten.png \\host\kitten.png fake.png missing.png")
        self.assertEqual(task_images(self.app.store,"a"),[])
        for path in ("../private.png","/kitten.png","C:/kitten.png","//host/file.png",
                     "kitten.png:other","NUL.png",".hidden/kitten.png"):
            with self.subTest(path=path):
                self.assertIsNone(local_image(self.work,path,1000))
        with patch("gcx.previews.stat.S_ISLNK",return_value=True):
            self.assertIsNone(local_image(self.work,"kitten.png",1000))

    def test_size_limit_and_missing_file_do_not_interfere_with_text(self):
        self.record("a","Codex","kitten.png")
        with patch("gcx.previews.MAX_BYTES",len(self.png)-1):
            self.assertEqual(task_images(self.app.store,"a"),[])
        (self.work/"kitten.png").unlink()
        self.assertEqual(task_images(self.app.store,"a"),[])
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"kitten.png")


if __name__=="__main__":
    unittest.main()
