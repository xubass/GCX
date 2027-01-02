"""Run the collaboration UI against a local bridge fixture in both languages."""
from pathlib import Path
import base64
import io
import json
from PIL import Image
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]

def exercise(browser, locale, width, height):
    page=browser.new_page(viewport=dict(width=width,height=height),reduced_motion="reduce")
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.set_default_timeout(4000)
    page.add_init_script("""
        localStorage.setItem("gcxLanguage",%s);
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={postMessage:msg=>messages.push(msg),addEventListener:(_,fn)=>window.deliver=data=>fn({data})};
    """ % json.dumps(locale))
    page.goto((ROOT/"ui/index.html").as_uri())
    path="D:/work/ecommerce"
    state=dict(type="state",path=path,name="拾物集",projects=[dict(path=path,name="拾物集",current=True)],
               linked=True, busy="", chat="GCX", error="", events=[], session="", active=False,
               maxSteps=6, step=0, job="", phase="idle", installed=True, permission="ask", progressHint=None)
    def emit(**data):
        page.evaluate("obj=>deliver(obj)",data)
        assert not errors, errors
    def last():
        return page.evaluate("messages.at(-1)")
    def shot(name):
        if locale=="zh-CN":
            (ROOT/".build").mkdir(exist_ok=True)
            page.screenshot(path=str(ROOT/".build"/f"{name}-{width}.png"))
    emit(**state)
    assert not page.locator("#notebook,.collab-book,.project-overview,.note-suggestion").count()
    assert page.is_visible("#attachments")
    assert not any(label in page.inner_text("body") for label in ("Gemini 协作","Gemini workspace","项目记忆"))
    shot("work")
    assert not page.evaluate("messages.some(m=>m.cmd==='checkProgress')")
    page.click("[data-do=settings]")
    page.click("#settings-tab-tasks")
    toggle=page.locator("input[aria-describedby=setting-hint-syncProgress]")
    assert not toggle.is_checked()
    toggle.click()
    assert last()["cmd"]=="setProgressSync" and last()["enabled"] and last()["path"]==path
    page.keyboard.press("Escape")
    assert not page.is_visible("#externalProgress")
    page.fill("#entry","改造移动端首页")
    item=dict(id="abc",source="Codex",at="2027-01-01T11:00:00+08:00")
    state["progressHint"]=item
    emit(**state)
    assert page.is_visible("#externalProgress") and "Codex" in page.inner_text("#externalProgress")
    shot("external-hint")
    page.click(".progress-review")
    assert last()["cmd"]=="import"
    preview=dict(type="progressPreview",job="",path=path,text="开发进度  已接入支付接口",**item)
    emit(**preview)
    assert "已接入支付接口" in page.inner_text("#modalBody")
    shot("external-preview")
    page.click("#modalFoot .secondary")
    assert page.input_value("#entry")=="改造移动端首页" and not page.is_visible("#externalProgress.attached")
    page.click("#import")
    emit(**preview)
    page.click("#modalFoot .primary")
    assert page.is_visible("#externalProgress.attached")
    page.click("#externalProgress .icon")
    assert not page.is_visible("#externalProgress")
    assert last()["cmd"]=="dismissProgress"
    state["progressHint"]=None
    page.click("#import")
    emit(**preview)
    page.click("#modalFoot .primary")
    assert page.input_value("#entry")=="改造移动端首页"
    shot("external-attached")
    stream=io.BytesIO()
    Image.new("RGB",(125,90),"#9fbcb8").save(stream,"PNG")
    data=stream.getvalue()
    src="data:image/png;base64,"+base64.b64encode(data).decode()
    page.fill("#entry","改造移动端首页")
    page.click("#attachments")
    page.locator(".visual-settings input[type=file]").set_input_files(
        dict(name="image.png",mimeType="image/png",buffer=data))
    page.locator(".visual-item").wait_for()
    target=page.locator(".visual-target")
    assert not target.is_visible()
    page.check(".visual-settings .row input")
    assert target.is_visible() and target.input_value()=="auto"
    assert target.locator("option").count()==5
    shot("visual-scope")
    target.select_option("mobile")
    page.click("#modalFoot .primary")
    assert ("仅手机端" if locale=="zh-CN" else "Mobile only") in page.inner_text("#visualDraft")
    page.click("#attachments")
    assert target.input_value()=="mobile"
    page.click("#modalFoot .primary")
    shot("visual-draft")
    page.click("#send")
    assert last()["images"]==[src] and last()["collaborate"] and last()["visual"] and last()["visualTarget"]=="mobile"
    assert last()["externalProgress"]=="abc" and last()["text"]=="改造移动端首页"
    assert "已接入支付接口" not in str(last())
    emit(type="submitted",path=path,taskSubmitted=True,job="1",text="改造移动端首页")
    user=dict(id=1,job="1",role="user",author="You",kind="",text="改造移动端首页",at="2026-12-01T14:00:00")
    plan=dict(user,id=2,role="gemini",author="Gemini",kind="Plan and acceptance criteria",
        text=json.dumps(dict(plan=["整理导航栏","调整搜索和商品卡片的间距"],checks=["390px 宽可完成搜索","桌面端保持原布局"])))
    report=dict(user,id=3,role="codex",author="Codex",kind="Execution report",text="保存路径：index.html")
    state.update(job="1",events=[user,plan,report],active=True,phase="report",tag="t1",step=1,canSteer=False)
    emit(**state)
    assert not page.is_visible("#visualDraft") and page.is_visible(".gemini-plan")
    assert not page.is_visible("#externalProgress")
    assert page.locator("#actionBar button").count()==0
    assert not page.is_visible("#modal")
    shot("plan")
    # Only the text of an old, still unconfirmed receipt can be approved.
    emit(**dict(state,phase="visual",visualBatch="v1"))
    assert page.locator("#actionBar button").count()==1
    assert ("不附图片" if locale=="zh-CN" else "without images") in page.inner_text("#actionBar")
    page.click("#actionBar button")
    assert last()==dict(cmd="confirmVisual",path=path,job="1",phase="visual",tag="t1",batch="v1",positions=[],images=[])
    emit(**dict(state,phase="sending",sendingPictures=True))
    assert ("添加图片" if locale=="zh-CN" else "Attaching images") in page.inner_text("#actionBar")
    offline=dict(state,linked=False,savedChat=True,watchReason="attachments",error="blocked")
    emit(**offline)
    assert ("附件" if locale=="zh-CN" else "attachments") in page.inner_text("#notice")
    assert "5" in page.inner_text("#actionBar")
    assert page.locator("#actionBar").evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    shot("attachment-watch")
    page.click("#serviceLink")
    assert "5" in page.inner_text("#servicePane")
    assert page.is_visible("#manualAction")
    emit(**dict(offline,watchReason="draft"))
    assert ("草稿" if locale=="zh-CN" else "draft") in page.inner_text("#servicePane .service-error")
    assert ("附件" if locale=="zh-CN" else "attachments") not in page.inner_text("#servicePane .service-error")
    page.click("#manualAction")
    assert last()["cmd"]=="stopConnect"
    emit(**state)
    assert not page.is_visible("#notice")
    chat=dict(user,id=4,job="chat-img",text="画一张图")
    answer=dict(chat,id=5,role="gemini",author="Gemini",kind="Summary",text="OK",imageCount=1)
    state.update(active=False,phase="done",job="1",events=[user,plan,report,chat,answer])
    emit(**state)
    page.click("#import")
    emit(**dict(preview,job="1",id="other"))
    page.click("#modalFoot .primary")
    page.click("#chatMode")
    assert not page.is_visible("#externalProgress")
    req=page.evaluate("messages.findLast(m=>m.cmd==='taskImages')")
    emit(type="taskImages",job=chat["job"],path=path,request=req["request"],
         images=[dict(name="Gemini-5-1.png",event=5,src=src)])
    page.click(".use-asset")
    page.click("#modalFoot .primary")
    assert last()["cmd"]=="useAsset" and "src" not in last()
    emit(type="assetAdded",path=path,job="chat-img",name="assets/gemini/Gemini-5-1.png")
    assert "assets/gemini/Gemini-5-1.png" in page.input_value("#entry")
    assert page.is_visible("#externalProgress.attached")
    assert not errors,errors
    page.close()
    print("PASS",locale,width,height,flush=True)

if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        for locale in ("zh-CN","en"):
            for size in [(1170,800),(688,490)]:
                exercise(browser,locale,*size)
        browser.close()
