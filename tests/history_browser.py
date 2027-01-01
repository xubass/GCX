"""Navigate rendered turns without touching a live project or a model."""
import sys
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT=Path(__file__).resolve().parents[1]


def exercise(browser,lang,width,height):
    page=browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(3500)
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.add_init_script("""localStorage.setItem("gcxLanguage","%s");
        window.commands=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>commands.push(m),addEventListener:(n,f)=>window.deliver=data=>f({data})};
    """%lang)
    page.goto((ROOT/"ui/index.html").as_uri())
    path="D:/sample"
    chat="chat-sample"
    events=[]
    def turn(job,text):
        for role,body in [("user",text),("gemini","A short reply.")]:
            events.append(dict(id=len(events)+1,at="2026-12-29T13:24:00",job=job,role=role,
                               author="You" if role=="user" else "Gemini",text=body,
                               kind="Summary" if role=="gemini" else ""))
    def render(**changes):
        data=dict(type="state",path=path,name="sample",projects=[dict(path=path,current=True,name="sample")],
                  events=events,job="work",goal="Earlier task",phase="done",active=False,inputMode="chat",
                  installed=True,linked=True,chatLinked=True,busy="",error="",permission="ask")
        page.evaluate("data=>deliver(data)",{**data,**changes})
        assert not errors,errors
    def screenshot(name):
        if "--screenshots" in sys.argv and lang=="zh-CN":
            page.screenshot(path=ROOT/".build"/f"gcx-history-{name}-{width}.png")
    rail=page.locator("#turnHistory")
    marks=rail.locator("button")
    preview=page.locator("#turnPreview")
    thread=page.locator("#thread")
    def wait_for_layout():
        # Wait for the composer and the history ResizeObserver after a view change.
        page.evaluate("() => new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>r())))")
    def check_center():
        wait_for_layout()
        box=rail.bounding_box()
        grip=page.locator("#railResize").bounding_box() or page.locator("#layout").bounding_box()
        pane=thread.bounding_box()
        assert abs(box["y"]+box["height"]/2-grip["y"]-grip["height"]/2)<=1,(box,grip)
        assert pane["y"]<=box["y"] and box["y"]+box["height"]<=pane["y"]+pane["height"]
    def lengths():
        return marks.evaluate_all("els=>els.map(el=>parseFloat(getComputedStyle(el,'::before').width))")

    turn("work","Earlier task")
    turn(chat,"第一轮 <img src=x onerror=alert(1)>")
    for n in range(1,21):
        turn(chat,f"第 {n+1} 轮，查看生成的图片并确认尺寸。")
    render()
    expect(marks).to_have_count(21)
    expect(marks.last).to_have_attribute("aria-current","location")
    check_center()
    assert lengths()==[6]*20+[9]
    assert marks.last.bounding_box()["width"]==(22 if width>1050 else 18)
    assert rail.bounding_box()["x"]+rail.bounding_box()["width"]<=page.locator("#feed").bounding_box()["x"]
    page.fill("#entry","line\n"*6)
    check_center()
    page.click("#growEntry")
    if height>=800:
        check_center()
    else:
        wait_for_layout()
        assert rail.bounding_box()["y"]+rail.bounding_box()["height"]<=page.locator("#center").bounding_box()["y"]
    page.click("#growEntry")
    page.fill("#entry","keep my draft")
    check_center()
    page.evaluate("commands.length=0")
    screenshot("marks")
    marks.nth(12).hover()
    expect(preview).to_be_visible()
    assert ("历史记录" if lang=="zh-CN" else "Message history") in preview.inner_text()
    assert "13 / 21" in preview.inner_text() and "第 13 轮" in preview.inner_text()
    box=marks.nth(12).bounding_box()
    sizes=lengths()
    assert 15>=sizes[12]>sizes[11]>sizes[10]>sizes[9]>sizes[8]==6,sizes
    assert abs(sizes[11]-sizes[13])<0.2,sizes
    screenshot("preview")
    # The peak follows the pointer continuously without moving the click targets.
    x,y=box["x"]+box["width"]/2,box["y"]+box["height"]/2
    page.mouse.move(x,y+box["height"]/2)
    sizes=lengths()
    assert abs(sizes[12]-sizes[13])<0.2 and sizes[13]>sizes[14],sizes
    page.mouse.move(x,y+box["height"])
    sizes=lengths()
    assert sizes[13]>sizes[12]>sizes[11] and "14 / 21" in preview.inner_text()
    assert box==marks.nth(12).bounding_box()
    page.mouse.move(x+60,y)
    expect(preview).to_be_hidden()
    assert lengths()==[6]*20+[9]
    marks.nth(12).click()
    expect(preview).to_be_hidden()
    expect(marks.nth(12)).to_have_attribute("aria-current","location")
    target=page.locator("#feed>.user").nth(12)
    assert 0<=target.bounding_box()["y"]-thread.bounding_box()["y"]<30
    marks.nth(12).press("Home")
    expect(marks.first).to_be_focused()
    check_center()
    assert "<img" in preview.inner_text() and not preview.locator("img").count()
    assert lengths()[0]>lengths()[1]>lengths()[2]
    assert preview.bounding_box()["y"]>=thread.bounding_box()["y"]
    assert rail.locator('button[tabindex="0"]').count()==1
    page.keyboard.press("Enter")
    assert thread.evaluate("el=>el.scrollTop")<20
    page.keyboard.press("ArrowDown")
    expect(marks.nth(1)).to_be_focused()
    page.keyboard.press("Escape")
    expect(preview).to_be_hidden()
    thread.evaluate("el=>el.scrollTop=el.scrollHeight")
    expect(marks.last).to_have_attribute("aria-current","location")
    assert page.input_value("#entry")=="keep my draft" and page.evaluate("commands.length===0")
    # Keep the marks reachable when the conversation outgrows the viewport.
    for n in range(60):
        turn(chat,"A longer conversation "+str(n))
    render()
    expect(marks).to_have_count(81)
    expect(marks.last).to_have_attribute("aria-current","location")
    assert rail.evaluate("el=>el.scrollHeight>el.clientHeight && el.scrollTop>0")
    page.keyboard.press("Control+b")
    check_center()
    marks.last.press("Home")
    page.keyboard.press("Enter")
    expect(marks.first).to_have_attribute("aria-current","location")
    page.keyboard.press("End")
    expect(marks.last).to_be_focused()
    hint=preview.bounding_box()
    bounds=thread.bounding_box()
    assert hint["y"]+hint["height"]<=bounds["y"]+bounds["height"]
    page.keyboard.press("Enter")
    expect(marks.last).to_have_attribute("aria-current","location")
    page.keyboard.press("Control+b")
    page.locator(".task").filter(has_text="Earlier task").click()
    expect(marks).to_have_count(1)
    check_center()
    assert lengths()==[9]
    screenshot("single")
    marks.first.hover()
    assert lengths()==[11]
    expect(preview).to_contain_text("Earlier task")
    page.click("#chatMode")
    expect(marks).to_have_count(81)
    check_center()
    assert page.input_value("#entry")=="keep my draft"
    page.click("#new")
    expect(rail).to_be_hidden()
    expect(preview).to_be_hidden()
    assert not errors,errors
    page.close()
    print("PASS history",lang,width)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    exercise(browser,locale,*size)
        finally:
            browser.close()
