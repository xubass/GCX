"""Exercise the real WebView assets with local events and a fake clipboard."""
import sys
from pathlib import Path
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]


def check_gallery(page,job,sizes):
    # Use real intrinsic sizes so the height and width limits both get exercised.
    images=page.evaluate("""sizes=>sizes.map(([w,h],i)=>{
        const canvas=document.createElement("canvas");
        canvas.width=w;
        canvas.height=h;
        return {name:"long-image-name-".repeat(6)+i+".png",src:canvas.toDataURL()};
    })""",sizes)
    request=page.evaluate("lastCommand")
    assert request["cmd"]=="taskImages" and request["job"]==job
    page.evaluate("data=>loadState(data)",dict(type="taskImages",path=request["path"],job=job,
                                               request=request["request"],images=images))
    for index,(w,h) in enumerate(sizes):
        card=page.locator(".image-card").nth(index)
        card.wait_for(state="visible")
        frame=card.locator(".image-frame").bounding_box()
        image=card.locator("img").bounding_box()
        caption=card.locator(".image-caption")
        download=caption.locator(".image-download").bounding_box()
        assert all(abs(frame[k]-image[k])<1 for k in image),(frame,image)
        assert abs(image["height"]*w/h-image["width"])<1,image
        assert abs(download["x"]+download["width"]-image["x"]-image["width"])<1
        assert caption.evaluate("el=>el.scrollWidth<=el.clientWidth")
    assert page.locator(".image-gallery").evaluate("el=>el.scrollWidth<=el.clientWidth")


