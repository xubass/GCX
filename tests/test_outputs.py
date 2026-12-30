"""Local output recovery with synthetic GCX and /cx history, no application launches."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from gcx.gui import Console
from gcx.outputs import MAX_FILES, open_output, task_files
from gcx.state import Store, enqueue, log


class Outputs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.work = self.home/"工作区 One"
        self.work.mkdir()
        env = patch.dict(os.environ,OIL_DELEGATE_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.app = Console(self.work,self.home/"db")
        self.addCleanup(self.app.close)
        self.store = self.app.store
        self.messages = []
        self.app.emit = lambda k,**d:self.messages.append((k,d))
        self.html = self.work/"pelican_bike.html"
        with self.store.update() as s:
            enqueue(s,"Make a page","console",access="task")
            self.job=s["job"]
            log(s,"Gemini · 项目修改","Create pelican_bike.html")
            log(s,"系统","第 1 步已交给 /cx · workspace-write")
            log(s,"需检查","/cx 调用失败。You’ve hit your usage limit.")
            s.update(phase="error")
        at = datetime.fromisoformat(self.store.events()[-2][1]).astimezone(timezone.utc)
        self.ts = at.timestamp()
        self.run = self.home/"runs"/(at.strftime("%Y%m%dT%H%M%S")+"-123456abcd")
        self.run.mkdir(parents=True)
        self.meta = dict(workspace=str(self.work),runner="codex",mode="workspace-write",
                         started_at=at.isoformat(),finished_at=at.isoformat(),status="failed")
        self.prompt = "用户目标：Make a page\n本步骤：Create pelican_bike.html\nother instructions"
        (self.run/"prompt.txt").write_text(self.prompt,encoding="utf8")
        self.meta_file=self.run/"result.json"
        self.meta_file.write_text(json.dumps(self.meta),encoding="utf8")
        self.journal=self.run/"events.jsonl"
        self.write(self.html,"<html><body><script>throw Error('must not execute')</script></body></html>")
        self.change(self.html)
        self.change(self.html,"update")

    def write(self,path,text):
        path.write_text(text,encoding="utf8")
        os.utime(path,(self.ts,self.ts))

    def change(self,path,kind="add",status="completed",event="item.completed"):
        with self.journal.open("a",encoding="utf8") as f:
            print(json.dumps(dict(type=event,item=dict(type="file_change",status=status,
                  changes=[dict(path=str(path),kind=kind)]))),file=f)

    def get(self):
        return task_files(self.store,self.job)

    def dispatch_program(self,plan,program):
        # Simulate the result of a local generator with no patch or saved
        # /cx report. Use the real approval, dispatch and history code.
        with self.store.update() as s:
            enqueue(s,"Build a page","console",access="task")
            self.job=s["job"]
            log(s,"Gemini · 项目修改",plan)
            s.update(phase="run",request=plan,mode="workspace-write",tag="approved",approval="approved")
        def run(*args,**kwargs):
            program()
            raise RuntimeError("You’ve hit your usage limit.")
        with patch.object(self.app.router.codex,"dispatch",side_effect=run) as delegate:
            self.app.router.run_step(self.store.read())
        delegate.assert_called_once()
        self.assertEqual(self.store.read()["phase"],"error")

    def test_program_output_survives_failed_call_and_reopen_without_report(self):
        page=self.work/"动画 作品"/"鹈鹕 (骑行).html"
        def program():
            page.parent.mkdir()
            self.write(page,"<html><body>new output</body></html>")
            self.write(page.parent/"unrelated.html","other")
        self.dispatch_program("保存为“动画 作品/鹈鹕 (骑行).html”。",program)
        reopened=Store(self.work,self.store.home)
        result=task_files(reopened,self.job)
        self.assertEqual(result["status"],"written")
        self.assertFalse(result["reviewed"])
        self.assertEqual([f["name"] for f in result["files"]],["动画 作品/鹈鹕 (骑行).html"])
        self.assertEqual(result["files"][0]["kind"],"add")
        self.assertNotIn("_outputs",self.store.read())
        self.assertFalse(any("new output" in str(event) for event in reopened.events()))
        self.write(page,"<html><body>other content</body></html>")
        self.assertEqual(self.get()["files"][0]["check"],"changed")
        page.unlink()
        self.assertEqual(self.get()["files"][0]["check"],"missing")

    def test_live_file_appears_during_dispatch_and_is_rechecked_on_change(self):
        page=self.work/"elephant_bike.html"
        views=[]
        def program():
            watch=self.app.router.live_outputs
            def sample():
                watch.next_sample=0
                self.app.snapshot()
                watch.future.result(timeout=3)
                views.append(self.app.snapshot())
            sample()
            self.write(page,"")
            sample()
            sample()
            self.write(page,"<html><body>v1</body></html>")
            sample()
            sample()
            msg=dict(path=str(self.work),job=self.job,request=17)
            self.app.handle(dict(cmd="taskFiles",**msg))
            action=dict(cmd="openOutput",action="open",index=0,**msg)
            self.app.handle(action)
            self.write(page,"<html><body>second edit</body></html>")
            self.app.handle(action)
            sample()
            sample()
            page.unlink()
            sample()
            self.write(page,"<html><body>final</body></html>")
        with patch("gcx.outputs.os.startfile",create=True) as launch:
            self.dispatch_program("保存为 elephant_bike.html。",program)
            launch.assert_called_once_with(str(page),"open")
        self.assertEqual([v["outputRevision"] for v in views],[0,0,0,0,1,0,3,0])
        self.assertTrue(all(v["expectedFile"]==page.name and v["phase"]=="running" for v in views))
        self.assertEqual([v["status"] for _,v in self.messages],["writing","opened","stale"])
        item=self.messages[0][1]["files"][0]
        self.assertNotIn("identity",item)
        self.assertEqual((item["check"],item["name"]),("pending",page.name))
        self.assertIsNone(self.app.router.live_outputs)
        self.assertNotIn("outputRevision",self.app.snapshot())
        self.assertEqual(self.get()["status"],"written")

    def test_program_does_not_claim_unchanged_or_other_files(self):
        self.dispatch_program("Create report.html and update pelican_bike.html",
                              lambda:self.write(self.work/"other.html","unrelated"))
        self.assertEqual(self.get()["status"],"failed")
        self.assertFalse(self.get()["files"])
        self.assertFalse(self.store.output_snapshots(self.job))

    def test_chinese_generation_request_does_not_need_a_space_before_the_filename(self):
        page = self.work/"骑行.html"
        self.dispatch_program("请生成骑行.html。",lambda:self.write(page,"<html><body>ok</body></html>"))
        self.assertEqual([item["name"] for item in self.get()["files"]],["骑行.html"])

    def test_unquoted_absolute_path_in_report_is_scoped_to_this_workspace(self):
        root = self.work
        page = root/"page.html"
        outside = self.home/"outside.html"
        for path in (page,outside,root/outside.name):
            self.write(path,"<html><body>ok</body></html>")
        with self.store.update() as s:
            enqueue(s,"read","console",access="read")
            log(s,"Codex",f"Read {page} and {outside}")
            self.job=s["job"]
        self.assertEqual([f["name"] for f in self.get()["files"]],["page.html"])

    def test_command_update_is_retained_only_with_its_own_history(self):
        self.dispatch_program("更新 pelican_bike.html。",lambda:self.write(self.html,"<html><body>ok</body></html>"))
        item=self.get()["files"][0]
        self.assertEqual(item["kind"],"update")
        self.assertTrue(item["open"])
        self.assertTrue(self.store.output_snapshots(self.job))
        with self.store.update() as s:
            enqueue(s,"another","console")
            for i in range(200):
                log(s,"系统",i)
        self.assertTrue(self.store.output_snapshots(self.job))
        self.assertEqual(self.get()["files"][0]["kind"],"update")
        latest=self.store.events(1,job=self.job)[0][0]
        self.store.delete_thread(self.store.path,self.job,latest)
        self.assertFalse(self.store.output_snapshots(self.job))
        self.assertFalse(self.get()["files"])

    def test_completed_change_survives_failed_exit_and_history(self):
        with self.store.update() as s:
            enqueue(s,"unrelated","console")
        result = self.get()
        self.assertEqual(result["status"],"written")
        self.assertFalse(result["reviewed"])
        self.assertEqual(len(result["files"]),1)
        item=result["files"][0]
        self.assertEqual((item["name"],item["kind"],item["open"]),("pelican_bike.html","add",True))
        self.assertEqual(task_files(self.store,"unrelated")["files"],[])
        self.assertNotIn("pelican_bike.html",str(self.store.read()))

    def test_historical_model_uses_the_original_request_after_prompt_updates(self):
        with self.store.update() as s:
            s.update(mode="workspace-write",request="Create pelican_bike.html",step=1)
        expected=dict(name="recorded-model",effort="high")
        with patch("gcx.gui.session_model",return_value=expected) as lookup:
            self.app.snapshot()
            self.app.current.model_lookup.result(timeout=3)
            self.assertEqual(lookup.call_args.kwargs["prompt"],self.prompt)
            self.assertEqual(self.app.snapshot()["events"][-1]["codexModel"],expected)

    def test_interrupted_model_follows_its_own_history_after_switching_tasks(self):
        with self.store.update() as s:
            enqueue(s,"different job","console")
            s.update(codex_model=dict(name="new-model",effort="low"))
        expected=dict(name="old-model",effort="high")
        with patch("gcx.outputs.session_model",return_value=expected) as lookup:
            self.assertEqual(self.get()["interruptedModel"],expected)
            self.assertEqual(lookup.call_args.kwargs["prompt"],self.prompt)
            self.assertNotIn("interruptedModel",task_files(self.store,s["job"]))
            lookup.assert_called_once()

    def test_failed_patch_wrong_prompt_and_wrong_project_cannot_create_a_link(self):
        self.journal.write_text("",encoding="utf8")
        self.change(self.html,status="failed")
        self.change(self.html,event="item.started")
        self.assertEqual(self.get()["status"],"failed")
        self.assertFalse(self.get()["files"])
        self.change(self.html)
        self.meta_file.write_text(json.dumps(dict(self.meta,workspace=str(self.home))),encoding="utf8")
        self.assertFalse(self.get()["files"])
        self.meta_file.write_text(json.dumps(self.meta),encoding="utf8")
        (self.run/"prompt.txt").write_text("different job\n",encoding="utf8")
        self.assertFalse(self.get()["files"])

    def test_only_metadata_is_used_for_output_links(self):
        for text in ("<html><body>","<html><body><script>const = 4</script></body></html>"):
            self.write(self.html,text)
            with patch("subprocess.run",side_effect=AssertionError("GCX must not run local tests")):
                result=self.get()
            self.assertEqual(result["status"],"written")
            self.assertEqual(result["files"][0]["check"],"exists")
        self.write(self.html,"")
        self.assertEqual(self.get()["files"][0]["check"],"empty")
        os.utime(self.html,(self.ts+4,self.ts+4))
        self.assertEqual(self.get()["files"][0]["check"],"changed")
        self.html.unlink()
        self.assertEqual(self.get()["files"][0]["check"],"missing")
        self.change(self.html,"delete")
        self.assertFalse(self.get()["files"])

    def test_paths_and_extensions_are_scoped_to_project(self):
        for name in ("../outside.html","bad.exe","bad.lnk","bad.ps1",".private.html"):
            f=self.work/name
            self.write(f,"abc")
            self.change(f)
        for name in ("//example/share/test.html","NUL.html","bad.txt:stream.html",r"\\?\D:\foo.html"):
            self.change(name)
        self.assertEqual([f["name"] for f in self.get()["files"]],[self.html.name])
        with patch("gcx.previews.stat.S_ISLNK",return_value=True):
            self.assertFalse(self.get()["files"])

    def test_controller_never_accepts_a_destination_from_renderer(self):
        message=dict(path=str(self.work),job=self.job,request=7)
        self.app.handle(dict(cmd="taskFiles",**message))
        self.app.file_request[-1].result(timeout=6)
        self.app.pulse()
        kind,view=self.messages[-1]
        self.assertEqual(kind,"taskFiles")
        self.assertEqual(view["limit"],MAX_FILES)
        self.assertNotIn("identity",view["files"][0])
        request=dict(cmd="openOutput",action="open",index=0,**message)
        with patch("gcx.outputs.os.startfile",create=True) as launch:
            for bad in (dict(index=-1),dict(index=False),dict(job="other"),dict(path="elsewhere"),
                        dict(request=8),dict(action="run")):
                self.app.handle(dict(request,**bad))
                self.assertEqual(self.messages[-1][1]["status"],"stale")
            launch.assert_not_called()
            self.app.handle(dict(request,name="bad.exe",href="https://example.invalid",target="other"))
            launch.assert_called_once_with(str(self.html),"open")
            self.app.handle(dict(request,action="folder"))
            launch.assert_called_with(str(self.work))
            self.write(self.html,"replaced")
            self.app.handle(request)
            self.assertEqual(self.messages[-1][1]["status"],"stale")
            self.assertEqual(launch.call_count,2)
            self.app.select(self.home)
            self.assertIsNone(self.app.file_page)

    def test_report_links_without_false_generation_or_acceptance(self):
        folder=self.work/"含空格 目录"
        folder.mkdir()
        output=folder/"示例 1.json"
        self.write(output,'{"ok":true}')
        with self.store.update() as s:
            log(s,"Codex","[文件](含空格 目录/示例 1.json)\n保存路径：.\\含空格 目录\\示例 1.json")
            log(s,"Gemini · 结论","Complete")
            s.update(phase="done")
        self.assertEqual(self.get()["status"],"reviewed")
        self.assertEqual([f["check"] for f in self.get()["files"]],["exists","exists"])
        with self.store.update() as s:
            enqueue(s,"read","console",access="read")
            log(s,"Codex","Check \x60pelican_bike.html\x60.")
            other=s["job"]
        result=task_files(self.store,other)
        self.assertEqual(result["status"],"reference")
        self.assertFalse(result["reviewed"])

    def test_scripting_file_only_allows_opening_containing_folder(self):
        script=self.work/"code.js"
        self.write(script,"not executed")
        self.change(script)
        item=self.get()["files"][-1]
        self.assertEqual(self.get()["status"],"written")
        self.assertFalse(item["open"])
        with patch("gcx.outputs.os.startfile",create=True) as launch:
            self.assertEqual(open_output(self.work,item,False),"blocked")
            launch.assert_not_called()
