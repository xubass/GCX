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
from gcx.router import interpret, request, task_prompt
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

    def test_fast_and_read_only(self):
        self.action("submit",text="inspect",permission="read",visual=True,collaborate=True,execution={"strategy":"fast"})
        self.assertFalse(self.store.read().get("visual"))
        self.router.tick()
        self.assertNotIn("自主规划",self.store.read()["asked"])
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
