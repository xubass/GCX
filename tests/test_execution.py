"""Exercise the GCX choices using local fixtures. No model or user task is launched."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import gcx_dispatch
from gcx import adapters
from gcx.execution import model_catalog, options, resolve
from gcx.router import accept, interpret, request, Router, task_prompt
from gcx.state import Store, enqueue, queue_followup, start_next


class ExecutionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.work=self.root/"workspace"
        self.work.mkdir()
        env=patch.dict(os.environ,CODEX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        levels=[{"effort":level} for level in ("low","medium","high","xhigh","max")]
        models=[dict(slug="default",visibility="list",supported_reasoning_levels=levels),
                dict(slug="smaller",visibility="list",supported_reasoning_levels=levels[:3]),
                dict(slug="hidden",visibility="hide",supported_reasoning_levels=levels)]
        (self.root/"models_cache.json").write_text(json.dumps(dict(models=models)),encoding="utf8")
        self.config=self.root/"config.toml"
        self.original='model = "default"\nmodel_reasoning_effort = "max"'
        self.config.write_text(self.original,encoding="utf8")
        self.store=Store(self.work,self.root/"state")

    def test_scope_and_prompt(self):
        self.assertEqual(list(model_catalog()),["default","smaller"])
        for invalid in (dict(model="unknown"),dict(model="--help"),dict(model="hidden"),
                        dict(model="smaller",effort="max"),dict(effort="max --flag"),dict(strategy="write"),dict(strategy="fast"),
                        dict(sandbox="unsafe"),[],dict(effort=None)):
            with self.assertRaises(ValueError):
                options(invalid)
        for strategy,effort in [("standard","medium"),("deep","xhigh")]:
            s=dict(mode="workspace-write",goal="Build a page",request="edit",execution=options(dict(strategy=strategy)))
            self.assertEqual(resolve(s),("",effort))
            self.assertIn("只做一次集中检查",task_prompt(s))
            self.assertNotIn("修复复测",task_prompt(s))
        self.assertEqual(resolve(dict(mode="read")),("","low"))
        self.assertEqual(resolve(dict(mode="workspace-write",execution=dict(strategy="fast",effort="max"))),("","max"))

    def test_legacy_queue_preserves_fast_without_offering_it(self):
        s=self.store.read()
        enqueue(s,"active","console")
        queue_followup(s,"queued",workflow={"planning":True})
        item=s["queue"][0]
        item["execution"]["strategy"]="fast"  # entry saved before the upgrade
        s["phase"]="done"
        start_next(s)
        self.assertFalse(s["planning"])
        self.assertIn("最关键的使用路径",request(s,"t"))
        self.assertEqual(resolve(dict(s,mode="workspace-write")),("","low"))
        self.assertNotIn("discussion",s)

    def test_gemini_suggestion_and_queue_do_not_override_manual_choice(self):
        with self.store.update() as s:
            enqueue(s,"task","console",access="task",execution={"model":"smaller"})
            s["tag"]="this"
            self.assertIn("不追加测试",request(s,"this"))
            accept(s,json.dumps(dict(gcx="this",action="edit",text="save page",effort="high")))
            queue_followup(s,"next",execution=dict(strategy="deep",effort="low"))
        codex=Mock()
        codex.dispatch.return_value=dict(codex_response="saved")
        bot=Router(self.store,None,codex)
        bot.run_step(self.store.read())
        self.assertEqual(codex.dispatch.call_args.kwargs,dict(session="",model="smaller",effort="high"))
        with self.store.update() as s:
            self.assertEqual(s["phase"],"report")
            accept(s,json.dumps(dict(gcx="this",action="done",text="Gemini final")))
            self.assertEqual(s["summary"],"Gemini final")
            start_next(s)
            self.assertEqual(s["execution"]["strategy"],"deep")
            s.update(mode="read",suggested_effort="high")
            self.assertEqual(resolve(s),("","low"))
        self.assertEqual(self.config.read_text(encoding="utf8"),self.original)
        for key,value in [("effort","max"),("model","smaller"),("access","task")]:
            with self.assertRaises(ValueError):
                interpret(json.dumps(dict(gcx="id",action="edit",text="a",**{key:value})),"id")

    def test_independent_checks_in_one_round(self):
        s=self.store.read()
        enqueue(s,"优化商城","console",workflow={"visual":True})
        for prompt in (request(s,"this"),task_prompt(dict(s,mode="workspace-write",request="修改页面"))):
            self.assertIn("只做一次集中检查",prompt)
            self.assertIn("分别设置超时",prompt)
            self.assertIn("保留已完成的结果",prompt)
            self.assertIn("继续其余独立检查",prompt)
            self.assertNotIn("优先使用一个现有命令",prompt)
        self.assertNotIn("集中检查",task_prompt(dict(s,mode="read",request="查找入口")))

    def test_offline_browser_helper_is_scoped_to_web_checks_and_write_dispatch(self):
        key="GCX_BROWSER_CHECK"
        for strategy in ("standard","deep"):
            s=self.store.read()
            enqueue(s,"生成 index.html","console",execution=dict(strategy=strategy))
            job=dict(s,mode="workspace-write",request="实现筛选")
            self.assertIn("require(process.env."+key+")",task_prompt(job))
            self.assertNotIn(key,task_prompt(dict(job,mode="read")))
            self.assertNotIn(key,task_prompt(dict(job,goal="改后端日志",request="修改日志")))
        with patch.object(adapters,"CX",Path(__file__)), patch.object(adapters,"DELEGATE",Path(__file__)), \
                patch.object(adapters.subprocess,"run") as run:
            client=adapters.Codex(self.work)
            for mode in ("workspace-write","read"):
                run.return_value=Mock(returncode=0,stdout=json.dumps(dict(exit_code=0,mode=mode,codex_response="ok")))
                client.dispatch(mode,"offline","check")
                child=run.call_args.kwargs["env"]
                if mode=="workspace-write":
                    self.assertTrue(Path(child[key]).is_file())
                    self.assertEqual(Path(child[key]).name,"browser-check.cjs")
                else:
                    self.assertEqual(child.get(key),os.environ.get(key))

    @unittest.skipUnless(adapters.DELEGATE.is_file(),"local oil-delegate skill required")
    def test_real_runner_command_without_launching_it(self):
        delegate=gcx_dispatch.load(adapters.DELEGATE)
        gcx_dispatch.configure(delegate,"smaller","medium")
        for mode,scope in (("read","read-only"),("workspace-write","workspace-write")):
            for session in ("","example"):
                args,stdin,env=delegate.build_invocation("codex","codex",self.work,"test",session,mode,None)
                self.assertEqual(args[args.index("--model")+1],"smaller")
                self.assertIn('model_reasoning_effort="medium"',args)
                self.assertIn(f'sandbox_mode="{scope}"' if session else scope,args)
                self.assertEqual("resume" in args,bool(session))
                self.assertEqual(stdin,"test")
                self.assertEqual(args[-1],"-")
                self.assertFalse(env)
        with self.assertRaises(ValueError):
            delegate.build_invocation("codex","codex",self.work,"unsafe","","write",None)

    @unittest.skipUnless(adapters.CX.is_file() and adapters.DELEGATE.is_file(),"local skill scripts required")
    def test_real_bridge_transfers_options_to_delegate_with_fake_execution(self):
        # The child loads the installed modules but replaces the runner entry
        # point before parsing arguments. No Codex executable is started.
        entry=self.root/"offline.py"
        entry.write_text(f"import sys\nsys.path.insert(0,{str(adapters.ROOT)!r})\n"+"""
