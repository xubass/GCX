"""Optional, offline browser interaction test. Run with python tests/composer_browser.py."""
from pathlib import Path
import json
import sys
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]


def check_reply_drafts(page, deliver, last, projects):
    a,b=projects
    event=dict(id=44,job="drafts",role="user",author="You",kind="",text="Current task",at="2026-12-01T14:00:00")
    run=dict(job=event["job"],events=[event],active=True,phase="running",step=1,permission="read")
    question=dict(run,phase="question",tag="first")
    other=dict(path=b["path"],name=b["name"],projects=[dict(a,current=False),dict(b,current=True)])

    # Cancelling with an unsent answer restores the next task and its own permission.
    deliver(**run)
    page.fill("#entry","Next task A")
    page.click("#rights")
    page.click("button[role=menuitemradio][data-access=task]")
    deliver(**question)
    assert page.input_value("#entry")=="" and page.get_attribute("#rights","data-access")=="read"
    page.fill("#entry","Only an answer")
    page.click("#cancel")
    page.click("#modalFoot .danger")
    assert last()["cmd"]=="cancel"
    deliver(**dict(question,active=False,phase="cancelled"))
    assert page.input_value("#entry")=="Next task A"
    assert page.get_attribute("#rights","data-access")=="task"
    page.press("#entry","Enter")
    assert last()["cmd"]=="submit" and last()["text"]=="Next task A" and last()["permission"]=="task"
    page.evaluate("()=>deliver({type:'submitted',job:'drafts',text:'Next task A'})")

    # The same turn survives project and Chat switches. A new tag, step or kind
    # of request cannot inherit that answer, even in the same task.
    deliver(**run)
    page.fill("#entry","Another task")
    page.click("#rights")
    page.click("button[role=menuitemradio][data-access=read]")
    deliver(**question)
    page.fill("#entry","Unsent answer")
    page.click("#chatMode")
    page.fill("#entry","Chat draft")
    deliver(**other)
    assert page.input_value("#entry")=="" and page.get_attribute("#rights","data-access")=="ask"
    page.fill("#entry","Task in B")
    deliver(**question)
    assert page.input_value("#entry")=="Unsent answer"
    page.click("#chatMode")
    assert page.input_value("#entry")=="Chat draft"
    deliver(**dict(question,tag="second",inputMode="chat"))
    assert page.input_value("#entry")=="Chat draft"
    page.click("#workMode")
    assert page.input_value("#entry")==""
    page.fill("#entry","Second answer")
    held=dict(question,tag="second",phase="held")
    deliver(**held)
    assert page.input_value("#entry")==""
    page.fill("#entry","Old summary")
    deliver(**other)
    assert page.input_value("#entry")=="Task in B"
    deliver(**dict(held,step=2))
    assert page.input_value("#entry")==""
    page.fill("#entry","New summary")
    page.press("#entry","Enter")
    assert last()==dict(cmd="reply",path=a["path"],job=run["job"],phase="held",
                        tag="second",step=2,text="New summary")
    page.evaluate("()=>deliver({type:'submitted',job:'drafts',text:'New summary'})")
    deliver(**dict(run,phase="report",step=2))
    assert page.input_value("#entry")=="Another task" and page.get_attribute("#rights","data-access")=="read"

    # An external reply can finish a turn while Chat is visible. An empty
    # next-task draft should not acquire either the reply or edit permission.
    page.fill("#entry","")
    page.click("#rights")
    page.click("button[role=menuitemradio][data-access=task]")
    deliver(**dict(question,tag="third"))
    page.fill("#entry","Answered elsewhere")
    page.click("#chatMode")
    deliver(**dict(run,phase="report",inputMode="chat"))
    assert page.input_value("#entry")=="Chat draft"
    page.click("#workMode")
    assert page.input_value("#entry")=="" and page.locator("#send[data-do=stopWork]").is_enabled()
    assert page.locator("#stopDraft").is_hidden() and page.locator("#queueTask").is_disabled()
    assert page.get_attribute("#rights","data-access")=="ask"


