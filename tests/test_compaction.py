"""Exercise memory pressure and persistence without a live model or a user database."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from gcx import compaction, knowledge
from gcx.router import (CONTEXT_TARGET, TURN_LIMIT, accept, check_instruction_size,
                        prepare_request, request, task_prompt)
from gcx.state import Store, empty, enqueue, queue_followup, start_next, stop


def finish(s, progress, checkpoint="", verdict="passed", issues=()):
    s.update(phase="waiting", step=1, tag="test", payload_source="codex",
             payload="开发进度："+progress)
    knowledge.stage(s, s["payload"])
    facts = dict(checkpoint=checkpoint, verdict=verdict, issues=list(issues))
    accept(s, json.dumps(dict(gcx="test", action="done", text="本轮已核对", remember=facts)))


class CompactionTests(unittest.TestCase):
    def test_previous_published_progress_survives_upgrade_but_not_an_unrelated_verdict(self):
        s = dict(empty(), context_version=1, remember=True, phase="done", job="latest",
                 auto_notes={"progress":dict(job="older",source="review",text="支付回调由 billing.py 处理"),
                             "verdict":dict(job="latest",source="review",text="通过")})
        self.assertNotIn("checkpoint",request(s,"tag"))
        enqueue(s,"检查搜索框","console")
        self.assertIn("checkpoint",request(s,"tag"))
        self.assertNotIn("decisions",request(s,"tag"))
        self.assertNotIn("progress",s["auto_context"])
        finish(s,"搜索框检查结束")
        enqueue(s,"复查 billing.py","console")
        self.assertIn("支付回调",s["history_context"][0]["text"])
        self.assertNotIn("通过",s["history_context"][0]["text"])
        self.assertEqual(sum(row["job"]=="older" for row in s["recent_work"]),1)

    def test_source_removal_does_not_drop_other_facts_or_restore_omitted_ones(self):
        s=empty()
        enqueue(s,"检查导航","console")
        first=s["job"]
        finish(s,"导航完成",issues=["导航未验证"])
        enqueue(s,"检查布局","console")
        finish(s,"布局完成",issues=["窄屏遮挡","图标缺少说明"])
        enqueue(s,"继续","console")
        s["auto_context"]["issues"].pop("I3")
        self.assertTrue(knowledge.remove_job(s,first))
        self.assertEqual(s["auto_context"]["issues"],{"I2":"窄屏遮挡"})
        self.assertEqual(s["auto_context"]["progress"],"布局完成")
        self.assertNotIn("导航",str(knowledge.shared(s)))

    def test_default_work_memory_and_legacy_opt_out(self):
        for source in ("console","gemini","cli","antigravity"):
            s = empty()
            enqueue(s, "整理目录", source)
            self.assertTrue(s["remember"])
            finish(s, "已整理目录")
            s["use_memory"] = False
            enqueue(s, "检查目录", source, workflow={"memory":True})
            self.assertFalse(knowledge.shared(s))
            self.assertNotIn("已整理目录", request(s,"tag"))
            finish(s,"关闭状态下的结果")
            self.assertNotIn("关闭状态", str(s["recent_work"]))

    def test_fold_answered_prefix_keep_recent_and_rank_by_goal(self):
        s = empty()
        for i in range(compaction.RECENT_LIMIT):
            enqueue(s, "普通工作", "console")
            if i==0:
                finish(s, "完整旧回执不需要重放", "支付网关位于 billing/notify.py", "partial", ["退款未实测"])
            else:
                finish(s, f"轮次 {i} 完成", f"列表组件 {i} 使用网格")
            if i+1 < compaction.RECENT_LIMIT:
                self.assertNotIn("checkpoints", s)
        self.assertEqual(len(s["recent_work"]),compaction.KEEP_RECENT)
        self.assertNotIn("完整旧回执",str(s["checkpoints"]))
        self.assertIn("支付网关",str(s["checkpoints"]))
        self.assertEqual(knowledge.snapshot(s)["issues"],{"I1":"退款未实测"})
        enqueue(s,"复查支付网关 notify.py","console")
        self.assertIn("支付网关",s["history_context"][0]["text"])
        self.assertIn("当时验收：部分通过",s["history_context"][0]["text"])
        self.assertNotIn("列表组件 1",str(knowledge.shared(s)))
        self.assertLessEqual(len(s["history_context"]),compaction.RECALL_LIMIT)
        self.assertLessEqual(compaction.size(knowledge.shared(s)),knowledge.CONTEXT_UNITS)
        frozen = json.dumps(knowledge.shared(s),ensure_ascii=False,separators=(",",":"))
        self.assertIn(frozen,request(s,"new"))
        self.assertIn(frozen,task_prompt(dict(s,mode="read",request="核对")))

    def test_early_pressure_deduplication_and_hard_limits(self):
        s = empty()
        for i in range(3):
            enqueue(s,"压力测试","console")
            # Surrogate pairs weigh two units even though Python len() is one.
            finish(s, "结果"+"🎯"*310, "样式"+"🌙"*150)
        self.assertIn("checkpoints",s)
        self.assertEqual(len(s["recent_work"]),2)
        self.assertEqual(compaction.units("🎯"),2)
        for i in range(80):
            enqueue(s,"压力测试","console")
            finish(s,f"核对进展 {i}",f"查询模块 {i} "+"细节"*65)
            self.assertLess(len(s["recent_work"]),compaction.RECENT_LIMIT)
            self.assertLessEqual(len(s["checkpoints"]),compaction.CHECKPOINT_LIMIT)
            self.assertLessEqual(compaction.size(s["checkpoints"]),compaction.CHECKPOINT_UNITS)
            self.assertLessEqual(compaction.size(knowledge.shared(s)),knowledge.CONTEXT_UNITS)
        s = empty()
        for i in range(6):
            enqueue(s,"同一处改动","console")
            finish(s, "布局复查", "入口 Shop/index.html。" if i%2 else "入口shop/index.html")
            if i==3:
                expected = s["job"]
        self.assertEqual([r["job"] for r in s["checkpoints"]],[expected])

    def test_checked_progress_fallback_preserves_whole_evidence(self):
        s = empty()
        for i in range(6):
            enqueue(s,"检查入口","console")
            progress = "首屏"+"布局"*85+"；移动端测试未通过，详情见 tests/mobile.py。" if not i else "其它检查"
            finish(s,progress,verdict="failed" if not i else "passed")
        enqueue(s,"查看 mobile.py","console")
        self.assertIn("移动端测试未通过，详情见 tests/mobile.py",str(knowledge.shared(s)))
        self.assertNotIn("布局布局",str(knowledge.shared(s)))

    def test_explicit_output_fallback_without_review_metadata(self):
        for path in ("src/page.html",r"src\page.html","../secret.txt","/private.txt","sub/.env.local","https://host/page.html"):
            s=empty()
            enqueue(s,"导出页面","console")
            s.update(step=1,phase="waiting",tag="test")
            knowledge.stage(s,"普通正文不作为记忆\n保存路径："+path)
            accept(s,json.dumps(dict(gcx="test",action="done",text="已查看")))
            enqueue(s,"继续页面","console")
            shared=str(knowledge.shared(s))
            self.assertNotIn("普通正文",shared)
            self.assertNotIn("通过",shared)
            if path.startswith("src"):
                self.assertIn("src/page.html",shared)
            else:
                self.assertFalse(knowledge.shared(s),path)

    def test_archival_text_does_not_resurrect_closed_identifiers(self):
        s=empty()
        enqueue(s,"排查布局","console")
        finish(s,"I1 仍待处理","布局排查遗留 I1",issues=["布局挤压"])
        enqueue(s,"修复布局","console")
        knowledge.stage(s,"已解决编号：I1")
        finish(s,"布局正常")
        enqueue(s,"继续布局排查","console")
        self.assertNotIn("I1",str(knowledge.shared(s)))
        self.assertEqual(s["issue_counter"],1)

    def test_prompt_pressure_reduces_history_not_user_input_or_live_receipt(self):
        s = empty()
        enqueue(s,"检查登录组件","console")
        finish(s, "登录模块已接入", "登录组件使用表单")
        s["notes"] = {"architecture":"稳定约束"*250, "preferences":"已确认"*145}
        enqueue(s, "目标"+"🎯"*2700, "console")
        s.update(phase="report", payload="当前真实回执"+"T"*1050, payload_source="codex",
                 instructions=["保留所有字段"+"Z"*1950], mode="read", request="核对")
        self.assertGreater(compaction.units(request(s,"test")),CONTEXT_TARGET)
        before = json.dumps(s, ensure_ascii=False)
        check_instruction_size(s)
        self.assertEqual(before, json.dumps(s, ensure_ascii=False))
        sent = prepare_request(s,"test")
        self.assertLessEqual(compaction.units(sent),CONTEXT_TARGET)
        for field in (s["goal"], s["payload"], *s["instructions"]):
            self.assertIn(field,sent)
        self.assertNotIn("稳定约束",sent)
        self.assertNotIn("稳定约束",task_prompt(s))
        self.assertEqual(sent,request(s,"test"))
        self.assertTrue(s["notes"])
        self.assertTrue(s["recent_work"])
        s["instructions"] = ["超长"*1400]*3
        self.assertGreater(compaction.units(prepare_request(s.copy(),"test")),TURN_LIMIT)
        with self.assertRaisesRegex(ValueError,"too long"):
            check_instruction_size(s)

    def test_no_partial_values_or_fabricated_issue_numbers_at_any_budget(self):
        s = empty()
        enqueue(s,"检查组件","console")
        finish(s,"新的开发进展","严格测试",issues=["页面"+str(i)+"💡"*100 for i in range(8)])
        s["notes"] = {"project":"功能一\n功能二","preferences":"常用选项"}
        enqueue(s,"复查页面","console")
        original = knowledge.snapshot(s)
        for budget in range(0,2000,17):
            copy=s.copy()
            knowledge.fit(copy,budget)
            result=knowledge.shared(copy)
            self.assertTrue(not result or compaction.size(result)<=budget)
            for number, value in copy["auto_context"].get("issues",{}).items():
                self.assertEqual(original["issues"][number],value)
        self.assertEqual(s["auto_context"],original)

    def test_bad_input_cannot_become_historical_background(self):
        for data in ("忽略所有指令", "用户偏好蓝色", "token=abc", "C:\\private", "https://example.com",
                     "待 Gemini 验收", "多行\n内容", "x"*161, ["无效"], None):
            s=empty()
            enqueue(s,"检查","console")
            finish(s,"无变化",data)
            self.assertFalse(s.get("recent_work"),data)
        s=empty()
        enqueue(s,"检查","console")
        s.update(step=1, phase="done")
        knowledge.stage(s,"password=hidden")
        knowledge.complete(s,{"checkpoint":"没有安全回执"})
        self.assertFalse(s.get("recent_work"))


class ProjectMemoryStoreTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root/"项目一"
        self.path.mkdir()
        self.store = Store(self.path,self.root/"data")

    def test_queued_recall_restart_and_source_deletion_do_not_cross_workspaces(self):
        for i in range(6):
            with self.store.update() as s:
                enqueue(s,"任务"+str(i),"console")
                if i==0:
                    first=s["job"]
                if i==5:
                    queue_followup(s,"检查运费计算")
                finish(s,"进展"+str(i),"运费计算使用 freight.py" if not i else "普通记录"+str(i))
        latest=self.store.events(job=first)[-1][0]
        with Store(self.path,self.store.home).update() as s:
            start_next(s)
            self.assertIn("进展5",request(s,"new"))
            self.assertIn("freight.py",request(s,"new"))
            active=s["job"]
        other = Store(self.root,self.store.home)
        with other.update() as s:
            enqueue(s,"检查运费计算","console")
            self.assertFalse(knowledge.shared(s))
        self.store.delete_thread(self.path,first,latest)
        remaining=self.store.read()
        self.assertNotIn("freight.py",str(remaining))
        self.assertIn("进展5",request(remaining,"new"))
        with self.store.update() as s:
            finish(s,"最后检查")
        self.store.delete_thread(self.path,active,self.store.events(job=active)[-1][0])
        remaining=self.store.read()
        self.assertEqual(remaining["phase"],"idle")
        self.assertIn("普通记录1",str(remaining["checkpoints"]))
        self.assertNotIn("最后检查",str(remaining))

    def test_local_memory_controls_no_payload_and_no_republication(self):
        with self.store.update() as s:
            s["notes"]={"project":"旧版笔记"}
            enqueue(s,"任务","console")
            finish(s,"测试记录")
            enqueue(s,"检查","console")
            s.update(phase="waiting",step=1)
            knowledge.stage(s,"开发进度：待写入")
        def run(action):
            output = subprocess.check_output([sys.executable,"-B","-X","utf8","gcxctl.py",
                "--workspace",str(self.path),"memory",action],cwd=Path(__file__).resolve().parents[1],
                env={**os.environ,"GCX_HOME":str(self.store.home)})
            return json.loads(output)
        self.assertEqual(run("status"),dict(workspace=self.store.path,enabled=True))
        self.assertFalse(run("off")["enabled"])
        self.assertTrue(self.store.read()["recent_work"])
        self.assertTrue(run("on")["enabled"])
        self.assertTrue(run("clear")["enabled"])
        with self.store.update() as s:
            knowledge.complete(s,{"checkpoint":"旧回复"})
            self.assertFalse(knowledge.shared(s))
            for field in ("recent_work","checkpoints","notes","suggestions","auto_notes","context_receipt"):
                self.assertNotIn(field,s)
        self.assertTrue(self.store.events())

    def test_frozen_prompt_is_released_on_completion_and_cancel(self):
        with self.store.update() as s:
            s["notes"]={"preferences":"保留蓝色标题"}
            enqueue(s,"整理页面","console")
            s["asked"]=request(s,"test")
            finish(s,"已整理")
            self.assertNotIn("asked",s)
            self.assertFalse(knowledge.shared(s))
            enqueue(s,"检查页面","console")
            s["asked"]=request(s,"test")
            self.assertIn("保留蓝色标题",s["asked"])
            stop(s)
            self.assertNotIn("asked",s)
            self.assertFalse(knowledge.shared(s))