def exercise(browser,lang,width):
    page=browser.new_page(viewport={"width":width,"height":820 if width>800 else 560},device_scale_factor=1.5)
    page.set_default_timeout(3000)
    errors=[]
    page.on("pageerror",lambda e:errors.append(str(e)))
    page.add_init_script("""
        localStorage.setItem('gcxLanguage','%s');
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:m=>window.lastCommand=m,addEventListener:(n,f)=>window.loadState=data=>f({data})};
        Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>window.copied=text}});
    """%lang)
    page.goto((ROOT/"ui/index.html").as_uri())
    path="D:/work/tets_GCX"
    task="让codex查看自己的版本"
    plan="目标：查看本机 Codex CLI 的版本号。范围：只读执行一次 codex --version，不查询其他组件，不修改任何文件。验收条件：原样返回该命令行的完整输出（或报错信息）。"
    raw="WARNING: proceeding, even though we could not create PATH aliases: Could not find home directory\ncodex-cli 0.177.3"
    state=dict(type="state",path=path,name="tets_GCX",linked=True,installed=True,busy="",chat="GCX",
               projects=[dict(path=path,current=True,name="tets_GCX")],error="",maxSteps=6,permission="ask",
               step=1,model="Neon",preferredModel="Neon",session="",taskMode=True)

    def event(num,role,text,kind="",at="19:10:55"):
        return dict(id=num,role=role,text=text,kind=kind,at="2026-12-27T"+at,
                    author={"gemini":"Gemini","user":"You","codex":"Codex"}.get(role,"GCX"))
    def show(events,phase="done",job="a",**extra):
        data=dict(state,job=job,phase=phase,goal=events[0]["text"],events=[dict(e,job=job) for e in events],
                  active=phase not in {"done","error","cancelled"},**extra)
        page.evaluate("data=>loadState(data)",data)
        assert not errors,errors
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    def screenshot(label):
        if "--screenshots" not in sys.argv or lang!="zh-CN":return
        page.mouse.move(12,12)
        page.evaluate("document.activeElement.blur()")
        page.evaluate("document.getElementById('thread').scrollTop=0")
        thread=page.locator("#thread").bounding_box()
        box=page.locator("#feed").bounding_box()
        clip=dict(x=box["x"]-20,y=box["y"],width=box["width"]+40,height=min(thread["height"],box["height"]))
        page.screenshot(path=str(ROOT/".build"/f"gcx-{label}-{width}.png"),clip=clip)
    def copy(selector,expected):
        page.locator(selector).click()
        assert page.evaluate("window.copied")==expected
    page.evaluate("data=>loadState(data)",dict(state,events=[],job="",active=False,phase="idle"))
    version=[event(1,"user",task,at="19:10:38"),event(2,"gemini",plan,"Read-only request"),
             event(3,"system","Step 1 sent to Codex for read-only."),
             event(4,"codex",raw,"Execution report","19:11:13")]
    version[-1]["codexModel"]=dict(name="gpt-6.3-astra",effort="max")
    show(version)
    assert ("已用时 35 秒" if lang=="zh-CN" else "Worked for 35s") in page.inner_text("#feed summary")
    assert "gpt-6.3-astra · max" in page.inner_text("#feed summary")
    assert page.inner_text(".answer code")=="0.177.3"
    assert "WARNING" not in page.inner_text("#feed")
    assert page.locator(".warning-count").is_visible()
    screenshot("answer")
    page.locator("#feed summary").focus()
    page.keyboard.press("Enter")
    assert page.locator(".terminal-output").text_content()==raw
    assert page.locator(".terminal-output").is_visible()
    screenshot("expanded")
    page.locator(".terminal-output").scroll_into_view_if_needed()
    assert page.evaluate("""()=>{
      const row=document.querySelector('.terminal-output').getBoundingClientRect();
      return row.bottom<=document.querySelector('#composer').getBoundingClientRect().top
          && row.right<=innerWidth;
    }""")
    copy(".step.codex button",raw)
    copy(".step.gemini button",plan)
    copy(".answer button","codex-cli 0.177.3")
    copy("#feed .user button",task)
    question=event(10,"user","如何在终端查看版本？")
    snippet='codex --version\npython --version'
    text=("## 查看工具版本\n在项目目录打开 **PowerShell**，分别运行以下命令。\n\n"
          "```powershell\n"+snippet+"\n```\n\n"
          "| 命令 | 用途 |\n| --- | --- |\n| `codex --version` | 显示 Codex CLI 版本 |\n"
          "| `python --version` | 显示 Python 版本 |\n\n"
          "- 记录命令的完整输出。\n- 如果命令不可用，检查 `PATH`。")
    show([question,event(11,"gemini",text,"Summary")],job="b")
    assert page.locator(".answer h3").count()==page.locator(".answer strong").count()==1
    assert page.locator(".answer li").count()==2
    assert page.locator(".answer table tr").count()==3
    assert page.locator(".answer pre code").text_content()==snippet
    screenshot("format")
    copy(".snippet button",snippet)
    copy(".answer .reply-tools button",text)
    attack="<img src=x onerror='window.bad=1'>\n<script>alert(1)</script>"
    show([question,event(12,"gemini",attack+"\n```html\n"+attack+"\n```","Summary")],job="b")
    assert page.locator("#feed img,#feed script").count()==0 and attack in page.inner_text("#feed")
    edit=event(13,"gemini","Review changes before approving","Edit request")
    show([question,edit],"approve","c")
    assert "Review changes before approving" in page.inner_text("#feed")
    show([question,edit,event(14,"issue","Visible problem")],"error","c")
    assert page.locator(".issue").is_visible()
    failed=event(140,"issue","Codex reached its usage limit. This step did not finish.",at="19:31:03")
    failed["codexModel"]=version[3]["codexModel"]
    show([version[0],edit,failed],"error","failed")
    assert "gpt-6.3-astra" in page.inner_text(".issue")
    assert ("20 分 25 秒" if lang=="zh-CN" else "20m 25s") in page.inner_text(".issue")
    assert not page.locator("#actionBar time").count()
    request_event=event(141,"user","让codex生成一个2d鹈鹕骑自行车的html",at="19:10:38")
    write=event(142,"system","Step 1 sent to Codex for workspace edits.")
    edit_plan=event(143,"gemini",plan,"Edit request")
    approved=event(144,"system","Approved edits for this step only.")
    running=[event(135,"user","帮让codex我生成一个大象骑自行车的html"),edit_plan,approved,write]
    now=page.evaluate("Date.now()")
    live=dict(expectedFile="elephant_bike.html",codexModel=failed["codexModel"],
              taskSince=now-905000,phaseSince=now-780000)
    for key in ("taskSince","phaseSince"):
        live[key]=page.evaluate("ms=>new Date(ms).toISOString()",live[key])
    show(running,"running","elephant",outputRevision=0,**live)
    assert page.locator(".pending-output").is_visible() and not page.locator(".file-link").count()
    page.fill("#entry","next task")
    show(running,"running","elephant",outputRevision=1,**live)
    request=page.evaluate("lastCommand")
    assert request["cmd"]=="taskFiles" and request["job"]=="elephant"
    pending=dict(type="taskFiles",job="elephant",path=path,request=request["request"],status="writing",
                 reviewed=False,files=[dict(name=live["expectedFile"],kind="add",size=56898,
                                            check="pending",modified=now,open=True)])
    page.evaluate("d=>loadState(d)",pending)
    assert page.locator('.file-result[data-status="writing"] .file-link').count()==2
    assert ("等待 Codex 返回报告" if lang=="zh-CN" else "Waiting for the Codex report") in page.inner_text("#actionBar")
    assert page.locator("#actionBar .step-time").inner_text().startswith("13:")
    assert page.locator("#actionBar time").inner_text().startswith("15:")
    assert page.input_value("#entry")=="next task"
    assert not page.locator(".file-review,.file-validation").count()
    page.click(".file-path")
    assert page.evaluate("lastCommand.cmd==='openOutput' && lastCommand.job==='elephant'")
    show(running,"running","elephant",outputRevision=0,**live)
    page.evaluate("d=>loadState(d)",pending)
    assert not page.locator(".file-link").count()
    assert page.input_value("#entry")=="next task"
    page.fill("#entry","")
    # The same plan stays expanded only while the user must review it.
    show([request_event,edit_plan],"approve","pelican")
    assert page.locator("#feed>.step .plan-fields dt").all_inner_texts()==["目标","范围","验收条件"]
    show([request_event,edit_plan],"run","pelican")
    assert page.locator("#feed>.step").count()==0
    interrupted=[request_event,edit_plan,approved,write,failed]
    show(interrupted,"error","pelican")
    request=page.evaluate("lastCommand")
    assert request["cmd"]=="taskFiles" and request["job"]=="pelican"
    item=dict(name="pelican_bike.html",kind="add",open=True,size=53125,check="exists")
    files=dict(type="taskFiles",job="pelican",path=path,request=request["request"],status="written",
               reviewed=False,files=[item])
    for change in (dict(job="other"),dict(path="elsewhere"),dict(request=-1)):
        page.evaluate("data=>loadState(data)",dict(files,**change))
        assert not page.locator(".file-result").count()
    page.evaluate("data=>loadState(data)",files)
    assert page.locator(".issue").is_visible()
    phase_label="执行中断" if lang=="zh-CN" else "Execution interrupted"
    saved="文件已保存" if lang=="zh-CN" else "Files saved"
    assert page.text_content("#jobStatus")==phase_label and saved in page.inner_text(".issue")
    assert page.locator("#feed>.activity:not([open]) .trail article").count()==3
    assert not page.locator("#feed>.system:not(.issue)").count() and plan[:10] not in page.inner_text("#feed")
    show(interrupted,"error","pelican")
    assert page.text_content("#jobStatus")==phase_label
    page.click("#feed summary")
    assert page.locator(".plan-fields").is_visible()
    copy(".step.gemini button",plan)
    page.click("#feed summary")
    # Layout changes never resend or re-authorize a task. They retain the current output and draft.
    page.fill("#entry","draft")
    for index,layout in [(1,"chat"),(2,"timeline"),(0,"card")]:
        page.click("[data-do=settings]")
        page.click("#settings-tab-tasks")
        page.locator(".output-choices button").nth(index).click()
        assert page.locator(".output-choices [aria-pressed=true]").count()==1
        assert page.evaluate("localStorage.getItem('gcxOutputStyle')")==layout
        page.keyboard.press("Escape")
        assert page.locator("#feed").get_attribute("data-output")==layout
        assert page.locator(".file-result").is_visible() and page.locator(".issue").is_visible()
        assert page.input_value("#entry")=="draft" and page.evaluate("lastCommand")==request
        assert page.evaluate("""()=>{
          const feed=document.querySelector('#feed'), row=feed.querySelector('.file-result');
          return feed.scrollWidth<=feed.clientWidth && row.scrollWidth<=row.clientWidth;
        }""")
    page.fill("#entry","")
    assert ("本地验证通过" if lang=="zh-CN" else "Local validation passed") not in page.inner_text(".file-result")
    assert ("尚未验收" if lang=="zh-CN" else "review pending") in page.inner_text(".file-result")
    assert page.inner_text(".file-path")==r"D:\work\tets_GCX\pelican_bike.html"
    assert page.locator(".file-title .file-link").evaluate("el=>getComputedStyle(el).textDecorationLine")=="underline"
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    screenshot("outputs")
    if width>800:
        page.click(".open-file")
        assert page.evaluate("lastCommand.cmd==='openOutput' && lastCommand.action==='open' && lastCommand.index===0")
    for selector in (".file-title [role=link]",".file-path"):
        page.click(selector)
        command=page.evaluate("lastCommand")
        assert command["action"]=="open" and command["index"]==0 and command["job"]=="pelican"
        assert command["cmd"]=="openOutput" and "name" not in command and "target" not in command
    page.locator(".file-row .icon").first.click()
    assert page.evaluate("lastCommand.action==='folder'")
    page.locator(".file-row .icon").last.click()
    assert page.evaluate("window.copied")==r"D:\work\tets_GCX\pelican_bike.html"
    # A changed file must refresh the listing, never reuse a stale open target.
    page.evaluate("loadState({type:'outputResult',status:'stale'})")
    refreshed=page.evaluate("lastCommand")
    assert refreshed["cmd"]=="taskFiles" and refreshed["request"]>request["request"]
    page.evaluate("data=>loadState(data)",files)
    assert not page.locator(".file-result").count()
    long_item=dict(item,name="subfolder/"+"long_"*35+".js",open=False,check="exists")
    page.evaluate("data=>loadState(data)",dict(files,request=refreshed["request"],status="written",files=[long_item]))
    assert not page.locator(".open-file").count()
    toggle=page.locator(".file-disclosure>summary")
    changes=page.locator(".change-list")
    assert toggle.is_visible() and not changes.is_visible()
    toggle.click()
    assert page.evaluate("document.querySelector('.file-result').scrollWidth<=document.querySelector('.file-result').clientWidth")
    page.click(".change-title [role=link]")
    assert page.evaluate("lastCommand.action==='folder'")
    show([request_event,write,event(145,"system","Cancelled. Existing edits are preserved.")],"cancelled","cancel-output")
    page.evaluate("data=>loadState(data)",dict(files,job="cancel-output",request=page.evaluate("lastCommand.request")))
    assert page.text_content("#jobStatus")==("已取消" if lang=="zh-CN" else "Cancelled")
    assert not page.locator(".interrupted").count()
    summary=event(147,"gemini","已保存 [查看动画](pelican_bike.html)。\n保存路径：.\\pelican_bike.html\nhttps://example.com/evil.html","Summary")
    show([request_event,write,event(146,"codex","pelican_bike.html","Execution report"),summary],job="complete")
    request=page.evaluate("lastCommand")
    page.evaluate("data=>loadState(data)",dict(files,job="complete",request=request["request"],status="reviewed",reviewed=True))
    assert page.locator(".answer-body .file-link").count()==2
    assert page.locator(".answer-body a").count()==0
    assert page.locator('.file-result[data-status="reviewed"]').count()==1
    page.locator(".answer-body .file-link").first.click()
    assert page.evaluate("lastCommand.job==='complete' && lastCommand.action==='open'")
    copy(".answer .reply-tools button",summary["text"])
    # File disclosures do not dispatch a task or inherit expansion from another job.
    code=dict(item,name="services/api/src/main/model.py",kind="update",open=False)
    refs=dict(item,name="docs/overview.md",kind="reference",check="reference")
    batch=[dict(item,name="services/api/notes.md"),code,dict(code,name="db/V28.sql",kind="add"),
           dict(code,name="ai/service/main.py"),dict(code,name="ai/service/settings.py")]
    def deliver(items,status="reviewed"):
        req=page.evaluate("lastCommand")
        assert req["cmd"]=="taskFiles",req
        payload=dict(files,job=req["job"],request=req["request"],status=status,
                     reviewed=status=="reviewed",files=items,limit=24)
        page.evaluate("data=>loadState(data)",payload)
        assert not errors,errors
        return req
    batch_events=[request_event,write,event(301,"codex","Code updated","Execution report"),
                  event(302,"gemini","See services/api/src/main/model.py","Summary")]
    show(batch_events,job="file-batch")
    req=deliver(batch)
    assert not changes.is_visible() and page.locator(".file-count").inner_text()=="5"
    assert page.locator(".file-result").bounding_box()["height"]<=46
    assert not page.locator(".file-path,.file-symbol").count()
    assert "notes.md" not in page.inner_text(".file-result")
    assert page.locator(".answer-body .file-link").is_visible()
    toggle.click()
    assert page.locator(".change-row").count()==5 and changes.is_visible()
    assert page.evaluate("lastCommand")==req
    assert page.locator(".change-kind").first.inner_text()==("新增" if lang=="zh-CN" else "Added")
    assert page.locator(".change-kind").nth(1).inner_text()==("修改" if lang=="zh-CN" else "Modified")
    assert page.locator(".change-title").nth(1).get_attribute("title")==r"D:\work\tets_GCX\services\api\src\main\model.py"
    assert page.locator(".change-row").first.bounding_box()["height"]<=40
    assert not page.locator(".activity[open]").count()
    for layout in ("timeline","chat","card"):
        page.evaluate("style=>document.querySelector('#feed').dataset.output=style",layout)
        assert page.evaluate("""()=>[...document.querySelectorAll('.file-result,.change-row,.change-list')]
                                 .every(el=>el.scrollWidth<=el.clientWidth)""")
    toggle.click()
    assert not changes.is_visible() and page.evaluate("lastCommand")==req
    page.locator(".answer-body .file-link").click()
    assert page.evaluate("lastCommand.index===1 && lastCommand.action==='folder'")
    toggle.focus()
    page.keyboard.press("Enter")
    assert changes.is_visible()
    first=page.locator(".change-row").first
    first.locator(".file-link").click()
    assert page.evaluate("lastCommand.index===0 && lastCommand.action==='open' && !('name' in lastCommand)")
    first.hover()
    assert first.locator(".change-tools").evaluate("el=>getComputedStyle(el).opacity")=="1"
    first.locator(".icon").first.click()
    assert page.evaluate("lastCommand.index===0 && lastCommand.action==='folder'")
    first.locator(".icon").last.click()
    assert page.evaluate("window.copied")==r"D:\work\tets_GCX\services\api\notes.md"

    many=batch+[dict(code,name=f"app-{n}/config.py") for n in range(18)]+[refs]
    show(batch_events,job="long-list")
    deliver(many)
    assert not changes.is_visible() and page.locator(".file-count").all_inner_texts()==["23","1"]
    toggle.click()
    assert page.locator(".file-limit").is_visible()
    assert changes.evaluate("el=>el.scrollHeight>el.clientHeight && el.clientHeight<=228")
    changes.evaluate("el=>el.scrollTop=150")
    page.wait_for_function("document.querySelector('.change-list').scrollTop===150")
    page.evaluate("()=>new Promise(requestAnimationFrame)")
    page.evaluate("loadState({type:'outputResult',status:'stale'})")
    deliver(many)
    assert changes.is_visible() and changes.evaluate("el=>el.scrollTop")==150
    toggle.click()
    assert not changes.is_visible()

    show(batch_events,job="file-alert")
    deliver([dict(code,check="missing",size=0),dict(code,name="empty.py",check="empty",size=0),
             dict(code,name="new.py",check="changed")],"attention")
    assert not changes.is_visible() and page.locator(".check-files").is_visible()
    assert "3" in page.locator(".file-state").inner_text()
    toggle.click()
    assert page.locator(".change-kind.needs-check").count()==3 and not first.locator(".file-link").count()
    assert first.locator(".icon").count()==1
    page.click(".check-files")
    deliver(batch)
    assert changes.is_visible() and not page.locator(".check-files").count()
    show(batch_events,job="references")
    deliver([refs,dict(refs,name="notes.md")],"reference")
    assert page.locator(".file-count").all_inner_texts()==["2"] and not changes.is_visible()
    assert ("文件变更" if lang=="zh-CN" else "File changes") not in toggle.inner_text()
    show([request_event,write,failed],"error","no-output")
    request=page.evaluate("lastCommand")
    page.evaluate("data=>loadState(data)",dict(files,job="no-output",request=request["request"],status="failed",files=[]))
    assert page.locator('.file-result[data-status="failed"]').count()==1
    assert saved not in page.inner_text(".issue") and page.text_content("#jobStatus")==phase_label
    assert not page.locator(".file-link").count()
    page.fill("#entry","draft while checking")
    page.click(".check-files")
    check=page.evaluate("lastCommand")
    assert check["cmd"]=="taskFiles" and check["request"]>request["request"]
    assert page.input_value("#entry")=="draft while checking"
    missing=dict(item,open=False,check="missing",size=0)
    page.evaluate("data=>loadState(data)",dict(files,job="no-output",request=check["request"],status="attention",files=[missing]))
    assert not page.locator(".file-link,.open-file").count()
    assert page.locator(".check-files").is_visible()
    page.fill("#entry","")
    show([request_event,write,dict(failed,codexModel=None)],"error","legacy")
    assert "gpt-6.3-astra" not in page.inner_text(".issue")
    page.evaluate("data=>loadState(data)",dict(files,job="legacy",request=page.evaluate("lastCommand.request"),
                                                  interruptedModel=failed["codexModel"]))
    assert page.inner_text(".issue").count("gpt-6.3-astra")==1
    special="作品 01/鹈鹕 (ride)+[1].html"
    title="已保存 [打开]("+special+")。\n保存路径：.\\作品 01\\鹈鹕 (ride)+[1].html\n"+path+"/"+special
    show([request_event,write,event(148,"gemini",title,"Summary")],job="spaces")
    request=page.evaluate("lastCommand")
    page.evaluate("data=>loadState(data)",dict(files,job="spaces",request=request["request"],files=[dict(item,name=special)]))
    assert page.locator(".answer-body .file-link").count()==3
    assert page.locator(".answer-body .file-link").last.inner_text()==path+"/"+special
    copy(".answer .reply-tools button",title)
    show([question,event(15,"gemini","Which file?","Question")],"question","d")
    assert "Which file?" in page.inner_text("#feed")
    show([question,event(16,"codex",raw,"Execution report"),event(17,"gemini","Verified","Summary")],job="e")
    assert page.locator(".answer").count()==1 and "Verified" in page.inner_text(".answer")
    assert "0.177.3" not in page.inner_text("#feed")
    cancelled=event(18,"system","Cancelled. Existing edits are preserved.")
    show([question,version[3],cancelled],phase="cancelled",job="f")
    assert page.locator("#feed>.system").is_visible()
    assert page.locator(".answer").count()==0
    # The host supplies the bytes in a separate reply. Chat text cannot set an image source.
    events=[question,event(19,"codex","kitten.png","Execution report"),
            event(20,"gemini","Saved kitten.png","Summary")]
    show(events,job="picture")
    request=page.evaluate("lastCommand")
    assert request["cmd"]=="taskImages" and request["job"]=="picture"
    assert "name" not in request and "src" not in request
    assert not page.locator("#feed img").count()
    tiny="data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    payload=dict(type="taskImages",path=path,job="picture",request=request["request"],
                 images=[dict(name="kitten.png",src=tiny)])
    for change in (dict(path="other"),dict(job="old"),dict(request=-1),
                   dict(images=[dict(name="remote",src="https://example.org/not-loaded.png")])):
        page.evaluate("data=>loadState(data)",{**payload,**change})
        assert not page.locator("#feed img").count()
    page.evaluate("data=>loadState(data)",payload)
    page.wait_for_selector(".image-card:visible")
    assert page.locator("#feed img").count()==1
    assert "1 × 1" in page.inner_text(".image-caption")
    page.locator("#toast").wait_for(state="hidden",timeout=4000)
    page.click(".image-caption .image-download")
    save=page.evaluate("lastCommand")
    assert save==dict(cmd="saveImage",path=path,job="picture",phase="done",index=0,
                      request=request["request"],language=lang)
    assert not page.locator("#modal").is_visible()
    page.evaluate("loadState({type:'imageSaveResult',status:'cancelled'})")
    assert page.locator("#toast").is_hidden()
    page.click(".image-frame")
    assert page.locator("#modal img").is_visible()
    assert page.locator("#modal .image-download").inner_text()==("下载原图" if lang=="zh-CN" else "Download original")
    page.click("#modal .image-download")
    assert page.evaluate("lastCommand")==save
    page.evaluate("loadState({type:'imageSaveResult',status:'saved'})")
    assert page.locator("#modal #toast").is_visible()
    assert page.locator("#modal #toast").inner_text()==("图片已保存" if lang=="zh-CN" else "Image saved")
    page.click(".image-toggle")
    assert page.locator(".image-viewer.actual-size").count()==1
    page.keyboard.press("Escape")
    assert not page.locator("#modal img").count()
    assert not page.locator("#modal .image-download").count()
    assert page.locator("body>#toast").count()==1
    show(events,job="wide")
    check_gallery(page,"wide",[(2688,1512)])
    show([question,event(22,"codex","kitten.png and second.png","Execution report")],job="two")
    check_gallery(page,"two",[(900,1600),(1024,1024)])
    page.locator(".image-caption .image-download").last.click()
    assert page.evaluate("lastCommand.index===1 && lastCommand.job==='two'")
    show([question,event(21,"gemini","New task","Summary")],job="next")
    page.evaluate("data=>loadState(data)",payload)
    assert not page.locator("#feed img").count()
    assert not errors,errors
    page.close()
    print("PASS replies",lang,width)


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for lang in ("zh-CN","en"):
                for width in (1170,688):
                    exercise(browser,lang,width)
        finally:
            browser.close()
