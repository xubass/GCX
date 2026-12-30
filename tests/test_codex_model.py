"""No external calls: use a private CLI index and an isolated GCX project."""
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from gcx.codex_model import cli_default, session_model
from gcx.gui import Console
from gcx.router import task_prompt
from gcx.state import control, enqueue, log, queue_followup, start_next


class ModelDisplay(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ,CODEX_HOME=str(self.home))
        env.start()
        self.addCleanup(env.stop)
        self.work = self.home/"一个 project's files"
        self.work.mkdir()
        self.start = "2026-12-01T11:30:00+00:00"
        self.ts = int(datetime.fromisoformat(self.start).timestamp())
        self.index = self.home/"state_5.sqlite"
        with closing(sqlite3.connect(self.index)) as db:
            db.execute("""CREATE TABLE threads(
                id TEXT, source TEXT, cwd TEXT, created_at INTEGER, updated_at INTEGER,
                first_user_message TEXT, model TEXT, reasoning_effort TEXT)""")

    def insert(self, sid, prompt="GCX", *, model="model-1", source="exec", cwd=None, timestamp=None):
        ts = timestamp or self.ts
        with closing(sqlite3.connect(self.index)) as db:
            db.execute("INSERT INTO threads VALUES(?,?,?,?,?,?,?,?)",
                       (sid,source,cwd or "\\\\?\\"+str(self.work),ts,ts,prompt,model,"max"))
            db.commit()

    def test_cli_preference_is_not_a_session(self):
        config = self.home/"config.toml"
        config.write_text('model="demo"\nmodel_reasoning_effort="high"\nprofile="test"\n'
                          '[profiles.test]\nmodel="demo-2"\nother="private"\n',encoding="utf-8-sig")
        self.assertEqual(cli_default(),dict(name="demo-2",effort="high"))
        self.assertIsNone(session_model(self.work,"missing"))
        config.write_text("bad TOML",encoding="utf8")
        self.assertIsNone(cli_default())
        self.insert("bad",model="unexpected\nprivate")
        self.assertIsNone(session_model(self.work,"bad"))
        (self.home/"state_10.sqlite").write_bytes(b"not a database")
        self.assertIsNone(session_model(self.work,"bad"))

    def test_live_lookup_is_scoped_to_new_matching_exec_thread(self):
        prompt="示例\n100%_check"
        params=dict(started=self.start,prompt=prompt)
        self.insert("earlier",prompt,timestamp=self.ts-1)
        self.insert("other",prompt,cwd=str(self.home))
        self.insert("desktop",prompt,source="vscode")
        self.insert("different","示例\n100XYcheck")
        self.insert("suffix",prompt+" other text")
        self.assertIsNone(session_model(self.work,**params))
        self.assertIsNone(session_model(self.work,"other"))
        self.assertIsNone(session_model(self.work,"earlier",started=self.start))
        self.insert("actual",prompt.replace("\n","\r\n")+"\r\n\r\n[oil-delegate runtime context]")
        self.assertEqual(session_model(self.work,**params),dict(name="model-1",effort="max"))
        self.insert("duplicate",prompt)
        self.assertIsNone(session_model(self.work,**params))
        self.assertEqual(session_model(self.work,"actual")["name"],"model-1")

    def test_task_time_and_model_survive_steps_and_project_changes(self):
        app = Console(self.work,self.home/"db")
        self.addCleanup(app.close)
        with patch("gcx.state.stamp",return_value=self.start), app.store.update() as s:
            enqueue(s,"goal","console")
            queue_followup(s,"next")
            s.update(phase="running",mode="read",request="step one",step=1,codex_started=self.start)
        first = app.store.read()
        self.insert("actual",task_prompt(first))
        app.snapshot()
        app.current.model_lookup.result(timeout=3)
        view = app.snapshot()
        self.assertEqual(view["taskSince"],self.start)
        self.assertEqual(view["codexModel"],dict(name="model-1",effort="max"))
        app.select(self.home)
        other = app.snapshot()
        self.assertIsNone(other["codexModel"])
        self.assertEqual(next(p for p in other["projects"] if p.get("active"))["taskSince"],self.start)
        app.select(self.work)
        app.router.finish(first,dict(codex_session_id="actual",codex_response="Result one"))
        self.assertEqual(app.snapshot()["taskSince"],self.start)
        with app.store.update() as s:
            s.update(phase="run",request="step two",tag="second")
        self.insert("actual2",model="model-2")
        with patch.object(app.router.codex,"dispatch",return_value=dict(
                codex_session_id="actual2",codex_response="Result two")):
            app.router.run_step(app.store.read())
        with app.store.update() as s:
            control(s,"pause")
            control(s,"resume")
            self.assertEqual(s["task_started"],self.start)
            s["phase"]="done"
        with app.store.update() as s:
            start_next(s)
        view = app.snapshot()
        self.assertNotEqual(view["taskSince"],self.start)
        self.assertIsNone(view["codexModel"])
        results=[e for e in view["events"] if e["role"]=="codex"]
        self.assertEqual([e["codexModel"]["name"] for e in results],["model-1","model-2"])
        self.assertEqual([e["text"] for e in results],["Result one","Result two"])
        with app.store.update() as s:
            for i in range(200):
                log(s,"系统",i)
        recent = app.snapshot()
        self.assertFalse(any(e["job"]==first["job"] for e in recent["events"]))
        app.handle(dict(cmd="loadOlder",path=app.store.path,before=recent["historyBefore"]))
        restored = [e for e in app.snapshot()["events"] if e["job"]==first["job"]]
        self.assertEqual([e for e in restored if e["role"]=="codex"],results)
        app.store.delete_thread(app.store.path,first["job"],restored[-1]["id"])
        with closing(app.store.connect()) as db:
            self.assertEqual(db.execute("select count(*) from execution_models").fetchone()[0],0)

    def test_previous_task_can_use_returned_session_id(self):
        app = Console(self.work,self.home/"db")
        self.addCleanup(app.close)
        self.insert("from-bridge")
        with app.store.update() as s:
            enqueue(s,"goal","console")
            del s["task_started"]
            s.update(phase="done",session="from-bridge",step=1,payload_source="codex")
            log(s,"Codex","OK")
        app.snapshot()
        app.current.model_lookup.result(timeout=3)
        view = app.snapshot()
        self.assertEqual(view["taskSince"],view["events"][0]["at"])
        self.assertEqual(view["events"][-1]["codexModel"],dict(name="model-1",effort="max"))

    def test_failed_call_has_model_and_duration_without_a_session_id(self):
        app = Console(self.work,self.home/"db")
        self.addCleanup(app.close)
        with patch("gcx.state.stamp",return_value=self.start), app.store.update() as s:
            enqueue(s,"test","console")
            s.update(phase="running",step=1,mode="read",request="step")
            log(s,"系统","第 1 步已交给 /cx · read")
        job = app.store.read()
        self.insert("failed",task_prompt(job))
        self.insert("later",task_prompt(job),timestamp=self.ts+10000)
        with patch("gcx.state.stamp",return_value="2026-12-01T11:32:25+00:00"):
            app.router.finish(job,error="/cx 调用失败。You’ve hit your usage limit. private")
        app.snapshot()
        app.current.model_lookup.result(timeout=3)
        view=app.snapshot()
        self.assertEqual(view["phase"],"error")
        self.assertEqual(view["events"][-1]["codexModel"]["name"],"model-1")
        self.assertIn("usage limit",view["events"][-1]["text"])
        self.assertNotIn("private",str(view))
