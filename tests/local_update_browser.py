"""Exercise the installed local update dialogs offline with the real WebView assets."""
import json
import sys

from playwright.sync_api import sync_playwright
from themes_browser import ROOT, STATE


RELEASE = dict(version="1.0.34", current="1.0.34", previous="1.0.33", local=True)
PROJECTS = [
    dict(path="D:/example", name="商城前端", current=True, phase="running",
         goal="调整商品详情页的移动端布局", active=True, linked=True, workJob="shop", step=3),
    dict(path="D:/orders", name="订单服务", phase="waiting",
         goal="验证订单状态同步", active=True, linked=True, workJob="orders", step=1),
]


def exercise(browser, lang, theme, width, height):
    page = browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(3500)
    errors = []
    page.on("pageerror",lambda error: errors.append(str(error)))
    page.add_init_script("""
        localStorage.gcxLanguage=%s;
        localStorage.gcxTheme=%s;
        localStorage.gcxAutoUpdates="0";
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>messages.push(m),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})};
    """ % (json.dumps(lang),json.dumps(theme)))
    page.goto((ROOT/"ui/index.html").as_uri())

    def deliver(data):
        page.evaluate("data=>deliver(data)",data)
        assert not errors, errors

    def state(**extra):
        deliver(dict(STATE,release={**RELEASE,**extra},projects=PROJECTS))

    def event(kind, **info):
        deliver(dict(type="maintenance",event=kind,**info))

    def check(name, capture=False):
        assert not errors, errors
        assert page.is_visible("#localUpdate") and page.get_attribute("#localUpdate","data-screen")==name, name
        boxes = page.evaluate("""() => ['#modal','#modalBody','#modalFoot'].map(
          id=>{const n=document.querySelector(id);return [id,n.scrollWidth,n.clientWidth,n.getBoundingClientRect().bottom]})""")
        assert all(scroll<=client+1 and bottom<=height for _,scroll,client,bottom in boxes), (name,boxes)
        if capture and "--screenshots" in sys.argv:
            (ROOT/".build").mkdir(exist_ok=True)
            page.screenshot(path=str(ROOT/".build"/f"local-{name}-{theme}.png"))

    def action(name):
        last = page.evaluate("messages.filter(m=>m.cmd==='maintenance').at(-1)")
        assert last["action"]==name, last
        return last

    def settings():
        page.click('[data-do=settings]')
        page.click("#settings-tab-updates")

    def build(stage):
        state(build=dict(id="one",stage=stage,version="1.0.35"),current="1.0.35" if stage=="ready" else "1.0.34")

    primary = "#modalFoot .primary"
    state()
    settings()
    assert "GitHub" in page.inner_text("#installActions")
    assert page.locator("#installActions button").first.inner_text() in ("打包更新","Build update")
    page.locator("#installActions button").first.click()
    action("publish")
    event("local",source="D:/开发目录/<script>bad()</script>",token="local-token")
    check("source")
    assert not page.locator("#localUpdate script").count()
    page.click(primary)
    assert action("confirmPublish")["token"]=="local-token"
    event("started")
    build("pack")
    check("progress")
    page.click(".local-details")
    assert page.is_visible("#localUpdate .local-source")
    build("verify")
    assert page.is_visible("#localUpdate .local-source")
    page.click(".local-details")
    check("progress",True)
    page.click(primary)
    build("install")
    assert not page.is_visible("#modal")
    settings()
    assert page.is_disabled("#checkUpdate")
    page.click("#installActions button")
    check("progress")
    page.keyboard.press("Escape")
    build("ready")
    check("ready",True)
    assert "2" in page.inner_text(".local-note")
    page.click("#modalFoot .secondary")
    build("ready")
    assert not page.is_visible("#modal")
    page.fill("#entry","待发送的需求")
    settings()
    page.click("#installActions .primary")
    check("draft")
    assert not page.evaluate("messages.some(m=>m.action==='restart')")
    page.click(primary)
    assert page.input_value("#entry")=="待发送的需求"
    page.fill("#entry","")
    for cancel in (True,False):
        settings()
        page.click("#installActions .primary")
        assert action("restart")["version"]=="1.0.35"
        check("checking")
        event("pause",token="pause-token",projects=PROJECTS,version="1.0.35")
        check("pause",True)
        assert page.locator(".local-project").count()==2
        if cancel:
            page.click("#modalFoot .secondary")
            action("restart")
    page.click(primary)
    assert action("confirmRestart")["token"]=="pause-token"
    state(current="1.0.35",restart=dict(stage="waiting",version="1.0.35"))
    check("waiting")
    page.keyboard.press("Escape")
    action("cancelRestart")
    event("cancelled")
    state(current="1.0.35")
    assert not page.is_visible("#modal")
    state(current="1.0.35",restart=dict(stage="saving",version="1.0.35"))
    check("saving")
    page.keyboard.press("Escape")
    check("saving")
    event("failed",message="Backup failed <img src=x>")
    state(current="1.0.35")
    check("failed")
    assert not page.locator("#localUpdate img").count()
    page.click(primary)
    page.reload()
    state(current="1.0.35",version="1.0.35",restored=dict(projects=PROJECTS))
    check("finished", True)
    assert not page.evaluate("messages.some(m=>m.action==='continueProject')")
    page.locator(".local-project button").first.click()
    assert action("continueProject")["project"]==PROJECTS[0]["path"]
    state(current="1.0.35",version="1.0.35",restored=dict(projects=PROJECTS[1:]))
    assert page.locator(".local-project button").count()==1
    page.click(primary)
    action("dismissRestore")
    page.reload()
    state()
    page.click("[data-do=settings]")
    state(current="1.0.35")
    assert page.is_visible(".settings-view")
    page.keyboard.press("Escape")
    page.wait_for_selector('#localUpdate[data-screen="ready"]')
    page.keyboard.press("Escape")
    state(current="1.0.35")
    assert not page.is_visible("#modal")
    assert not errors, errors
    page.close()
    print("PASS local update",lang,theme,width,height,flush=True)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for args in [("zh-CN","graphite",1170,800),("zh-CN","cloud",1170,800),
                         ("zh-CN","paper",390,560),("en","midnight",688,490),("en","pine",390,560)]:
                exercise(browser,*args)
        finally:
            browser.close()
