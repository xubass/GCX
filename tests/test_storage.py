"""Exercise real filesystem switches only inside a disposable GCX profile."""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from gcx import storage
from gcx.gui import Console
from gcx.instance import ProjectLock
from gcx.state import Store, enqueue, log


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base=Path(tmp.name).resolve()
        self.root=self.base/"original"
        self.target=self.base/"数据 and chats"
        self.work=self.base/"work"
        self.work.mkdir()
        env=patch.dict(os.environ,GCX_HOME=str(self.root))
        env.start()
        self.addCleanup(env.stop)
        self.store=Store(self.work,self.root)
        with self.store.update() as s:
            enqueue(s,"商城首页","console")
            s.update(phase="done",auto_notes={"progress":dict(text="已完成",job=s["job"],source="review",at="0")})
            log(s,"Gemini · 结论","通过")
        chat,_,_=self.store.begin_chat("","hello")
        self.store.finish_chat(chat,("https://gemini.google.com/app/test","turn","reply",[("png",b"png")]))
        for name in ("drafts/draft.bin","recent.txt","WebView2/EBWebView/Default/Local Storage/leveldb/preferences",
                     "WebView2/EBWebView/Default/Cache/data","WebView2/gcx-window.json"):
            path=self.root/name
            path.parent.mkdir(exist_ok=True,parents=True)
            path.write_bytes(name.encode())

    def fragment(self, size=5*1024**2):
        with closing(self.store.connect()) as db:
            db.execute("CREATE TABLE disposable(payload BLOB)")
            db.execute("INSERT INTO disposable VALUES(zeroblob(?))",(size,))
            db.execute("DROP TABLE disposable")
            db.execute("PRAGMA user_version=12")
            return db.execute("PRAGMA page_size").fetchone()[0]*db.execute("PRAGMA freelist_count").fetchone()[0]

    def contents(self,home):
        with closing(sqlite3.connect((home/storage.DB).as_uri()+"?mode=ro",uri=True)) as db:
            self.assertEqual(db.execute("PRAGMA integrity_check").fetchall(),[("ok",)])
            self.assertEqual(db.execute("PRAGMA foreign_key_check").fetchall(),[])
            return db.execute("PRAGMA user_version").fetchone(),sorted(db.iterdump())

    def test_storage_analysis_counts_only_identical_content_and_keeps_snapshot_bytes(self):
        payload = b"same-content" * 30000
        other = b"diff-content" * 30000
        chat, _, _ = self.store.begin_chat("", "private-message")
        self.store.finish_chat(chat, ("https://gemini.google.com/app/two","next","reply",
                                      [("png", v) for v in (payload, other, payload, payload)]))
        free = self.fragment(1024**2)
        backup = storage.snapshot(self.root)
        paths = [self.store.db, backup/storage.DB]
        before = [p.read_bytes() for p in paths]
        with closing(self.store.connect()) as db:
            messages = db.execute("SELECT message FROM events").fetchall()
        result = storage.analyze(self.root)
        self.assertEqual([p.read_bytes() for p in paths], before)
        current, copies = result["live"], result["backups"]
        self.assertEqual(current["imageCount"], 5)
        self.assertEqual(current["imageBytes"], 3+4*len(payload))
        self.assertEqual(current["largestImageBytes"], len(payload))
        self.assertEqual(current["duplicateImageCount"], 2)
        self.assertEqual(current["duplicateImageBytes"], 2*len(payload))
        self.assertEqual(current["messageBytes"], sum(len(m.encode("utf8")) for m, in messages))
        self.assertEqual(current["eventCount"], len(messages))
        self.assertEqual(current["freePageBytes"], free)
        self.assertEqual(copies["analyzed"], 1)
        self.assertEqual(copies["skipped"], 0)
        for k in ("databaseBytes", "freePageBytes", "imageBytes", "imageCount"):
            self.assertEqual(copies[k], current[k])
        self.assertNotIn("private-message", str(result))
        self.assertNotIn("same-content", str(result))
        self.assertNotIn(str(self.work), str(result))

    def test_analysis_skips_unique_image_bodies_and_unreadable_snapshots(self):
        chat, _, _ = self.store.begin_chat("", "second")
        self.store.finish_chat(chat, ("https://gemini.google.com/app/three","next","reply",[("png", b"longer")]))
        backup = storage.snapshot(self.root)
        (backup/storage.DB).write_bytes(b"SQLite format 3\x00" + b"x"*200)
        with patch.object(storage.hashlib, "sha256", side_effect=AssertionError("unexpected BLOB read")):
            result = storage.analyze(self.root)
        self.assertEqual(result["live"]["duplicateImageBytes"], 0)
        self.assertEqual(result["backups"]["analyzed"], 0)
        self.assertEqual(result["backups"]["skipped"], 1)
        self.assertTrue((backup/storage.DB).exists())

    def test_storage_analysis_cli_does_not_initialize_empty_or_upgrade_old_profile(self):
        home = self.base/"user's 旧库"
        home.mkdir()
        path = home/storage.DB
        def analyze():
            return json.loads(subprocess.check_output(
                [sys.executable,"-B","-X","utf8","gcxctl.py","storage","--analyze"],
                cwd=Path(__file__).resolve().parents[1], env={**os.environ,"GCX_HOME":str(home)}))
        self.assertIsNone(analyze()["live"])
        self.assertFalse(path.exists())
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE projects(workspace TEXT PRIMARY KEY, data TEXT)")
        before = path.read_bytes()
        result = analyze()["live"]
        self.assertEqual(result["imageCount"], 0)
        self.assertEqual(result["eventCount"], 0)
        self.assertEqual(before, path.read_bytes())

    def test_compact_in_open_window_preserves_records_and_reports_actual_bytes(self):
        app=Console(self.work,self.root)
        self.addCleanup(app.close)
        notices=[]
        app.emit=lambda kind,**fields:notices.append((kind,fields))
        free=self.fragment()
        before=storage.info(self.root)
        self.assertEqual(before["reclaimable"],free)
        self.assertEqual(before["databaseUsed"]+free,before["database"])
        self.assertEqual(before["images"],3)
        original=self.contents(self.root)
        with storage.access(self.root),closing(self.store.connect()) as observer:
            observer.execute("PRAGMA data_version").fetchone()
            app.handle(dict(cmd="storageCompact"))
            self.assertEqual(observer.execute("SELECT content FROM chat_images").fetchone(),(b"png",))
        kind,after=notices[-1]
        self.assertEqual(kind,"storageInfo")
        self.assertEqual(after["freed"],before["database"]-after["database"])
        self.assertGreater(after["freed"],4*1024**2)
        self.assertEqual(after["reclaimable"],0)
        self.assertEqual(after["count"],0)
        self.assertEqual(original,self.contents(self.root))
        self.assertEqual(storage.compact(self.root),0)
        self.assertIsNone(app.storage_change)
        self.assertFalse(app.scheduler.stopping)

    def test_compact_does_not_create_database_or_require_new_schema_for_info(self):
        self.assertEqual(storage.info(self.base)["reclaimable"],0)
        self.assertEqual(storage.compact(self.base),0)
        self.assertFalse((self.base/storage.DB).exists())
        with closing(sqlite3.connect(self.base/storage.DB)) as db:
            db.execute("CREATE TABLE projects(workspace TEXT PRIMARY KEY,data TEXT)")
        old=storage.info(self.base)
        self.assertEqual(old["images"],0)
        self.assertEqual(old["database"],old["databaseUsed"])

    def test_compact_rejects_conflicts_and_low_space_without_changes(self):
        self.fragment()
        original=self.contents(self.root)
        size=self.store.db.stat().st_size
        with storage._lease(self.root/".backup.lock",True):
            with self.assertRaisesRegex(ValueError,"pending tasks"):
                storage.compact(self.root)
        with closing(self.store.connect()) as writer:
            writer.execute("BEGIN IMMEDIATE")
            with self.assertRaisesRegex(ValueError,"pending tasks"):
                storage.compact(self.root)
        with patch.object(storage.shutil,"disk_usage",return_value=Mock(free=1)):
            with self.assertRaisesRegex(ValueError,"free disk space"):
                storage.compact(self.root)
        with patch.object(storage,"_verify",side_effect=ValueError("broken")):
            with self.assertRaisesRegex(ValueError,"broken"):
                storage.compact(self.root)
        self.assertEqual(original,self.contents(self.root))
        self.assertEqual(size,self.store.db.stat().st_size)

    def test_compact_checks_other_projects_queues_and_pending_chats(self):
        self.fragment()
        other=Store(self.base,self.root)
        with other.update() as s:
            enqueue(s,"other project","console")
        with self.assertRaisesRegex(ValueError,"pending tasks"):
            storage.compact(self.root)
        with other.update() as s:
            s.update(phase="done",queue=[dict(text="later")])
        with self.assertRaisesRegex(ValueError,"pending tasks"):
            storage.compact(self.root)
        with other.update() as s:
            s["queue"]=[]
        other.begin_chat("","waiting")
        with self.assertRaisesRegex(ValueError,"pending tasks"):
            storage.compact(self.root)

    def test_compact_backup_uses_quoted_path_keeps_live_database_and_rotates(self):
        self.fragment()
        original=self.contents(self.root)
        source=self.store.db.read_bytes()
        home=self.base/"user's 数据"
        home.mkdir()
        (home/storage.DB).write_bytes(source)
        storage.set_limit(home,1)
        first=storage.snapshot(home)
        self.assertEqual(original,self.contents(first))
        self.assertLess((first/storage.DB).stat().st_size,len(source)-4*1024**2)
        self.assertEqual((home/storage.DB).read_bytes(),source)
        with patch.object(storage,"_check_db",side_effect=ValueError("invalid")):
            with self.assertRaisesRegex(ValueError,"invalid"):
                storage.snapshot(home)
        self.assertEqual(list((home/"backups").iterdir()),[first])
        second=storage.snapshot(home)
        self.assertEqual(storage._snapshots(home),[second])
        self.assertFalse(first.exists())
        self.assertEqual(original,self.contents(second))

    def test_small_free_list_and_legacy_sqlite_use_online_backup(self):
        self.fragment(1024**2)
        with patch.object(storage.tempfile,"TemporaryDirectory",side_effect=AssertionError):
            first=storage.snapshot(self.root)
        self.assertEqual(storage.info(first)["reclaimable"],storage.info(self.root)["reclaimable"])
        self.fragment()
        with patch.object(sqlite3,"sqlite_version_info",(3,26,0)):
            second=storage.snapshot(self.root)
        self.assertEqual(storage.info(second)["reclaimable"],storage.info(self.root)["reclaimable"])
        self.assertEqual(self.contents(second),self.contents(self.root))

    def test_interrupted_vacuum_into_retries_cleanly_but_disk_errors_do_not_publish(self):
        self.fragment()
        original=self.contents(self.root)
        connect=sqlite3.connect
        error=sqlite3.OperationalError("interrupted")
        error.sqlite_errorcode=sqlite3.SQLITE_INTERRUPT
        class Interrupted(sqlite3.Connection):
            def execute(self,query,params=()):
                if query.startswith("VACUUM"):
                    Path(params[0]).write_bytes(b"partial")
                    raise error
                return super().execute(query,params)
        def fail_copy(*args,**kwargs):
            return connect(*args,**kwargs,factory=Interrupted)
        with patch.object(sqlite3,"connect",fail_copy):
            first=storage.snapshot(self.root)
            self.assertEqual(self.contents(first),original)
            self.assertEqual({p.name for p in first.iterdir()},{storage.DB,"drafts","recent.txt"})
            error.sqlite_errorcode=sqlite3.SQLITE_FULL
            with self.assertRaises(sqlite3.OperationalError):
                storage.snapshot(self.root)
        self.assertEqual(list((self.root/"backups").iterdir()),[first])
        self.assertEqual(self.contents(self.root),original)

    def test_move_and_restore(self):
        self.target.mkdir()
        previous=self.store.read()
        events=self.store.events()
        storage.set_limit(self.root,3)
        result=storage.migrate(self.root,self.target)
        self.assertEqual(storage.location(),self.target)
        self.assertTrue((Path(result["previous"])/storage.DB).is_file())
        self.assertEqual(storage.info(self.target)["limit"],3)
        self.assertEqual((self.target/"drafts/draft.bin").read_bytes(),b"drafts/draft.bin")
        self.assertTrue((self.target/"WebView2/gcx-window.json").is_file())
        self.assertTrue((self.root/storage.DB).samefile(self.target/storage.DB))
        moved=Store(self.work,self.target)
        self.assertEqual(moved.events(),events)
        self.assertEqual(moved.read(),previous)
        self.assertEqual(len(moved.sidebar_chats()),1)
        with storage.access(self.target):
            with self.assertRaisesRegex(ValueError,"Close other"):
                storage.migrate(self.target,self.root)
        with self.assertRaisesRegex(ValueError,"changed"):
            with storage.access(self.root):
                pass
        another=self.base/"third"
        storage.migrate(self.target,another)
        self.assertEqual(storage.location(),another)
        self.assertTrue((self.target/storage.DB).is_file())
        storage.migrate(another,self.root)
        self.assertEqual(storage.location(),self.root)
        self.assertFalse(storage._link(self.root))
        self.assertEqual(Store(self.work,self.root).events(),events)
        self.assertEqual(storage.info(self.root)["count"],3)

    def test_retention_skips_manual_and_incomplete_data(self):
        folder=self.root/"backups"
        corrupt=folder/"20250101-001100-feedface"
        corrupt.mkdir(parents=True)
        (corrupt/storage.DB).write_bytes(b"not a database")
        unusual=storage.snapshot(self.root)
        (unusual/"drafts"/"keep").mkdir()
        for name in ("manual",".pending-123","20251122-101112-feedface"):
            (folder/name).mkdir(parents=True)
            (folder/name/"keep").write_text("unmanaged")
        for i in range(7):
            with self.store.update() as s:
                log(s,"系统",str(i))
            latest=storage.snapshot(self.root)
        self.assertEqual(storage.info(self.root)["count"],5)
        self.assertEqual((latest/"drafts/draft.bin").read_bytes(),b"drafts/draft.bin")
        self.assertEqual(storage.set_limit(self.root,2),3)
        self.assertEqual(storage.info(self.root)["count"],2)
        self.assertEqual(len(list(folder.glob("*/keep"))),3)
        self.assertTrue((unusual/"drafts"/"keep").is_dir())
        self.assertEqual((corrupt/storage.DB).read_bytes(),b"not a database")
        for invalid in (0,101,True,None,"5",2.5):
            with self.assertRaises(ValueError):
                storage.set_limit(self.root,invalid)
        before=storage._snapshots(self.root)
        with patch.object(storage,"_check_db",side_effect=ValueError("failed")):
            with self.assertRaisesRegex(ValueError,"failed"):
                storage.snapshot(self.root)
        self.assertEqual(before,storage._snapshots(self.root))

    def test_reject_busy_unsafe_and_overwrite(self):
        self.target.mkdir()
        (self.target/"keep").write_text("keep")
        for path in (self.target,self.root,self.root/"inner",self.base,Path("relative")):
            with self.assertRaises(ValueError):
                storage.migrate(self.root,path)
        self.assertEqual((self.target/"keep").read_text(),"keep")
        elsewhere=self.base/"empty"
        lock=ProjectLock(self.store)
        self.assertTrue(lock.acquire())
        try:
            with self.assertRaisesRegex(ValueError,"Close other"):
                storage.migrate(self.root,elsewhere)
        finally:
            lock.close()
        with self.store.update() as s:
            enqueue(s,"unfinished","console")
        with self.assertRaisesRegex(ValueError,"Close other"):
            storage.migrate(self.root,elsewhere)
        self.assertFalse(elsewhere.exists())

    def test_failure_after_switch_rolls_back(self):
        validate=storage._check_db
        def fail_once(path):
            if storage._link(self.root) and path==self.root/storage.DB:
                raise RuntimeError("failed after switch")
            validate(path)
        events=self.store.events()
        with patch.object(storage,"_check_db",side_effect=fail_once):
            with self.assertRaisesRegex(RuntimeError,"after switch"):
                storage.migrate(self.root,self.target)
        self.assertFalse(storage._link(self.root))
        self.assertEqual(storage.location(),self.root)
        self.assertEqual(self.store.events(),events)

    def test_cache_preserves_preferences_and_data(self):
        path=self.root/"WebView2/EBWebView/Default"
        before=self.store.events()
        self.assertGreater(storage.info(self.root)["cache"],0)
        storage.clear_cache(self.root)
        self.assertFalse((path/"Cache").exists())
        self.assertTrue((path/"Local Storage/leveldb/preferences").exists())
        self.assertEqual(self.store.events(),before)

    def test_console_requires_native_candidate_and_one_use_confirmation(self):
        app=Console(self.work,self.root)
        self.addCleanup(app.close)
        notices=[]
        app.emit=lambda kind,**fields:notices.append((kind,fields))
        app.handle(dict(cmd="storageInfo"))
        self.assertEqual(notices[-1][1]["limit"],5)
        app.handle(dict(cmd="storageLimit",limit=8))
        self.assertEqual(storage.limit(self.root),8)
        app.handle(dict(cmd="storagePicked",path=str(self.target)))
        correct=notices[-1][1]["token"]
        for token in ("wrong",correct):
            with self.assertRaises(ValueError):
                app.handle(dict(cmd="storageCommit",token=token))
        self.assertIsNone(app.storage_change)
        app.handle(dict(cmd="storagePicked",path=str(self.target)))
        app.handle(dict(cmd="storageCommit",token=notices[-1][1]["token"],target="elsewhere"))
        self.assertEqual(app.storage_change[1],self.target)
        self.assertFalse(self.target.exists())
