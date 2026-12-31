"""Exercise both quota displays in the local WebView template with no network."""
import json
import sys
import time

from playwright.sync_api import sync_playwright

from themes_browser import ROOT, STATE


def exercise(browser, locale, palette, width, height):
    page = browser.new_page(viewport=dict(width=width, height=height), offline=True, reduced_motion="reduce")
    page.set_default_timeout(3500)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.add_init_script("""
        localStorage.gcxLanguage=%s;
        localStorage.gcxTheme=%s;
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={
          postMessage: msg=>messages.push(msg),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})
        };
    """ % (json.dumps(locale),json.dumps(palette)))
    page.goto((ROOT/"ui/index.html").as_uri())
    assert not errors, errors
    assert page.evaluate("messages.length===1 && messages[0].autoUsage===true")
    now = int(time.time())

    def send(gemini, codex):
        page.evaluate("data=>deliver(data)",dict(STATE,usage=dict(gemini=gemini,codex=codex)))

    def reading(short, weekly):
        return dict(status="ok", updatedAt=now,
                    windows=[dict(remaining=short, minutes=300, resetAt=now+6800),
                             dict(remaining=weekly, minutes=10080, resetAt=now+420000)])

    def screenshot(tag):
        if "--screenshots" in sys.argv:
            page.screenshot(path=str(ROOT/".build"/f"usage-{tag}-{locale}-{width}.png"))

    send(reading(94,62),reading(12,55))
    assert page.locator("#usageSummary b").all_text_contents()==["62%","12%"]
    page.fill("#entry","保留草稿")
    page.click("#usageButton")
    assert page.locator("#usagePanel:popover-open").count()==1
    assert page.locator("#modal").is_hidden()
    assert page.locator("#usagePanel progress").evaluate_all("rows=>rows.map(e=>e.value)")==[94,62,12,55]
    assert page.locator("#usagePanel [data-level=low]").count()==1
    assert page.evaluate("""() => ['#usagePanel','#usageButton','header','.usage-caption'].every(
        s=>Array.from(document.querySelectorAll(s)).every(n=>n.scrollWidth<=n.clientWidth+1))""")
    screenshot("both")
    send(dict(status="closed"),reading(0,55))
    assert page.locator("#usageSummary b").all_text_contents()==["—","0%"]
    assert page.locator("#usagePanel [data-level=empty]").count()==1
    assert page.locator("#usagePanel:popover-open").count()==1
    screenshot("closed")
    for reason,zh,en in (("settings-menu","设置","settings"),("return-link","侧栏","sidebar")):
        send(dict(reading(94,62),status="closed",reason=reason),reading(34,65))
        assert (zh if locale=="zh-CN" else en) in page.locator("#usageDetails").inner_text()
        assert page.locator("#usageSummary b").first.inner_text()=="62%"
        assert page.input_value("#entry")=="保留草稿"
    send(dict(status="foreground"),reading(34,65))
    assert ("前台" if locale=="zh-CN" else "background") in page.locator("#usageDetails").inner_text()
    send(dict(status="draft"),reading(34,65))
    assert ("草稿" if locale=="zh-CN" else "draft") in page.locator("#usageDetails").inner_text()
    # Same surface and still no refresh click. Gemini omits reset timestamps
    # on this version of the desktop usage page.
    live=dict(status="ok",updatedAt=now,windows=[
        dict(period="primary",minutes=300,remaining=98),
        dict(period="secondary",minutes=10080,remaining=99)])
    send(live,reading(34,65))
    assert page.locator("#usageSummary b").all_text_contents()==["98%","34%"]
    assert page.locator("#usagePanel progress").evaluate_all("rows=>rows.map(e=>e.value)")==[98,99,34,65]
    assert page.locator("#usageDetails .usage-account").first.locator("p").count()==0
    assert page.evaluate("messages.length===1")
    page.click("#refreshUsage")
    assert page.evaluate("messages.length===2 && messages.at(-1).cmd==='refreshUsage'")
    send(dict(status="closed",loading=True),dict(reading(0,55),loading=True))
    assert page.is_disabled("#refreshUsage")
    old = reading(15,42)
    old["windows"][0]["resetAt"]=now-60
    send(dict(old,status="closed"),dict(status="missing"))
    assert page.locator("#usageSummary b").all_text_contents()==["42%","—"]
    assert page.locator(".usage-item[data-level=cached] svg").count()==1
    assert page.locator("#usageDetails progress").count()==1
    page.keyboard.press("Escape")
    assert page.locator("#usagePanel").is_hidden()
    assert page.input_value("#entry")=="保留草稿"
    page.click("[data-do=settings]")
    page.click("#settings-tab-connection")
    page.locator('[aria-describedby="setting-hint-autoUsage"]').uncheck()
    assert page.evaluate("messages.at(-1).cmd==='autoUsage' && messages.at(-1).enabled===false")
    page.reload()
    assert page.evaluate("messages[0].autoUsage===false && messages[0].autoConnect===true")
    send({}, {})
    page.click("#usageButton")
    assert page.locator("#usagePanel progress").count()==0
    assert page.locator("#usageSummary b").all_text_contents()==["—","—"]
    assert not errors, errors
    page.close()
    print("PASS quota",locale,width,height)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            exercise(browser,"zh-CN","graphite",1170,800)
            exercise(browser,"en","cloud",688,490)
        finally:
            browser.close()
