"""Offline navigation, theme and preference tests for the full-window settings page."""
from pathlib import Path
import json
import sys

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
STATE = dict(type="state", path="D:/example", name="example",
             projects=[dict(path="D:/example", name="example", current=True)],
             linked=True, busy="", chat="GCX", error="", events=[], session="", active=False,
             maxSteps=6, step=0, job="", phase="idle", installed=True, permission="ask")


def exercise(browser, language, width, height):
    page = browser.new_page(viewport=dict(width=width, height=height), offline=True,
                            color_scheme="light", reduced_motion="reduce")
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script("""
        if (!localStorage.gcxLanguage) localStorage.gcxLanguage = %s;
        window.messages = [];
        window.chrome = window.chrome || {};
        window.chrome.webview = {
          postMessage: message => messages.push(message),
          addEventListener: (name, fn) => window.deliver = data => fn({data})
        };
    """ % json.dumps(language))

    def check_tray(message):
        assert message["language"] == page.evaluate("localStorage.gcxLanguage")
        assert message["trayColors"] == page.evaluate("gcxTheme.trayColors")
        assert page.evaluate(r"/^(#[\da-f]{6} ){6}#[\da-f]{6}$/i.test(gcxTheme.trayColors)")
        assert message["trayColors"].split()[0] == page.evaluate(
            "getComputedStyle(document.documentElement).getPropertyValue('--panel').trim()")

    def load(palette, auto):
        if page.url == "about:blank":
            page.goto((ROOT / "ui/index.html").as_uri())
        else:
            page.reload()
        assert not errors, errors
        ready, = page.evaluate("messages")
        assert ready["cmd"] == "ready" and ready["autoConnect"] is auto
        assert page.get_attribute("html", "data-theme") == palette
        assert ready["frame"] == page.evaluate("gcxTheme.frame")
        check_tray(ready)
        page.evaluate("data=>deliver(data)", STATE)

    def selected():
        return page.get_attribute(".theme-choice[aria-pressed=true]", "data-palette")

    def check_group(group):
        assert page.get_attribute('[role=tab][aria-selected=true]', 'aria-controls') == "settings-"+group
        assert page.locator('[role=tabpanel]:visible').count() == 1
        assert page.locator("#settings-"+group).is_visible()
        assert page.evaluate("""() => ['.settings-view','.settings-tabs','[role=tabpanel]:not([hidden])']
          .every(selector=>{
            const node=document.querySelector(selector);
            return node.scrollWidth<=node.clientWidth && node.scrollHeight<=node.clientHeight+1;
          })"""), group
        if "--screenshots" in sys.argv:
            page.locator("#modal").screenshot(path=str(ROOT/".build"/f"settings-{group}-{language}-{width}.png"))

    def select(key):
        page.click(f'.theme-choice[data-palette="{key}"]')
        assert selected() == key
        assert page.evaluate("localStorage.gcxTheme") == key
        assert page.evaluate("messages.at(-1).cmd==='theme' && messages.at(-1).frame===gcxTheme.frame")
        check_tray(page.evaluate("messages.at(-1)"))
        assert page.input_value("#entry") == draft
        assert page.evaluate("""() => {
          const body = document.querySelector('#modalBody');
          return body.scrollWidth <= body.clientWidth && Array.from(
            body.querySelectorAll('.theme-choice'), b=>b.scrollWidth <= b.clientWidth).every(Boolean);
        }""")

    load("graphite", True)
    draft = "保留这份草稿 / keep this draft"
    page.fill("#entry", draft)
    page.click("[data-do=settings]")
    sections = ["appearance","tasks","shortcuts","connection","storage"]
    def check_tabs(names):
        assert page.get_by_role("tab").evaluate_all("tabs=>tabs.map(t=>t.id)")==[
            "settings-tab-"+name for name in names]
    check_tabs(sections)
    assert page.get_by_role("tablist").get_attribute("aria-orientation")=="vertical"
    assert page.locator("#modal").bounding_box()==dict(x=0,y=0,width=width,height=height)
    nav=page.get_by_role("tablist").bounding_box()
    assert nav["x"] + nav["width"] <= page.locator(".settings-content").bounding_box()["x"]
    assert page.locator(".settings-back").bounding_box()["y"] < nav["y"]
    page.click(".settings-back")
    assert not page.locator("#modal").is_visible() and page.input_value("#entry")==draft
    page.click("[data-do=settings]")
    check_group("appearance")
    assert selected() == "graphite" and page.locator(".theme-choice").count() == 6
    page.locator("#settings-tab-appearance").press("ArrowDown")
    check_group("tasks")
    page.keyboard.press("ArrowUp")
    check_group("appearance")
    page.keyboard.press("End")
    assert page.locator("[role=tab]").last.get_attribute("aria-selected")=="true"
    assert page.evaluate("messages.at(-1).cmd")== "storageInfo"
    page.click("#settings-tab-shortcuts")
    check_group("shortcuts")
    assert page.locator("#settings-shortcuts .shortcut").count()==3
    enter=page.locator("#settings-shortcuts input")
    enter.uncheck()
    assert page.evaluate("localStorage.sendWithEnter")=="0"
    page.click("#settings-tab-connection")
    check_group("connection")
    checkbox = page.get_by_role("checkbox", name="自动连接 Gemini" if language == "zh-CN"
                                else "Connect to Gemini automatically")
    assert checkbox.is_checked()
    assert page.locator("#settingsConnection .dot.online").count()==1
    page.evaluate("data=>deliver(data)", dict(STATE,linked=False))
    assert page.locator("#settingsConnection .dot.online").count()==0
    assert page.locator("#settings-connection").is_visible()
    page.locator("#settings-tab-connection").press("Home")
    assert page.locator("#settings-appearance").is_visible()
    assert page.input_value("#entry")==draft and page.get_attribute("#rights","data-access")=="ask"
    palettes = set()
    for key in ("graphite", "cloud", "midnight", "pine", "paper"):
        select(key)
        assert page.get_attribute("html", "data-theme") == key
        colors = page.evaluate(r"""async () => {
          await Promise.all(document.querySelector('#send').getAnimations().map(a => a.finished));
          const style = selector => getComputedStyle(document.querySelector(selector));
          const luminance = css => {
            const [r,g,b] = css.match(/\d+/g).map(n=>Number(n)/255)
              .map(n=>n<=0.04045?n/12.92:((n+0.055)/1.055)**2.4);
            return 0.2126*r+0.7152*g+0.0722*b;
          };
          const contrast = (a,b) => (Math.max(a,b)+0.05)/(Math.min(a,b)+0.05);
          const surfaces = ['html','#rail','#composer','#modal'].map(x=>style(x).backgroundColor);
          return {surfaces, contrast: [
            contrast(luminance(style('#entry').color),luminance(surfaces[2])),
            contrast(luminance(style('.settings-tabs [aria-selected=false]').color),luminance(style('.settings-rail').backgroundColor)),
            contrast(luminance(style('#send').color),luminance(style('#send').backgroundColor))
          ]};
        }""")
        assert min(colors["contrast"]) >= 4.5, (key, colors)
        palettes.add(tuple(colors["surfaces"]))
        if "--screenshots" in sys.argv and key in ("midnight","paper"):
            page.screenshot(path=str(ROOT/".build"/f"theme-{language}-{key}-{width}.png"))
    assert len(palettes) == 5
    select("system")
    assert page.get_attribute("html", "data-theme") == "cloud"
    page.emulate_media(color_scheme="dark")
    page.wait_for_selector("html[data-theme=graphite]",state="attached")
    assert selected() == "system"
    select("pine")
    page.emulate_media(color_scheme="light")
    page.click("#settings-tab-connection")
    checkbox.uncheck()
    assert page.evaluate("localStorage.gcxAutoConnect") == "0"
    page.click("#settings-tab-appearance")
    page.click('.locale-choices button[lang][aria-pressed=false]')
    assert selected() == "pine" and page.get_attribute("html","data-theme") == "pine"
    assert page.evaluate("document.activeElement.matches('.locale-choices [aria-pressed=true]')")
    check_tray(page.evaluate("messages.at(-1)"))
    assert page.input_value("#entry") == draft
    assert page.evaluate("messages.map(m=>m.cmd).filter(cmd=>cmd!=='theme')")==["ready","storageInfo"]
    load("pine", False)
    page.click("[data-do=settings]")
    assert selected() == "pine"
    page.click("#settings-tab-shortcuts")
    assert not enter.is_checked()
    page.click("#settings-tab-connection")
    page.get_by_role("checkbox", name="Connect to Gemini automatically" if language=="zh-CN"
                     else "自动连接 Gemini").check()
    page.click("#settingsConnection")
    assert page.locator("#servicePane").is_visible() and not page.locator(".settings-view").count()
    page.evaluate("localStorage.gcxTheme='unknown'")
    load("graphite", True)
    release = dict(version="1.0.1", current="1.0.1", previous="1.0.0", local=True)
    page.evaluate("data=>deliver(data)", dict(STATE, release=release))
    page.fill("#entry", draft)
    page.click("[data-do=settings]")
    check_group("appearance")
    check_tabs(sections+["startup","updates"])
    page.click("#settings-tab-updates")
    check_group("updates")
    assert "1.0.1" in page.inner_text("#settings-updates")
    assert not page.evaluate("messages.some(m=>m.cmd==='maintenance'||m.cmd==='startup')")
    locale=page.get_attribute("html","lang")
    search=page.get_by_role("searchbox")
    page.keyboard.press("Control+f")
    assert search.evaluate("el=>el===document.activeElement")
    search.fill("并行" if locale=="zh-CN" else "PARALLEL")
    check_group("tasks")
    assert page.get_by_role("tab").count()==1
    assert page.locator(".settings-caption:visible").count()==1
    assert page.inner_text(".settings-caption:visible")==("偏好设置" if locale=="zh-CN" else "Preferences")
    search.press("Enter")
    assert page.evaluate("document.activeElement.id")=="settings-tab-tasks"
    page.keyboard.press("Escape")
    check_tabs(sections+["startup","updates"])
    assert search.input_value()==""
    assert search.evaluate("el=>el===document.activeElement")
    search.fill("NoResult-Dummy")
    assert page.locator(".settings-empty").is_visible()
    assert not page.locator(".settings-pane:visible").count()
    page.click(".settings-empty button")
    check_group("tasks")
    search.fill("开机 自启动" if locale=="zh-CN" else "startup tray")
    check_group("startup")
    assert page.get_by_role("tab").count()==1
    assert page.evaluate("messages.at(-1).cmd==='startup' && !('enabled' in messages.at(-1))")
    for term in ("任务栏", "最小化", "system tray" if locale=="en" else "系统托盘", "taskbar"):
        search.fill(term)
        assert page.locator("#settings-startup").is_visible()
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    assert not page.locator("#modal").is_visible() and page.input_value("#entry")==draft
    page.click("[data-do=settings]")
    page.click("#settings-tab-startup")
    assert page.evaluate("messages.at(-1).cmd==='startup' && !('enabled' in messages.at(-1))")
    controls=page.locator("#settings-startup input")
    assert controls.count()==5 and page.locator("#settings-startup input:disabled").count()==5
    options=dict(hideOnStartup=True,minimizeToTray=False,keepRunning=True,showTrayIcon=True)
    def respond(enabled=True, **extra):
        page.evaluate("data=>deliver(data)",dict(type="startup",enabled=enabled,options=options,**extra))
    respond()
    check_group("startup")
    assert controls.evaluate_all("nodes=>nodes.map(n=>n.checked)") == [True,True,False,True,True]
    assert page.evaluate("""() => Array.from(document.querySelectorAll('#settings-startup input')).every(
        node=>node.getAttribute('aria-label')&&document.getElementById(node.getAttribute('aria-describedby')))""")
    for enabled in (False,True):
        page.click("#startupToggle")
        msg=page.evaluate("messages.at(-1)")
        assert msg["cmd"]=="startup" and msg["key"]=="startup" and msg["enabled"] is enabled
        assert page.locator("#startupToggle").is_disabled()
        respond(enabled)
        assert page.is_checked("#startupToggle") is enabled
    def change(key, value):
        toggle=page.locator("#"+key+"Toggle")
        toggle.press("Space")
        msg=page.evaluate("messages.at(-1)")
        assert msg["cmd"]=="startup" and msg["key"]==key and msg["enabled"] is value
        options[key]=value
        respond()
        assert toggle.is_checked() is value
    change("hideOnStartup",False)
    change("minimizeToTray",True)
    change("showTrayIcon",False)
    assert page.locator("#minimizeToTrayToggle").is_disabled() and not page.is_checked("#minimizeToTrayToggle")
    assert page.is_checked("#keepRunningToggle")
    change("keepRunning",False)
    change("showTrayIcon",True)
    assert page.is_checked("#minimizeToTrayToggle")
    page.click("#keepRunningToggle")
    respond(failedKey="keepRunning")
    assert not page.is_checked("#keepRunningToggle")
    assert ("重试" if locale=="zh-CN" else "Try again") in page.inner_text("#keepRunningHint")
    respond(False,failed=True)
    assert page.locator("#startupToggle").is_disabled()
    assert page.locator("#settings-startup input:enabled").count()==4
    page.click("#settings-tab-appearance")
    page.click("#settings-tab-startup")
    respond()
    assert controls.evaluate_all("nodes=>nodes.map(n=>n.checked)") == [True,False,True,False,True]
    page.click("#settings-startup button")
    assert page.evaluate("messages.at(-1).cmd")=="showWindow"
    assert page.locator("#modalFoot .primary").is_visible()
    page.click("#modalFoot .secondary")
    assert page.input_value("#entry")==draft
    assert not page.evaluate("messages.some(m=>m.cmd==='close')")
    page.click("[data-do=settings]")
    page.click("#settings-tab-updates")
    assert "1.0.0" in page.inner_text("#modalBody")
    assert page.locator("#checkUpdate").is_visible()
    assert page.locator("#installActions .secondary").count()==2
    if "--screenshots" in sys.argv:
        page.locator("#modal").screenshot(path=str(ROOT/".build"/f"release-{language}-{width}.png"))
    page.locator("#installActions .secondary").first.click()
    assert page.evaluate("messages.at(-1).action")=="publish"
    assert page.input_value("#entry")==draft
    page.click("[data-do=settings]")
    page.click("#settings-tab-updates")
    page.locator("#installActions .secondary").last.click()
    assert page.evaluate("messages.at(-1).action")=="rollback"
    page.evaluate("deliver({type:'closeRequest'})")
    assert page.evaluate("messages.at(-1).cmd")=="showWindow"
    page.click("#modalFoot .primary")
    assert page.evaluate("messages.at(-1).cmd")=="close"
    assert not errors, errors
    page.close()
    print("PASS themes", language, width, height)


if __name__ == "__main__":
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN", "en"):
                for size in ((1170,800), (688,490)):
                    exercise(browser, locale, *size)
        finally:
            browser.close()
