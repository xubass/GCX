"""Offline settings and real controller, with disposable data and a simulated native folder choice."""
from contextlib import closing
import json
from pathlib import Path
import sys
import tempfile

from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gcx import storage
from gcx.gui import Console


def exercise(browser,locale,width,height,base):
    home=base/"GCX"
    app=Console(base,home)
    page=browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(4000)
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.add_init_script("""
        localStorage.setItem("gcxLanguage",%s);
        window.commands=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>commands.push(m),addEventListener:(n,f)=>window.put=d=>f({data:d})};
    """%json.dumps(locale))
    app.emit=lambda kind,**data:page.evaluate("d=>put(d)",dict(type=kind,**data))
    def sync():
        commands=page.evaluate("commands.splice(0)")
        for msg in commands:
            if msg["cmd"] not in ("ready","browseStorage"):
                app.handle(msg)
        assert not errors,errors
        return commands
    try:
        with closing(app.store.connect()) as db:
            db.execute("CREATE TABLE scratch(payload BLOB)")
            db.execute("INSERT INTO scratch VALUES(zeroblob(1048576))")
            db.execute("DROP TABLE scratch")
        page.goto((ROOT/"ui/index.html").as_uri())
        app.emit("state",**app.snapshot())
        page.click("[data-do=settings]")
        page.click("#settings-tab-storage")
        assert sync()[-1]["cmd"]=="storageInfo"
        assert str(home) in page.inner_text("#settings-storage")
        assert page.input_value("#backupLimit")=="5"
        zh=locale=="zh-CN"
        assert ("可回收空间" if zh else "Reclaimable space") in page.inner_text(".storage-legend")
        before=storage.info(home)
        assert before["reclaimable"]>=1048576
        assert page.locator(".storage-legend>div").count()==5
        assert page.evaluate("""n=>document.querySelector('.storage-usage strong').textContent.includes(storageSize(n))""",
                             sum(before[k] for k in ("database","profile","drafts","backups")))
        assert page.evaluate("""n=>document.querySelector('.storage-size').textContent===storageSize(n)""",
                             before["databaseUsed"]-before["images"])
        page.click("#compactDatabase")
        assert page.is_disabled("#compactDatabase")
        assert sync()[-1]["cmd"]=="storageCompact"
        assert ("已释放" if zh else "Freed") in page.inner_text("#storageControls")
        assert page.is_disabled("#compactDatabase")
        assert storage.info(home)["database"]<before["database"]
        assert page.evaluate("document.querySelector('#settings-storage').scrollWidth<=document.querySelector('#settings-storage').clientWidth")
        for _ in range(3):
            page.click("#storageControls .row:nth-child(4) button")
            sync()
        assert storage.info(home)["count"]==3
        page.fill("#backupLimit","0")
        assert page.locator("#backupLimit+button").is_disabled()
        page.fill("#backupLimit","2")
        page.click("#backupLimit+button")
        page.keyboard.press("Escape")
        sync()
        assert storage.info(home)["count"]==3
        page.fill("#backupLimit","2")
        page.click("#backupLimit+button")
        page.click("#modalFoot .danger")
        sync()
        assert page.input_value("#backupLimit")=="2"
        assert storage.info(home)["count"]==2
        target=base/"test volume"
        target.mkdir()
        page.click("#moveStorage")
        assert sync()[-1]["cmd"]=="browseStorage"
        app.handle(dict(cmd="storagePicked",path=str(target)))
        assert str(target) in page.inner_text("#modalBody")
        page.click("#modalFoot .primary")
        msg=sync()[-1]
        assert msg["cmd"]=="storageCommit" and "target" not in msg
        assert app.storage_change[1]==target and not any(target.iterdir())
        assert not errors,errors
        print("PASS data settings",locale,width)
    finally:
        page.close()
        app.close()


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for lang in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    with tempfile.TemporaryDirectory() as tmp:
                        exercise(browser,lang,*size,Path(tmp))
        finally:
            browser.close()
