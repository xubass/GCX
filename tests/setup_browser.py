"""Offline first-use journeys against the real UI and a recording WebView."""
import json
from pathlib import Path

from playwright.sync_api import sync_playwright


ROOT = Path(__file__).resolve().parents[1]
PROJECT = dict(path="D:/Projects", name="Projects", current=True)
READY = dict(gemini="available", codex="ready", bridge="ready")


def exercise(browser, locale, width, height):
    page = browser.new_page(viewport=dict(width=width, height=height), reduced_motion="reduce")
    page.set_default_timeout(4000)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script("""
        localStorage.gcxLanguage=%s;
        localStorage.gcxTheme=%s;
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>messages.push(m),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})};
    """ % (json.dumps(locale), json.dumps("graphite" if locale=="zh-CN" else "cloud")))
    page.goto((ROOT/"ui/index.html").as_uri())

    def state(items=READY, phase="welcome", action="", component="", problems=None):
        data = dict(type="state", path=PROJECT["path"], name=PROJECT["name"], projects=[PROJECT],
                    linked=False, busy="", chat="", error="", events=[], session="", active=False,
                    maxSteps=6, step=0, job="", phase="idle", installed=True, permission="ask",
                    setup=dict(phase=phase, action=action, component=component, items=items, errors=problems or {}))
        page.evaluate("obj=>deliver(obj)",data)
        assert not errors, errors

    def last():
        return page.evaluate("messages.at(-1)")

    def fit():
        assert page.evaluate("""() => ['#modal','#modalBody','#setupList','#modalFoot'].every(
            selector=>{const e=document.querySelector(selector);return e.scrollWidth<=e.clientWidth+1})
            && document.querySelector('#modalFoot').getBoundingClientRect().bottom<=innerHeight""")

    assert last()["checkSetup"]
    state({},"checking","check")
    assert not page.is_visible("#modal")
    state(phase="done")
    assert not page.is_visible("#modal")
    page.reload()
    assert not last()["checkSetup"]
    page.evaluate("localStorage.removeItem('gcxSetupV1')")
    page.reload()
    missing=dict.fromkeys(READY,"missing")
    state(missing)
    assert page.is_visible("#setupList") and page.locator("#setupList button").count()==3
    assert not page.evaluate("messages.some(m=>m.cmd==='setup')")
    fit()
    if width>900:
        page.screenshot(path=str(ROOT/".build"/("setup-"+locale+".png")))
    page.click('[data-setup="all"]')
    assert last()["action"]=="install" and last()["component"]=="all"
    state(missing,action="install",component="bridge")
    assert not page.locator("#setupList button:enabled").count()
    assert page.locator('[data-state="busy"]').count()==1
    state(dict(READY,gemini="missing"),problems={"gemini":"signature"})
    assert page.locator('[data-state="failed"]').count()==1
    fit()
    page.click('[data-setup="gemini"]')
    assert last()["action"]=="install" and last()["component"]=="gemini"
    state(dict(READY,gemini="closed",codex="login"))
    page.click('[data-setup="gemini"]')
    assert last()["action"]=="login" and last()["component"]=="gemini"
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert last()["action"]=="check"
    state(dict(READY,codex="login"))
    assert page.is_visible('[data-setup="chat"]')
    page.click('[data-setup="codex"]')
    assert last()["action"]=="login" and last()["component"]=="codex"
    state()
    fit()
    page.click('[data-setup="enter"]')
    assert last()["action"]=="enter" and not page.is_visible("#modal")
    state(phase="done")
    page.click("[data-do=settings]")
    page.click("#settings-tab-connection")
    page.click("#settings-connection .row .secondary")
    assert last()["action"]=="check" and page.is_visible("#setupList")
    state(phase="done")
    assert page.locator("#setupList [data-state=ready]").count()==4
    page.click('[data-setup="connect"]')
    assert page.is_visible("#servicePane")
    page.keyboard.press("Escape")
    assert not page.is_visible("#modal")
    for choice in ("chat","later"):
        page.evaluate("localStorage.removeItem('gcxSetupV1')")
        page.reload()
        state(dict(missing,gemini="available"))
        fit()
        if choice=="chat":
            page.click('[data-setup="chat"]')
            assert page.evaluate("messages.at(-2).cmd==='setMode' && messages.at(-2).mode==='chat'")
            assert last()["action"]=="enter"
        else:
            page.keyboard.press("Escape")
            assert last()["action"]=="later"
        state(dict(missing,gemini="available"))
        assert not page.is_visible("#modal")
        page.reload()
        assert not last()["checkSetup"]
    assert not errors, errors
    page.close()
    print("PASS",locale,width,height,flush=True)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for language in ("zh-CN","en"):
                for size in ((1170,800),(688,490),(390,560)):
                    exercise(browser,language,*size)
        finally:
            browser.close()