from pathlib import Path
import gcx_dispatch as dispatch, json, os
root=Path(__file__).parent
original=dispatch.load
def load(path):
    module=original(path)
    if path==dispatch.CX:
        module.BRIDGE_DIR=root/"bridge"
        module.CODEX_DIR=root/"empty"
    else:
        def offline():
            def arg(key): return sys.argv[sys.argv.index(key)+1]
            sid=arg('--session') if '--session' in sys.argv else None
            args,stdin,env=module.build_invocation(arg('--runner'),'offline',Path(arg('--workspace')),
                arg('--prompt'),sid,arg('--mode'),None)
            assert dispatch.KEY not in os.environ and stdin=='offline prompt'
            print(json.dumps(dict(status='completed',session_id='test-only',exit_code=0,
                                  response=json.dumps(args))))
            return 0
        module.main=offline
    return module
dispatch.load=load
dispatch.__file__=__file__
raise SystemExit(dispatch.main())
""",encoding="utf8")
        cx=adapters.Codex(self.work)
        with patch.object(adapters,"DISPATCH",entry):
            for session,model,effort in (("","smaller","medium"),("test-only","","low")):
                result=cx.dispatch("read","offline prompt","offline",session=session,model=model,effort=effort)
                args=json.loads(result["codex_response"])
                self.assertEqual("resume" in args,bool(session))
                self.assertEqual("--model" in args,bool(model))
                self.assertIn(f'model_reasoning_effort="{effort}"',args)
                self.assertIn("read-only",str(args))
