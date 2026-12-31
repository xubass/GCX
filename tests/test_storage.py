"""Exercise real filesystem switches only inside a disposable GCX profile."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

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