def exercise(browser, locale, width, height):
    page = browser.new_page(viewport={"width": width, "height": height}, reduced_motion="reduce")
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.add_init_script("""
        localStorage.setItem("gcxLanguage", %s);
        window.messages = [];
        Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}});
        window.chrome = window.chrome || {};
        window.chrome.webview = {
          postMessage:msg=>messages.push(msg),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})
        };
    """ % json.dumps(locale))
    page.goto((ROOT / "ui/index.html").as_uri())
    state = dict(type="state", path="D:/work/gemini_codex", name="gemini_codex",
                 projects=[dict(path="D:/work/gemini_codex",name="gemini_codex",current=True),
                           dict(path="D:/work/test",name="test",current=False)],
                 linked=True, busy="", chat="GCX", error="", events=[], session="", active=False,
                 maxSteps=6, step=0, job="", phase="idle", installed=True, permission="ask",
                 codexDefault=dict(name="cli-default",effort="high"),
                 codexModels={"cli-default":["low","medium","high","xhigh","max"],"coder-pro":["medium","high"]})
    def deliver(**change):
        page.evaluate("obj=>deliver(obj)", {**state, **change})
        assert not errors, errors
    def last():
        return page.evaluate("messages.at(-1)")
    deliver(savedChat=True,linked=False,busy="reconnect",connectStep="restore")
    assert page.locator("#entry").is_enabled()
    page.fill("#entry","A task while connecting")
    assert page.locator("#send").is_enabled()
    assert page.locator("#connectionLabel").inner_text() in ("正在连接…","Connecting…")
    page.click("#serviceLink")
    assert page.locator("#serviceAction").is_enabled()
    page.keyboard.press("Escape")
    assert last()["cmd"]=="ready" and last()["parallelLimit"]==3
    deliver(savedChat=True,linked=False,autoConnectEnabled=True)
    assert ("自动连接" if locale=="zh-CN" else "will connect") in page.inner_text("#footnote")
    deliver(savedChat=True,linked=False,autoConnectEnabled=False)
    assert ("本地排队" if locale=="zh-CN" else "queue") in page.inner_text("#footnote")
    assert last()["cmd"]=="ready"
    deliver(savedChat=True,linked=False,error="Open the saved project chat in Gemini and retry.")
    page.locator("#notice .secondary").click()
    assert last()["cmd"]=="reconnect"
    deliver(savedChat=True)
    assert page.locator("#entry").input_value()=="A task while connecting"
    page.fill("#entry","")
    # A retired project preference must preserve the selected executor/effort.
    legacy=dict(model="coder-pro",effort="medium",strategy="fast")
    deliver(preferredExecution=legacy)
    assert page.inner_text("#strategyLabel")==("标准" if locale=="zh-CN" else "Standard")
    assert "coder-pro" in page.inner_text("#codexLabel")
    deliver(savedChat=True)
    assert page.locator("#link,#newHeader,[data-do=quickConnect]").count()==0
    assert page.locator("#serviceLink").is_visible()
    assert page.locator("#rights").get_attribute("data-access")=="ask"
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"home-{locale}-{width}.png"))
    assert page.inner_text("#modelLabel")=="Neon"
    assert page.inner_text("#codexLabel")=="Codex · Auto"
    assert page.inner_text("#strategyLabel")==("标准" if locale=="zh-CN" else "Standard")
    page.click("#codexChoice")
    assert page.locator("#codexModels").is_visible() and not page.locator("#modal").is_visible()
    assert "cli-default" in page.inner_text("#codexModels .model-summary")
    slider=page.locator("#codexModels input")
    assert slider.get_attribute("max")=="5"
    slider.press("End")
    assert slider.input_value()=="5"
    page.click("#codexModels .model-summary")
    page.click("#codexModels [data-model=coder-pro]")
    assert slider.get_attribute("max")=="2" and slider.input_value()=="0"
    slider.press("ArrowRight")
    assert slider.input_value()=="1"
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"executor-{locale}-{width}.png"))
    page.click("main",position={"x":8,"y":12},timeout=3000)
    assert page.locator("#codexModels").is_hidden()
    page.click("#strategyChoice")
    assert page.locator("[data-strategy]").count()==2
    assert page.locator("[data-strategy=fast]").count()==0
    assert page.locator("[data-strategy=standard]").get_attribute("aria-checked")=="true"
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"strategy-{locale}-{width}.png"))
    page.click("[data-strategy=deep]")
    assert "coder-pro" in page.inner_text("#codexLabel")
    page.click("#modelChoice")
    assert page.locator("#taskModels").is_visible() and not page.locator("#modal").is_visible()
    page.click("#taskModels .model-summary")
    assert page.locator(".model-list [aria-checked=true]").get_attribute("data-model")=="Neon"
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"models-{locale}-{width}.png"))
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    assert page.inner_text("#modelLabel")=="Helium"
    previous_count=page.evaluate("messages.length")
    page.click("#projectChoice")
    popup=page.locator("#composerProject")
    assert popup.is_visible() and not page.locator("#modal").is_visible()
    assert page.inner_text("#currentFolderName")==state["name"]
    assert page.inner_text("#currentFolderPath")==state["path"]
    assert "test" not in popup.inner_text() and popup.locator("button").count()==2
    assert page.evaluate("""()=>{
      const menu=document.getElementById('composerProject').getBoundingClientRect();
      const button=document.getElementById('projectChoice').getBoundingClientRect();
      return menu.top>=0 && menu.bottom<=button.top && menu.left>=0 && menu.right<=innerWidth;
    }""")
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"current-folder-{locale}-{width}.png"))
    page.click("#currentFolder")
    assert not popup.is_visible() and page.evaluate("messages.length")==previous_count
    page.click("#projectChoice")
    page.click("#chooseFolder")
    assert not popup.is_visible() and last()["cmd"]=="browse"
    page.locator("#projects button.project").last.click()
    assert last()["cmd"]=="project" and last()["target"]=="D:/work/test"
    assert not last().get("disconnect")
    page.click("[data-do=settings]")
    page.click("#settings-tab-tasks")
    page.locator(".limit-choices button").nth(1).click()
    assert last()["cmd"]=="parallelLimit" and last()["count"]==2
    assert page.evaluate("localStorage.getItem('parallelLimit')")=="2"
    assert page.locator(".limit-choices button").all_text_contents()==[str(i) for i in range(1,11)]
    page.locator(".limit-choices button").last.click()
    assert last()["count"]==10
    page.locator(".limit-choices button").nth(2).click()
    assert last()["count"]==3
    page.keyboard.press("Escape")
    model=dict(name="gpt-6.3-astra",effort="max")
    active_since=page.evaluate("new Date(Date.now()-125000).toISOString()")
    projects=[dict(state["projects"][0],active=True,phase="running",linked=True,executing=True,
                   taskSince=active_since,codexModel=model),
              dict(state["projects"][1],active=True,phase="waiting",linked=True,executing=True),
              dict(path="D:/work/mobile",name="Mobile",current=False,active=True,
                   phase="running",linked=True,executing=True),
              dict(path="D:/work/app",name="Another long project name",current=False,active=True,
                   phase="queued",linked=True,queued=True)]
    run=dict(job="parallel",active=True,phase="running",step=1,projects=projects,
             inUse=3,codexRunning=2,concurrency=3,backgroundActive=3,
             events=[dict(id=1,job="parallel",role="user",author="You",kind="",
                          text="First project",at="2026-12-01T12:00:00")])
    deliver(**run)
    page.fill("#entry","Private draft A")
    page.click("#projectChoice")
    assert popup.is_visible() and "Mobile" not in popup.inner_text()
    page.keyboard.press("Escape")
    assert not popup.is_visible() and page.input_value("#entry")=="Private draft A"
    page.click("#rights")
    page.locator("button[data-access=read]").click()
    assert page.locator("#slotCount").inner_text()=="3 / 3"
    assert page.locator(".project-state").count()==4
    assert page.evaluate("document.getElementById('projects').scrollWidth<=document.getElementById('projects').clientWidth")
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"projects-{locale}-{width}.png"))
    page.click("#parallel")
    assert page.locator("#parallelPane button.choice").count()==4
    assert page.inner_text("#parallelPane time").startswith("2:")
    assert model["name"] in page.inner_text("#parallelPane")
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"parallel-{locale}-{width}.png"))
    page.locator("#parallelPane button.choice").last.click()
    assert last()["cmd"]=="project" and last()["target"]=="D:/work/app"
    other={**run,"path":"D:/work/app","name":"Another long project name","phase":"queued",
           "waitingSlot":True,"projects":[dict(p,current=p["path"]=="D:/work/app") for p in projects]}
    deliver(**other)
    assert page.inner_text("#modelLabel")=="Neon"
    page.click("#projectChoice")
    assert page.inner_text("#currentFolderName")==other["name"]
    assert state["name"] not in popup.inner_text()
    page.mouse.click(width-20,height-20)
    assert not popup.is_visible()
    assert page.locator("#entry").input_value()==""
    assert page.locator("#rights").get_attribute("data-access")=="ask"
    assert "等待并发空位" in page.locator("#actionBar").inner_text() or "free slot" in page.locator("#actionBar").inner_text()
    page.fill("#entry","Private draft B")
    page.locator("button.project").first.click()
    assert last()["cmd"]=="project" and not last().get("disconnect")
    deliver(**run)
    assert page.locator("#entry").input_value()=="Private draft A"
    assert page.inner_text("#modelLabel")=="Helium"
    assert page.locator("#rights").get_attribute("data-access")=="read"
    deliver(**other)
    assert page.locator("#entry").input_value()=="Private draft B"
    assert page.locator("#rights").get_attribute("data-access")=="ask"
    deliver(**{**other,"busy":"reconnect","waitingDesktop":True,"linked":False})
    assert page.locator("#projectChoice").is_enabled()
    in_use=[dict(p,waitingDesktop=True,waitingForProject="Mobile",queued=False) if p["current"] else p
            for p in other["projects"]]
    deliver(**dict(other,waitingDesktop=True,waitingForProject="Mobile",waitingSlot=False,projects=in_use))
    assert "Mobile" in page.inner_text("#actionBar")
    assert page.inner_text("#jobStatus") in ("等待 Gemini","Waiting for Gemini")
    page.click("#parallel")
    assert "Mobile" in page.locator('#parallelPane [data-project="D:/work/app"]').inner_text()
    page.keyboard.press("Escape")
    deliver(**dict(other,connection="Waiting for Gemini to finish the previous task.",
                   waitingDesktop=True,waitingSlot=False,linked=False))
    assert ("上一项任务" if locale=="zh-CN" else "previous task") in page.inner_text("#actionBar")
    assert page.locator("#actionBar button").count()==0
    deliver(**dict(other,connection="Waiting for Gemini to finish the previous task.",
                   waitingDesktop=False,waitingSlot=False,linked=False,error="Gemini is still replying."))
    assert page.locator("#actionBar button").count()==1
    recovering=dict(other,waitingSlot=False,linked=False,savedChat=True,recovering=True,recoveryAttempt=2,
                    recoveryReason="connection",error="Gemini is still replying.",
                    projects=[dict(p,recovering=True,queued=False,linked=False) if p["current"] else p
                              for p in other["projects"]])
    deliver(**recovering)
    assert ("自动重连" if locale=="zh-CN" else "reconnecting automatically") in page.inner_text("#actionBar")
    assert page.locator("#actionBar button").count()==0 and page.locator("#notice").is_hidden()
    page.click("#parallel")
    assert ("正在重连" if locale=="zh-CN" else "Reconnecting") in page.locator('#parallelPane [data-project="D:/work/app"]').inner_text()
    page.keyboard.press("Escape")
    page.click("#serviceLink")
    assert ("第 2 次重连" if locale=="zh-CN" else "attempt 2") in page.inner_text("#servicePane")
    page.click("#serviceAction")
    assert last()["cmd"]=="stopConnect"
    deliver(**dict(recovering,recoveryReason="busy"))
    assert ("空闲" if locale=="zh-CN" else "busy") in page.inner_text("#actionBar")
    deliver(**dict(recovering,recovering=False,error="Gemini could not reconnect. Your task is saved. Check Gemini and reconnect."))
    assert page.locator("#notice .secondary").count()==0
    assert ("自动重连失败" if locale=="zh-CN" else "could not reconnect") in page.inner_text("#notice")
    page.locator("#actionBar button").click()
    assert last()["cmd"]=="reconnect"
    deliver()
    page.fill("#entry","Keep my draft")
    for mode in ["read","ask","task"]:
        page.click("#rights")
        if "--screenshots" in sys.argv and mode=="read":
            page.screenshot(path=str(ROOT/".build"/f"permission-{locale}-{width}.png"))
        page.locator(f"button[role=menuitemradio][data-access={mode}]").click()
        assert page.locator("#rights").get_attribute("data-access")==mode
        assert page.locator("#entry").input_value()=="Keep my draft"
        deliver(name="Long_Project_"*25)
        assert page.evaluate("""()=>{
          const [box,entry,project,model,permission,send]=['composer','entry','projectChoice','modelChoice','rights','send'].map(id=>document.getElementById(id).getBoundingClientRect());
          const [executor,strategy]=['codexChoice','strategyChoice'].map(id=>document.getElementById(id).getBoundingClientRect());
          return project.left>=box.left && project.right<=model.left && (model.right<=executor.left || model.bottom<=executor.top)
            && executor.right<=strategy.left && strategy.right<=permission.left && permission.right<=send.left
            && send.right<=box.right && project.y>=entry.bottom && permission.y>=entry.bottom
            && getComputedStyle(document.querySelector('#accessLabel')).display!=='none'
            && document.documentElement.scrollWidth<=innerWidth;
        }""")
    page.click("#send")
    assert last()["cmd"]=="submit" and last()["permission"]=="task" and last()["model"]=="Helium"
    assert last()["execution"]==dict(model="coder-pro",effort="medium",strategy="deep")
    page.evaluate("()=>deliver({type:'submitted',job:'a',text:'Keep my draft'})")
    deliver(job="a",phase="question",permission="task",active=True,
            events=[dict(id=1,job="a",role="user",author="You",kind="",text="Keep my draft",at="2026-12-01T12:00:00")])
    assert page.locator("#rights").get_attribute("data-access")=="task"
    assert page.locator("#modelChoice").is_disabled() and page.inner_text("#modelLabel")=="Neon"
    assert page.locator("#codexChoice").is_disabled() and page.locator("#strategyChoice").is_disabled()
    page.click("#rights")
    assert page.locator(".permission-list").count()==0
    page.keyboard.press("Escape")
    page.fill("#entry","Clarification")
    page.click("#send")
    assert last()["cmd"]=="reply" and "permission" not in last()
    page.evaluate("()=>deliver({type:'submitted',job:'a',text:'Clarification'})")
    proposal=dict(job="a",phase="question",active=True,permission="ask",proposal=True,
                  taskSince=page.evaluate("new Date(Date.now()-135000).toISOString()"),
                  execution=dict(strategy="deep",effort="high",model="coder-pro"),step=1,
                  events=[dict(id=1,job="a",role="user",author="You",kind="",text="做一个任务面板",at="2026-12-01T12:00:00"),
                          dict(id=2,job="a",role="gemini",author="Gemini",kind="Question",
                               text="**A　按项目分组**，方便比较多个项目的进度。\n\n**B　按时间排序**，方便回顾最新变化。\n\n我推荐 A。你想采用哪种？也可以组合或修改。",at="2026-12-01T12:01:00")])
    deliver(**proposal,tag="choose1")
    assert page.locator("#actionBar button.primary").is_enabled()
    assert page.locator("#send").is_disabled()
    page.fill("#entry","为什么选 A？")
    assert ("继续讨论" if locale=="zh-CN" else "Continue discussion") in page.get_attribute("#send","title")
    page.press("#entry","Control+Enter")
    assert last()["cmd"]=="reply" and last()["tag"]=="choose1" and "confirmPlan" not in last()
    page.evaluate("()=>deliver({type:'submitted',job:'a',text:'为什么选 A？'})")
    deliver(**proposal,tag="choose2")
    page.fill("#entry","采用 A，加上 B 的排序。不要弹窗。")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    if "--screenshots" in sys.argv:
        page.locator("#toast").wait_for(state="hidden")
        page.screenshot(path=str(ROOT/".build"/f"proposal-{locale}-{width}.png"))
    page.click("#actionBar button.primary")
    assert last()["cmd"]=="reply" and last()["tag"]=="choose2" and last()["confirmPlan"]
    assert last()["text"]=="采用 A，加上 B 的排序。不要弹窗。" and "permission" not in last()
    page.evaluate("()=>deliver({type:'submitted',job:'a',text:'采用 A，加上 B 的排序。不要弹窗。'})")
    deliver(**proposal,tag="choose3")
    page.click("#actionBar button.primary")
    assert last()["cmd"]=="reply" and last()["tag"]=="choose3" and last()["confirmPlan"] and last()["text"]
    page.evaluate("()=>deliver({type:'submitted',job:'a',text:messages.at(-1).text})")
    deliver(job="a",phase="done",permission="task")
    assert page.locator("#rights").get_attribute("data-access")=="ask"
    page.click("[data-do=settings]")
    assert ("任务权限" if locale=="zh-CN" else "Task permissions") not in page.text_content("#modalBody")
    page.keyboard.press("Escape")
    page.click("#rights")
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Enter")
    assert page.locator("#rights").get_attribute("data-access")=="read"
    deliver(linked=False,busy="reconnect",savedChat=True,job="a",phase="done")
    page.fill("#entry","查看codex版本")
    page.press("#entry","Enter")
    task=last()
    assert task["cmd"]=="submit" and task["permission"]=="read" and task["text"]=="查看codex版本"
    page.evaluate("()=>deliver({type:'submitted',job:'b',text:'查看codex版本'})")
    history=[dict(id=2,job="b",role="user",author="You",kind="",text=task["text"],at="2026-12-01T12:00:00")]
    deliver(linked=False,busy="reconnect",savedChat=True,job="b",active=True,phase="queued",events=history)
    assert page.locator("#actionBar").is_visible() and page.locator("#actionBar button").count()==0
    assert page.evaluate("document.activeElement.id")=="entry"
    page.keyboard.type("Typing immediately")
    assert page.locator("#entry").input_value()=="Typing immediately"
    page.fill("#entry","")
    stage_start=page.evaluate("new Date(Date.now()-12000).toISOString()")
    deliver(job="b",active=True,phase="running",step=1,permission="read",events=history,phaseSince=stage_start)
    assert page.inner_text("#actionBar time") in ("0:12","0:13")
    assert "cli-default" in page.inner_text("#actionBar") and ("默认" if locale=="zh-CN" else "default") in page.inner_text("#actionBar")
    task_start=page.evaluate("new Date(Date.now()-3723000).toISOString()")
    active=dict(job="b",active=True,step=1,permission="read",events=history,model="Neon",
                taskSince=task_start,phaseSince=stage_start,codexModel=model)
    deliver(**active,phase="running")
    assert page.inner_text("#actionBar time").startswith("1:02:")
    assert "0:1" in page.get_attribute("#actionBar .task-time","title")
    assert page.inner_text("#actionBar .run-model")=="gpt-6.3-astra · max"
    assert "Neon" not in page.inner_text("#jobStatus")
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    before=page.inner_text("#actionBar time")
    page.wait_for_function("text=>document.querySelector('#actionBar time').textContent!==text",arg=before,timeout=3000)
    if "--screenshots" in sys.argv:
        page.locator("#toast").wait_for(state="hidden")
        page.screenshot(path=str(ROOT/".build"/f"timing-{locale}-{width}.png"))
        page.locator("#actionBar").screenshot(path=str(ROOT/".build"/f"progress-{locale}-{width}.png"))
    page.click("#serviceLink")
    assert all(text in page.inner_text("#servicePane") for text in ("cli-default","gpt-6.3-astra","max"))
    page.keyboard.press("Escape")
    for phase in ("waiting","approve","question"):
        deliver(**active,phase=phase)
        assert page.inner_text("#actionBar time").startswith("1:02:")
        assert "gpt-6.3-astra" not in page.inner_text("#actionBar")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    deliver(**active,phase="running")
    # Below 740 px the header saves space and the action bar carries progress.
    assert page.locator("#actionBar").is_visible()
    assert "Codex" in page.locator("#actionBar").inner_text()
    if width>740:
        assert page.locator("#jobStatus").is_visible()
    history.append(dict(id=3,job="b",role="codex",author="Codex",kind="Execution report",codexModel=model,
                        text="codex-cli 0.177.3",at="2026-12-01T12:01:00"))
    deliver(job="b",phase="done",step=1,permission="read",events=history)
    assert not page.locator("#actionBar time").is_visible()
    assert page.locator("#feed .answer code").inner_text()=="0.177.3"
    assert page.locator("#feed .terminal-output").text_content()=="codex-cli 0.177.3"
    assert "gpt-6.3-astra · max" in page.inner_text("#feed summary")
    assert "gpt-6.3-astra" in page.locator("#feed .step-model").text_content()
    assert not page.locator("#feed .terminal-output").is_visible()
    assert page.locator("#jobStatus").text_content() in ("已完成","Completed")
    assert not page.locator("#actionBar").is_visible()
    assert page.locator("#entry").is_enabled() and page.locator("#rights").get_attribute("data-access")=="ask"
    assert last()==task
    # Reproduce a slow final review while the next task is being composed.
    thread=dict(job="b",active=True,step=1,permission="task",events=history)
    for phase in ("queued","sending","waiting","run","running","report","approve"):
        deliver(**thread,phase=phase)
        assert page.locator("#entry").is_visible() and page.locator("#entry").is_editable(),phase
        assert page.locator("#rights").get_attribute("data-access")=="ask"
        assert page.locator("#send[data-do=stopWork]").is_enabled() and page.locator("#send svg").is_hidden()
        assert page.eval_on_selector("#send","b=>getComputedStyle(b,'::after').width")=="12px"
        assert page.locator("#pause, [data-do=pause], header #cancel").count()==0
        assert page.locator("#composer .send-controls button:visible").count()==1
        assert page.locator("#cancel").is_hidden()
        assert page.locator("#send").get_attribute("aria-label")==("停止任务" if locale=="zh-CN" else "Stop task")
        assert page.evaluate("""()=>{
          const [box,send,rights]=['composer','send','rights'].map(id=>document.getElementById(id).getBoundingClientRect());
          return rights.right<=send.left && send.right<=box.right &&
            Math.abs(rights.top-send.top)<2 && document.querySelector('#workSend').getBoundingClientRect().bottom<=innerHeight;
        }"""),phase
        page.fill("#entry","更新标题")
        assert page.locator("#send[data-do=steerTask]").is_enabled() and page.locator("#send svg").is_visible()
        assert page.get_attribute("#send","aria-label")==("提交补充指令" if locale=="zh-CN" else "Send instruction")
        assert page.locator("#stopDraft").is_visible() and page.locator("#cancel").is_hidden()
        page.fill("#entry","  \n ")
        assert page.locator("#send[data-do=stopWork]").is_enabled() and page.locator("#stopDraft").is_hidden()
        page.fill("#entry","")
    deliver(**thread,phase="running")
    before=page.evaluate("messages.length")
    page.press("#entry","Enter")
    assert page.evaluate("messages.length")==before
    page.fill("#entry","保持原有布局")
    page.press("#entry","Shift+Enter")
    assert page.evaluate("messages.length")==before
    page.fill("#entry","保持原有布局")
    page.click("#stopDraft")
    assert page.locator("#modalFoot .danger").is_visible() and page.evaluate("messages.length")==before
    page.keyboard.press("Escape")
    assert page.input_value("#entry")=="保持原有布局"
    # Tasks paused outside the composer can still resume from the status bar.
    deliver(**thread,phase="running",paused=True)
    assert page.locator("#composer .send-controls button:visible").count()==1
    assert page.locator("#send[data-do=steerTask]").is_enabled()
    page.click("#actionBar button")
    assert last()["cmd"]=="resume"
    deliver(**thread,phase="running")
    if "--screenshots" in sys.argv:
        page.locator("#work").screenshot(path=str(ROOT/".build"/f"instruction-{locale}-{width}.png"))
    page.click("#send")
    assert last()==dict(cmd="steer",text="保持原有布局",path=state["path"],job="b",phase="running")
    assert not page.locator("#entry").is_editable() and page.locator("#send").is_disabled()
    page.evaluate("path=>deliver({type:'instructionAdded',path,job:'b',text:'保持原有布局'})",state["path"])
    note=dict(history[0],id=4,kind="Task instruction",text="保持原有布局")
    with_note=dict(thread,events=history+[note])
    deliver(**with_note,phase="running",pendingInstructions=1,pendingInstructionIds=[4])
    assert page.input_value("#entry")=="" and "1" in page.inner_text("#workHint")
    assert page.locator("#send[data-do=stopWork]").is_enabled()
    withdraw=page.locator("#feed .withdraw-instruction")
    assert withdraw.is_visible() and withdraw.inner_text()==("撤回" if locale=="zh-CN" else "Withdraw")
    assert page.locator("#feed .instruction-pending").is_visible()
    withdraw.click()
    assert last()==dict(cmd="withdrawInstruction",path=state["path"],job="b",phase="running",id=4)
    assert withdraw.is_disabled() and page.input_value("#entry")==""
    page.evaluate("path=>deliver({type:'instructionWithdrawn',path,job:'b',id:4,text:'保持原有布局'})",state["path"])
    removed=dict(note,kind="",role="system",author="GCX",text="Instruction withdrawn.")
    deliver(**dict(thread,events=history+[removed]),phase="running",pendingInstructionIds=[])
    assert page.input_value("#entry")=="保持原有布局" and page.locator("#send[data-do=steerTask]").is_enabled()
    assert withdraw.count()==0 and "保持原有布局" not in page.inner_text("#feed")
    page.fill("#entry","Use dark mode")
    page.press("#entry","Enter")
    assert last()["cmd"]=="steer" and last()["text"]=="Use dark mode"
    page.evaluate("path=>deliver({type:'instructionAdded',path,job:'b',text:'Use dark mode'})",state["path"])
    notes=dict(thread,events=history+[removed,dict(note,id=5,text="Use dark mode"),dict(note,id=6)])
    deliver(**notes,phase="running",pendingInstructions=2,pendingInstructionIds=[5,6])
    assert withdraw.count()==2
    page.fill("#entry","Keep my unsent draft")
    withdraw.last.click()
    assert last()["id"]==6
    page.evaluate("path=>deliver({type:'instructionWithdrawn',path,job:'b',id:6,text:'保持原有布局'})",state["path"])
    assert page.input_value("#entry")=="Keep my unsent draft"
    remaining=dict(thread,events=notes["events"][:-1]+[dict(removed,id=6)])
    deliver(**remaining,phase="report",pendingInstructions=1,pendingInstructionIds=[5])
    assert withdraw.count()==1
    # Claiming the batch does not append an event. The old controls must still disappear.
    deliver(**remaining,phase="sending",pendingInstructions=0,pendingInstructionIds=[])
    assert withdraw.count()==0 and page.locator("#feed .instruction-pending").count()==0
    deliver(**thread,phase="report",canSteer=False)
    assert page.locator("#send").is_disabled() and page.locator("#queueTask").is_enabled()
    page.fill("#entry","")
    deliver(**thread,phase="running")
    page.click("#send")
    page.click("#modalFoot .danger")
    assert last()==dict(cmd="cancel",path=state["path"],job="b",phase="running")
    deliver(**thread,phase="running",paused=True,cancel_after=True)
    assert page.locator("#actionBar button").count()==0 and page.locator("#send").is_disabled()
    page.fill("#entry","Do not send")
    page.press("#entry","Enter")
    assert last()["cmd"]=="cancel" and page.locator("#send").is_disabled() and page.locator("#stopDraft").is_hidden()
    deliver(**thread,phase="running")
    page.fill("#entry","Next task")
    page.click("#rights")
    page.locator("button[role=menuitemradio][data-access=read]").click()
    deliver(**thread,phase="waiting",payloadSource="codex")
    bar=page.locator("#actionBar").inner_text()
    assert ("核对执行结果" in bar or "reviewing the result" in bar) and "6" not in bar
    assert page.locator("#entry").input_value()=="Next task" and page.locator("#send").is_enabled()
    page.click("#queueTask")
    assert last()["cmd"]=="queue" and last()["permission"]=="read" and last()["text"]=="Next task"
    assert last()["execution"]==dict(model="coder-pro",effort="medium",strategy="deep")
    assert last()["model"]=="Helium"
    page.evaluate("()=>deliver({type:'submitted',job:'b',text:'Next task'})")
    pending=[dict(id="one",text="Next task",permission="read")]
    deliver(**thread,phase="waiting",payloadSource="codex",queue=pending)
    assert page.locator("#upNext").is_visible()
    assert page.evaluate("document.activeElement.id")=="entry"
    assert page.locator("#entry").is_editable() and page.locator("#entry").input_value()==""
    assert page.evaluate("""()=>{
      const [bar,queue,entry,send]=['actionBar','upNext','entry','send'].map(id=>document.getElementById(id).getBoundingClientRect());
      return bar.bottom<=queue.top && queue.bottom<=entry.top && send.bottom<innerHeight
        && document.documentElement.scrollWidth<=innerWidth;
    }""")
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"queue-{locale}-{width}.png"))
    page.fill("#entry","Third task draft")
    deliver(**thread,phase="question",queue=pending)
    assert page.locator("#entry").input_value()==""
    page.fill("#entry","Clarify")
    page.press("#entry","Enter")
    assert last()["cmd"]=="reply" and last()["text"]=="Clarify"
    page.evaluate("()=>deliver({type:'submitted',job:'b',text:'Clarify'})")
    deliver(**thread,phase="waiting",payloadSource="user",queue=pending)
    assert page.locator("#entry").input_value()=="Third task draft"
    page.click("#upNext .icon")
    assert last()["cmd"]=="unqueue" and last()["id"]=="one"
    deliver(**thread,phase="waiting",confirming=True)
    assert ("确认 Gemini" if locale=="zh-CN" else "Checking delivery") in page.inner_text("#actionBar")
    assert ("无需再次发送" if locale=="zh-CN" else "No need to send again") in page.inner_text("#actionBar")
    deliver(**thread,phase="waiting",confirming=True,rechecking=True)
    assert ("核对原回复" if locale=="zh-CN" else "Checking the original reply") in page.inner_text("#actionBar")
    deliver(**thread,phase="waiting",recovering=True,recoveryReason="reply",recoveryAttempt=1)
    assert ("不会重发" if locale=="zh-CN" else "won’t resend") in page.inner_text("#actionBar")
    assert page.locator("#actionBar button").count()==0
    timeout=dict(history[0],id=29,role="issue",text="Gemini timed out. GCX did not resend the request.")
    expired=dict(job="b",phase="error",events=[history[0],timeout],tag="late",canRecheck=True,
                 savedChat=True,linked=False)
    deliver(**dict(expired,canRecheck=False,canSubmitReport=True))
    assert ("提交回执" if locale=="zh-CN" else "Submit report") in page.inner_text("#actionBar")
    page.locator("#actionBar button").click()
    assert last()==dict(cmd="submitReport",path=state["path"],job="b",phase="error",tag="late")
    deliver(**expired,error="Gemini is still replying.")
    assert ("没有重发" if locale=="zh-CN" else "did not resend") in page.inner_text("#feed")
    assert ("草稿" if locale=="zh-CN" else "draft") not in page.inner_text("#notice")
    assert ("重新连接" if locale=="zh-CN" else "Reconnect") in page.inner_text("#actionBar")
    assert ("核对并继续" if locale=="zh-CN" else "Check and continue") in page.inner_text("#actionBar")
    page.locator("#actionBar button").click()
    assert last()==dict(cmd="recheck",path=state["path"],job="b",phase="error",tag="late")
    deliver(**expired,busy="reconnect",recovering=True,recoveryReason="reply")
    assert page.locator("#actionBar button").count()==0
    assert page.locator("#feed .issue").count()==0
    assert ("不会重发" if locale=="zh-CN" else "won’t resend") in page.inner_text("#actionBar")
    deliver(**expired,error="Gemini has an unsent draft. Save or clear the draft before reconnecting.")
    assert page.locator("#feed .issue").count()==1
    assert ("草稿" if locale=="zh-CN" else "draft") in page.inner_text("#notice")
    deliver(job="b",phase="error",events=history,tag="late",canRecheck=True,queue=pending)
    assert page.locator("#actionBar button").count()==2
    page.locator("#actionBar button").first.click()
    assert last()==dict(cmd="recheck",path=state["path"],job="b",phase="error",tag="late")
    assert page.locator("#entry").input_value()=="Third task draft"
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    recovered=[dict(history[0],id=30,role="issue",text="Gemini has not confirmed this message. Check the chat before resending."),
               dict(history[0],id=31,role="system",text="Checking the original message without resending it."),
               dict(history[0],id=32,role="gemini",author="Gemini",text="Read the CLI version")]
    deliver(job="b",phase="done",events=[history[0],*recovered,dict(history[1],id=33)])
    page.click("#feed summary")
    assert ("已接回原回复" if locale=="zh-CN" else "Original reply recovered") in page.inner_text("#feed")
    assert page.locator("#feed .issue").count()==0
    deliver(job="b",phase="done",events=[history[0],timeout,*recovered[1:],dict(history[1],id=34)])
    assert page.locator("#feed .issue").count()==0
    assert ("已接回原回复" if locale=="zh-CN" else "Original reply recovered") in page.text_content("#feed")
    deliver(job="b",phase="waiting",active=True,rechecking=True,events=[history[0],timeout,recovered[1]])
    assert page.locator("#feed .issue").count()==0
    assert ("已接回原回复" if locale=="zh-CN" else "Original reply recovered") not in page.text_content("#feed")
    deliver(job="b",phase="error",events=history,queue=pending)
    page.click("#actionBar button")
    assert last()["cmd"]=="startNext" and last()["id"]=="one"
    deliver(job="c",active=True,phase="queued",events=history+[dict(history[0],job="c",id=4,text="Next task")])
    assert page.locator("#entry").input_value()=="Third task draft"
    assert page.locator("#entry").is_editable() and not page.locator("#upNext").is_visible()
    # A draft typed during b cannot silently steer the automatically started c.
    count=page.evaluate("messages.length")
    page.press("#entry","Enter")
    assert page.locator("#modal").is_visible() and page.evaluate("messages.length")==count
    page.keyboard.press("Escape")
    page.fill("#entry","")
    # The left rail uses dedicated project actions. Project names and task
    # previews navigate directly, without opening the project picker.
    page.fill("#entry","")
    page.set_default_timeout(4000)
    a,b=state["projects"]
    caption="优化项目侧栏和任务切换体验" if locale=="zh-CN" else "Review navigation"
    review="验证后台任务" if locale=="zh-CN" else "Verify background tasks"
    form="构建项目表单" if locale=="zh-CN" else "Build a form"
    folders=[a,dict(b,phase="done"),dict(path="D:/demo/tools",name="Tools",current=False)]
    titles={a["path"]:dict(count=1,items=[dict(job="design",title=caption,latest=30)]),
            b["path"]:dict(count=2,items=[dict(job="latest",title=review,latest=20),
                                          dict(job="early",title=form,latest=15)])}
    event=dict(history[0],job="design",text=caption)
    first=dict(job="design",phase="done",goal=event["text"],events=[event],projects=folders,threads=titles)
    deliver(**first)
    assert page.locator("#projects .task").count()==3
    assert page.locator("#projects .task .unread").count()==1
    msg_count=page.evaluate("messages.length")
    page.locator(".project").first.click()
    assert not page.locator("#modal").is_visible() and page.evaluate("messages.length")==msg_count
    assert page.locator(".task.selected").inner_text()==caption
    line=page.locator(".project-line").first
    line.hover()
    line.locator(".project-actions button").first.click()
    details=page.locator("#projectDetails")
    assert details.is_visible() and a["path"] in details.inner_text()
    assert page.inner_text(".menu-count") in ("1 次聊天","1 chat")
    bounds=details.bounding_box()
    assert bounds["x"]>=0 and bounds["x"]+bounds["width"]<=width
    assert bounds["y"]>=0 and bounds["y"]+bounds["height"]<=height
    if "--screenshots" in sys.argv:
        page.screenshot(path=str(ROOT/".build"/f"sidebar-menu-{locale}-{width}.png"),
                        clip=dict(x=0,y=170,width=bounds["x"]+bounds["width"]+22,height=270))
    page.fill("#entry","keep this draft")
    def check_open(target):
        assert last()==dict(cmd="openProjectFolder",path=a["path"],target=target,job="design",phase="done")
        assert not details.is_visible() and not page.locator("#modal").is_visible()
        assert page.input_value("#entry")=="keep this draft"
    def show_details(row):
        row.hover()
        row.locator(".project-actions button").first.click()
    assert ("文件资源管理器" if locale=="zh-CN" else "File Explorer") in page.get_attribute(".menu-path","title")
    page.click(".menu-path span")
    check_open(a["path"])
    show_details(line)
    page.click(".menu-folder-row .icon")
    assert page.evaluate("window.copied")==a["path"] and not details.is_visible()
    second=page.locator(".project-line").nth(1)
    second.locator(".project-folder").click()
    check_open(b["path"])
    show_details(second)
    page.press(".menu-heading .project-folder","Enter")
    check_open(b["path"])
    assert page.evaluate("messages.length")==msg_count+3
    msg_count+=3
    page.fill("#entry","")
    show_details(line)
    page.click(".menu-edit")
    page.fill("#projectAlias","GCX studio")
    page.press("#projectAlias","Enter")
    assert page.inner_text("#name")=="GCX studio"
    assert a["path"] in page.get_attribute("#projectChoice","title")
    deliver(**first)
    assert page.inner_text("#name")=="GCX studio"
    second=page.locator(".project-line").nth(1)
    second.hover()
    second.locator(".project-actions button").first.click()
    assert b["path"] in details.inner_text()
    page.click(".menu-heading [aria-pressed]")
    assert page.locator(".project").first.inner_text()==b["name"]
    assert page.evaluate("messages.length")==msg_count
    page.click("#toggleProjects")
    assert not page.locator("#projects").is_visible()
    page.click("#toggleProjects")
    page.click("#projectView")
    page.locator("#projectOptions .menu-option").last.click()
    assert page.locator("#projects .task").count()==0
    page.click("#projectView")
    page.locator("#projectOptions .menu-option").last.click()
    assert page.locator("#projects .task").count()==3
    page.locator(".task").filter(has_text=form).click()
    assert last()["cmd"]=="project" and last()["target"]==b["path"]
    assert not page.locator("#modal").is_visible()
    switched=dict(path=b["path"],name=b["name"],job="latest",phase="done",threads=titles,
                  projects=[dict(p,current=p["path"]==b["path"]) for p in folders],
                  events=[dict(event,job="early",text=form),
                          dict(event,job="latest",text=review,id=12)])
    deliver(**switched)
    assert page.inner_text("#pageTitle")==form
    page.locator(".project").first.click()
    assert page.inner_text("#pageTitle")==review
    assert page.locator(".task .unread").count()==0
    second.hover()
    second.locator(".project-actions button").last.click()
    assert last()["cmd"]=="project" and last()["target"]==a["path"]
    deliver(**first)
    assert page.locator("#entry").is_editable() and not page.locator("#thread").is_visible()
    assert not page.locator("#modal").is_visible()
    page.locator(".project-line").first.hover()
    page.locator(".project-actions button").first.click()
    assert page.get_attribute(".menu-heading [aria-pressed]","aria-pressed")=="true"
    page.click(".menu-heading [aria-pressed]")
    assert page.locator(".project").first.inner_text()=="GCX studio"
    page.click("#projectView")
    page.locator("#projectOptions .menu-option").nth(1).click()
    assert page.evaluate("localStorage.getItem('byName')")=="true"
    page.click(".section-heading [data-do=browse]")
    assert last()["cmd"]=="browse"
    check_reply_drafts(page,deliver,last,state["projects"])
    assert not errors, errors
    page.close()
    print("PASS",locale,width,height)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    exercise(browser,locale,*size)
        finally:
            browser.close()
