"""Local protocol and GUI checks. Never upload files or run the production desktop."""
from __future__ import annotations

import base64
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from gcx import adapters, knowledge, vision
from gcx.gui import Console
from gcx.router import (can_submit_report, interpret, pending_report_draft, request,
                        submit_report, task_prompt)
from gcx.state import Store


class Collaboration(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        self.work=self.root/"项目"
        self.work.mkdir()
        self.app=Console(self.work,self.root/"state")
        self.addCleanup(self.app.close)
        self.sent=[]
        self.app.emit=lambda kind,**kwargs:self.sent.append((kind,kwargs))
        self.store=self.app.store
        self.router=self.app.router
        self.router.desktop=Mock()
        self.router.codex=Mock()
        self.screen=dict(chat="https://gemini.google.com/app/sample",taskMode=True,last="last",title="Sample",
                         busy=False,draft=False,question="previous",response="previous")
        self.router.desktop.read.side_effect=lambda _:self.screen.copy()
        self.router.bind(self.screen)
        data=io.BytesIO()
        Image.new("RGBA",(75,64),(170,100,75,128)).save(data,"PNG")
        self.png=data.getvalue()
        self.image="data:image/png;base64,"+base64.b64encode(self.png).decode()

    def action(self,cmd,**extra):
        state=self.store.read()
        args={k:state.get(k) for k in ("job","phase","tag","step")}
        self.app.handle(dict(args,cmd=cmd,path=self.store.path,**extra))

    def response(self,action,text="step",**fields):
        s=self.store.read()
        self.assertEqual(s["phase"],"waiting")
        reply=json.dumps(dict(gcx=s["tag"],action=action,text=text,**fields),ensure_ascii=False)
        self.screen.update(last="new"+s["tag"],question=s["asked"],response=reply)
        self.router.tick()
        self.router.tick()
        return self.store.read()

    def test_standard_recommends_and_revises_without_forcing_a_design_round(self):
        self.action("submit",text="做一个任务面板",collaborate=True)
        self.router.tick()
        first=self.store.read()["asked"]
        self.assertIn("标准协作",first)
        self.assertIn("推荐做法",first)
        self.assertNotIn("仅当关键决策",first)
        self.response("ask","推荐 A 全部项目，也可 B 当前项目。",proposal=True)
        self.assertTrue(self.app.snapshot()["proposal"])
        self.action("reply",text="B 有什么好处？不要新窗口")
        self.router.tick()
        discussed=self.store.read()["asked"]
        self.assertIn("尚未定案",discussed)
        self.assertIn("不要新窗口",discussed)
        self.assertIn("A 全部项目",discussed)
        self.response("ask","B 的干扰少，建议显示当前项目，可选平铺。",proposal=True)
        self.action("reply",text="按 B 做，保留搜索框",confirmPlan=True)
        self.router.tick()
        self.assertIn("用户已定案",self.store.read()["asked"])
        s=self.response("edit","改面板",plan=["当前项目内保留搜索框"],checks=["不新增窗口"])
        self.assertEqual((s["phase"],s["step"]),("approve",0))
        prompt=task_prompt(s)
        for expected in ("不要新窗口","按 B 做，保留搜索框","当前项目内保留搜索框","不新增窗口"):
            self.assertIn(expected,prompt)
        self.assertNotIn("A 全部项目",prompt)
        self.action("cancel")
        self.action("submit",text="按钮改成下载",collaborate=True)
        self.router.tick()
        self.assertNotIn("保留搜索框",self.store.read()["asked"])
        self.assertEqual(self.response("edit","改按钮",plan=["改文字"],checks=["显示下载"])["phase"],"approve")

    def written(self, report="已实现，浏览器交互未验证"):
        self.action("submit", text="创建静态页面", execution={"strategy":"standard"}, permission="task")
        self.router.tick()
        self.response("edit","创建首页", plan=["仅改首页"],checks=["首页可打开"])
        self.router.codex.dispatch.return_value=dict(codex_response=report, codex_session_id="same")
        self.router.tick()
        self.router.tick()
        return self.store.read()

    def malformed(self, action="edit", tag=None, end="}"):
        s=self.store.read()
        # The real maintenance-page regression lost JSON escapes in the
        # accessibility tree. GCX must never infer an executable instruction.
        reply='{"gcx":"%s","action":"%s","text":"使用<meta charset="UTF-8">"%s' % (
            tag or s["tag"],action,end)
        self.screen.update(last="new"+s["tag"],question=s["asked"],response=reply)
        with patch("gcx.router.REPLY_GRACE",0):
            self.router.tick()
            self.router.tick()
        return self.store.read()

    def test_single_write_and_bounded_gemini_review_even_if_it_requests_another_check(self):
        s=self.written()
        self.assertIn("只返回 done",s["asked"])
        self.assertNotIn("read|edit",s["asked"])
        self.assertIn("同一次写入任务",self.router.desktop.send.call_args_list[0].args[2])
        self.assertNotIn("过程中不测试",self.router.desktop.send.call_args_list[0].args[2])
        prompt=self.router.codex.dispatch.call_args.args[1]
        self.assertIn("忽略 Gemini 步骤",prompt)
        self.assertIn("实施缺口",prompt)
        self.assertEqual(prompt.count("只做一次集中检查"),1)
        blocked=self.response("read","再次检查语法和浏览器")
        self.assertEqual((blocked["phase"],blocked["step"]),("report",1))
        self.assertEqual(blocked["payload"],s["payload"])
        self.router.tick()
        correction=self.store.read()
        self.assertIn('action 必须为 "done"',correction["asked"])
        self.assertNotIn(s["payload"],correction["asked"])
        self.assertEqual(self.response("done","实现完成，浏览器未验证")["phase"],"done")
        self.router.codex.dispatch.assert_called_once()

    def test_repeated_review_request_stops_without_overwriting_receipt(self):
        original=self.written()
        self.response("edit","再验一遍")
        self.router.tick()
        s=self.response("read","我还要验收")
        self.assertEqual(s["phase"],"error")
        self.assertIn("拦截重复验收",s["detail"])
        self.assertEqual(s["payload"],original["payload"])
        self.router.codex.dispatch.assert_called_once()

    def test_real_implementation_gap_can_be_addressed_within_existing_permissions(self):
        s=self.written("已生成页面\n实施缺口：导航点击后错误跳转，需要修复。")
        self.assertNotIn("只返回 done",s["asked"])
        s=self.response("edit","修复导航跳转")
        self.assertEqual((s["phase"],s["step"]),("run",1))
        self.assertEqual(s["approval"],s["tag"])

    def test_changed_brief_is_not_swallowed_by_final_review(self):
        self.written()
        self.action("steer",text="新增打印按钮")
        s=self.response("done","已完成早先需求")
        self.assertEqual(s["phase"],"report")
        with patch("gcx.state.time.time",return_value=s["instruction_after"]):
            self.router.tick()
        self.assertIn("新增打印按钮",self.store.read()["asked"])
        s=self.response("edit","新增打印按钮",plan=["加按钮"],checks=["可打印"])
        self.assertEqual(s["phase"],"run")

    def test_format_correction_once_preserves_approval_and_never_echoes_broken_content(self):
        self.action("submit",text="创建维护页",collaborate=True)
        self.router.tick()
        before=self.store.read()
        self.assertIn("按 JSON 转义",before["asked"])
        correction=self.malformed()
        self.assertEqual(correction["phase"],"report")
        self.assertNotIn("approval",correction)
        self.router.tick()
        s=self.store.read()
        self.assertNotEqual(before["tag"],s["tag"])
        self.assertIn("重新序列化",s["asked"])
        self.assertNotIn("charset",s["asked"])
        self.assertNotIn(before["goal"],s["asked"])
        step=self.response("edit","创建维护页",plan=["静态页面"],checks=["标题正确"])
        self.assertEqual((step["phase"],step["step"]),("approve",0))
        self.assertNotIn("reply_fix",step)
        self.router.codex.dispatch.assert_not_called()

    def test_format_correction_is_not_consent_and_cannot_change_action(self):
        self.action("submit",text="做面板",execution={"strategy":"deep"},permission="task")
        self.router.tick()
        self.malformed("ask")
        self.router.tick()
        bad=self.response("edit","写入",plan=["越过确认"],checks=["修改"])
        self.assertEqual(bad["phase"],"error")
        self.assertIn("格式无效",bad["detail"])
        self.assertEqual(self.router.desktop.send.call_count,2)
        self.router.codex.dispatch.assert_not_called()

    def test_repeated_or_wrong_turn_format_errors_do_not_loop(self):
        self.action("submit",text="做面板",collaborate=True)
        self.router.tick()
        self.malformed()
        self.router.tick()
        s=self.malformed()
        self.assertEqual(s["phase"],"error")
        self.assertIn("格式无效",s["detail"])
        self.assertNotIn("超时",s["detail"])
        self.assertTrue(self.app.snapshot()["canRecheck"])
        self.action("recheck")
        with patch("gcx.router.REPLY_GRACE",0):
            self.router.tick()
            self.router.tick()
        self.assertEqual(self.router.desktop.send.call_count,2)
        self.action("submit",text="新任务",collaborate=True)
        self.router.tick()
        self.assertNotIn("reply_fix",self.store.read())
        s=self.malformed(tag='0'*16)
        self.assertEqual(s["phase"],"error")
        self.assertEqual(self.router.desktop.send.call_count,3)
        self.router.codex.dispatch.assert_not_called()

    def test_malformed_final_review_uses_a_fresh_done_only_turn_without_redispatch(self):
        self.written()
        self.assertEqual(self.malformed("done")["phase"],"report")
        self.router.tick()
        s=self.response("done","已实现，未验证")
        self.assertEqual(s["phase"],"done")
        self.router.codex.dispatch.assert_called_once()

    def test_correction_does_not_follow_another_chat_turn_or_accept_duplicate_keys(self):
        self.action("submit",text="做面板",collaborate=True)
        self.router.tick()
        self.malformed()
        self.screen.update(last="different",question="another user message")
        with self.assertRaises(RuntimeError):
            self.router.tick()
        self.router.desktop.send.assert_called_once()
        self.router.codex.dispatch.assert_not_called()
        with self.assertRaises(ValueError):
            interpret('{"gcx":"t","action":"ask","action":"edit","text":"ok"}',"t")

    def test_deep_read_discuss_confirm_execute_and_review_the_same_choice(self):
        self.action("submit",text="管理多个项目",collaborate=True,model="Helium",permission="task",
                    execution=dict(strategy="deep",effort="high"))
        self.router.tick()
        self.assertIn("2 至 3 种",self.store.read()["asked"])
        self.assertIn("不可缺少的实现细节",self.store.read()["asked"])
        self.assertIn("各方案保持相同功能范围",self.store.read()["asked"])
        self.assertIn("示例展示",self.store.read()["asked"])
        read=self.response("read","查现有列表",plan=["临时调查"],checks=["调查回执"])
        self.assertEqual(read["phase"],"run")
        self.assertNotIn("plan",read)
        self.router.codex.dispatch.return_value=dict(codex_response="可以复用列表",codex_session_id="test")
        self.router.tick()
        self.assertIn("只调查",self.router.codex.dispatch.call_args.args[1])
        self.router.tick()
        self.assertIn("深度协作",self.store.read()["asked"])
        q=self.response("ask","A 时间线，B 复用列表，推荐 B。")
        self.assertEqual(q["phase"],"question")
        self.assertTrue(q["proposal"])
        self.action("reply",text="B 能加等待项吗？")
        self.router.tick()
        self.assertIn("先回答用户疑问",self.store.read()["asked"])
        self.assertIn("可选扩展",self.store.read()["asked"])
        self.assertIn("上次提案是候选",self.store.read()["asked"])
        self.assertNotIn("各方案保持相同功能范围",self.store.read()["asked"])
        self.response("ask","能，建议项目列表加等待项。",proposal=True)
        with self.assertRaises(ValueError):
            self.action("reply",tag=q["tag"],text="stale",confirmPlan=True)
        self.action("reply",text="选 B，加入等待项，不要弹窗",confirmPlan=True)
        restored=Store(self.work,self.store.home).read()
        self.assertEqual(restored["discussion"]["stage"],"confirmed")
        self.assertNotIn("approval",restored)
        self.router.tick()
        self.assertNotIn("2 至 3 种",self.store.read()["asked"])
        self.assertIn("不代表接受额外功能",self.store.read()["asked"])
        s=self.response("edit","按项目展示等待项",plan=["复用项目列表"],checks=["点击等待项原地打开"])
        self.assertEqual(s["phase"],"run")
        self.router.codex.dispatch.return_value=dict(codex_response="已实现列表并验证点击行为")
        self.router.tick()
        called=self.router.codex.dispatch.call_args
        self.assertEqual((called.args[0],called.kwargs["effort"],called.kwargs["session"]),("workspace-write","high","test"))
        self.assertIn("不要弹窗",called.args[1])
        self.assertIn("失败场景",called.args[1])
        self.assertIn("不得擅加",called.args[1])
        self.router.tick()
        review=self.store.read()["asked"]
        for term in ("逐条验收","不要弹窗","点击等待项原地打开","剩余风险"):
            self.assertIn(term,review)
        self.assertNotIn("2 至 3 种",review)
        self.assertEqual(self.response("done","已完成")["phase"],"done")
        self.assertEqual(self.router.codex.dispatch.call_count,2)
        self.assertTrue(all(c.kwargs["model"]=="Helium" for c in self.router.desktop.send.call_args_list))

    def test_deep_blocks_direct_edits_and_discussion_is_not_consent(self):
        self.action("submit",text="做个首页",execution={"strategy":"deep"},permission="task")
        edit=dict(plan=["做首页"],checks=["能打开"])
        self.router.tick()
        first=self.response("edit",**edit)
        self.assertEqual(first["phase"],"report")
        self.assertNotIn("approval",first)
        self.router.tick()
        self.assertIn("跳过了方案讨论",self.store.read()["asked"])
        second=self.response("edit",**edit)
        self.assertEqual(second["phase"],"question")
        self.assertTrue(second["proposal"])
        self.assertIn("能打开",second["request"])
        self.action("reply",text="为什么这样做？")
        self.router.tick()
        self.assertEqual(self.response("edit",**edit)["phase"],"report")
        self.router.tick()
        self.response("ask","建议做单页。",proposal=True)
        self.action("reply",text="就这样做",confirmPlan=True)
        self.router.tick()
        self.assertEqual(self.response("edit")["phase"],"report")
        self.router.tick()
        self.assertEqual(self.response("edit",**edit)["phase"],"run")
        self.action("steer",text="改为商品详情页")
        s=self.store.read()
        self.assertEqual(s["discussion"]["stage"],"open")
        self.assertNotIn("approval",s)
        self.assertNotIn("plan",s)
        self.router.codex.dispatch.assert_not_called()

    def test_deep_clarification_is_not_a_proposal_and_planning_can_finish(self):
        self.action("submit",text="先做规划",collaborate=True,execution={"strategy":"deep"})
        self.router.tick()
        self.response("ask","主要给谁用？",proposal=False)
        self.assertFalse(self.app.snapshot()["proposal"])
        with self.assertRaises(ValueError):
            self.action("reply",text="同意",confirmPlan=True)
        self.action("reply",text="内部使用，先给建议")
        self.router.tick()
        self.assertIn("内部使用",self.store.read()["asked"])
        self.assertEqual(self.response("done","以下是方案")["phase"],"done")
        self.router.codex.dispatch.assert_not_called()
        for obj in (dict(action="ask",proposal="yes"),dict(action="edit",proposal=True),dict(action="done",proposal=False)):
            with self.assertRaises(ValueError):
                interpret(json.dumps(dict(gcx="x",text="test",**obj)),"x")

    def test_decisions_and_followup_instructions_keep_their_order_after_restart(self):
        self.action("submit",text="做个项目列表",execution={"strategy":"deep"})
        self.router.tick()
        self.response("ask","A 两列，B 三列，建议 B。",proposal=True)
        self.action("reply",text="用三列",confirmPlan=True)
        self.router.tick()
        self.assertEqual(self.response("edit",plan=["排版"],checks=["列表可见"])["phase"],"approve")
        self.action("steer",text="改用两列")
        s=self.store.read()
        with patch("gcx.state.time.time",return_value=s["instruction_after"]):
            self.router.tick()
        question=self.response("ask","建议宽屏两列，窄屏一列。",proposal=True)
        self.router.recover()
        reopened=Store(self.work,self.store.home)
        self.assertEqual(reopened.read()["request"],question["request"])
        self.assertEqual(reopened.status()["proposal_tag"],question["tag"])
        self.action("reply",text="同意，手机单列",confirmPlan=True)
        self.router.tick()
        proposed=self.store.read()["asked"]
        final=self.response("edit","按新布局开发",plan=["宽屏并排窄屏堆叠"],checks=["390px 宽只有一栏"])
        self.assertEqual(final["phase"],"approve")
        for msg in (proposed,task_prompt(final)):
            self.assertLess(msg.index("用三列"),msg.index("改用两列"))
            self.assertLess(msg.index("改用两列"),msg.index("同意，手机单列"))
            self.assertEqual(msg.count("改用两列"),1)
        self.router.codex.dispatch.assert_not_called()

    def test_long_reply_does_not_discard_the_open_proposal(self):
        self.action("submit",text="做个面板",execution={"strategy":"deep"})
        self.router.tick()
        self.response("ask","采用哪种方向？",proposal=True)
        before=self.store.read()
        with self.assertRaisesRegex(ValueError,"too long"):
            self.action("reply",text="\x01"*2800,confirmPlan=True)
        self.assertEqual(before,self.store.read())
        self.action("reply",text="采用 B",confirmPlan=True)
        self.assertEqual(self.store.read()["discussion"]["stage"],"confirmed")

    def test_plan_feedback_preserves_a_saved_review(self):
        self.action("submit",text="做首页",permission="task",execution={"strategy":"deep"})
        self.router.tick()
        self.response("ask","A 或 B？",proposal=True)
        self.action("reply",text="A，保留导航",confirmPlan=True)
        self.router.tick()
        self.response("edit","实现首页",plan=["保留导航"],checks=["导航可用"])
        self.router.codex.dispatch.return_value=dict(codex_response="导航可用",codex_session_id="test")
        self.router.tick()
        self.router.desktop.send.side_effect=adapters.NotSubmitted(
            "Gemini could not open in the background. Nothing was sent.")
        self.router.tick()
        s=self.store.read()
        self.assertTrue(can_submit_report(s))
        old=dict(s,asked=request(dict(s,phase="report"),s["tag"],legacy=True))
        self.assertNotEqual(s["asked"],old["asked"])
        self.assertTrue(can_submit_report(old))
        self.assertFalse(can_submit_report(dict(old,payload="changed")))
        submit_report(old,old["job"],old["tag"])
        self.assertEqual(pending_report_draft(old),old["asked"])
        submit_report(s,s["job"],s["tag"])
        self.assertEqual(pending_report_draft(s),s["asked"])
        self.assertIn("保留导航",s["asked"])

    def test_only_user_can_confirm_and_dispatch_checks_the_gate_again(self):
        self.action("submit",text="开发项目",permission="task",execution={"strategy":"deep"})
        self.router.tick()
        self.response("ask","比较两个选择",proposal=True)
        for invalid in (1,"yes",{}):
            with self.assertRaises(ValueError):
                self.action("reply",text="A",confirmPlan=invalid)
        with self.store.update() as s:
            s.update(phase="run",approval=s["tag"],mode="workspace-write")
        self.assertEqual(self.router.run_step(self.store.read()),"已停止")
        self.router.codex.dispatch.assert_not_called()
        self.assertEqual(self.store.read()["step"],0)

    def test_old_pending_note_reconciles_only_from_exact_archived_turn_without_replay(self):
        report="项目现状：入口 shop/index.html\n开发进度：源码修改完成，待Gemini验收。\n未解决问题：首屏待验证"
        summary="最终验收结论：未通过（未实测）"
        with self.store.update() as s:
            s.update(job="old",phase="done",tag="abc",asked="[GCX/abc] saved",step=1,remember=True,
                     payload_source="codex",payload=report,summary=summary,notebook_version=3,
                     auto_notes={k:dict(text=t,job="old",source="report",at="earlier") for k,t in
                        (("project","入口 shop/index.html"),("progress","源码修改完成，待Gemini验收。"))})
        reply=dict(gcx="abc",action="done",text=summary,remember=dict(progress="未通过，待实测",project="其他",
                   issues=["静态检查中止"],decisions="旧提议"))
        self.screen.update(question="[GCX/abc] saved",response=json.dumps(reply))
        for field,value in (("question","unrelated"),("response",json.dumps(dict(reply,text="不同结论"))),
                            ("response",json.dumps(dict(reply,gcx="old"))),("draft",True)):
            with patch.dict(self.screen,{field:value}):
                self.router.tick()
            self.assertEqual(self.store.read()["notebook_version"],3)
        self.router.tick()
        self.router.tick()
        s=self.store.read()
        self.assertEqual((s["notebook_version"],s["phase"],s["step"]),(4,"done",1))
        self.assertEqual(knowledge.snapshot(s),dict(project="入口 shop/index.html",progress="未通过，待实测",
                                                    verdict="未通过",issues={"I1":"静态检查中止"}))
        self.assertFalse(s.get("suggestions"))
        with self.store.update() as s:
            s.pop("auto_notes")
        self.router.tick()
        self.assertFalse(knowledge.snapshot(self.store.read()))
        self.router.codex.dispatch.assert_not_called()
        self.router.desktop.send.assert_not_called()

    def test_plan_is_required_for_writes_and_respects_approval(self):
        self.action("submit",text="实现首页",collaborate=True)
        self.router.tick()
        self.assertIn("自主规划",self.store.read()["asked"])
        s=self.response("edit")
        self.assertEqual((s["phase"],s["step"]),("report",0))
        self.router.tick()
        s=self.response("edit",plan=["复用页头","完成首屏"],checks=["宽度390无水平滚动"])
        self.assertEqual(s["phase"],"approve")
        self.assertIn("宽度390无水平滚动",task_prompt(s))
        self.router.codex.dispatch.assert_not_called()
        self.action("steer",text="只做页头")
        self.assertNotIn("plan",self.store.read())
        deadline=self.store.read()["instruction_after"]
        with patch("gcx.state.time.time",return_value=deadline-1):
            self.router.tick()
            self.assertEqual(self.store.read()["phase"],"report")
        with patch("gcx.state.time.time",return_value=deadline):
            self.router.tick()
        self.assertNotIn("instruction_after",self.store.read())
        self.response("edit")
        self.router.tick()
        self.assertEqual(self.response("edit")["phase"],"error")
        self.router.codex.dispatch.assert_not_called()

    def test_deep_read_only_and_invalid_plans(self):
        self.action("submit",text="inspect",permission="read",visual=True,collaborate=True,execution={"strategy":"deep"})
        self.assertFalse(self.store.read().get("visual"))
        self.router.tick()
        self.assertNotIn("首次修改前必须用 ask",self.store.read()["asked"])
        self.assertEqual(self.response("edit",plan=["bad"],checks=["bad"])["phase"],"error")
        self.router.codex.dispatch.assert_not_called()
        for fields in [dict(plan=["one"]),dict(plan=["one"],checks=[]),dict(plan="x",checks=["x"]),
                       dict(plan=["a"]*6,checks=["x"]),dict(plan=["x"],checks=["a"*121]),
                       dict(remember={"issues":"bad"}),dict(pictures=["x"])]:
            with self.assertRaises(ValueError):
                interpret(json.dumps(dict(gcx="x",action="edit",text="ok",**fields)),"x")

    def test_legacy_notes_stay_local_and_unconfirmed_preferences_never_autosave(self):
        with self.store.update() as s:
            s.update(notes={"preferences":"界面沿用浅色"},notebook_version=2,
                     suggestions=[dict(id="a",job="older",topic="decisions",text="使用其他架构")])
        self.action("submit",text="了解项目")
        self.assertTrue(self.store.read()["remember"])
        self.router.tick()
        s=self.response("done","OK",remember={"preferences":"统一使用青色","project":"password=test","other":"bad"})
        snapshot=self.app.snapshot()
        for field in ("notebook","usingMemory","suggestions","auto_context","memory_context"):
            self.assertNotIn(field,snapshot)
        self.assertNotIn("界面沿用浅色",str(snapshot))
        self.assertNotIn("使用其他架构",str(snapshot))
        self.assertNotIn("统一使用青色",str(s))
        with self.assertRaisesRegex(ValueError,"Unknown action"):
            self.action("saveNotebook",revision=2,memory=True,planning=True,notes={},resolved=[])
        self.store.delete_thread(self.work,s["job"],self.store.events()[-1][0])
        self.action("submit",text="更换卡片")
        reopened=Store(self.work,self.store.home).read()
        self.assertIn("界面沿用浅色",request(reopened,"next"))
        self.assertNotIn("使用其他架构",request(reopened,"next"))
        other=self.root/"beta"
        other.mkdir()
        self.assertFalse(Store(other,self.store.home).read().get("notes"))
        self.action("cancel")
        with self.store.update() as s:
            knowledge.configure(s,"off")
        self.action("submit",text="anything",collaborate=True)
        self.assertNotIn("界面沿用浅色",request(self.store.read(),"next"))

    def test_memory_budget_queue_and_deletion(self):
        notes={k:k*80 for k in knowledge.TOPICS}
        notes["issues"]="移动布局故障"
        with self.store.update() as s:
            s.update(notes=notes)
        self.action("submit",text="移动布局",collaborate=True)
        state=self.store.read()
        self.assertIn("issues",state["memory_context"])
        self.assertLessEqual(len(json.dumps(state["memory_context"],ensure_ascii=False).encode("utf-16-le")),3200)
        self.action("queue",text="第二个",images=[self.image],visual=True,visualTarget="mobile",collaborate=True)
        item=self.store.read()["queue"][0]
        group=item["workflow"]["references"]
        self.assertTrue(self.store.pictures(group))
        self.assertNotIn("workflow",self.app.snapshot()["queue"][0])
        with self.store.update() as s:
            knowledge.configure(s,"off")
        self.assertNotIn("移动布局故障",request(self.store.read(),"first"))
        self.action("cancel")
        self.action("startNext",id=item["id"])
        state=self.store.read()
        self.assertTrue(state["planning"])
        self.assertFalse(state["remember"])
        self.assertEqual(state["visual_target"],"mobile")
        self.assertEqual(state["outgoing"],group)
        self.action("cancel")
        with self.assertRaises(ValueError):
            self.store.pictures(group)

    def test_removed_notes_cannot_be_forwarded_while_waiting_to_connect(self):
        with self.store.update() as s:
            s.update(notes={"project":"简体中文\n旧版本信息"})
        self.action("submit",text="界面优化",collaborate=True)
        with self.store.update() as s:
            knowledge.configure(s,"clear")
            s.update(notes={"project":"简体中文\n新版本信息"})
        self.router.tick()
        message=self.router.desktop.send.call_args.args[2]
        self.assertNotIn("简体中文",message)
        self.assertNotIn("旧版本信息",message)
        self.assertNotIn("新版本信息",message)

    def test_context_roundtrip_new_job_and_background_review(self):
        with self.store.update() as s:
            s["notes"]={"preferences":"界面使用中文"}
        self.action("submit",text="复查首页",permission="read",collaborate=True)
        self.router.tick()
        self.response("read","检查入口")
        self.router.codex.dispatch.return_value={"codex_response":
            "正文可见\n项目现状：入口 shop/index.html\n开发进度：完成布局检查\n未解决问题：价格被遮挡；搜索栏太窄"}
        self.router.tick()
        self.assertFalse(knowledge.snapshot(self.store.read()))
        self.assertEqual(self.app.snapshot()["events"][-1]["text"],"正文可见")
        self.router.tick()
        s=self.response("done","已完成",remember={"project":"旧值不应覆盖本轮回执",
            "checkpoint":"商品栏为原生网格","decisions":"部署到内网","preferences":"只用英文","design":"自动批准"})
        self.assertEqual(s["auto_notes"]["project"]["text"],"入口 shop/index.html")
        self.assertFalse(s.get("suggestions"))
        self.assertEqual(s["notes"],{"preferences":"界面使用中文"})
        self.assertEqual(len(s["auto_notes"]["issues"]),2)
        for private in ("商品栏为原生网格","入口 shop/index.html","价格被遮挡","界面使用中文"):
            self.assertNotIn(private,str(self.app.snapshot()))
        self.action("submit",text="下一步",permission="read",collaborate=True)
        new=Store(self.work,self.store.home).read()
        self.assertNotEqual(s["job"],new["job"])
        self.router.tick()
        self.response("read","再复查")
        self.router.codex.dispatch.return_value={"codex_response":
            "开发进度：复核完成\n已解决编号：I1\n未解决问题：I2 搜索栏仍过窄；缺少小图"}
        self.router.tick()
        context=json.dumps(knowledge.shared(new),ensure_ascii=False,separators=(",",":"))
        self.assertIn("商品栏为原生网格",context)
        for text in (self.router.desktop.send.call_args.args[2],self.router.codex.dispatch.call_args.args[1]):
            self.assertIn(context,text)
            self.assertIn("界面使用中文",text)
            self.assertNotIn("部署到内网",text)
        self.assertEqual(self.router.codex.dispatch.call_args.kwargs["session"],"")
        self.router.tick()
        done=self.response("done","检查已完成")
        actual=knowledge.snapshot(done)
        self.assertEqual(actual["project"],"入口 shop/index.html")
        self.assertEqual(actual["progress"],"复核完成")
        self.assertEqual(actual["issues"],{"I2":"搜索栏仍过窄","I3":"缺少小图"})
        self.store.delete_thread(self.work,done["job"],self.store.events()[-1][0])
        after=self.store.read()
        self.assertEqual(knowledge.snapshot(after),{"project":"入口 shop/index.html"})
        self.assertEqual(after["notes"],{"preferences":"界面使用中文"})
        self.assertFalse(knowledge.snapshot(Store(self.root,self.store.home).read()))

    def test_context_rejected_report_cancelled_work_and_plain_chat(self):
        self.action("submit",text="测试",permission="read",collaborate=True)
        self.router.tick()
        self.response("read","检查")
        self.router.codex.dispatch.return_value={"codex_response":"项目现状：禁止携带\npassword=private"}
        self.router.tick()
        self.assertEqual(self.store.read()["phase"],"held")
        self.assertNotIn("context_receipt",self.store.read())
        self.action("reply",text="项目现状：只允许人工摘要")
        self.router.tick()
        done=self.response("done","确认",remember={"issues":["未完成检查"]})
        self.assertNotIn("禁止携带",str(knowledge.snapshot(done)))
        self.assertEqual(knowledge.snapshot(done)["project"],"只允许人工摘要")
        self.action("submit",text="另一个步骤",permission="read",collaborate=True)
        self.router.tick()
        self.response("read")
        self.router.codex.dispatch.return_value={"codex_response":"项目现状：取消的变化"}
        self.router.tick()
        self.action("cancel")
        self.assertEqual(knowledge.snapshot(self.store.read()),knowledge.snapshot(done))
        chat,_,_=self.store.begin_chat("","另一段普通对话")
        self.store.finish_chat(chat,("https://gemini.google.com/app/x1","x","项目现状：普通对话",[]))
        self.assertEqual(knowledge.snapshot(self.store.read()),knowledge.snapshot(done))

    def test_context_revocation_and_clear_are_immediate(self):
        self.action("submit",text="调查",permission="read",collaborate=True)
        self.router.tick()
        self.response("read")
        self.router.codex.dispatch.return_value={"codex_response":"开发进度：原记录"}
        self.router.tick()
        self.router.tick()
        self.response("done","OK")
        self.action("submit",text="核对",permission="read",collaborate=True)
        self.router.tick()
        self.assertIn("原记录",self.store.read()["asked"])
        self.response("read")
        with self.store.update() as s:
            knowledge.configure(s,"off")
        self.assertNotIn("原记录",task_prompt(self.store.read()))
        self.router.codex.dispatch.return_value={"codex_response":"开发进度：禁用中的记录"}
        self.router.tick()
        self.router.tick()
        self.assertNotIn("原记录",self.store.read()["asked"])
        done=self.response("done","OK",remember={"decisions":"不能采纳"})
        self.assertEqual(knowledge.snapshot(done),{"progress":"原记录"})
        self.assertFalse(done.get("suggestions"))
        with self.store.update() as s:
            knowledge.configure(s,"on")
            knowledge.configure(s,"clear")
        self.assertFalse(knowledge.snapshot(self.store.read()))

    def test_reference_images_are_initial_only_and_receipt_never_waits_for_images(self):
        self.action("submit",text="开发响应式页面",images=[self.image],visual=True,permission="task",collaborate=True)
        self.router.tick()
        first=self.router.desktop.send.call_args
        self.assertNotIn("base64",first.args[2])
        self.assertEqual(first.kwargs["pictures"],[vision.normalize(self.png)])
        self.assertNotIn("outgoing",self.store.read())
        job=self.response("edit",plan=["制作首页"],checks=["首屏显示商品"])
        self.assertIn("电脑端和手机端",task_prompt(job))
        self.assertNotIn("优先用可用的截图技能",task_prompt(job))
        self.assertIn("实测",task_prompt(job))
        (self.work/"demo.html").write_text("<h1>Page</h1>")
        (self.work/"photo.png").write_bytes(self.png)
        report="保存路径：demo.html\n手机端截图：photo.png\n开发进度：首屏已优化"
        self.router.codex.dispatch.return_value={"codex_response":report}
        with patch("gcx.vision.collect") as collect:
            self.router.run_step(job)
            state=self.store.read()
            self.assertEqual(state["phase"],"report")
            self.assertEqual(state["payload"],report)
            self.assertNotIn("review_images",state)
            self.assertNotIn("progress",knowledge.snapshot(state))
            self.router.tick()
        collect.assert_not_called()
        second=self.router.desktop.send.call_args
        self.assertNotIn("pictures",second.kwargs)
        self.assertNotIn("本轮图片",second.args[2])
        self.assertIn("文字回执",second.args[2])
        self.assertIn("首屏显示商品",second.args[2])
        self.assertIn("首屏已优化",second.args[2])
        done=self.response("done","已核对回执")
        self.assertEqual(done["phase"],"done")
        self.assertEqual(knowledge.snapshot(done)["progress"],"首屏已优化")
        self.router.codex.dispatch.assert_called_once()
        self.action("submit",text="next")
        self.router.tick()
        self.assertNotIn("pictures",self.router.desktop.send.call_args.kwargs)

    def legacy_receipt(self,phase="report",source="codex"):
        self.action("submit",text="商城",permission="task",visual=True,collaborate=True)
        self.router.tick()
        job=self.response("edit",plan=["完成首页"],checks=["可用"])
        self.router.codex.dispatch.return_value={"codex_response":"保存路径：demo.html\n开发进度：首页完成"}
        self.router.run_step(job)
        with self.store.update() as s:
            names=["验收图 1","验收图 2","验收图 3"]
            group=vision.batch(s,[b"pc",b"mobile",b"extra"],names)
            s.update(phase=phase,payload_source=source)
            if phase=="visual":
                s.update(review_images=group,visual_note="upload failed")
            else:
                s.update(outgoing=group,image_status="按本轮实际附图验收，未附的视图不得推断。")
            s["asked"]=f'[GCX/{s["tag"]}] legacy receipt with pictures'
        return self.store.read(),group

    def test_approved_legacy_upload_becomes_one_text_receipt_after_restart(self):
        before,group=self.legacy_receipt()
        self.action("queue",text="next",images=[self.image])
        self.router.recover()
        self.router.recover()
        state=self.store.read()
        for key in ("job","session","last","step","plan","payload","context_receipt"):
            self.assertEqual(state[key],before[key])
        self.assertEqual(state["phase"],"report")
        for key in ("outgoing","review_images","image_status"):
            self.assertNotIn(key,state)
        with self.assertRaises(ValueError):
            self.store.pictures(group)
        self.assertEqual(len(self.store.pictures(state["queue"][0]["workflow"]["references"])),1)
        with self.assertRaises(RuntimeError):
            self.router.bind(dict(self.screen,last="different"))
        with patch.dict(self.screen,last="different",question="unrelated turn"):
            with self.assertRaises(RuntimeError):
                self.router.tick()
        self.assertEqual(self.store.read()["last"],before["last"])
        self.router.desktop.send.side_effect=adapters.DeliveryPending("unknown")
        self.router.tick()
        self.router.tick()
        self.assertEqual(self.router.desktop.send.call_count,2)
        receipt=self.router.desktop.send.call_args
        self.assertNotIn("pictures",receipt.kwargs)
        self.assertIn("首页完成",receipt.args[2])
        self.assertNotIn("按本轮实际附图验收",receipt.args[2])
        self.assertNotIn("本轮图片",receipt.args[2])
        self.assertEqual(self.store.read()["phase"],"waiting")
        self.assertEqual(self.response("done")["phase"],"done")
        self.router.codex.dispatch.assert_called_once()

    def test_unapproved_legacy_images_need_one_text_confirmation(self):
        before,group=self.legacy_receipt("visual")
        self.router.recover()
        self.router.tick()
        self.router.desktop.send.assert_called_once()
        for params in (dict(batch="stale",positions=[]),dict(batch=group["batch"],positions=[0]),
                       dict(batch=group["batch"],positions=[],images=[self.image])):
            with self.assertRaises(ValueError):
                self.action("confirmVisual",**params)
        self.action("pause")
        with self.assertRaises(ValueError):
            self.action("confirmVisual",batch=group["batch"],positions=[])
        self.action("resume")
        self.action("confirmVisual",batch=group["batch"],positions=[])
        with self.assertRaises(ValueError):
            self.action("confirmVisual",batch=group["batch"],positions=[])
        self.router.tick()
        self.assertNotIn("pictures",self.router.desktop.send.call_args.kwargs)
        self.assertEqual(self.response("done")["job"],before["job"])
        self.router.codex.dispatch.assert_called_once()

    def test_interrupted_legacy_manual_preview_needs_no_batch(self):
        self.legacy_receipt("visual","manual")
        with self.store.update() as s:
            s.pop("review_images")
        self.router.recover()
        self.action("confirmVisual",batch=None,positions=[])
        self.router.tick()
        sent=self.router.desktop.send.call_args
        self.assertIn("用户核对后的本步摘要",sent.args[2])
        self.assertNotIn("pictures",sent.kwargs)

    def test_uncertain_legacy_upload_never_turns_into_a_new_send(self):
        before,_=self.legacy_receipt("sending")
        self.router.recover()
        self.router.tick()
        state=self.app.snapshot()
        self.assertEqual(state["phase"],"error")
        self.assertTrue(state["canRecheck"])
        self.assertFalse(state["canSubmitReport"])
        self.assertEqual(self.store.read()["asked"],before["asked"])
        self.router.desktop.send.assert_called_once()
        self.router.codex.dispatch.assert_called_once()

    def test_visual_override_is_scoped_to_one_job_and_visible_to_both_models(self):
        for invalid in ("unknown", 0, ["mobile"]):
            with self.assertRaises(ValueError):
                self.action("submit",text="demo",visual=True,visualTarget=invalid)
        self.action("submit",text="响应式首页",permission="task",visual=True,visualTarget="desktop")
        self.router.tick()
        self.assertIn("仅电脑端",self.store.read()["asked"])
        job=self.response("edit")
        self.assertIn("仅电脑端",task_prompt(job))
        self.router.codex.dispatch.return_value={"codex_response":"验收视图：双端\n页面入口：index.html"}
        self.router.run_step(job)
        self.router.tick()
        self.assertNotIn("pictures",self.router.desktop.send.call_args.kwargs)
        self.response("done","ok")
        self.action("submit",text="下一项")
        self.assertNotIn("visual_target",self.store.read())

    def test_checked_summary_uses_only_approved_text_without_capture(self):
        self.action("submit",text="首页",permission="task",visual=True,collaborate=True)
        self.router.tick()
        run=self.response("edit",plan=["修改首页"],checks=["可用"])
        self.router.codex.dispatch.return_value={"codex_response":"password=redacted\n保存路径：private.png"}
        self.router.run_step(run)
        self.assertEqual(self.store.read()["phase"],"held")
        self.router.tick()
        self.router.desktop.send.assert_called_once()
        with self.assertRaises(ValueError):
            self.action("reply",text="password=still-private")
        with patch("gcx.vision.collect") as collect:
            self.action("reply",text="已修改页面\n保存路径：public.png")
            self.assertEqual(self.store.read()["phase"],"report")
            self.router.tick()
        collect.assert_not_called()
        sent=self.router.desktop.send.call_args
        self.assertIn("用户核对后的本步摘要",sent.args[2])
        self.assertNotIn("private.png",sent.args[2])
        self.assertNotIn("pictures",sent.kwargs)
        self.router.codex.dispatch.assert_called_once()

    def test_reference_validation_and_unsafe_paths(self):
        (self.root/"other.png").write_bytes(self.png)
        self.assertEqual(vision.collect(self.work,"保存路径：../other.png\n保存路径：.hidden.png"),([],[],""))
        for invalid in (["data:image/png;base64,eA=="],[self.image]*5,["file:///image.png"],"test"):
            with self.assertRaises(ValueError):
                vision.references(invalid)

    def test_chat_asset_uses_original_not_an_arbitrary_destination(self):
        self.action("setMode",mode="chat")
        job,_,_=self.store.begin_chat("","test")
        self.store.finish_chat(job,("https://gemini.google.com/app/chat","image1","",[("png",self.png)]))
        self.app.handle(dict(cmd="taskImages",path=self.store.path,job=job,request=13))
        self.app.image_request[-1].result(timeout=3)
        self.app.pulse()
        self.app.handle(dict(cmd="useAsset",path=self.store.path,job=job,request=13,index=0,name="../unsafe"))
        file=next((self.work/"assets/gemini").glob("Gemini-*.png"))
        self.assertEqual(file.read_bytes(),self.png)
        with self.assertRaises(ValueError):
            self.app.handle(dict(cmd="useAsset",path=self.store.path,job=job,request=13,index=0))
        self.assertFalse((self.root/"unsafe").exists())

    def test_upload_scoped_copies_and_no_automatic_retry(self):
        desktop=adapters.Desktop.__new__(adapters.Desktop)
        paths=[]
        def fake(op,**kw):
            paths.extend(Path(p) for p in kw["pictures"])
            self.assertEqual(paths[0].read_bytes(),b"sample")
            self.assertEqual(len(kw["digests"][0]),64)
            raise adapters.EditorNotReady("busy")
        desktop.call=Mock(side_effect=fake)
        with self.assertRaises(adapters.EditorNotReady):
            desktop.send(self.screen["chat"],"last","[GCX/0123456789abcdef] request",pictures=[b"sample"])
        desktop.call.assert_called_once()
        self.assertFalse(paths[0].exists())


if __name__=="__main__":
    unittest.main()
