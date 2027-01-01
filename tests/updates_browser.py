"""Offline update journeys using the shipped UI, a recording WebView and a virtual clock."""
import json
import sys

from playwright.sync_api import sync_playwright
from themes_browser import ROOT, STATE


RELEASE = dict(version="1.0.37", current="1.0.37", previous="1.0.36", local=False)
SIZE=17680384
CHANGES = [
    dict(kind="fixed", text="从托盘恢复后，补充要求不再重复显示。"),
    dict(kind="new", text="现在可以按关键词搜索历史任务。"),
    dict(kind="improved", text="长对话优先显示最近的消息，打开更快。"),
    dict(kind="fixed", text="取消选择图片后，输入框可以继续打字。"),
    dict(kind="improved", text="项目目录被移动后，可以直接重新选择路径。"),
]


def exercise(browser, lang, theme, width, height):
    page = browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror",lambda error: errors.append(str(error)))
    page.clock.install()
    page.add_init_script("""
        localStorage.gcxLanguage=%s;
        localStorage.gcxTheme=%s;
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>messages.push(m),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})};
    """ % (json.dumps(lang),json.dumps(theme)))

    def state(**extra):
        data = dict(STATE,release=RELEASE)
        data.update(extra)
        page.evaluate("data=>deliver(data)",data)
        assert not errors, errors

    def load(**extra):
        if page.url=="about:blank":
            page.goto((ROOT/"ui/index.html").as_uri())
        else:
            page.reload()
        state(**extra)

    def result(status="available",version="1.0.38",notes=CHANGES):
        data=dict(type="updateResult",status=status)
        if status=="available":
            data.update(version=version,notes=notes,size=SIZE)
        if status in ("available","current"):
            data["checked"]=page.evaluate("Math.floor(Date.now()/1000)")
        page.evaluate("data=>deliver(data)",data)
        assert not errors, errors

    def checks():
        return page.evaluate("messages.filter(m=>m.cmd==='checkUpdate').map(m=>m.manual)")

    def settings():
        page.click('[data-do=settings]')
        page.click("#settings-tab-updates")
        assert page.locator("#checkUpdate").is_visible()

    def fit():
        assert not errors, errors
        boxes = page.evaluate("""() => ['#modal','#modalBody','#modalFoot'].map(
          id=>{const n=document.querySelector(id);return [id,n.scrollWidth,n.clientWidth,n.getBoundingClientRect().bottom]})""")
        assert all(scroll<=client+1 and bottom<=height for _,scroll,client,bottom in boxes), boxes

    def capture(name):
        if "--screenshots" in sys.argv:
            (ROOT/".build").mkdir(exist_ok=True)
            page.screenshot(path=str(ROOT/".build"/f"update-{name}-{theme}-{width}.png"))

    load()
    page.clock.run_for(2400)
    assert not checks()
    page.clock.run_for(2000)
    assert checks()==[False]
    result()
    assert page.is_visible("#updateNotes")
    assert "1.0.37" in page.inner_text("#modalTitle") and "1.0.38" in page.inner_text("#modalTitle")
    assert page.locator("#updateItems li:visible").count()==3
    assert not page.evaluate("messages.some(m=>m.cmd==='maintenance')")
    assert page.inner_text("#modalFoot .primary")==("立即更新" if lang=="zh-CN" else "Update now")
    fit()
    capture("popup")
    page.click(".update-toggle")
    assert page.locator("#updateItems li:visible").count()==5
    fit()
    page.click(".update-toggle")
    page.click("#modal [data-do=dismiss]")
    assert not page.is_visible("#modal")
    assert not page.evaluate("localStorage.gcxLaterUntil")
    # Closing one dialog is not permission to suppress the next launch.
    page.clock.fast_forward(12*3600*1000+1000)
    assert checks()==[False,False]
    result()
    assert not page.is_visible("#modal")
    load()
    page.clock.run_for(4500)
    result()
    assert page.is_visible("#updateNotes")
    # Also reproduce a manual discovery, close via ×, then restart.
    page.keyboard.press("Escape")
    settings()
    page.click("#checkUpdate")
    result()
    assert page.is_visible("#updateNotes")
    page.click("#modal [data-do=dismiss]")
    assert not page.evaluate("localStorage.gcxLaterUntil")
    load()
    page.clock.run_for(4500)
    assert checks()==[False]
    result()
    assert page.is_visible("#updateNotes")
    page.click("#modalFoot .secondary")
    assert page.evaluate("Number(localStorage.gcxLaterUntil)-Date.now()>86390000")
    load()
    page.clock.run_for(4500)
    result()
    assert not page.is_visible("#modal")
    assert page.locator("[data-do=settings].update-dot").count()==1
    settings()
    assert page.evaluate("""document.querySelector("#availableUpdate span").textContent.includes(
        new Date(Number(localStorage.gcxLaterUntil)).toLocaleString(document.documentElement.lang,
          {dateStyle:"short",timeStyle:"short"}))""")
    capture("settings")
    page.click("#checkUpdate")
    assert checks()==[False,True] and page.is_disabled("#checkUpdate")
    result()
    page.click(".update-skip")
    assert page.is_visible("#settings-updates")
    assert not page.locator("[data-do=settings].update-dot").count()
    assert page.evaluate("localStorage.gcxSkippedUpdate")== "1.0.38"
    load()
    page.clock.run_for(4500)
    result()
    assert not page.is_visible("#modal")
    settings()
    page.click("#checkUpdate")
    result(notes=[dict(kind="fixed",text="<b>literal</b>")])
    assert page.inner_text("#updateItems span")=="<b>literal</b>" and not page.locator("#updateItems b").count()
    page.click("#modalFoot .primary")
    assert page.evaluate("messages.at(-1).action==='online' && messages.at(-1).version==='1.0.38'")
    assert not page.evaluate("'url' in messages.at(-1)")
    assert not page.is_visible("#modal")

    def progress(stage,identifier,**extra):
        build=dict(stage=stage,id=identifier,online=True,version="1.0.38",size=SIZE,received=0)
        build.update(extra)
        state(release=dict(RELEASE,build=build,current="1.0.38" if stage=="ready" else RELEASE["version"]))
        fit()

    progress("download","one")
    assert page.is_visible("#downloadMeter")
    page.focus("#modalFoot .primary")
    progress("download","one",received=SIZE//2)
    assert "50%" in page.inner_text("#downloadAmount")
    assert page.evaluate("document.activeElement.matches('#modalFoot .primary')")
    capture("download")
    page.click("#modalFoot .local-details")
    assert page.evaluate("messages.at(-1).action==='cancelDownload' && messages.at(-1).id==='one'")
    progress("download","one",cancelling=True,received=SIZE//2)
    assert page.is_disabled("#modalFoot .local-details")
    progress("cancelled","one")
    assert not page.is_visible("#modal")
    page.clock.run_for(3600)
    settings()
    page.click("#availableUpdate button")
    page.click("#modalFoot .primary")
    progress("download","two")
    progress("failed","two",message="Download failed. Check the network and retry.")
    assert page.is_visible("#localUpdate[data-screen=failed]")
    capture("retry")
    page.click("#modalFoot .primary")
    assert page.evaluate("messages.at(-1).action==='online' && messages.at(-1).version==='1.0.38'")
    progress("download","three")
    page.click("#modalFoot .primary")
    progress("download","three",received=SIZE//2)
    assert not page.is_visible("#modal")
    settings()
    assert page.is_disabled("#checkUpdate")
    assert "50%" in page.inner_text("#backgroundDownload")
    page.focus("#installActions button")
    progress("download","three",received=SIZE*3//4)
    amount=page.inner_text("#backgroundDownload")
    assert "75%" in amount and "MiB" in amount
    assert page.evaluate("document.activeElement.matches('#installActions button')")
    capture("background")
    page.click("#installActions button")
    assert page.is_visible("#downloadMeter") and amount==page.inner_text("#downloadAmount")
    progress("verify","three")
    assert not page.is_visible("#downloadMeter")
    progress("install","three")
    assert not page.is_visible("#modalFoot .local-details")
    capture("install")
    page.click("#modalFoot .primary")
    progress("ready","three")
    assert page.is_visible("#localUpdate[data-screen=ready]")
    assert ("安装完成" if lang=="zh-CN" else "Installed") in page.inner_text("#modalTitle")
    capture("ready")
    page.click("#modalFoot .secondary")
    assert not page.evaluate("messages.some(m=>m.action==='restart')")
    settings()
    assert page.is_disabled("#checkUpdate") and "1.0.38" in page.inner_text("#installActions")
    assert not page.evaluate("messages.some(m=>m.cmd==='downloadUpdate')")

    # A newer version waits for setup, other projects, the composer and existing dialogs.
    load(setup=dict(phase="checking"))
    page.clock.run_for(4400)
    result(version="1.0.39")
    assert not page.is_visible("#modal")
    state(backgroundActive=1)
    page.clock.run_for(3500)
    assert not page.is_visible("#modal")
    page.fill("#entry","keep this draft")
    state()
    page.clock.run_for(3500)
    assert not page.is_visible("#modal") and page.input_value("#entry")=="keep this draft"
    page.fill("#entry","")
    settings()
    page.clock.run_for(3500)
    assert page.is_visible("#settings-updates")
    page.keyboard.press("Escape")
    page.clock.run_for(3500)
    assert page.is_visible("#updateNotes")
    page.click("#modalFoot .secondary")
    assert page.evaluate("localStorage.gcxLaterUpdate")== "1.0.39"
    # A resident process can go a full day without restarting.
    page.clock.fast_forward(12*3600*1000+1000)
    assert checks()==[False,False]
    result(version="1.0.39")
    assert not page.is_visible("#modal")
    page.clock.fast_forward(12*3600*1000+1000)
    if len(checks())==3:
        result(version="1.0.39")
    assert page.is_visible("#updateNotes")
    page.keyboard.press("Escape")
    assert page.evaluate("Number(localStorage.gcxLaterUntil)<=Date.now()")
    load()
    page.clock.run_for(4500)
    result(version="1.0.39")
    assert page.is_visible("#updateNotes")
    page.keyboard.press("Escape")
    settings()
    page.locator("#setting-hint-updatePrompts").click()
    page.keyboard.press("Escape")
    load()
    page.clock.run_for(4500)
    result(version="1.0.40")
    assert not page.is_visible("#modal")
    settings()
    page.locator("#setting-hint-autoUpdates").click()
    load()
    page.clock.run_for(5500)
    assert not checks()
    settings()
    for code in ("offline","limited","invalid","current"):
        page.click("#checkUpdate")
        assert checks()[-1] and page.is_disabled("#checkUpdate")
        result(code)
        assert page.is_enabled("#checkUpdate") and page.is_visible("#settings-updates")
        assert not page.is_visible("#availableUpdate")
        assert "…" not in page.inner_text("#updateStatus")
    page.click("#checkUpdate")
    page.keyboard.press("Escape")
    result(version="1.0.41")
    assert not page.is_visible("#modal")
    settings()
    page.click("#availableUpdate button")
    assert page.is_visible("#updateNotes")
    state(release=dict(RELEASE,current="1.0.41"))
    assert not page.is_visible("#modal")
    settings()
    assert page.is_disabled("#checkUpdate") and "1.0.41" in page.inner_text("#installActions")

    page.evaluate("localStorage.clear()")
    load()
    page.clock.run_for(4500)
    page.evaluate("""notes=>deliver({type:'updateResult',status:'available',version:'1.0.38',notes,
      cached:true,checked:Math.floor(Date.now()/1000)-120})""",CHANGES)
    assert page.is_visible("#updateNotes")
    page.keyboard.press("Escape")
    settings()
    assert ("上次发现" if lang=="zh-CN" else "Offline") in page.inner_text("#updateStatus")
    page.keyboard.press("Escape")
    page.clock.fast_forward(3600*1000+1000)
    assert checks()==[False,False]
    result(version="1.0.39")
    assert page.is_visible("#updateNotes")

    page.evaluate("localStorage.clear()")
    load(release=dict(version="1.0.37",source=True))
    page.clock.run_for(6000)
    assert not checks()
    settings()
    assert not page.locator("#settings-tab-startup").count()
    page.click("#checkUpdate")
    result()
    assert page.is_visible("#updateNotes")
    assert page.inner_text("#modalFoot .primary")==("复制下载链接" if lang=="zh-CN" else "Copy download link")
    page.keyboard.press("Escape")
    assert not errors, errors
    page.close()
    print("PASS updates",lang,theme,width,height,flush=True)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for args in [("zh-CN","graphite",1170,800),("zh-CN","cloud",1170,800),
                         ("zh-CN","paper",390,560),("en","midnight",688,490),("en","pine",390,560)]:
                exercise(browser,*args)
        finally:
            browser.close()
