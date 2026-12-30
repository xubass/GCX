"""Offline production-settings checks, without opening GCX or submitting work."""
import sys

from playwright.sync_api import sync_playwright
from themes_browser import ROOT, STATE


def exercise(browser, locale, width, height):
    page = browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(3500)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.add_init_script("""
        localStorage.gcxLanguage='%s';
        window.messages=[];
        window.chrome = window.chrome || {};
        window.chrome.webview = {
          postMessage: message => messages.push(message),
          addEventListener: (name, fn) => window.deliver = data => fn({data})
        };
    """ % locale)
    state = dict(STATE,release=dict(version="1.0.5",current="1.0.5",previous="1.0.4",local=True))
    draft = "keep me / 保留草稿"
    def send(**extra):
        page.evaluate("data=>deliver(data)",dict(state,**extra))

    def open_settings(limit, **extra):
        if page.url == "about:blank":
            page.goto((ROOT/"ui/index.html").as_uri())
        else:
            page.reload()
        assert not errors,errors
        ready, = page.evaluate("messages")
        assert ready["cmd"]=="ready" and ready["parallelLimit"]==limit,ready
        send(**extra)
        page.fill("#entry",draft)
        page.click("[data-do=settings]")
        page.click("#settings-tab-tasks")

    def check_view(mode):
        assert not errors,errors
        assert page.input_value("#entry")==draft
        if "--screenshots" in sys.argv:
            page.locator("#modal").screenshot(path=str(ROOT/".build"/f"parallel-{locale}-{width}-{mode}.png"))
        dims=page.evaluate("""() => ['.settings-view','#settings-tasks','.limit-picker','.limit-heading',
          '.limit-choices','.limit-custom','.limit-auto'].map(selector=>{
            const e=document.querySelector(selector);
            return [selector,e.clientWidth,e.scrollWidth,e.clientHeight,e.scrollHeight];
          })""")
        assert all(w>=sw and h>=sh-1 for _,w,sw,h,sh in dims),dims

    def sent(count):
        last=page.evaluate("messages.at(-1)")
        assert last["cmd"]=="parallelLimit" and last["count"]==count,last
        assert page.evaluate("localStorage.parallelLimit")==str(count)

    auto=page.locator(".limit-modes button").last
    manual=page.locator(".limit-modes button").first
    field=page.locator("#customLimit")
    apply=page.locator(".limit-custom button")
    open_settings(3)
    assert page.inner_text(".limit-choices button[aria-pressed=true]")=="3"
    check_view("manual")
    for count in range(1,11):
        page.locator(".limit-choices button").nth(count-1).click()
        sent(count)
        assert field.input_value()==str(count)
    for invalid in ("0","33","-1","2.5",""):
        field.fill(invalid)
        assert apply.is_disabled() and field.get_attribute("aria-invalid")=="true"
        field.press("Enter")
        sent(10)
    check_view("invalid")
    field.fill("32")
    apply.click()
    sent(32)
    assert page.locator(".limit-choices button[aria-pressed=true]").count()==0
    field.fill("12")
    field.press("Enter")
    sent(12)
    open_settings(12,concurrency=12)
    assert field.input_value()=="12"
    auto.click()
    sent("auto")
    assert auto.get_attribute("aria-pressed")=="true" and not field.is_visible()
    send(concurrency=5,inUse=4,autoConcurrency=dict(cpu=43,memory=52,unavailable=False))
    assert page.inner_text("#slotCount")=="4 / 5"
    assert "5" in page.inner_text("#autoLimitValue") and "43%" in page.inner_text("#autoLimitSummary")
    check_view("auto")
    send(concurrency=3,autoConcurrency=dict(cpu=None,memory=None,unavailable=True))
    assert "3" in page.inner_text("#autoLimitSummary")
    check_view("fallback")
    open_settings("auto",concurrency=4,autoConcurrency=dict(cpu=29,memory=45,unavailable=False))
    assert auto.get_attribute("aria-pressed")=="true" and "4" in page.inner_text("#autoLimitValue")
    manual.click()
    sent(12)
    assert field.input_value()=="12"
    for legacy in ("1","2","3","999","1e1","-5","x"):
        page.evaluate("n=>localStorage.setItem('parallelLimit',n)",legacy)
        open_settings(int(legacy) if legacy in ("1","2","3") else 3)
    page.evaluate("localStorage.removeItem('parallelManualLimit');localStorage.parallelLimit='2'")
    open_settings(2)
    auto.click()
    open_settings("auto")
    manual.click()
    sent(2)
    assert not errors,errors
    page.close()
    print("PASS parallel settings", locale, width, height)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    exercise(browser,locale,*size)
        finally:
            browser.close()
