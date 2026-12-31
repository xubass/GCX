"""Exercise the GCX rail and its deletion handler against disposable projects."""
import json
from pathlib import Path
import sys
import tempfile
from unittest.mock import Mock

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


def chat_rail(browser,lang,home):
    work=home/"tets_GCX"
    work.mkdir()
    other=home/"gemini_codex"
    other.mkdir()
    app=Console(work,home/"state")
    a=app.store
    b=Store(other,app.home)
    page=browser.new_page(viewport=dict(width=1024,height=784),offline=True,reduced_motion="reduce")
    page.set_default_timeout(3500)
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.add_init_script("""
      localStorage.setItem('gcxLanguage',%s);
      window.chrome=window.chrome||{};
      window.commands=[];
      window.chrome.webview={postMessage:m=>commands.push(m),addEventListener:(n,f)=>window.deliver=d=>f({data:d})};
    """%json.dumps(lang))
    app.emit=lambda kind,**data:page.evaluate("d=>deliver(d)",dict(type=kind,**data))
    def sync():
        commands=page.evaluate("commands.splice(0)")
        for message in commands:
            if message["cmd"]!="ready":app.handle(message)
        view=app.snapshot()
        view["threads"]=a.sidebar_threads(p["path"] for p in view["projects"])
        view["chatIndex"]=a.sidebar_chats()
        app.emit("state",**view)
        assert not errors,errors
        return commands
    def seed(store,title,n):
        job,_,_=store.begin_chat("",title)
        store.finish_chat(job,(f"https://gemini.google.com/app/rail{n}",f"cursor{n}",f"reply {n}"))
        return job
    def menu(name):
        line=page.locator("#chats .task-line").filter(has_text=name)
        line.hover()
        line.locator(".chat-more").click()
    try:
        finish(b,"检查本地开发环境")
        old=seed(a,"怎样优化商品图片的加载速度？",0)
        with a.update() as s:
            enqueue(s,"检查商城首页","console")
            for i in range(202):log(s,"系统",str(i))
            s["phase"]="done"
        for i,title in enumerate(("移动端布局建议","如何选择页面配色？","购物车交互设计","商城首页文案"),1):
            seed(a,title,i)
        foreign=seed(b,"比较两种开发方案",5)
        page.goto((ROOT/"ui/index.html").as_uri())
        sync()
        assert page.locator("#projects .task").count()==2
        assert page.locator("#chats .task").count()==6
        assert "reply" not in page.inner_text("#chats")
        page.click("#toggleProjects")
        page.fill("#entry","work draft")
        page.click("#newChat")
        assert sync()[-1]["mode"]=="chat"
        assert page.input_value("#entry")=="" and not page.is_visible("#projects")
        assert a.sidebar_chats()[0]["job"]==foreign
        page.click("#workMode")
        sync()
        assert page.input_value("#entry")=="work draft"
        page.click("#toggleChats")
        page.reload()
        sync()
        assert not page.is_visible("#projects") and not page.is_visible("#chats")
        page.click("#toggleChats")
        page.locator("#chats .task").last.click()
        assert sync()[-1]["thread"]==old
        sync()
        assert page.get_attribute("#chatMode","aria-pressed")=="true"
        assert "reply 0" in page.inner_text("#feed")
        page.fill("#entry","my chat draft")
        menu("怎样优化")
        page.locator("#chatDetails .menu-option").first.click()
        assert "怎样优化" in page.locator("#chats .task").first.inner_text()
        menu("怎样优化")
        page.locator("#chatDetails .menu-option").nth(1).click()
        page.fill("#chatAlias","商品图片加载优化")
        page.press("#chatAlias","Enter")
        assert page.inner_text("#pageTitle")=="商品图片加载优化"
        assert a.events(job=old)[0][-1].startswith("怎样优化")
        if "--screenshots" in sys.argv:
            page.mouse.move(900,100)
            page.locator("#rail").screenshot(path=str(ROOT/".build"/f"chat-rail-{lang}.png"))
        page.click("#chatView")
        page.locator("#chatOptions .menu-option").last.click()
        assert page.locator("#chats .task").count()==5
        page.click("#chatView")
        page.locator("#chatOptions .menu-option").last.click()
        page.keyboard.press("Control+k")
        page.fill("#query","两种开发")
        assert page.locator("#results button").count()==1
        page.press("#query","Enter")
        command=sync()[-1]
        assert command["thread"]==foreign and command["mode"]=="chat" and app.store.path==b.path
        assert "reply 5" in page.inner_text("#feed")
        assert page.input_value("#entry")==""
        app.router.desktop=Mock()
        page.fill("#entry","follow up")
        page.click("#send")
        assert sync()[-1]["thread"]==foreign
        assert app.current.chat_turn[:4]==(foreign,"https://gemini.google.com/app/rail5","cursor5","follow up")
        assert page.locator("#chats .task").count()==6
        menu("比较两种")
        assert page.locator("#chatDetails .menu-clear-history").is_disabled()
        page.keyboard.press("Escape")
        page.click("#send")
        sync()
        page.locator("#chats .task").first.click()
        sync()
        assert app.store.path==a.path and page.input_value("#entry")=="my chat draft"
        menu("比较两种")
        page.locator("#chatDetails .menu-clear-history").click()
        page.click("#modalFoot .danger")
        sync()
        assert page.locator("#chats .task").count()==5 and not b.events(job=foreign)
        assert b.read()["goal"]=="检查本地开发环境"
        assert "reply 0" in page.inner_text("#feed")
        assert not errors,errors
        print("PASS chat rail",lang)
    finally:
        app.close()
        page.close()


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
        data["chatIndex"]=app.store.sidebar_chats()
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
    def project_menu(name):
        row=page.locator(".project-line").filter(has_text=name)
        row.hover()
        row.locator("[aria-controls=projectDetails]").click()
        button=page.locator("#projectDetails .menu-clear-history")
        expect(button).to_be_visible()
        expect(button).to_have_text("清空聊天记录" if lang=="zh-CN" else "Clear chat history")
        bounds=page.locator("#projectDetails").bounding_box()
        assert bounds["y"]>=0 and bounds["y"]+bounds["height"]<=height
        return button
    def clear_history(target,count):
        project_menu(target.name).click()
        expect(page.locator("#modalFoot .secondary")).to_be_focused()
        body=page.inner_text("#modalBody")
        expected=("3 个任务" if lang=="zh-CN" else "3 tasks") if count==3 else (
            "1 个任务 · 1 次聊天" if lang=="zh-CN" else "1 task · 1 chat")
        assert str(target) in body and expected in body,body
        assert ("项目记忆" if lang=="zh-CN" else "Project memory") in body
        page.click("#modalFoot .danger")
        message=page.evaluate("commands.at(-1)")
        assert message["cmd"]=="clearProjectHistory" and message["count"]==count
        assert message["target"]==str(target)
        app.handle(message)
        redraw()
        expect(page.locator("#toast")).to_be_visible()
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
        assert project_menu(workspace.name).is_disabled()
        page.keyboard.press("Escape")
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
        # Clear from the menu, first in a background project and then the current
        # one. The latter has more than one page of mixed work and chat history.
        app.emit=lambda kind,**data:page.evaluate("d=>receiveState(d)",dict(type=kind,**data))
        page.fill("#entry","draft in current chat")
        count=page.evaluate("commands.length")
        clear=project_menu(workspace.name)
        if "--screenshots" in sys.argv:
            page.locator("#projectDetails").screenshot(path=str(ROOT/".build"/f"clear-menu-{lang}-{width}.png"))
        clear.click()
        if "--screenshots" in sys.argv:
            page.locator("#modal").screenshot(path=str(ROOT/".build"/f"clear-confirm-{lang}-{width}.png"))
        page.keyboard.press("Escape")
        assert page.evaluate("commands.length")==count
        assert app.projects[Store(workspace,home/"state").key].store.events()
        clear_history(workspace,3)
        assert "correct reply" in page.inner_text("#feed")
        assert page.input_value("#entry")=="draft in current chat"
        assert project_menu(workspace.name).is_disabled()
        page.keyboard.press("Escape")
        page.click("#workMode")
        project_menu(other.name).click()
        assert ("未发送的草稿" if lang=="zh-CN" else "unsent drafts") in page.inner_text("#modalBody")
        page.keyboard.press("Escape")
        page.click("#chatMode")
        assert page.input_value("#entry")=="draft in current chat"
        clear_history(other,2)
        assert not other_store.events() and not page.is_visible("#thread")
        assert page.input_value("#entry")=="draft in current chat"
        assert page.locator(".task").count()==0 and page.locator(".project").count()==2
        assert project_menu(other.name).is_disabled()
        page.keyboard.press("Escape")
        page.reload()
        redraw()
        assert page.locator(".task").count()==0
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
                with tempfile.TemporaryDirectory() as tmp:
                    chat_rail(browser,locale,Path(tmp))
                for size in ((1170,800),(688,490)):
                    with tempfile.TemporaryDirectory() as tmp:
                        exercise(browser,locale,*size,Path(tmp))
        finally:
            browser.close()
