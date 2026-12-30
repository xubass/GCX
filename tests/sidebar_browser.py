"""Exercise the GCX rail and its deletion handler against disposable projects."""
import json
from pathlib import Path
import sys
import tempfile

from playwright.sync_api import expect, sync_playwright

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gcx.gui import Console
from gcx.state import Store, enqueue, log


def finish(store, title):
    with store.update() as s:
        enqueue(s,title,"console")
        s["phase"]="done"
        log(s,"Gemini · 结论","任务已完成。")


def exercise(browser,lang,width,height,home):
    workspace=home/"tets_GCX"
    workspace.mkdir()
    other=home/"gemini_codex"
    other.mkdir()
    other_store=Store(other,home/"state")
    finish(other_store,"查看 Codex 版本")
    app=Console(workspace,home/"state")
    page=browser.new_page(viewport=dict(width=width,height=height),offline=True,reduced_motion="reduce")
    page.set_default_timeout(4000)
    errors=[]
    page.on("pageerror",lambda exc: errors.append(str(exc)))
    page.add_init_script("""
        localStorage.setItem('gcxLanguage',%s);
        window.chrome=window.chrome||{};
        window.commands=[];
        window.chrome.webview={postMessage:m=>commands.push(m),addEventListener:(n,f)=>window.receiveState=data=>f({data})};
    """%json.dumps(lang))
    def redraw():
        data=app.snapshot()
        data["threads"]=app.store.sidebar_threads(p["path"] for p in data["projects"])
        page.evaluate("d=>receiveState(d)",dict(type="state",**data))
        assert not errors,errors
    def rail_width():
        return page.locator("#rail").bounding_box()["width"]
    def delete(index):
        page.locator(".task").nth(index).hover()
        page.locator(".delete-thread").nth(index).click()
        page.click("#modalFoot .danger")
        message=page.evaluate("commands.at(-1)")
        assert message["cmd"]=="deleteThread"
        app.handle(message)
        redraw()
    try:
        for title in ("生成一个海边骑行的 HTML 动画","优化页面布局和交互","让 Codex 生成一版原创的 2D 大象骑自行车动画"):
            finish(app.store,title)
        page.goto((ROOT/"ui/index.html").as_uri())
        redraw()
        # Expanding a project can make the rail taller than the viewport. The
        # projects region must remain an independent scroll container instead
        # of pushing the whole sidebar past the window.
        base=app.snapshot()
        overflow=dict(base)
        overflow["projects"]=list(base["projects"])+[
            dict(base["projects"][0],path=str(home/f"extra-{n}"),folderName=f"extra-{n}",name=f"extra-{n}",current=False)
            for n in range(24)]
        page.evaluate("d=>receiveState(d)",dict(type="state",**overflow))
        projects=page.locator("#projects")
        assert projects.evaluate("el=>el.scrollHeight>el.clientHeight"), "sidebar should scroll when expanded"
        projects.evaluate("el=>el.scrollTop=el.scrollHeight")
        assert projects.evaluate("el=>el.scrollTop>0"), "sidebar scroll position should move"
        assert projects.evaluate("el=>Math.abs(el.getBoundingClientRect().right-el.parentElement.getBoundingClientRect().right)<=1"), "scrollbar should sit beside the sidebar divider"
        assert page.evaluate("getComputedStyle(document.querySelector('#railResize'),'::after').display==='none'"), "resize grip should stay hidden"
        def thumb():
            return projects.evaluate("el=>getComputedStyle(el,'::-webkit-scrollbar-thumb').backgroundColor")
        page.mouse.move(width-8,12)
        dim=thumb()
        position=projects.evaluate("el=>el.scrollTop")
        page.locator("#rail").hover(position={"x":10,"y":20})
        bright=thumb()
        assert dim!=bright, "sidebar scrollbar should brighten on hover"
        projects.hover(position={"x":24,"y":40})
        assert thumb()==bright
        page.mouse.move(width-8,12)
        assert thumb()==dim and projects.evaluate("el=>el.scrollTop")==position
        # A click leaves focus on the heading even after the pointer moves away.
        heading=page.locator("#toggleProjects")
        heading.click()
        heading.click()
        expect(heading).to_be_focused()
        assert thumb()==bright
        page.mouse.move(width-8,12)
        assert thumb()==dim, "sidebar focus must not keep the thumb highlighted"
        redraw()
        start=rail_width()
        handle=page.locator("#railResize")
        target=335 if width>900 else 228
        page.mouse.move(start,height//2)
        page.mouse.down()
        page.mouse.move(target,height//2,steps=6)
        page.mouse.up()
        assert rail_width()==target and not page.evaluate("document.body.classList.contains('resizing')")
        page.reload()
        redraw()
        assert rail_width()==target
        page.keyboard.press("Control+b")
        assert not handle.is_visible()
        page.keyboard.press("Control+b")
        assert rail_width()==target
        page.mouse.move(width-8,12)
        buttons=page.locator(".delete-thread")
        assert buttons.count()==4
        def shown():
            return buttons.evaluate_all("""items=>items.flatMap((el,i)=>{
                const style=getComputedStyle(el);
                if(style.opacity==='0' && style.pointerEvents!=='none')throw Error('Hidden delete is clickable');
                return style.opacity==='0'?[]:[i];
            })""")
        assert shown()==[]
        rows=page.locator(".task")
        rows.first.hover()
        assert shown()==[0]
        assert buttons.first.evaluate("""el=>{
            const row=el.parentElement.getBoundingClientRect(),icon=el.getBoundingClientRect();
            const text=el.previousElementSibling.querySelector('.truncate').getBoundingClientRect();
            return row.right-icon.right<=4 && text.right<=icon.left;
        }""")
        if "--screenshots" in sys.argv:
            page.screenshot(path=str(ROOT/".build"/f"rail-{lang}-{width}.png"),
                            clip=dict(x=0,y=0,width=target+16,height=height))
        rows.nth(1).hover()
        assert shown()==[1]
        page.mouse.move(width-8,12)
        assert shown()==[]
        page.locator(".project-actions").first.locator("button").last.focus()
        page.keyboard.press("Tab")
        expect(rows.first).to_be_focused()
        assert shown()==[0]
        page.keyboard.press("Tab")
        expect(buttons.first).to_be_focused()
        assert shown()==[0]
        page.locator("#entry").focus()
        assert shown()==[]
        page.set_viewport_size(dict(width=688,height=height))
        expect(handle).to_have_attribute("aria-valuenow",str(min(target,248)))
        assert rail_width()<=248
        page.set_viewport_size(dict(width=width,height=height))
        expect(handle).to_have_attribute("aria-valuenow",str(target))
        assert rail_width()==target
        handle.press("ArrowLeft")
        assert rail_width()==target-8
        handle.press("End")
        assert rail_width()<=width-440
        assert page.evaluate("document.querySelector('.tools').scrollWidth<=document.querySelector('.tools').clientWidth")
        handle.press("Home")
        assert rail_width()==182
        handle.dblclick()
        assert rail_width()==start
        page.locator(".task").first.click()
        page.mouse.move(width-8,12)
        assert shown()==[]
        page.fill("#entry","unsent draft")
        count=page.evaluate("commands.length")
        rows.first.hover()
        buttons.first.click()
        assert "GCX" in page.inner_text("#modalBody")
        assert "大象" in page.inner_text("#modalBody")
        page.keyboard.press("Escape")
        assert page.evaluate("commands.length")==count
        delete(3)
        assert not other_store.events() and buttons.count()==3
        assert page.locator(".task.selected").count()==1
        delete(1)
        assert buttons.count()==2 and page.is_visible("#thread")
        delete(0)
        assert buttons.count()==1 and not page.is_visible("#thread")
        assert page.input_value("#entry")=="unsent draft"
        page.reload()
        redraw()
        assert buttons.count()==1
        with app.store.update() as s:
            enqueue(s,"in progress","console")
        redraw()
        assert buttons.first.is_disabled() and buttons.last.is_enabled()
        delete(1)
        assert buttons.count()==1 and app.store.read()["phase"]=="queued"
        # Loading history must restore the earlier portion of the selected
        # task too, without showing old report text as a sidebar title.
        app.handle(dict(cmd="cancel",path=app.store.path,job=app.store.read()["job"],phase="queued"))
        with app.store.update() as s:
            s.update(job="legacy",phase="done")
            log(s,"Codex","private old report")
            enqueue(s,"current task","console")
            log(s,"用户补充","early note")
            for n in range(198):
                log(s,"系统","in progress")
            log(s,"Gemini · 结论","finished")
            s.update(phase="done")
        redraw()
        page.locator(".task").first.click()
        assert page.locator(".task").count()==1
        assert "current task" not in page.inner_text("#feed")
        assert page.locator(".turn-mark").count()==1
        page.fill("#entry","unsent draft")
        page.click(".load-history")
        request=page.evaluate("commands.at(-1)")
        assert request["cmd"]=="loadOlder"
        app.handle(request)
        redraw()
        assert page.locator(".load-history").count()==0
        assert page.locator(".task").count()==3
        assert "current task" in page.inner_text("#feed")
        assert page.locator(".turn-mark").count()==2
        assert "current task" in page.locator(".turn-mark").first.get_attribute("aria-label")
        assert "private old report" not in page.inner_text("#projects")
        assert page.input_value("#entry")=="unsent draft"
        # Another project's recent links can refer to a conversation that
        # precedes all 200 events in the project's most recent page.
        chat,_,_=other_store.begin_chat("","earlier conversation")
        other_store.finish_chat(chat,("https://gemini.google.com/app/old","turn","correct reply"))
        with other_store.update() as state:
            enqueue(state,"later task","console")
            for n in range(205):
                log(state,"系统",n)
            state["phase"]="done"
        redraw()
        page.locator(".task").filter(has_text="earlier conversation").click()
        request=page.evaluate("commands.at(-1)")
        assert request["cmd"]=="project" and request["thread"]==chat
        app.handle(request)
        redraw()
        assert "correct reply" in page.inner_text("#feed")
        assert page.locator(".turn-mark").count()==1
        assert "earlier conversation" in page.locator(".turn-mark").get_attribute("aria-label")
        assert page.locator(".task.selected").inner_text().strip()=="earlier conversation"
        assert not errors,errors
        print("PASS sidebar",lang,width)
    finally:
        app.close()
        page.close()


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    with tempfile.TemporaryDirectory() as tmp:
                        exercise(browser,locale,*size,Path(tmp))
        finally:
            browser.close()
