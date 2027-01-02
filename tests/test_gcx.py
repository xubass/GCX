"""Offline tests only. Never communicate with a live Gemini or Codex instance."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from gcx import adapters, progress, reports
from gcx.instance import ProjectLock, is_open
from gcx.router import (ANSWER_TIMEOUT, WAIT_TIMEOUT, Router, MAX_STEPS, can_recheck,
                        can_submit_report, interpret, pending_report_draft, recheck, submit_report)
from gcx.state import Store, add_instruction, control, enqueue, queue_followup, queue_ready, start_next


class FakeScreen:
    def __init__(self):
        self.chat = "https://gemini.google.com/app/test-id"
        self.view = dict(chat=self.chat,taskMode=True,title="GCX",last="m0",question="前一轮",response="历史",
                         busy=False,draft=False)
        self.messages = []
        self.count = 0
        self.delay_echo = False

    def send(self,chat,after,text,*,model="Neon"):
        assert chat == self.chat and after == self.view["last"]
        self.messages.append(text)
        self.view.update(busy=not self.delay_echo)
        if self.delay_echo:
            raise adapters.DeliveryPending(adapters.UNCONFIRMED)

    def read(self,chat):
        return dict(self.view)

    def matches_task_draft(self,chat,after,text):
        return False

    def turn(self,question,response):
        self.count += 1
        self.view.update(last=f"m{self.count}",question=question,response=response,busy=False)


class LoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)
        self.work = self.d/"有 空格's 项目"
        self.work.mkdir()
        self.store = Store(self.work,self.d/"db")
        self.screen = FakeScreen()
        self.codex = Mock()
        self.codex.dispatch.return_value = {"codex_session_id":"cx1","codex_response":"Teal"}
        self.bot = Router(self.store,self.screen,self.codex)
        self.bot.bind(self.screen.view)

    def act(self,cmd,text="",expected=None):
        with self.store.update() as s:
            control(s,cmd,text,expected)

    def start(self, goal="测试色", access="ask"):
        with self.store.update() as s:
            enqueue(s,goal,"console",access=access)
        self.bot.tick()
        self.check("waiting")

    def check(self,phase):
        self.assertEqual(self.store.read()["phase"],phase)

    def incoming(self,q,a):
        self.screen.turn(q,a)
        self.bot.tick()
        self.bot.tick()

    def response(self,action,text="执行本步"):
        obj = dict(gcx=self.store.read()["tag"],action=action,text=text)
        self.incoming(self.screen.messages[-1], json.dumps(obj,ensure_ascii=False))

    def slow_click(self, goal="让codex查看自己的版本"):
        self.screen.delay_echo=True
        self.start(goal)
        self.assertIn("confirm_until",self.store.read())

    def steer(self, text):
        with self.store.update() as s:
            add_instruction(s, text)

    def test_instruction_replaces_obsolete_plan_and_final_answer_before_queue(self):
        self.start("界面调整", access="task")
        first = self.store.read()
        with self.store.update() as s:
            queue_followup(s,"另一项任务")
        self.steer("只调整标题")
        self.steer("保留字号")
        self.assertEqual(self.store.read()["asked"],first["asked"])
        self.response("edit","过期的修改")
        self.check("report")
        self.bot.tick()
        self.assertNotEqual(self.store.read()["tag"],first["tag"])
        self.assertIn('"用户补充指令":["只调整标题","保留字号"]',self.screen.messages[-1])
        self.steer("再保留颜色")
        self.response("done","旧结论")
        self.check("report")
        self.bot.tick()
        self.assertIn("再保留颜色",self.screen.messages[-1])
        self.response("edit","只改标题")
        self.bot.tick()
        self.codex.dispatch.assert_called_once()
        prompt=self.codex.dispatch.call_args.args[1]
        for text in ("只调整标题","保留字号","再保留颜色"):
            self.assertIn(text,prompt)
        self.assertNotIn("过期的修改",prompt)
        self.assertNotIn("另一项任务",prompt)
        self.bot.tick()
        self.response("done","新结论")
        final=self.store.read()
        self.assertEqual((final["job"],final["step"],final["summary"]),(first["job"],1,"新结论"))
        self.bot.tick()
        next_job=self.store.read()
        self.assertEqual(next_job["goal"],"另一项任务")
        self.assertFalse(next_job.get("instructions") or next_job.get("pending_instructions"))

    def test_withdraw_before_dispatch_removes_only_the_pending_instruction(self):
        self.start()
        job=self.store.read()["job"]
        self.steer("撤回这条")
        event=self.store.events()[-1][0]
        self.assertEqual(self.store.withdraw_instruction(job,event),"撤回这条")
        self.assertNotIn("pending_instructions",self.store.read())
        self.response("read")
        self.check("run")
        def during_dispatch(*args,**kwargs):
            self.steer("保留样式")
            self.steer("不要保留这句")
            self.store.withdraw_instruction(job,self.store.events()[-1][0])
            return dict(codex_response="本步完成",codex_session_id="cx1")
        self.codex.dispatch.side_effect=during_dispatch
        self.bot.tick()
        self.check("report")
        self.bot.tick()
        self.assertIn("保留样式",self.screen.messages[-1])
        self.assertIn("本步完成",self.screen.messages[-1])
        self.assertNotIn("不要保留这句",self.screen.messages[-1])
        self.response("read")
        self.codex.dispatch.side_effect=None
        self.bot.tick()
        prompt=self.codex.dispatch.call_args.args[1]
        self.assertIn("保留样式",prompt)
        self.assertNotIn("不要保留这句",prompt)

    def test_claimed_instruction_cannot_be_withdrawn_during_send(self):
        with self.store.update() as s:
            enqueue(s,"测试","console")
            add_instruction(s,"同一条")
        job=s["job"]
        claimed=self.store.events()[-1][0]
        send=self.screen.send
        def during_send(*args,**kwargs):
            self.steer("同一条")
            with self.assertRaisesRegex(ValueError,"no longer pending"):
                self.store.withdraw_instruction(job,claimed)
            self.store.withdraw_instruction(job,self.store.events()[-1][0])
            send(*args,**kwargs)
        self.screen.send=during_send
        self.bot.tick()
        self.check("waiting")
        self.assertEqual(self.store.read()["instructions"],["同一条"])
        self.assertNotIn("pending_instructions",self.store.read())
        self.assertEqual(self.screen.messages[-1].count("同一条"),1)

    def test_instruction_during_codex_keeps_receipt_session_and_step(self):
        self.start()
        self.response("read")
        def during_dispatch(mode,prompt,label,**kwargs):
            self.steer("不要动样式")
            self.assertNotIn("不要动样式",prompt)
            return dict(codex_response="当前步骤回执",codex_session_id="cx1")
        self.codex.dispatch.side_effect=during_dispatch
        self.bot.tick()
        self.check("report")
        self.assertEqual(self.store.read()["pending_instructions"],["不要动样式"])
        self.bot.tick()
        self.assertIn("当前步骤回执",self.screen.messages[-1])
        self.assertIn("不要动样式",self.screen.messages[-1])
        self.assertNotIn("pending_instructions",self.store.read())
        self.response("edit","只修改文案")
        self.check("approve")
        self.assertEqual(self.store.read()["session"],"cx1")
        self.codex.dispatch.assert_called_once()

    def test_instructions_during_send_pause_and_cancel(self):
        with self.store.update() as s:
            enqueue(s,"第一项","console",access="read")
            add_instruction(s,"仅检查布局")
        send=self.screen.send
        def while_sending(*args,**kwargs):
            self.steer("保留内容")
            send(*args,**kwargs)
        self.screen.send=while_sending
        self.bot.tick()
        self.screen.send=send
        self.assertIn("仅检查布局",self.screen.messages[-1])
        self.assertNotIn("保留内容",self.screen.messages[-1])
        self.act("pause")
        self.response("done")
        self.steer("确认配色")
        self.bot.tick()
        self.assertEqual(len(self.screen.messages),1)
        self.act("resume")
        self.bot.tick()
        self.assertIn("保留内容",self.screen.messages[-1])
        self.assertIn("确认配色",self.screen.messages[-1])
        self.response("edit")
        self.check("error")
        self.codex.dispatch.assert_not_called()

    def test_instruction_invalidates_pending_approval_and_claim(self):
        self.start()
        self.response("edit")
        self.check("approve")
        self.steer("换一个方案")
        self.check("report")
        self.bot.tick()
        self.response("edit","另一方案")
        self.check("approve")
        self.act("approve",expected=self.store.read()["job"])
        approved=self.store.read()
        self.steer("改成只读")
        self.assertNotIn("approval",self.store.read())
        self.bot.run_step(approved)
        self.codex.dispatch.assert_not_called()
        self.assertEqual(self.store.read()["step"],0)
        self.act("cancel")
        self.assertNotIn("pending_instructions",self.store.read())

    def test_instruction_still_checks_gemini_turn(self):
        self.start()
        self.steer("只分析")
        self.incoming(self.screen.messages[-1],'{"gcx":"wrong","action":"done","text":"stale"}')
        self.check("error")
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_late_echo_waits_through_stale_frames_and_resolves_once(self):
        self.slow_click()
        prompt=self.screen.messages[0]
        for draft in (True,False,False):
            self.screen.view.update(draft=draft)
            self.assertEqual(self.bot.tick(),"正在确认发送")
        self.screen.view.update(question=prompt,last="",busy=True)
        self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.assertNotIn("confirm_until",self.store.read())
        self.response("read","查询 Codex CLI")
        self.check("run")
        self.codex.dispatch.return_value=dict(codex_response="codex-cli 0.177.3")
        self.bot.tick()
        self.bot.tick()
        self.check("waiting")
        self.response("done","codex-cli 0.177.3")
        self.check("done")
        self.assertEqual(self.store.read()["summary"],"codex-cli 0.177.3")
        self.assertEqual(len(self.screen.messages),2)
        self.codex.dispatch.assert_called_once()
        self.assertEqual(self.codex.dispatch.call_args.args[0],"read")
        self.assertNotIn("OpenAI.Codex",self.codex.dispatch.call_args.args[1])

    def test_late_echo_cancellation_does_not_reactivate_on_reply(self):
        self.slow_click()
        self.act("cancel")
        self.response("read")
        self.check("cancelled")
        self.assertNotIn("confirm_until",self.store.read())
        self.codex.dispatch.assert_not_called()
        self.assertEqual(len(self.screen.messages),1)

    def test_native_unconfirmed_click_reads_only_and_wakes_just_the_matching_stale_frame(self):
        self.screen.send=Mock(side_effect=RuntimeError(adapters.UNCONFIRMED))
        self.screen.wake_reply=Mock()
        self.start("生成网页")
        s=self.store.read()
        self.assertIn("confirm_until",s)
        self.screen.view.update(minimized=True,question=s["asked"])
        for wrong in (dict(question="previous"),dict(draft=True),dict(taskMode=False),dict(temporary=True)):
            with patch.dict(self.screen.view,**wrong):
                self.assertEqual(self.bot.tick(),"正在确认发送")
        self.screen.wake_reply.assert_not_called()
        self.assertEqual(self.bot.tick(),"正在确认发送")
        self.screen.wake_reply.assert_called_once_with(dict(self.screen.view,staleReply=True),s["asked"])
        self.assertIn("confirm_until",self.store.read())
        self.screen.turn(s["asked"],json.dumps(dict(gcx=s["tag"],action="edit",text="网页")))
        with patch("gcx.router.time.time",return_value=s["confirm_until"]+1):
            self.assertEqual(self.bot.tick(),"正在核对新消息")
            self.assertEqual(self.bot.tick(),"已同步")
        self.check("approve")
        self.screen.send.assert_called_once()
        self.codex.dispatch.assert_not_called()

    def test_stale_question_empty_and_clipped_frames_settle_before_plan_is_accepted(self):
        self.start("生成网页")
        self.screen.wake_reply=Mock()
        s=self.store.read()
        answer=json.dumps(dict(gcx=s["tag"],action="edit",text="网页"))
        self.screen.view.update(minimized=True,question=s["asked"],busy=False)
        self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.screen.wake_reply.assert_called_once_with(dict(self.screen.view,staleReply=True),s["asked"])
        self.screen.wake_reply.reset_mock()
        self.screen.turn("",answer)
        for question in ("","[GCX/previous] old","different"):
            self.screen.view.update(question=question)
            for _ in range(2):
                self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.screen.wake_reply.assert_not_called()
        self.screen.view.update(question=s["asked"],response="")
        self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.screen.wake_reply.assert_called_once_with(dict(self.screen.view,staleReply=True),s["asked"])
        for body in ("  ",answer[:5],answer[:-2]):
            self.screen.view.update(response=body)
            for _ in range(2):
                self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.screen.view.update(response=answer)
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        with patch.dict(self.screen.view,last=s["last"],question="previous"):
            self.bot.tick()
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.assertEqual(self.bot.tick(),"已同步")
        self.check("approve")
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_blank_plan_after_grace_stops_until_original_reply_is_explicitly_rechecked(self):
        self.start("生成网页",access="task")
        with patch("gcx.router.REPLY_GRACE",0):
            self.incoming(self.screen.messages[-1],"")
        self.check("error")
        with self.store.update() as s:
            self.assertTrue(can_recheck(s))
            self.assertEqual(s["reply_guard"]["last"],self.screen.view["last"])
            recheck(s,s["job"],s["tag"])
        self.screen.view.update(response=json.dumps(dict(gcx=s["tag"],action="edit",text="创建网页")))
        self.bot.tick()
        self.bot.tick()
        self.check("run")
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_plan_metadata_arrives_before_text_and_checks_wrap_across_nodes(self):
        with self.store.update() as s:
            enqueue(s,"继续优化上次没有解决的三个问题","console",workflow={"planning":True})
        self.bot.tick()
        s=self.store.read()
        frame=dict(gcx=s["tag"],action="edit",plan=["压缩页头"],checks=["1440×900 首屏价格可见"])
        self.screen.turn(s["asked"],json.dumps(frame,ensure_ascii=False))
        for _ in range(3):
            self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.check("waiting")
        complete=json.dumps(dict(frame,text="优化商品列表"),ensure_ascii=False)
        self.screen.view.update(response=complete.replace("页头","页\r\n头").replace("1440","14\n40"))
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.assertEqual(self.bot.tick(),"已同步")
        self.check("approve")
        self.assertEqual(self.store.read()["plan"],{k:frame[k] for k in ("plan","checks")})
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_expired_reconnect_can_finish_two_strict_samples_without_a_resend(self):
        self.start("生成网页")
        s=self.store.read()
        self.screen.turn(s["asked"],json.dumps(dict(gcx=s["tag"],action="edit",text="创建网页")))
        self.screen.view.update(queryId="q1")
        bot=Router(self.store,self.screen,self.codex)
        bot.bind(self.screen.view)
        with patch("gcx.router.time.time",return_value=s["deadline"]+600):
            self.assertEqual(bot.tick(),"正在核对新消息")
            self.assertEqual(self.store.read()["reply_guard"],dict(last=self.screen.view["last"],queryId="q1"))
            self.assertEqual(bot.tick(),"已同步")
        self.check("approve")
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_expired_sample_grace_survives_restart_and_does_not_follow_another_answer(self):
        for changed in (False,True):
            with self.subTest(changed=changed):
                self.start("生成网页",access="task")
                s=self.store.read()
                self.screen.turn(s["asked"],json.dumps(dict(gcx=s["tag"],action="edit",text="创建网页")))
                with patch("gcx.router.time.time",return_value=s["deadline"]):
                    self.assertEqual(self.bot.tick(),"正在核对新消息")
                until=self.store.read()["reply_verify_until"]
                if changed:
                    self.screen.view.update(last="other-answer")
                self.bot=Router(self.store,self.screen,self.codex)
                self.bot.bind(self.screen.view)
                with patch("gcx.router.time.time",return_value=until-(1 if changed else 0)):
                    self.assertEqual(self.bot.tick(),"等待检查")
                self.check("error")
                self.codex.dispatch.assert_not_called()
                # Let the idle observer consume the late frame before the
                # next trial. It must never execute the expired instruction.
                self.assertEqual(self.bot.tick(),"正在核对新消息")
                self.assertEqual(self.bot.tick(),"已同步")
                self.check("error")
                self.codex.dispatch.assert_not_called()
        self.assertEqual(len(self.screen.messages),2)

    def test_expired_review_accepts_only_done_and_never_repeats_codex(self):
        for action in ("edit","done"):
            self.start("生成网页",access="task")
            self.response("edit")
            self.bot.tick()
            self.bot.tick()
            s=self.store.read()
            self.screen.turn(s["asked"],json.dumps(dict(gcx=s["tag"],action=action,text="验收")))
            with patch("gcx.router.time.time",return_value=s["deadline"]):
                if action=="edit":
                    self.assertEqual(self.bot.tick(),"等待检查")
                    self.check("error")
                    self.assertEqual(self.bot.tick(),"正在核对新消息")
                    self.assertEqual(self.bot.tick(),"已同步")
                    self.check("error")
                else:
                    self.assertEqual(self.bot.tick(),"正在核对新消息")
                    self.assertEqual(self.bot.tick(),"已同步")
                    self.check("done")
        self.assertEqual(self.codex.dispatch.call_count,2)
        self.assertEqual(len(self.screen.messages),4)

    def test_timeout_then_explicit_recheck_of_already_observed_reply(self):
        self.slow_click()
        with self.store.update() as s:
            s["confirm_until"]=1
        self.assertEqual(self.bot.tick(),"发送待检查")
        self.check("error")
        self.response("read")
        self.check("error")
        self.assertEqual(self.screen.view["last"],self.store.read()["last"])
        self.codex.dispatch.assert_not_called()
        with self.store.update() as s:
            self.assertTrue(can_recheck(s))
            for job,tag in (("wrong",s["tag"]),(s["job"],"wrong")):
                with self.assertRaises(ValueError):
                    recheck(s,job,tag)
            recheck(s,s["job"],s["tag"])
            with self.assertRaises(ValueError):
                recheck(s,s["job"],s["tag"])
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.check("waiting")
        self.assertEqual(self.bot.tick(),"已同步")
        self.check("run")
        self.assertFalse(can_recheck(self.store.read()))
        self.assertEqual(len(self.screen.messages),1)

    def test_legacy_answer_timeout_recovers_the_original_plan_once_after_reconnect(self):
        for detail in ("等待 Gemini 回答超过 5 分钟，未自动重发。",
                       "等待 Gemini 超时，未自动重发。请查看桌面对话。"):
            with self.subTest(detail=detail):
                self.start("生成电商页面")
                sent=len(self.screen.messages)
                with self.store.update() as s:
                    s.update(phase="error",detail=detail)
                    s.pop("reply_limit")
                self.response("edit","创建电商页面")
                self.bot.bind(self.screen.view)
                self.check("error")
                with self.store.update() as s:
                    self.assertEqual(s["last"],self.screen.view["last"])
                    recheck(s,s["job"],s["tag"])
                self.assertEqual(self.bot.tick(),"正在核对新消息")
                self.assertEqual(self.bot.tick(),"已同步")
                self.check("approve")
                self.bot.tick()
                self.assertEqual(len(self.screen.messages),sent)
                self.codex.dispatch.assert_not_called()
                self.act("cancel")

    def test_busy_reconnect_retains_cursor_and_requires_the_original_turn(self):
        self.start("生成地球",access="task")
        original=self.store.read()
        self.screen.view.update(question=original["asked"],busy=True,last="",queryId="q1",response="")
        for phase in ("waiting","error"):
            self.check(phase)
            for wrong in (dict(draft=True),dict(temporary=True),dict(question=original["asked"]+"!"),
                          dict(chat="different"),dict(taskMode=False)):
                with self.assertRaises((ValueError,RuntimeError)):
                    self.bot.bind(dict(self.screen.view,**wrong))
            self.bot.bind(self.screen.view)
            self.assertEqual(self.store.read()["last"],original["last"])
            if phase=="waiting":
                with self.store.update() as s:
                    s["deadline"]=1
                self.assertEqual(self.bot.tick(),"等待检查")
        with self.store.update() as s:
            self.assertEqual(s["detail"],ANSWER_TIMEOUT)
            recheck(s,s["job"],s["tag"])
        self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.response("edit","生成地球")
        self.check("run")
        self.bot.tick()
        self.check("report")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),1)
        with self.assertRaises(ValueError):
            self.bot.bind(dict(self.screen.view,busy=True))
        self.bot.tick()
        self.screen.view.update(queryId="q2")
        self.response("done","验收完成")
        self.check("done")
        self.assertEqual(len(self.screen.messages),2)

    def test_timeout_recheck_pins_known_ids_even_after_rebinding(self):
        for wrong in (dict(queryId="changed"),dict(last="changed")):
            with self.subTest(wrong=wrong):
                self.start("生成地球",access="task")
                with self.store.update() as s:
                    s["deadline"]=1
                self.screen.view.update(busy=True,question=s["asked"],last="pending-"+s["tag"],
                                        queryId="question",response="")
                self.bot.tick()
                self.screen.view.update(busy=False,response=json.dumps(dict(
                    gcx=s["tag"],action="edit",text="wrong")),**wrong)
                self.bot.bind(self.screen.view)
                with self.store.update() as s:
                    recheck(s,s["job"],s["tag"])
                self.bot.tick()
                self.bot.tick()
                self.check("error")
                self.codex.dispatch.assert_not_called()

    def test_timeout_on_report_only_accepts_a_final_answer(self):
        for action in ("read","edit","done"):
            with self.subTest(action=action):
                self.start("生成网页",access="task")
                self.response("edit")
                self.bot.tick()
                self.bot.tick()
                self.screen.view.update(busy=False)
                with self.store.update() as s:
                    s["deadline"]=1
                self.bot.tick()
                with self.store.update() as s:
                    self.assertEqual(s["detail"],WAIT_TIMEOUT)
                    recheck(s,s["job"],s["tag"])
                self.response(action)
                self.bot.tick()
                self.check("done" if action=="done" else "error")
        self.assertEqual(len(self.screen.messages),6)
        self.assertEqual(self.codex.dispatch.call_count,3)

    def test_only_recent_reply_growth_extends_wait_and_restart_keeps_the_cap(self):
        self.start()
        s=self.store.read()
        self.screen.view.update(busy=True,last="answer",question=s["asked"],queryId="q1",response="part")
        self.bot.tick()
        with patch("gcx.router.time.time",return_value=s["deadline"]-5):
            self.bot.tick()
            for wrong in (dict(draft=True),dict(question="different"),dict(temporary=True)):
                with patch.dict(self.screen.view,response="part two",**wrong):
                    self.bot.tick()
            self.assertEqual(self.store.read()["deadline"],s["deadline"])
            self.screen.view.update(response="part two")
            self.bot.tick()
            self.assertEqual(self.store.read()["deadline"],s["deadline"]+120)
        restarted=Router(self.store,self.screen,self.codex)
        restarted.bind(self.screen.view)
        with patch("gcx.router.time.time",return_value=s["deadline"]+119):
            restarted.tick()
            self.screen.view.update(response="part two three")
            restarted.tick()
        with patch("gcx.router.time.time",return_value=s["deadline"]+120):
            self.assertEqual(restarted.tick(),"等待检查")
        self.assertTrue(can_recheck(self.store.read()))
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_recheck_rejects_different_question_and_wrong_response_tag(self):
        self.slow_click()
        with self.store.update() as s:
            s["confirm_until"]=1
        self.bot.tick()
        with self.store.update() as s:
            recheck(s,s["job"],s["tag"])
        self.screen.turn(self.screen.messages[0]+" changed",json.dumps(dict(gcx=s["tag"],action="read",text="x")))
        self.assertEqual(self.bot.tick(),"正在确认发送")
        self.incoming(self.screen.messages[0],json.dumps(dict(gcx="wrong",action="read",text="x")))
        self.check("error")
        self.assertFalse(can_recheck(self.store.read()))
        self.codex.dispatch.assert_not_called()
        self.assertEqual(len(self.screen.messages),1)

    def test_late_plan_still_requires_write_approval(self):
        self.slow_click("修改项目")
        self.response("edit")
        self.check("approve")
        self.bot.tick()
        self.codex.dispatch.assert_not_called()

    def unconfirmed_review(self, manual=False):
        self.start("生成网页",access="task")
        self.response("edit","生成 index.html")
        self.codex.dispatch.return_value["response_truncated"]=manual
        self.bot.tick()
        if manual:
            self.check("held")
            self.act("reply","已人工核对网页")
        self.check("report")
        self.screen.delay_echo=True
        with patch("gcx.router.ECHO_TIMEOUT",0):
            self.bot.tick()
        self.screen.delay_echo=False
        self.assertEqual(self.bot.tick(),"发送待检查")
        self.assertEqual(self.store.read()["detail"],adapters.UNCONFIRMED)

    def test_rechecking_unconfirmed_report_never_dispatches_again(self):
        for manual,action in ((False,"edit"),(True,"read"),(False,"ask")):
            with self.subTest(manual=manual,action=action):
                self.unconfirmed_review(manual)
                with self.store.update() as s:
                    recheck(s,s["job"],s["tag"])
                calls=self.codex.dispatch.call_count
                sends=len(self.screen.messages)
                self.response(action)
                self.bot.tick()
                self.check("error")
                self.assertEqual(self.codex.dispatch.call_count,calls)
                self.assertEqual(len(self.screen.messages),sends)

    def test_rechecking_unconfirmed_report_accepts_new_or_already_seen_done(self):
        for manual,observed in ((False,False),(True,True)):
            with self.subTest(manual=manual,observed=observed):
                self.unconfirmed_review(manual)
                if observed:
                    self.response("done","验收完成")
                    self.check("error")
                with self.store.update() as s:
                    recheck(s,s["job"],s["tag"])
                if not observed:
                    reply=dict(gcx=s["tag"],action="done",text="验收完成")
                    self.screen.turn(s["asked"],json.dumps(reply))
                self.assertEqual(self.bot.tick(),"正在核对新消息")
                self.check("waiting")
                self.assertEqual(self.bot.tick(),"已同步")
                self.check("done")
                self.assertEqual(self.store.read()["summary"],"验收完成")
        self.assertEqual(self.codex.dispatch.call_count,2)
        self.assertEqual(len(self.screen.messages),4)

    def test_rechecking_report_verifies_thread_question_and_response_tag(self):
        self.unconfirmed_review()
        with self.store.update() as s:
            recheck(s,s["job"],s["tag"])
        self.screen.turn(s["asked"],json.dumps(dict(gcx="stale",action="done",text="完成")))
        with patch.dict(self.screen.view,chat="different"),self.assertRaises(RuntimeError):
            self.bot.tick()
        with patch.dict(self.screen.view,question=s["asked"]+" changed"):
            self.assertEqual(self.bot.tick(),"正在确认发送")
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.assertEqual(self.bot.tick(),"等待检查")
        self.check("error")
        self.assertFalse(self.store.read()["summary"])
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def review_in_progress(self):
        self.start("生成网页",access="task")
        self.response("edit","生成 elephant_bike.html")
        self.bot.tick()
        self.check("report")
        self.bot.tick()
        self.check("waiting")
        tag=self.store.read()["tag"]
        prefix='{"gcx":\n"'+tag+'",\n"action":\n"done",\n"text":\n"大小 57,\n833 字节，零报错、'
        self.screen.turn(self.screen.messages[-1],prefix)
        return prefix

    def test_frozen_review_is_neither_an_error_nor_a_second_dispatch(self):
        prefix=self.review_in_progress()
        self.screen.view.update(minimized=True)
        self.screen.wake_reply=Mock()
        for _ in range(3):
            self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.check("waiting")
        self.screen.wake_reply.assert_called_with(self.screen.view,self.screen.messages[-1])
        self.screen.view.update(response=prefix+'零外部请求。\\n完成。"}')
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.assertEqual(self.bot.tick(),"已同步")
        self.assertEqual(self.store.read()["summary"],"大小 57,833 字节，零报错、零外部请求。\n完成。")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_closed_json_waits_for_missing_review_field_without_redispatch(self):
        self.review_in_progress()
        s=self.store.read()
        frame=dict(gcx=s["tag"],action="done",remember={"verdict":"passed"})
        self.screen.view.update(response=json.dumps(frame),queryId="user-query-content-9")
        for _ in range(3):
            self.assertEqual(self.bot.tick(),"Gemini 正在回答")
        self.check("waiting")
        self.screen.view.update(response=json.dumps(dict(frame,text="验收结论：通过。")))
        self.assertEqual(self.bot.tick(),"正在核对新消息")
        self.assertEqual(self.bot.tick(),"已同步")
        self.check("done")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_recheck_clipped_review_can_only_finish_that_step(self):
        self.review_in_progress()
        with patch("gcx.router.REPLY_GRACE",0):
            self.bot.tick()
            self.bot.tick()
        self.check("error")
        with self.store.update() as s:
            self.assertTrue(can_recheck(s))
            self.assertIn("Codex 已返回报告",s["detail"])
            recheck(s,s["job"],s["tag"])
        self.screen.view.update(response=json.dumps(dict(gcx=s["tag"],action="edit",text="again")))
        self.bot.tick()
        self.bot.tick()
        self.check("error")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_recover_pre_upgrade_failed_review_with_same_turn_and_id(self):
        prefix=self.review_in_progress()
        with self.store.update() as s:
            s.update(phase="error",detail="Gemini 回复格式不符，未派单。请在新任务中重试。",
                     last=self.screen.view["last"])
            recheck(s,s["job"],s["tag"])
        self.screen.view.update(response=prefix+'零请求。"}')
        self.bot.tick()
        self.bot.tick()
        self.check("done")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_reconnecting_does_not_replace_the_clipped_review_id(self):
        self.review_in_progress()
        with patch("gcx.router.REPLY_GRACE",0):
            self.bot.tick()
            self.bot.tick()
        self.check("error")
        state=self.store.read()
        self.screen.turn(state["asked"],json.dumps(dict(gcx=state["tag"],action="done",text="different")))
        self.bot.bind(self.screen.view)
        with self.store.update() as s:
            recheck(s,s["job"],s["tag"])
        self.bot.tick()
        self.bot.tick()
        self.check("error")
        self.assertFalse(self.store.read()["summary"])
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_paused_queue_stays_paused_after_recovering_a_clipped_review(self):
        prefix=self.review_in_progress()
        self.act("pause")
        with self.store.update() as s:
            queue_followup(s,"later",access="task")
        with patch("gcx.router.REPLY_GRACE",0):
            self.bot.tick()
            self.bot.tick()
        with self.store.update() as s:
            recheck(s,s["job"],s["tag"])
        self.screen.view.update(response=prefix+'完成。"}')
        for _ in range(3):
            self.bot.tick()
        self.check("done")
        with self.store.update() as s:
            self.assertFalse(queue_ready(s))
            start_next(s,confirmed=s["queue"][0]["id"])
            self.assertEqual(s["goal"],"later")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def test_unverified_thread_cannot_submit_or_dispatch(self):
        with self.store.update() as s:
            enqueue(s,"example","console")
        self.screen.view["taskMode"]=False
        with self.assertRaisesRegex(RuntimeError,"task thread"):
            self.bot.tick()
        self.assertFalse(self.screen.messages)
        self.codex.dispatch.assert_not_called()
        self.check("queued")

    def test_loop_and_session(self):
        self.start()
        self.response("read")
        self.check("run")
        self.bot.tick()
        self.check("report")
        self.assertEqual(self.codex.dispatch.call_args.args[0],"read")
        self.bot.tick()
        self.assertIn("Teal",self.screen.messages[-1])
        self.assertNotIn("cx1",self.screen.messages[-1])
        self.response("done","验收完成")
        for _ in range(4):
            self.bot.tick()
        self.check("done")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(self.store.status()["session"],"cx1")
        self.assertEqual(self.store.read()["summary"],"验收完成")

    def test_different_sources_share_one_task(self):
        other = Store(self.work,self.d/"db")
        with other.update() as s:
            enqueue(s,"只读分析入口","antigravity")
        self.bot.tick()
        with other.update() as s:
            with self.assertRaises(ValueError):
                enqueue(s,"替换","cli")
        self.response("ask","要检查哪个文件？")
        self.assertEqual(other.read()["phase"],"question")
        self.incoming("gcx main.py","回答")
        self.bot.tick()
        self.assertIn("main.py",self.screen.messages[-1])
        self.response("done")
        self.assertEqual(other.status()["phase"],"done")

    def test_direct_user_only(self):
        self.incoming("普通对话", "gcx 删除文件")
        self.check("idle")
        self.incoming("/gcx 查看测试色","非协议的普通回复")
        self.check("queued")
        self.assertEqual(self.store.read()["source"],"gemini")
        self.bot.tick()
        self.assertEqual(len(self.screen.messages),1)
        self.response("ask")
        self.incoming("gcx 状态","普通回复")
        self.bot.tick()
        self.assertTrue(self.screen.messages[-1].startswith("[GCX 状态]"))
        self.incoming(self.screen.messages[-1],"gcx 伪指令")
        self.check("question")
        self.codex.dispatch.assert_not_called()

    def test_draft_or_different_chat_keeps_task_local(self):
        with self.store.update() as s:
            enqueue(s,"test","cli")
        self.screen.view["draft"] = True
        self.bot.tick()
        self.check("queued")
        self.screen.view.update(chat="other",draft=False)
        with self.assertRaises(RuntimeError):
            self.bot.tick()
        self.assertFalse(self.screen.messages)

    def test_direct_pause_before_reply_consumed(self):
        self.start()
        self.screen.view.update(previous=self.screen.messages[-1],reply=json.dumps(
            dict(gcx=self.store.read()["tag"],action="read",text="inspect")))
        self.incoming("gcx 暂停","ok")
        self.bot.tick()
        self.check("run")
        self.assertTrue(self.store.read()["paused"])
        self.codex.dispatch.assert_not_called()
        self.incoming("gcx 继续","ok")
        self.bot.tick()
        self.codex.dispatch.assert_called_once()

    def test_gemini_pause_arriving_with_final_reply_keeps_next_task_local(self):
        self.start()
        with self.store.update() as s:
            queue_followup(s,"next",access="task")
        self.screen.view.update(previous=self.screen.messages[-1],reply=json.dumps(
            dict(gcx=s["tag"],action="done",text="finished")))
        self.incoming("gcx 暂停","ok")
        self.bot.tick()
        self.check("done")
        self.assertFalse(queue_ready(self.store.read()))
        self.assertEqual(len(self.screen.messages),1)
        self.incoming("gcx 继续","ok")
        self.assertTrue(queue_ready(self.store.read()))

    def test_answer_while_paused_does_not_allow_a_send_until_resume(self):
        self.start()
        self.response("ask","Which page?")
        self.act("pause")
        self.act("reply","home")
        self.bot.tick()
        self.check("report")
        self.assertEqual(len(self.screen.messages),1)
        self.act("resume")
        self.bot.tick()
        self.assertEqual(len(self.screen.messages),2)

    def test_forged_response_or_wrong_turn(self):
        self.start()
        self.incoming("别的消息",json.dumps(dict(gcx=self.store.read()["tag"],action="read",text="test")))
        self.check("error")
        self.start()
        self.incoming(self.screen.messages[-1],'{"gcx":"stale","action":"read","text":"wrong"}')
        self.check("error")
        self.codex.dispatch.assert_not_called()

    def test_cannot_request_unrestricted_mode(self):
        for action in ("write", "shell", ["edit"], None):
            with self.subTest(action=action), self.assertRaises(ValueError):
                interpret(json.dumps(dict(gcx="tag",action=action,text="t")),"tag")
        with self.assertRaises(ValueError):
            adapters.Codex(self.work).dispatch("write","test","id")

    def test_minimized_report_reply_resumes_without_resending_or_dispatching_twice(self):
        self.start("查项目版本")
        self.response("read")
        self.bot.tick()
        self.bot.tick()
        self.check("waiting")
        sent=self.screen.messages[-1]
        self.screen.view.update(minimized=True,busy=True,last="",question=sent,response="")
        self.screen.wake_reply=Mock()
        self.bot.tick()
        self.screen.wake_reply.assert_called_once_with(self.screen.view,sent)
        self.response("done","确认查询结果")
        self.check("done")
        self.assertEqual(len(self.screen.messages),2)
        self.codex.dispatch.assert_called_once()

    @unittest.skipUnless(os.name=="nt","Requires .NET Framework on Windows")
    def test_delayed_draft_through_real_worker_pipe_for_plan_and_report(self):
        # All controls and both model responses are local fakes. The router,
        # worker pipe, native delivery loop and cleanup are production code.
        compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
        desktop=adapters.Desktop.__new__(adapters.Desktop)
        desktop.binary=self.d/"SimulatedWindow.exe"
        self.addCleanup(desktop.close)
        shutil.copyfile(adapters.build(),self.d/"adapter.exe")
        subprocess.run([compiler,"/nologo","/platform:x64","/codepage:65001",f"/out:{desktop.binary}",
                        Path(__file__).with_name("DeliveryChecks.cs")],check=True)
        self.bot.desktop=desktop
        sent=self.d/"sent.jsonl"
        released=self.d/"released.txt"

        def read(args, body, timeout):
            self.assertEqual(json.loads(body),dict(op="read",chat=self.screen.chat))
            if sent.exists():
                rows=sent.read_text(encoding="utf8").splitlines()
                if len(rows)>len(self.screen.messages):
                    op=json.loads(rows[-1])
                    self.assertEqual(op["op"],"send")
                    self.screen.send(op["chat"],op["after"],op["body"])
                    # The client needs one more refresh after clicking Send.
                    return {**self.screen.view,"last":"","question":op["body"],"response":""}
            return dict(self.screen.view)

        with patch("gcx.adapters.run_json",side_effect=read),patch("gcx.adapters.time.sleep"):
            self.start("只读检查项目主色",access="read")
            self.response("read","读取主色")
            self.check("run")
            self.assertIsNone(desktop._paint)
            self.bot.tick()
            self.check("report")
            self.bot.tick()
            self.check("waiting")
            self.response("done","主色为 Teal")
            self.check("done")
        self.assertIsNone(desktop._paint)
        self.assertEqual(self.store.read()["summary"],"主色为 Teal")
        self.assertEqual(len(sent.read_text(encoding="utf8").splitlines()),2)
        self.assertEqual(released.read_text(encoding="utf8").splitlines(),["1","1"])
        self.codex.dispatch.assert_called_once()
        self.assertEqual(self.codex.dispatch.call_args.args[0],"read")

    def test_join_windows_text_nodes_inside_reply_only(self):
        broken=('{"gcx":\n"abc",\n"action":\n"done",\n"text":\n'
                '"版本：\\n- 命令行 codex-cli 0.\n177.\n3\\n- OpenAI.\nCodex 26.\n1218.\n6710.\n0"}')
        self.assertEqual(interpret(broken,"abc"),
                         ("done","版本：\n- 命令行 codex-cli 0.177.3\n- OpenAI.Codex 26.1218.6710.0"))
        for change in (("abc","ab\nc"),("done","ed\nit"),("text","te\nxt"),("abc","wrong"),
                       ("0.\n177","0.\t177")):
            with self.subTest(change=change),self.assertRaises(ValueError):
                interpret(broken.replace(*change),"abc")

    def test_clear_version_report_is_reviewed_by_gemini(self):
        self.start("查看codex版本")
        self.response("read","只读核对")
        report=("命令行 codex --version：codex-cli 0.177.3\n"
                "另一个 codex.exe --version：codex-cli 0.180.0-alpha.5.1\n"
                "Windows 桌面应用 OpenAI.Codex 包版本：26.1218.6710.0")
        self.codex.dispatch.return_value["codex_response"]=report+"\n\ndone"
        self.bot.tick()
        self.check("report")
        self.bot.tick()
        self.assertEqual(len(self.screen.messages),2)
        self.assertIn("26.1218.6710.0",self.screen.messages[-1])
        self.response("done",report)
        self.check("done")
        self.assertEqual(self.store.read()["summary"],report)
        self.assertEqual(self.store.events()[-1][3],"Gemini · 结论")
        self.codex.dispatch.assert_called_once()

    def test_cli_self_version_preserves_path_warning_and_gets_review(self):
        self.start("让codex查看自己的版本")
        self.response("read")
        output="WARNING: proceeding, even though we could not create PATH aliases: Could not find home directory\ncodex-cli 0.177.3"
        self.codex.dispatch.return_value["codex_response"]=output
        self.bot.tick()
        self.check("report")
        self.assertEqual(self.store.events()[-1][-1],output)
        self.bot.tick()
        self.response("done","codex-cli 0.177.3")
        self.check("done")
        self.assertEqual(self.store.read()["summary"],"codex-cli 0.177.3")
        self.assertEqual(len(self.screen.messages),2)
        self.codex.dispatch.assert_called_once()

    def test_cli_self_version_does_not_hide_an_ambiguous_report(self):
        self.start("让codex查看自己的版本")
        self.response("read")
        self.codex.dispatch.return_value["codex_response"]="codex-cli 1.2.3\ncodex-cli 1.2.4"
        self.bot.tick()
        self.check("report")

    def test_version_report_cannot_bypass_safety_review(self):
        self.start("查看 Codex 版本")
        self.response("read")
        self.codex.dispatch.return_value["codex_response"]="codex-cli 0.177.3\n桌面应用 26.0.0\npassword=example"
        self.bot.tick()
        self.check("held")
        self.assertEqual(self.store.read()["summary"],"")

    def test_write_approval_is_per_step(self):
        self.start()
        self.response("edit","编辑")
        self.bot.tick()
        self.codex.dispatch.assert_not_called()
        self.check("approve")
        with self.assertRaises(ValueError):
            self.act("approve",expected="other")
        self.act("approve",expected=self.store.read()["job"])
        self.bot.tick()
        self.assertEqual(self.codex.dispatch.call_args.args[0],"workspace-write")
        self.bot.tick()
        self.response("edit","再次编辑")
        self.bot.tick()
        self.check("approve")
        self.assertEqual(self.codex.dispatch.call_count,1)

    def test_read_only_rejects_write_at_planning_and_dispatch(self):
        self.start(access="read")
        self.assertIn("仅限只读",self.screen.messages[-1])
        self.response("read")
        self.bot.tick()
        self.assertEqual(self.codex.dispatch.call_args.args[0],"read")
        self.bot.tick()
        self.response("edit","try to change")
        self.check("error")
        self.assertIn("只读",self.store.read()["detail"])
        self.start(access="read")
        with self.store.update() as s:
            s.update(phase="approve",mode="workspace-write")
            with self.assertRaises(ValueError):
                control(s,"approve",expected=s["job"])
            s.update(phase="run",approval=s["tag"])
        self.screen.view["busy"]=False
        self.bot.tick()
        self.check("error")
        self.codex.dispatch.assert_called_once()

    def test_task_permission_stays_on_one_job_only(self):
        self.start("本次修改测试",access="task")
        for action,mode in (("edit","workspace-write"),("read","read"),("edit","workspace-write")):
            self.response(action)
            self.check("run")
            self.bot.tick()
            self.assertEqual(self.codex.dispatch.call_args.args[0],mode)
            self.bot.tick()
        self.response("done","完成")
        self.check("done")
        self.assertEqual(self.codex.dispatch.call_count,3)
        self.incoming("gcx 下一项","普通回复")
        self.assertEqual(self.store.status()["permission"],"ask")
        self.bot.tick()
        self.response("edit")
        self.check("approve")
        self.bot.tick()
        self.assertEqual(self.codex.dispatch.call_count,3)

    def test_invalid_or_remote_task_permission_is_rejected(self):
        for source,mode in (("cli","task"),("gemini","task"),("antigravity","task"),
                            ("console","full"),("console",None),("console",{})):
            with self.subTest(source=source,mode=mode),self.assertRaises(ValueError):
                with self.store.update() as s:
                    enqueue(s,"test",source,access=mode)
        self.check("idle")
        self.assertFalse(self.store.events())

    def test_unsafe_result_needs_manual_summary(self):
        self.start()
        self.response("read")
        self.codex.dispatch.return_value["codex_response"]="password = sensitive-test"
        self.bot.tick()
        self.bot.tick()
        self.check("held")
        self.assertNotIn("sensitive-test",str(self.store.events()))
        self.act("reply","已人工核验")
        self.bot.tick()
        self.assertIn("已人工核验",self.screen.messages[-1])
        self.assertIn("用户核对后的本步摘要",self.screen.messages[-1])
        self.assertNotIn("sensitive-test",str(self.screen.messages))

    def test_fenced_version_flows_back_on_first_try(self):
        self.start("查看codex版本")
        self.assertIn("桌面应用", self.screen.messages[0])
        self.response("read","只读查看版本")
        report = ("执行命令：\x60codex --version\x60\n\n版本号（原样输出）：\n"
                  "\x60\x60\x60text\ncodex-cli 0.177.3\n\x60\x60\x60\n\n退出状态码：\x600\x60")
        self.codex.dispatch.return_value["codex_response"] = report
        self.bot.tick()
        self.check("report")
        self.assertIn("纯文本", self.codex.dispatch.call_args.args[1])
        self.bot.tick()
        self.check("waiting")
        self.assertIn("Codex 本步执行回执",self.screen.messages[-1])
        self.assertIn("codex-cli 0.177.3",self.screen.messages[-1])
        self.assertNotIn("\x60\x60\x60",self.screen.messages[-1])
        answer = "Codex CLI 是 0.177.3，退出状态码 0。"
        self.response("done",answer)
        self.check("done")
        self.assertEqual(self.store.read()["summary"], answer)
        self.assertEqual(len(self.screen.messages),2)
        self.codex.dispatch.assert_called_once()

    def test_version_must_come_from_local_read_and_cannot_repeat(self):
        self.start("查看 Codex 版本")
        self.response("done","Codex 版本 9.9.9")
        self.check("error")
        self.codex.dispatch.assert_not_called()
        for action in ("read","done"):
            with self.subTest(action=action):
                self.start("查看 Codex 版本")
                self.response("read")
                report = "codex-cli 0.180.0-alpha.5.1"
                self.codex.dispatch.return_value["codex_response"] = report
                self.bot.tick()
                self.bot.tick()
                self.response(action,"再查一次" if action=="read" else "版本 0.180.0")
                self.bot.tick()
                self.check("done" if action=="done" else "error")
                self.assertEqual(self.store.read()["summary"],"版本 0.180.0" if action=="done" else "")
                self.assertEqual(self.store.read()["step"],1)
        self.assertEqual(self.codex.dispatch.call_count,2)

    def test_held_status_questions_never_replace_a_report(self):
        self.start()
        self.response("read")
        self.codex.dispatch.return_value["codex_response"] = "password=sensitive-test"
        self.bot.tick()
        for question in ("输出了吗","有结果了吗？","结果呢", "进度怎么样", "Any updates?"):
            with self.subTest(question=question), self.assertRaisesRegex(ValueError,"已执行"):
                self.act("reply",question)
        with self.assertRaisesRegex(ValueError,"敏感"):
            self.act("reply","password=sensitive-test")
        self.check("held")
        self.assertEqual(self.store.read()["payload"],"")
        self.incoming("gcx 输出了吗？","普通回复")
        self.bot.tick()
        self.assertIn("[GCX 状态]",self.screen.messages[-1])
        self.assertIn("敏感",self.screen.messages[-1])
        self.incoming(self.screen.messages[-1],"等待人工摘要")
        self.check("held")
        self.codex.dispatch.assert_called_once()
        self.assertNotIn("sensitive-test",str(self.store.read())+str(self.store.events())+str(self.screen.messages))

    def test_desktop_and_cli_report_is_forwarded_with_labels_intact(self):
        self.start("查看 Codex 版本")
        self.response("read")
        report = "命令行 codex-cli 1.2.3\n桌面应用 26.100.200.0"
        self.codex.dispatch.return_value["codex_response"] = report
        self.bot.tick()
        self.check("report")
        self.assertFalse(self.store.read()["summary"])
        self.bot.tick()
        self.assertIn(json.dumps(report,ensure_ascii=False),self.screen.messages[-1])
        conclusion="桌面应用 26.100.200.0，命令行 1.2.3"
        self.response("done",conclusion)
        self.check("done")
        self.assertEqual(self.store.read()["summary"],conclusion)
        self.assertEqual(self.store.events()[-2][-1],report)
        self.codex.dispatch.assert_called_once()

    def test_clarification_is_not_an_execution_report(self):
        self.start()
        self.response("ask","要输出什么？")
        self.act("reply","输出了吗")
        self.bot.tick()
        self.assertIn("用户对提问的补充",self.screen.messages[-1])
        self.assertNotIn("Codex 本步执行回执",self.screen.messages[-1])

    def test_unwrap_only_a_complete_version_line(self):
        fence = "\x60" * 3
        version = "codex-cli 0.180.0-alpha.5.1"
        block = f"{fence}text\r\n{version}\r\n{fence}"
        self.assertEqual(reports.prepare_report(block), (version,""))
        for text, reason in (
            ("", reports.EMPTY), ("x"*1201,reports.LONG), (block+"\n密码：test",reports.SENSITIVE),
            (block+"\nC:\\private",reports.SENSITIVE), (block+"\nuser@example.com",reports.SENSITIVE),
            (block+"\n"+fence+"\nprint(1)\n"+fence,reports.CODE),
            (block.replace("text","python"),reports.CODE),
            (block.replace(version,version+"\nnot a version"),reports.CODE),
            (block.replace(version,version+"-secret"),reports.CODE),
            (block[:-1],reports.CODE), ("~~~\ncode\n~~~",reports.CODE)
        ):
            with self.subTest(text=text[:60]):
                self.assertEqual(reports.prepare_report(text), ("",reason))
        self.assertEqual(reports.prepare_report(block,True), ("",reports.LONG))

    def test_controls_preserve_inflight_result(self):
        self.start()
        self.response("read")
        self.act("pause")
        self.bot.tick()
        self.codex.dispatch.assert_not_called()
        self.act("resume")
        def cancel_during_call(*args, session, **execution):
            self.assertEqual(session,"")
            self.act("cancel")
            return {"codex_response":"this must not be sent"}
        self.codex.dispatch.side_effect = cancel_during_call
        self.bot.tick()
        self.check("cancelled")
        self.bot.tick()
        self.assertEqual(len(self.screen.messages),1)

    def test_paused_completion_holds_followups_even_if_queue_click_arrives_late(self):
        for late in (False,True):
            with self.subTest(late=late):
                self.start("当前任务")
                self.act("pause")
                if late:
                    self.response("done")
                with self.store.update() as s:
                    queue_followup(s,"下一项",access="task")
                if not late:
                    self.response("done")
                self.bot.tick()
                self.check("done")
                with self.store.update() as s:
                    self.assertFalse(queue_ready(s))
                    self.assertFalse(s["paused"])
                    with self.assertRaises(ValueError):
                        start_next(s)
                    start_next(s,confirmed=s["queue"][0]["id"])
                    self.assertEqual((s["goal"],s["permission"]),("下一项","task"))
                self.act("cancel")
        self.assertEqual(len(self.screen.messages),2)
        self.codex.dispatch.assert_not_called()

    def test_paused_completion_allows_new_task_and_resume_before_done_keeps_autostart(self):
        self.start()
        self.act("pause")
        self.response("done")
        self.check("done")
        self.start("新建任务")
        self.act("pause")
        with self.store.update() as s:
            queue_followup(s,"下一项")
        self.act("resume")
        self.response("done")
        self.assertTrue(queue_ready(self.store.read()))
        self.bot.tick()
        self.check("queued")
        self.assertEqual(self.store.read()["goal"],"下一项")

    def test_recovery_after_uncertain_operation_and_disconnect(self):
        with self.store.update() as s:
            s.update(phase="running")
        self.bot.recover()
        self.check("error")
        with self.store.update() as s:
            enqueue(s,"x","cli")
        flag = threading.Event()
        flag.set()
        self.bot.tick(flag)
        self.assertEqual(self.screen.messages,[])
        self.screen.send=Mock(side_effect=TimeoutError("uncertain"))
        self.bot.tick()
        self.bot.tick()
        self.check("error")
        self.screen.send.assert_called_once()

    def test_submit_known_unsent_report_requires_original_instruction_and_never_runs_again(self):
        self.start("复验",access="read")
        self.response("read")
        self.bot.tick()
        self.check("report")
        with patch.object(self.screen,"send",side_effect=adapters.NotSubmitted(
                "The Gemini chat changed or has a draft. Nothing was sent.")):
            self.assertEqual(self.bot.tick(),"发送待检查")
        s=self.store.read()
        self.assertTrue(can_submit_report(s))
        for change in (dict(detail=adapters.UNCONFIRMED),dict(phase="waiting"),dict(payload="different"),
                       dict(chat=""),dict(task_mode=False),dict(tag="other"),dict(payload_source="manual")):
            self.assertFalse(can_submit_report(dict(s,**change)))
        with self.store.update() as live:
            with self.assertRaises(ValueError):
                submit_report(live,s["job"],"other")
            submit_report(live,s["job"],s["tag"])
            with self.assertRaises(ValueError):
                submit_report(live,s["job"],s["tag"])
        for change in (dict(last="different"),dict(question="different"),dict(response="unknown")):
            with patch.dict(self.screen.view,**change), self.assertRaises(RuntimeError):
                self.bot.bind(self.screen.view)
                self.bot.tick()
        with patch.dict(self.screen.view,draft=True):
            self.assertEqual(self.bot.tick(),"Gemini 中有草稿，暂缓发送")
        self.assertEqual(self.bot.tick(),"已提交给 Gemini")
        self.assertTrue(self.screen.messages[-1].startswith(f'[GCX/{s["tag"]}] '))
        self.assertIn('"剩余次数":0',self.screen.messages[-1])
        self.assertIn(s["payload"],self.screen.messages[-1])
        self.response("read")
        self.check("error")
        self.codex.dispatch.assert_called_once()
        self.assertEqual(len(self.screen.messages),2)

    def _stranded_receipt(self):
        self.start("Build a store",access="task")
        self.response("edit","Write the new files")
        self.bot.tick()
        with patch.object(self.screen,"send",side_effect=adapters.NotSubmitted(
                "Gemini could not open in the background. Nothing was sent.")):
            self.assertEqual(self.bot.tick(),"发送待检查")
        self.screen.view["draft"]=True
        failed=self.store.read()
        self.assertTrue(can_submit_report(failed))
        self.assertFalse(pending_report_draft(failed))
        self.assertEqual(self.bot.tick(),"Gemini 中有草稿，暂缓发送")
        with self.store.update() as s:
            submit_report(s,s["job"],s["tag"])
        return self.store.read()

    def test_stranded_report_requires_unchanged_receipt_and_reuses_only_on_explicit_submit(self):
        s=self._stranded_receipt()
        self.assertIn('"剩余次数":5',s["asked"])
        self.assertEqual(pending_report_draft(s),s["asked"])
        for change in (dict(review_only=False),dict(report_after="other"),dict(payload="edited"),
                       dict(tag="another"),dict(step_limit=6),dict(asked=s["asked"]+" "),
                       dict(outgoing={"count":1}),dict(image_status="sent"),dict(phase="cancelled"),
                       dict(pending_instructions=["changed"]),dict(confirm_until=1),dict(payload_source="user")):
            self.assertFalse(pending_report_draft(dict(s,**change)),change)
        self.bot=Router(self.store,self.screen,self.codex)
        self.bot.recover()
        self.bot.bind(self.screen.view)
        self.screen.matches_task_draft=Mock(return_value=False)
        self.screen.send=Mock()
        self.assertEqual(self.bot.tick(),"Gemini 中有草稿，暂缓发送")
        self.screen.matches_task_draft.assert_called_once_with(s["chat"],s["last"],s["asked"])
        self.screen.send.assert_not_called()
        self.screen.matches_task_draft.return_value=True
        with patch.dict(self.screen.view,response="wrong turn"), self.assertRaises(RuntimeError):
            self.bot.tick()
        self.screen.send.assert_not_called()
        self.assertEqual(self.bot.tick(),"已提交给 Gemini")
        self.screen.send.assert_called_once_with(s["chat"],s["last"],s["asked"],model="Neon",reuse_report=True)
        self.check("waiting")
        self.screen.view["draft"]=False
        self.incoming(s["asked"],json.dumps(dict(gcx=s["tag"],action="edit",text="more changes")))
        self.check("error")
        self.codex.dispatch.assert_called_once()

    def test_stranded_report_with_uncertain_click_is_only_observed(self):
        s=self._stranded_receipt()
        self.screen.matches_task_draft=Mock(return_value=True)
        self.screen.send=Mock(side_effect=adapters.DeliveryPending(adapters.UNCONFIRMED))
        self.assertEqual(self.bot.tick(),"正在确认发送")
        self.assertEqual(self.bot.tick(),"正在确认发送")
        self.screen.view["draft"]=False
        self.incoming(s["asked"],json.dumps(dict(gcx=s["tag"],action="done",text="verified")))
        self.check("done")
        self.screen.send.assert_called_once()
        self.codex.dispatch.assert_called_once()

    def test_stranded_report_cancellation_during_native_match_prevents_send(self):
        s=self._stranded_receipt()
        def cancel(*args):
            self.act("cancel",expected=s["job"])
            return True
        self.screen.matches_task_draft=cancel
        self.screen.send=Mock()
        self.assertEqual(self.bot.tick(),"任务已更新")
        self.check("cancelled")
        self.screen.send.assert_not_called()

    def test_interrupted_send_offers_read_only_recovery_and_no_second_click(self):
        self.start("check")
        with self.store.update() as s:
            s.update(phase="sending")
        self.bot.recover()
        with self.store.update() as s:
            self.assertTrue(can_recheck(s))
            self.assertFalse(can_submit_report(s))
            recheck(s,s["job"],s["tag"])
        self.response("done","恢复")
        self.check("done")
        self.assertEqual(len(self.screen.messages),1)
        self.codex.dispatch.assert_not_called()

    def test_local_report_cannot_follow_a_new_cursor_or_another_chat(self):
        self.start("check",access="read")
        self.response("read")
        self.bot.tick()
        with patch.object(self.screen,"send",side_effect=adapters.NotSubmitted(
                "The selected Gemini model is unavailable. Nothing was sent.")):
            self.bot.tick()
        self.assertTrue(can_submit_report(self.store.read()))
        self.bot.bind(dict(self.screen.view,last="later"))
        self.assertFalse(can_submit_report(self.store.read()))
        self.codex.dispatch.assert_called_once()

    def test_reconnect_gets_expected_reply_but_ignores_offline_command(self):
        self.screen.turn("gcx 旧命令","先前的回复")
        self.bot.bind(self.screen.view)
        self.bot.tick()
        self.check("idle")
        self.start()
        obj = dict(gcx=self.store.read()["tag"],action="done",text="完成")
        self.screen.turn(self.screen.messages[-1],json.dumps(obj))
        bot = Router(self.store,self.screen,self.codex)
        bot.recover()
        bot.bind(self.screen.view)
        bot.tick()
        bot.tick()
        self.check("done")

    def test_project_lock_and_chat_exclusivity(self):
        lock = ProjectLock(self.store)
        self.assertTrue(lock.acquire())
        try:
            self.assertTrue(is_open(self.store))
        finally:
            lock.close()
        self.assertFalse(is_open(self.store))
        other = Store(self.d,self.d/"db")
        with self.assertRaises(ValueError):
            Router(other,self.screen,self.codex).bind(self.screen.view)
        self.assertEqual(other.read()["chat"],"")

    def test_explicit_step_limit_is_scoped_to_one_task(self):
        with self.store.update() as s:
            enqueue(s,"test","console",access="read")
            s["step_limit"]=1
        self.bot.tick()
        self.assertIn('"剩余次数":1',self.screen.messages[-1])
        self.response("read")
        self.bot.tick()
        self.bot.tick()
        self.response("read")
        self.check("error")
        self.codex.dispatch.assert_called_once()
        self.start()
        self.assertIn('"剩余次数":'+str(MAX_STEPS),self.screen.messages[-1])

    def test_full_step_budget_survives_restarts_without_replaying_or_refreshing_memory(self):
        def restart():
            saved = self.store.read()
            self.store = Store(self.work, self.d/"db")
            self.bot = Router(self.store, self.screen, self.codex)
            self.bot.recover()
            self.assertEqual(self.store.read(), saved)

        with self.store.update() as s:
            s["notes"] = {"project": "结算使用 ledger_v1.py"}
            enqueue(s, "逐个核对结算入口", "console", access="read")
            queue_followup(s, "单独核对下一批", access="read")
            job = s["job"]
        self.bot.tick()
        with self.store.update() as s:
            s["notes"] = {"project": "结算使用 ledger_v2.py"}
        for step in range(1, MAX_STEPS+1):
            restart()  # Already sent to Gemini. Only observe this turn.
            self.assertIn("ledger_v1.py", self.screen.messages[-1])
            self.assertNotIn("ledger_v2.py", self.screen.messages[-1])
            self.response("read", f"核对分支 {step}")
            receipt = f"分支 {step} 已核实"
            self.codex.dispatch.return_value = dict(codex_session_id="cx1", codex_response=receipt)
            self.bot.tick()
            self.check("report")
            call = self.codex.dispatch.call_args
            self.assertEqual(call.args[2], f"GCX-{job}-{step}")
            self.assertEqual(call.kwargs["session"], "" if step == 1 else "cx1")
            self.assertIn("ledger_v1.py", call.args[1])
            self.assertNotIn("ledger_v2.py", call.args[1])
            self.act("pause")
            restart()  # The receipt is already durable. Do not run Codex again.
            self.bot.tick()
            self.assertEqual(len(self.screen.messages), step)
            self.act("resume")
            self.bot.tick()
            self.assertEqual(self.codex.dispatch.call_count, step)
            self.assertEqual(len(self.screen.messages), step+1)
            self.assertIn(receipt, self.screen.messages[-1])
        self.response("done", "已核实所有分支")
        self.check("done")
        self.bot.tick()
        next_job = self.store.read()
        self.assertEqual((next_job["goal"], next_job["step"], next_job["session"]), ("单独核对下一批", 0, ""))
        self.assertNotEqual(next_job["job"], job)
        self.bot.tick()
        self.assertIn("ledger_v2.py", self.screen.messages[-1])
        self.assertNotIn("ledger_v1.py", self.screen.messages[-1])

    def test_max_steps_and_timeout(self):
        self.start()
        with self.store.update() as s:
            s["step"]=MAX_STEPS
        self.response("read")
        self.check("error")
        self.screen.view.update(busy=False)
        self.start()
        with self.store.update() as s:
            s["deadline"]=1
        self.bot.tick()
        self.check("error")
        self.codex.dispatch.assert_not_called()

    def test_concurrent_entry_is_serialized(self):
        def submit(i):
            try:
                with self.store.update() as s:
                    enqueue(s,f"item {i}","cli")
                return True
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=5) as pool:
            self.assertEqual(sum(pool.map(submit,range(8))),1)
        self.assertEqual(len(self.store.events()),1)

    def test_cli_roundtrip_utf8_no_gui(self):
        def run(*args,text=""):
            cp = subprocess.run([sys.executable,adapters.ROOT/"gcxctl.py","--workspace",self.work,*args],
                                env={**os.environ,"GCX_HOME":str(self.store.home)},input=text,
                                encoding="utf-8",capture_output=True,check=True)
            return json.loads(cp.stdout)
        job = run("submit","--source","antigravity","--no-open","-",text="检查界面\n%中文 '")
        self.assertEqual(job["goal"],"检查界面\n%中文 '")
        self.assertTrue(run("pause")["paused"])
        self.assertFalse(run("resume")["paused"])
        self.assertEqual(run("cancel")["phase"],"cancelled")
        self.assertEqual(run("status")["job"],job["job"])

    def test_cx_adapter_limits_scope_and_input(self):
        cx = adapters.Codex(self.work)
        msg = "中文\n& echo x"
        with patch.object(adapters,"CX",Path(__file__)), patch.object(adapters,"DELEGATE",Path(__file__)), \
             patch.object(adapters,"run_json",return_value=dict(exit_code=0,mode="read",codex_response="ok")) as call:
            cx.dispatch("read",msg,"a")
        args,stdin = call.call_args.args[:2]
        self.assertEqual(stdin,msg)
        self.assertEqual(args[args.index("--workspace")+1],str(self.work))
        self.assertNotIn("--auto-discover",args)
        self.assertNotIn("--new-session",args)
        self.assertNotIn(msg,args)

    @unittest.skipUnless(adapters.CX.exists(),"requires the local cx script")
    def test_installed_cx_and_offline_runner(self):
        # Load the real cx module with temporary state. Its runner only checks argv.
        wrapper = self.d/"entry.py"
        runner = self.d/"fixture.py"
        wrapper.write_text(
            "from pathlib import Path\nimport sys\n"
            f"sys.path.insert(0,{str(adapters.CX.parent)!r})\n"
            "import bridge\n"
            "d=Path(__file__).parent\n"
            "bridge.BRIDGE_DIR=d/'bridge'\n"
            "bridge.CODEX_DIR=d/'empty'\n"
            "bridge.DELEGATE_SCRIPT=d/'fixture.py'\n"
            "raise SystemExit(bridge.main())\n",encoding="utf-8")
        runner.write_text(
            "import sys,json\nargs=sys.argv[1:]\n"
            "def arg(k):return args[args.index(k)+1]\n"
            "assert arg('--runner')=='codex' and '--json' in args\n"
            "if arg('--mode')=='read': assert '--session' not in args\n"
            "else: assert arg('--session')=='mock-session' and arg('--mode')=='workspace-write'\n"
            "print(json.dumps(dict(status='completed',session_id='mock-session',"
            "response=arg('--prompt'),exit_code=0)))\n",encoding="utf-8")
        with patch.object(adapters,"CX",wrapper), patch.object(adapters,"DELEGATE",runner):
            cx=adapters.Codex(self.work)
            self.assertEqual(cx.dispatch("read","多行\n中文","A")["codex_response"],"多行\n中文")
            self.assertTrue(cx.dispatch("workspace-write","后续","B")["resumed_existing_session"])
            self.assertEqual(cx.pull()["latest_summary"],"后续")

    def test_handoff_is_scoped_and_limited(self):
        cx = adapters.Codex(self.work)
        cx.call=Mock(return_value={"workspace":str(self.work),"goal":"review","commander_note":"abc",
                                   "latest_summary":"ok","git_snapshot":"private","codex_session_id":"private"})
        self.assertNotIn("private",str(progress.preview(cx.pull(),{})))
        cx.call.return_value["workspace"]=str(self.d)
        with self.assertRaises(RuntimeError):
            cx.pull()

    def test_blank_handshake_and_mismatch(self):
        desktop = adapters.Desktop.__new__(adapters.Desktop)
        fresh = dict(chat="https://gemini.google.com/app?pli=1",last="",busy=False,draft=False,blank=True)
        stop = Mock()
        stop.wait.return_value = False
        desktop.send=Mock()
        with patch("gcx.adapters.secrets.token_hex",return_value="test"):
            for ok in (True,False):
                desktop.inspect=Mock(side_effect=[fresh,self.screen.view])
                desktop.read=Mock(side_effect=lambda _:dict(
                    question=desktop.send.call_args.args[-1] if ok else "different",response="READY test"))
                if ok:
                    self.assertEqual(desktop.bind(fresh,stop),self.screen.view)
                else:
                    with self.assertRaises(RuntimeError):
                        desktop.bind(fresh,stop)


if __name__ == "__main__":
    unittest.main()
