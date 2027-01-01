"""Restart boundaries using real Store, Console, scheduler and backup files."""
from concurrent.futures import Future
from contextlib import closing
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from gcx import updater
from gcx.gui import Console
from gcx.installation import Release
from gcx.shell import main_loop
from gcx.state import control, enqueue, log, queue_followup, queue_ready


class RestartTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / "data"
        self.work = self.root / "商城前端"
        self.other = self.root / "订单服务"
        self.work.mkdir()
        self.other.mkdir()
        self.base = self.root / "Programs/GCX"
        self.first, self.second = (self.base / "versions" / (v+"-"+h*16)
                                   for v,h in [("1.0.34","a"),("1.0.35","b")])
        for folder in [self.first,self.second]:
            (folder/"runtime").mkdir(parents=True)
            (folder/"runtime/pythonw.exe").touch()
            (folder/"console.pyw").touch()
            version, prefix = folder.name.split("-")
            (folder/"release.json").write_text(json.dumps(dict(version=version,sourceHash=prefix*4)), "utf-8")
        (self.base/"GCX.exe").touch()
        self.active(self.second.name)
        self.messages = []
        self.open(self.first)

    def active(self, identity):
        (self.base/"active.json").write_text(json.dumps(dict(Current=identity, Source=str(self.root),
                                                      Python=str(self.root/"python.exe"))), "utf-8")

    def open(self, folder):
        c = Console(self.work, self.home)
        self.addCleanup(c.close)
        c.release = Release(folder)
        c.emit = lambda kind, **data: self.messages.append((kind, data))
        self.app = c
        self.m = c.maintenance

    def action(self, action, **args):
        self.app.handle(dict(cmd="maintenance", action=action, version="1.0.35", **args))

    def offer(self):
        self.action("restart")
        kind, data = self.messages[-1]
        self.assertEqual((kind, data["event"]), ("maintenance","pause"))
        self.assertFalse(self.m.restart)
        return data

    def confirm(self):
        self.action("confirmRestart", token=self.offer()["token"])
        self.assertEqual(self.m.restart["stage"],"waiting")

    def job(self, phase="queued", queue=True):
        with self.app.store.update() as s:
            enqueue(s,"任务进度", "console", access="read")
            if queue:
                queue_followup(s, "下一件事")
            s.update(phase=phase,step=3,tag="step3")
            log(s,"系统","任务已派发")
        return self.app.current

    def save(self):
        self.app.pulse()
        self.assertEqual(self.m.restart["stage"], "saving", self.messages)
        self.assertFalse(self.app.can_close())
        path = self.m.backup.result(timeout=8)
        self.app.pulse()
        self.assertTrue(self.m.relaunch, self.messages)
        return path

    def test_two_projects_wait_for_final_receipt_then_resume_independently(self):
        p = self.job("running")
        before = p.store.read()
        events = p.store.events()
        self.app.select(self.other)
        other = self.job("approve")
        self.app.select(self.work)
        f = Future()
        p.pending = "codex", f
        data = self.offer()
        self.assertEqual({i["path"] for i in data["projects"]}, {p.store.path,other.store.path})
        self.assertFalse(p.store.read()["paused"])
        self.action("confirmRestart",token=data["token"])
        with patch.object(self.app.scheduler,"schedule",side_effect=AssertionError("new dispatch")):
            self.app.pulse()
            self.assertFalse(p.stop.is_set())
            self.assertFalse(self.app.can_close())
            self.assertEqual(self.m.restart["stage"], "waiting")
            with patch("gcx.router.session_model",return_value=None):
                p.router.finish(before,dict(codex_response="已完成商品布局，测试通过。",codex_session_id="session-A"))
            self.app.pulse()
            self.assertFalse(self.m.backup)
            f.set_result("finished")
            saved = self.save()
        with closing(sqlite3.connect(saved/"projects.sqlite3")) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(),("ok",))
            saved_events = db.execute("select count(*) from events where workspace=?",(p.store.key,)).fetchone()[0]
            self.assertEqual(saved_events, len(p.store.events()))
            self.assertEqual(db.execute("select count(*) from projects where json_extract(data,'$.paused')=1").fetchone(),(2,))
        marker = self.m.relaunch
        self.assertNotIn("session-A", marker)
        self.assertNotIn(p.store.path, marker)
        with patch("gcx.maintenance.subprocess.Popen") as launch:
            self.m.launch()
            self.assertEqual(launch.call_args.args[0],[self.base/"GCX.exe",str(self.work)])
            self.assertEqual(launch.call_args.kwargs["env"]["GCX_REOPEN"],marker)
        self.app.close()
        self.open(self.second)
        self.m.restore(marker)
        self.app.startup()
        self.assertEqual(len(self.m.restored["projects"]),2)
        self.assertTrue(all(not item.pending for item in self.app.projects.values()))
        self.assertEqual(self.app.store.path,str(self.work))
        current = self.app.store.read()
        self.assertEqual((current["phase"],current["session"],current["paused"]),("report","session-A",True))
        for key in ["job","queue","step","tag","permission"]:
            self.assertEqual(current[key],before[key])
        self.assertEqual(self.app.store.events()[:len(events)], events)
        self.assertIn("已完成商品布局",current["payload"])
        self.action("continueProject",project=p.store.path)
        self.assertFalse(self.app.store.read()["paused"])
        self.assertEqual(self.app.store.read()["phase"],"report")
        self.assertTrue(other.store.read()["paused"])
        self.action("continueProject",project=other.store.path)
        self.assertFalse(other.store.read()["paused"])
        self.assertEqual(other.store.read()["phase"],"approve")
        self.assertEqual(self.m.restored["projects"],[])

    def test_no_active_project_needs_only_one_click_and_starts_nothing(self):
        self.action("restart")
        self.assertFalse(self.messages)
        self.save()
        self.assertEqual(json.loads(self.m.relaunch), [self.second.name,{}])

    def test_native_window_is_closed_only_after_backup(self):
        closed = threading.Event()
        def commands():
            yield '{"cmd":"ready","autoConnect":false,"autoUsage":false}'
            yield '{"cmd":"maintenance","action":"restart","version":"1.0.35"}'
            closed.wait(6)
        def record(line):
            if line.strip()=="!close":
                self.assertTrue(self.m.backup.done() and self.m.backup.result().is_dir())
                self.assertTrue(self.m.relaunch)
                closed.set()
        proc=Mock(pid=10,stderr=io.StringIO())
        proc.stdout.__iter__ = Mock(return_value=commands())
        proc.stdin.write.side_effect=record
        proc.poll.return_value=None
        proc.wait.return_value=0
        with patch("gcx.shell.build_shell",return_value="host"), patch("gcx.shell.subprocess.Popen",return_value=proc):
            main_loop(self.app)
        self.assertTrue(closed.is_set())

    def test_draining_collects_pending_gemini_reply_but_never_dispatches_next_step(self):
        p = self.job("waiting")
        p.linked=True
        def finish_reply(*args):
            with p.store.update() as s:
                s.update(phase="run", request="新步骤")
                log(s,"Gemini","规划回执")
            return "已同步"
        self.confirm()
        with patch.object(p,"tick",side_effect=finish_reply) as tick, patch.object(p.router,"run_step") as step:
            self.app.pulse()
            p.pending[1].result(timeout=5)
            self.save()
            tick.assert_called_once()
            step.assert_not_called()
        self.assertTrue(p.store.read()["paused"])
        self.assertEqual(p.store.read()["phase"],"run")
        self.assertEqual(p.store.read()["request"],"新步骤")

    def test_ordinary_chat_reply_is_written_before_the_backup(self):
        p=self.app.current
        p.chat_mode=True
        p.handle(dict(cmd="chatSubmit",path=p.store.path,thread="",text="保留这条消息"))
        reply=Future()
        self.app.scheduler.chat_active = p,reply
        self.confirm()
        self.app.pulse()
        self.assertFalse(self.m.backup)
        reply.set_result(("https://gemini.google.com/app/abc","last-reply","这是最新回复"))
        snapshot = self.save()
        with closing(sqlite3.connect(snapshot/"projects.sqlite3")) as db:
            self.assertEqual(db.execute("select pending from chats").fetchone(),(0,))
            self.assertEqual(db.execute("select message from events order by id").fetchall(),
                             [("保留这条消息",),("这是最新回复",)])

    def test_queued_followup_does_not_start_when_last_step_finishes(self):
        p = self.job("waiting")
        self.confirm()
        with p.store.update() as s:
            s["phase"] = "done"
            self.assertTrue(queue_ready(s))
        self.save()
        old = p.store.read()
        self.assertTrue(old["queue_paused"])
        self.assertFalse(queue_ready(old))
        marker = self.m.relaunch
        self.app.close()
        self.open(self.second)
        self.m.restore(marker)
        self.action("continueProject",project=p.store.path)
        after = p.store.read()
        self.assertNotEqual(after["job"], old["job"])
        self.assertEqual(after["goal"],"下一件事")
        self.assertFalse(after["queue"])
        self.action("continueProject",project=p.store.path)
        self.assertEqual(self.messages[-1][1]["event"],"failed")
        self.assertEqual(p.store.read()["job"],after["job"])

    def test_cancelling_while_waiting_does_not_pause_or_stop(self):
        p = self.job("running")
        self.confirm()
        self.app.pulse()
        self.action("cancelRestart")
        self.assertIsNone(self.m.restart)
        self.assertFalse(p.store.read()["paused"] or p.stop.is_set())
        self.assertFalse(self.m.relaunch)

    def test_single_use_confirmation_is_bound_to_all_affected_jobs(self):
        p = self.job()
        data = self.offer()
        self.app.select(self.other)
        self.job()
        for token in (data["token"],"invented"):
            self.action("confirmRestart",token=token)
            self.assertEqual(self.messages[-1][1]["event"], "failed")
            self.assertFalse(self.m.restart)
            self.assertFalse(p.store.read()["paused"])
        self.confirm()
        # A CLI job replacement during drain must roll back the entire transaction.
        with self.app.store.update() as s:
            s["job"]="surprise"
        self.app.pulse()
        self.assertIsNone(self.m.restart)
        self.assertFalse(p.store.read()["paused"])
        self.assertFalse(self.app.store.read()["paused"])

    def test_backup_error_leaves_window_open_and_work_resumable(self):
        p = self.job()
        self.confirm()
        with patch("gcx.maintenance.storage.snapshot",side_effect=OSError("disk full")):
            self.app.pulse()
            self.assertIsInstance(self.m.backup.exception(timeout=8),OSError)
            self.app.pulse()
        self.assertEqual(self.messages[-1][1]["message"], "disk full")
        self.assertFalse(self.m.relaunch or self.app.scheduler.stopping or p.stop.is_set())
        with p.store.update() as s:
            self.assertTrue(s["paused"])
            control(s,"resume",expected=s["job"])
        self.assertFalse(p.store.read()["paused"])

    def test_local_preview_created_during_drain_prevents_restart(self):
        p = self.job("running")
        self.confirm()
        with p.store.update() as s:
            s["phase"]="held"
            p.router._held = s["job"], s["step"], "private excerpt"
        self.app.pulse()
        self.assertFalse(self.m.restart)
        self.assertIn("local-only",self.messages[-1][1]["message"])
        self.assertNotIn("private excerpt",str(self.messages))
        self.assertFalse(p.stop.is_set())

    def test_tampered_install_or_switched_target_cannot_restart(self):
        for identity in [self.first.name, "../untrusted", "1.0.35-"+"d"*16]:
            self.active(identity)
            self.action("restart")
            self.assertEqual(self.messages[-1][1]["event"],"failed")
            self.assertFalse(self.m.restart)
        self.active(self.second.name)
        self.action("restart")
        self.active(self.first.name)
        self.app.pulse()
        self.assertFalse(self.m.restart or self.m.relaunch)

    def test_background_build_is_single_and_does_not_freeze_the_scheduler(self):
        self.active(self.first.name)
        self.action("publish")
        token = self.messages[-1][1]["token"]
        self.assertEqual(self.messages[-1][1]["source"],str(self.root))
        f = Future()
        with patch.object(self.app.local_pool,"submit",return_value=f) as submit:
            self.action("confirmPublish",token=token)
            self.action("confirmPublish",token=token)
            submit.assert_called_once()
            submit.call_args.args[-1](("verify","1.0.35"))
        with patch.object(self.app.scheduler,"schedule") as schedule:
            self.app.pulse()
            schedule.assert_called_once()
        self.assertFalse(self.app.can_close())
        self.assertEqual(self.m.view()["build"]["stage"],"verify")
        self.active(self.second.name)
        f.set_result("1.0.35")
        self.app.pulse()
        self.assertEqual(self.m.view()["build"]["stage"],"ready")
        self.assertEqual(self.m.view()["current"],"1.0.35")
        self.assertFalse(self.m.restart)

    def test_online_transfer_only_uses_checked_asset_and_does_not_pause_work(self):
        self.active(self.first.name)
        self.app.updates = updater.Checker(self.home,"1.0.34")
        self.app.updates.available = updater.Asset("1.0.35",1024,"a"*64)
        project = self.job("queued")
        pending = Future()
        with patch.object(self.app.local_pool,"submit",return_value=pending) as submit:
            self.action("online",url="https://example.org/bad.exe",digest="b"*64,size=25)
            self.action("online")
            self.action("publish")
            submit.assert_called_once()
            callback,transfer,progress = submit.call_args.args
            self.assertEqual(callback,self.app.release.install_online)
            self.assertEqual(transfer.asset,self.app.updates.available)
            self.assertEqual(self.m.build["stage"],"download")
            progress(("download","1.0.35",512))
        with patch.object(self.app.scheduler,"schedule") as schedule:
            self.app.pulse()
            schedule.assert_called_once()
        self.assertFalse(self.app.can_close())
        self.assertEqual(self.m.view()["build"]["received"],512)
        self.action("cancelDownload",id="stale")
        self.assertFalse(self.m.build.get("cancelling"))
        self.action("cancelDownload",id=self.m.build["id"])
        self.assertTrue(self.m.build["cancelling"])
        pending.cancel()
        self.m.poll_build()
        self.assertEqual(self.m.build["stage"],"cancelled")
        self.assertFalse(self.m.restart or self.m.worker or project.store.read()["paused"])
        self.assertTrue(self.app.updates.select("1.0.35"))

    def test_already_paused_steps_remain_paused_and_never_automatically_resume(self):
        p = self.job("run")
        with p.store.update() as s:
            control(s, "pause")
        before = p.store.events()
        self.action("restart")
        self.save()
        self.assertEqual(p.store.events(),before)
        marker=self.m.relaunch
        self.app.close()
        self.open(self.second)
        self.m.restore(marker)
        self.app.automatic=True
        self.app.startup()
        self.app.pulse()
        self.assertTrue(self.app.store.read()["paused"])
        self.assertIsNone(self.app.current.pending)


if __name__=="__main__":
    unittest.main()
