"""Regression tests for short reviews displacing an accepted project handoff."""
import copy
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from gcx import compaction, knowledge
from gcx.router import accept, request, task_prompt
from gcx.state import Store, empty, enqueue


def finish(s, body, *, mode="read", **facts):
    s.update(mode=mode, phase="waiting", payload_source="codex", step=1, tag="tag", payload=body)
    knowledge.stage(s,body)
    accept(s,json.dumps(dict(gcx="tag",action="done",text="已核实",remember=facts)))


def build():
    s = empty()
    enqueue(s,"创建工作台","console")
    finish(s,"项目现状：入口 ui/index.html，离线运行\n开发进度：已完成 I1–I3，窄屏双栏交互验收通过。",
           mode="workspace-write",kind="project",verdict="passed")
    return s


def saved(state):
    return {k:copy.deepcopy(state.get(k)) for k in ("auto_notes","notebook_version",*knowledge.WORK_HISTORY)}


class RetentionTests(unittest.TestCase):
    def test_low_value_change_stays_recent_and_high_value_checkpoint_is_admitted(self):
        s = empty()
        for i in range(6):
            enqueue(s, "调整按钮", "console")
            finish(s, "开发进度：按钮颜色已调整", kind="change",
                   checkpoint="按钮颜色改成蓝色", verdict="passed", mode="workspace-write")
        self.assertNotIn("按钮颜色改成蓝色", str(s.get("checkpoints", [])))
        self.assertTrue(any(row.get("checkpointable") is False for row in s.get("recent_work", [])))

        s = empty()
        for i in range(6):
            enqueue(s, "维护备份", "console")
            finish(s, "开发进度：已完成备份保护", kind="change",
                   checkpoint="备份必须在完整性校验通过后才能轮换旧快照",
                   verdict="passed", mode="workspace-write")
        self.assertIn("完整性校验", str(s.get("checkpoints", [])))

    def test_none_kind_does_not_create_a_checkpoint(self):
        s = build()
        enqueue(s, "重复检查", "console")
        finish(s, "重复检查", kind="none",
               checkpoint="备份必须在完整性校验通过后才能轮换旧快照", verdict="passed")
        self.assertNotIn("完整性校验", str(s.get("recent_work", [])))
        self.assertNotIn("完整性校验", str(s.get("checkpoints", [])))

    def test_no_growth_after_reworded_audits_and_false_scope_claims(self):
        s = build()
        original = saved(s)
        units = set()
        for i in range(100):
            enqueue(s,"继续上次工作","console",access="read" if i%2 else "ask")
            background = knowledge.shared(s)
            units.add(compaction.size(background))
            self.assertIn("窄屏双栏",str(background))
            self.assertIn("ui/index.html",str(background))
            self.assertNotIn("历史线索（需复核）",background)
            finish(s,f"项目现状：一个按钮\n开发进度：第{i}次核实按钮",
                   checkpoint="重新确认按钮未改变",verdict="unverified",
                   kind=["none","change","project",None][i%4])
        self.assertEqual(len(units),1)
        self.assertEqual(saved(s),original)

    def test_new_finding_and_real_issues_survive_without_changing_verified_baseline(self):
        s = build()
        initial = knowledge.snapshot(s)
        for i in range(12):
            enqueue(s,"复查","console",access="read")
            finish(s,"项目现状：局部核对\n未解决问题：窄屏导出有遮挡",kind="finding",
                   checkpoint=f"第{i}次核实，导出在 src/save.py 中写入 CSV 文件。",verdict="partial")
        self.assertEqual(len(s["recent_work"]),2)
        self.assertEqual(s["issue_counter"],1)
        enqueue(s,"继续导出","console",access="read")
        self.assertIn("src/save.py",str(knowledge.shared(s)))
        self.assertEqual(s["auto_context"]["issues"],{"I1":"窄屏导出有遮挡"})
        finish(s,"已解决编号：I1",kind="none",verdict="passed")
        self.assertEqual(knowledge.snapshot(s),initial)

    def test_recall_and_priority_under_archive_pressure(self):
        s=build()
        source=s["job"]
        for i in range(1000):
            compaction.record(s,"",f"第{i}次检查，分页控件最多展示 8 条结果。","通过",job=str(i))
        self.assertLessEqual(len(s["checkpoints"]),2)
        for i in range(32):
            compaction.record(s,"",f"查看第 {i} 个控件","通过",job="inspection"+str(i))
        retained=next(row for row in s["checkpoints"] if row["job"]==source)
        self.assertIn("窄屏双栏",retained["checkpoint"])
        self.assertNotIn("I1",retained["checkpoint"])
        self.assertLessEqual(compaction.size(s["checkpoints"]),compaction.CHECKPOINT_UNITS)
        self.assertLessEqual(len(s["checkpoints"]),compaction.CHECKPOINT_LIMIT)
        self.assertTrue(knowledge.remove_job(s,source))
        self.assertNotIn("窄屏双栏",str(saved(s)))

    def test_local_changes_preserve_entry_and_new_architecture_supersedes_it(self):
        s=build()
        enqueue(s,"新增分页","console")
        s["mode"]="workspace-write"
        knowledge.stage(s,"项目现状：分页逻辑在 pager.js\n开发进度：已接入分页")
        finish(s,"开发进度：仅作抽查",kind="change",verdict="passed")
        self.assertEqual(knowledge.snapshot(s)["progress"],"已接入分页")
        self.assertIn("ui/index.html",knowledge.snapshot(s)["project"])
        enqueue(s,"换入口","console")
        finish(s,"项目现状：入口已迁至 ui/home.html\n开发进度：迁移完成",mode="workspace-write",
               kind="project",verdict="passed")
        self.assertEqual(knowledge.snapshot(s)["project"],"入口已迁至 ui/home.html")

    def test_critical_differences_are_not_deduplicated(self):
        for a,b in (("已通过","未通过"),("5 条","6 条"),("old.py","new.py"),("开启","关闭"),
                    ("v2","v3"),("有库存","无库存"),("仍失败","已通过")):
            start="在所有设备上复查分页组件的状态，桌面和窄屏都记录了结果："
            self.assertFalse(compaction.equivalent(start+a,start+b))
        self.assertTrue(compaction.equivalent("第3次复查，文件位于 ui/header.js","核实文件在 ui/header.js"))

    def test_layer_budgets_and_same_background_on_both_adapters(self):
        s=build()
        s["notes"]={"architecture":"架构"*490,"preferences":"偏好"*270}
        for i in range(10):
            compaction.record(s,"",f"检索组件 {i} "+"提示"*70,"通过",job=str(i))
        enqueue(s,"继续检索组件","console")
        shared=knowledge.shared(s)
        self.assertLessEqual(compaction.size(shared),2400)
        self.assertLessEqual(compaction.size(shared.get("历史线索（需复核）",[])),800)
        text=json.dumps(shared,ensure_ascii=False,separators=(",",":"))
        self.assertIn(text,request(s,"t"))
        self.assertIn(text,task_prompt(dict(s,request="继续",mode="read")))
        self.assertNotIn("kind 选",request(dict(s,context_version=2),"t"))
        self.assertIn("kind 选",request(s,"t"))


class UpgradeTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root=Path(tmp.name)
        self.store=Store(root,root/"state")
        self.folder=self.store.home/"backups"/"20260101-010101-01234567"
        self.folder.mkdir(parents=True)
        old=build()
        self.previous=old["job"]
        old.update(context_version=1,chat="https://example.org/app/demo",notebook_version=5)
        old.pop("recent_work",None)
        with self.store.update() as s:
            s.update(old)
        with closing(self.store.connect()) as cx, closing(sqlite3.connect(self.folder/self.store.db.name)) as dest:
            cx.backup(dest)
        with self.store.update() as s:
            enqueue(s,"核实状态","console",access="read")
            s["context_version"]=2
            s.pop("recent_work",None)
            finish(s,"项目现状：局部检查\n开发进度：查验按钮完成",verdict="passed")
        self.assertEqual(self.store.read()["notebook_version"],6)

    def test_migrates_adjacent_verified_baseline_once_without_replaying_events(self):
        before=self.store.events()
        with self.store.update() as s:
            self.assertEqual(s["context_version"],3)
            self.assertEqual(s["auto_notes"]["progress"]["job"],self.previous)
            self.assertEqual(s["notebook_version"],7)
            self.assertIn("按钮",str(s["recent_work"]))
        self.assertEqual(before,self.store.events())
        with self.store.update() as s:
            enqueue(s,"接着上次","console",access="read")
            self.assertIn("窄屏双栏",request(s,"new"))
            self.assertEqual(s["notebook_version"],7)
            finish(s,"重复检查",kind="none")
        latest=self.store.events(job=self.previous)[-1][0]
        self.store.delete_thread(self.store.path,self.previous,latest)
        self.assertNotIn("窄屏双栏",str(saved(self.store.read())))

    def test_do_not_restore_after_clear_deletion_opt_out_or_rebinding(self):
        from gcx import memory_upgrade
        original=self.store.read()
        with closing(self.store.connect()) as db:
            for change in (dict(notebook_version=7),dict(chat="https://example.org/app/b"),
                           dict(use_memory=False),dict(remember=False),dict(permission="task"),
                           dict(phase="waiting"),dict(auto_notes={}),dict(issue_counter=9)):
                s=dict(original,**change)
                memory_upgrade.upgrade(self.store,db,s)
                self.assertNotIn("窄屏双栏",str(saved(s)))
            db.execute("DELETE FROM events WHERE job=?",(self.previous,))
            memory_upgrade.upgrade(self.store,db,original)
            self.assertNotIn("窄屏双栏",str(saved(original)))

    def test_corrupt_snapshot_is_optional(self):
        (self.folder/self.store.db.name).write_bytes(b"not a database")
        with self.store.update() as s:
            enqueue(s,"继续工作","console")
            self.assertNotIn("窄屏双栏",str(knowledge.shared(s)))
