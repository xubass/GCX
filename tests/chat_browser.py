"""Offline WebView → Console integration with the Gemini/Codex adapters mocked."""
from pathlib import Path
from io import BytesIO
from PIL import Image
import json
import sys
from tempfile import TemporaryDirectory
import time
from unittest.mock import Mock

from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from gcx.gui import Console
from gcx.adapters import CHAT_CHANGED, CHAT_UNREAD, ChatMatchRequired, FirstTurn, StoppedReply


def exercise(browser,locale,width,height):
    page=browser.new_page(viewport=dict(width=width,height=height),reduced_motion="reduce")
    page.set_default_timeout(3000)
    errors=[]
    page.on("pageerror",lambda exc:errors.append(str(exc)))
    page.add_init_script("""
        localStorage.setItem("gcxLanguage",%s);
        window.messages=[];
        window.chrome=window.chrome||{};
        window.chrome.webview={
          postMessage:msg=>messages.push(msg),
          addEventListener:(name,fn)=>window.deliver=data=>fn({data})
        };
    """%json.dumps(locale))
    page.goto((ROOT/"ui/index.html").as_uri())
    with TemporaryDirectory() as td:
        root=Path(td)/"gemini_codex"
        root.mkdir()
        app=Console(root,Path(td)/"state")
        app.router.desktop=desktop=Mock()
        app.router.codex=codex=Mock()
        chat="https://gemini.google.com/app/mock"
        desktop.converse.side_effect=[(chat,"a","Hello. Example.html"),(chat,"b","Second reply")]
        app.emit=lambda kind,**data:page.evaluate("obj=>deliver(obj)",dict(type=kind,**data))
        def sync():
            commands=page.evaluate("messages.splice(0)")
            for msg in commands:
                if msg["cmd"]!="ready":
                    app.handle(msg)
            view=app.snapshot()
            view["threads"]=app.store.sidebar_threads(p["path"] for p in view["projects"])
            view["chatIndex"]=app.store.sidebar_chats()
            app.emit("state",**view)
            assert not errors,errors
            return commands
        def finish():
            start=time.monotonic()
            while app.current.chat_turn:
                assert time.monotonic()-start<4
                app.pulse()
                time.sleep(.01)
            sync()
            assert not codex.mock_calls
        def shot(name):
            if "--screenshots" in sys.argv:
                page.screenshot(path=str(ROOT/".build"/f"{name}-{locale}-{width}.png"))
        try:
            sync()
            page.fill("#entry","work draft")
            page.click("#chatMode")
            assert sync()[-1]["mode"]=="chat"
            assert page.get_attribute("#chatMode","aria-pressed")=="true"
            assert page.input_value("#entry")==""
            assert page.locator("#import:visible,#modelChoice:visible,#codexChoice:visible,#strategyChoice:visible,#rights:visible").count()==0
            assert page.locator("#chatProvider").is_visible()
            def check_indicator(online):
                color=page.eval_on_selector("#connectionDot","e=>getComputedStyle(e).backgroundColor")
                assert color==("rgb(112, 212, 163)" if online else "rgb(136, 136, 136)"),color
                labels=("已连接","未连接") if locale=="zh-CN" else ("Connected","Not connected")
                assert page.inner_text("#connectionLabel")==labels[0 if online else 1]
            check_indicator(False)
            page.click("#serviceLink")
            assert page.locator("#modalFoot .primary").is_enabled()
            page.keyboard.press("Escape")
            app.scheduler.chat_status(True,"Helium")
            sync()
            check_indicator(True)
            page.click("[data-do=settings]")
            page.click("#settings-tab-shortcuts")
            shortcuts=page.inner_text("#settings-shortcuts")
            assert ("新对话" if locale=="zh-CN" else "New chat") in shortcuts
            assert ("搜索对话" if locale=="zh-CN" else "Search chats") in shortcuts
            page.click("#settings-tab-connection")
            assert page.locator("#settingsConnection .dot.online").count()==1
            page.click("#settingsConnection")
            assert page.locator("#chatServicePane .dot.online").count()==1
            page.keyboard.press("Escape")
            assert not sync()
            assert page.inner_text("#chatModelLabel")=="Helium"
            shot("chat")
            page.fill("#entry","keep my draft")
            page.click("#chatProvider")
            assert not page.locator("#modal").is_visible()
            assert page.evaluate("""()=>{
              const box=document.querySelector('#chatModels').getBoundingClientRect();
              const button=document.querySelector('#chatProvider').getBoundingClientRect();
              return box.width>0 && box.width<=265 && box.height<=115 && box.top>=0 &&
                box.left>=0 && box.right<=innerWidth && Math.abs(box.bottom-button.top+8)<2;
            }""")
            assert "Helium" in page.inner_text("#chatModels .model-caption")
            assert page.get_attribute("#chatModels input","max")=="4"
            shot("chat-slider")
            page.click("#chatModels .icon:first-child")
            assert sync()[-1]["chatModel"]=="Helium"
            page.click("#chatModels .icon:nth-child(3)")
            assert sync()[-1]["chatModel"]==""
            page.locator("#chatModels input").press("End")
            assert sync()[-1]["chatModel"]=="Carbon"
            page.keyboard.press("Escape")
            assert page.locator("#chatModels").is_hidden()
            assert page.input_value("#entry")=="keep my draft"
            page.click("#chatProvider")
            page.click("#chatModels .model-summary")
            assert page.locator(".model-list [data-model]").count()==5
            assert page.locator(".model-list [aria-checked=true]").get_attribute("data-model")=="Carbon"
            shot("chat-models")
            page.click(".model-list [data-model=Auto]")
            assert sync()[-1]["chatModel"]=="Auto"
            assert page.locator("#chatModels").is_hidden() and page.input_value("#entry")=="keep my draft"
            assert page.inner_text("#chatModelLabel")==("自动" if locale=="zh-CN" else "Automatic")
            app.scheduler.chat_status(False)
            sync()
            check_indicator(False)
            page.fill("#entry","hello")
            page.press("#entry","Enter")
            msg=sync()[-1]
            assert msg["cmd"]=="chatSubmit" and not msg["thread"] and msg["text"]=="hello"
            assert msg["chatModel"]=="Auto"
            assert not ({"execution","permission","model"} & msg.keys())
            assert page.locator("#entry").is_editable()
            assert page.locator("#actionBar").is_hidden()
            assert page.locator("#send[data-do=stopChat]").is_enabled()
            assert page.locator("#send svg").is_hidden()
            assert page.eval_on_selector("#send","b=>getComputedStyle(b,'::after').width")=="12px"
            assert page.get_attribute("#send","aria-label")==("停止生成" if locale=="zh-CN" else "Stop generating")
            assert page.locator("#feed .user + .chat-progress").count()==1
            clock=page.locator(".chat-progress .chat-elapsed")
            initial=clock.inner_text()
            page.wait_for_function("s=>document.querySelector('.chat-elapsed').innerText!==s",arg=initial)
            page.fill("#entry","continue")
            page.press("#entry","Enter")
            assert not sync() and page.input_value("#entry")=="continue"
            page.click("#workMode")
            sync()
            assert page.locator("#send svg").is_visible() and page.get_attribute("#send","data-do")=="send"
            assert page.input_value("#entry")=="work draft"
            finish()
            assert page.input_value("#entry")=="work draft"
            page.click("#chatMode")
            sync()
            assert page.input_value("#entry")=="continue"
            check_indicator(True)
            assert desktop.converse.call_args.kwargs=={"model":"Auto"}
            assert "Hello. Example.html" in page.inner_text("#feed")
            assert page.evaluate("messages.length")==0
            page.click("#send")
            msg=sync()[-1]
            assert msg["cmd"]=="chatSubmit" and msg["thread"].startswith("chat-")
            view=app.snapshot()
            view["chatStage"]="wait"
            view["chatStarted"]-=9000
            view["chatTrace"]=[["queued",0],["open",0],["send",1],["wait",1],["thinking",2]]
            app.emit("state",**view)
            assert page.inner_text(".chat-current")==("思考中" if locale=="zh-CN" else "Thinking")
            page.click(".chat-progress summary")
            view["chatTrace"].append(["search",6])
            app.emit("state",**view)
            assert page.locator(".chat-progress[open] .chat-steps li").count()==5
            assert page.inner_text(".chat-current")==("正在搜索网页" if locale=="zh-CN" else "Searching the web")
            page.wait_for_function("""()=>document.querySelector('.chat-progress').getBoundingClientRect().bottom
                <=document.getElementById('thread').getBoundingClientRect().bottom+1""")
            shot("chat-progress")
            view["chatTrace"].append(["preview",9])
            view["chatPreview"]="“示例”在同一段里。\n\n### 1. 主要信息\n\n- 要点：第一行\n  - 子项：详细说明\n- 补充：第二行"
            app.emit("state",**view)
            assert page.locator(".chat-progress[open] + .chat-preview").count()==1
            assert page.locator(".chat-preview h3").count()==1
            assert page.locator(".chat-preview ul ul li").count()==1
            assert page.locator(".chat-preview strong").count()==3
            assert page.locator(".chat-preview p").inner_text()=="“示例”在同一段里。"
            assert page.locator(".chat-preview .reply-tools").count()==0
            view["chatPreview"]+="\n\nMore <script>text</script>\n\n|Key|Value|\n|---|---|\n|A|B\\|C|"
            app.emit("state",**view)
            assert page.locator(".chat-preview").count()==1 and page.locator(".chat-preview script").count()==0
            assert "More" in page.inner_text(".chat-preview")
            assert page.locator(".chat-preview table td").last.inner_text()=="B|C"
            shot("chat-preview")
            finish()
            assert page.locator(".chat-preview").count()==0
            assert page.locator(".chat-progress").count()==0
            assert page.locator(".chat-activity:not([open])").count()==2
            assert page.locator("#send svg").is_visible() and page.locator("#send").is_disabled()
            assert desktop.converse.call_args.args[:3]==("continue",chat,"a")
            assert "Second reply" in page.inner_text("#feed")
            assert "Hello. Example.html" in page.inner_text("#feed")
            shot("chat-turns")
            def interrupted_read(text,target,last,stop,progress,**opts):
                progress("open")
                progress("send")
                progress("wait")
                progress("wait","","processing")
                raise RuntimeError(CHAT_CHANGED)
            desktop.converse.side_effect=interrupted_read
            desktop.recover_chat_reply.return_value=(chat,"c","Recovered reply")
            page.fill("#entry","read this once")
            page.click("#send")
            sync()
            finish()
            hint=page.inner_text("#feed .issue")
            assert ("未读到匹配的回复" if locale=="zh-CN" else CHAT_UNREAD) in hint
            assert ("新建对话" if locale=="zh-CN" else "Start a new chat") not in hint
            # A failed re-read of a later turn used to show both a zero-second
            # trace and a second duration measured from the very first message.
            retry=app.snapshot()
            previous=retry["events"][-1]
            retry["events"][0]["at"]="2026-12-28T04:33:24-08:00"
            retry["events"][-2]["at"]="2026-12-28T17:32:54-08:00"
            retry["events"].append(dict(previous,id=previous["id"]+100,at="2026-12-28T17:33:24-08:00",
                                        chatTrace=[["queued",0],["read",0],["failed",0]]))
            app.emit("state",**retry)
            assert page.locator("#feed .issue").count()==1
            assert page.locator("#feed .issue .step-meta").count()==0
            assert page.locator("#feed .chat-activity summary time").last.inner_text()==(
                "重新读取 · 不到 1 秒" if locale=="zh-CN" else "Re-read · under 1s")
            sync()
            assert page.inner_text("#actionBar .primary")==("重新读取" if locale=="zh-CN" else "Read reply again")
            page.fill("#entry","draft during recovery")
            page.click("#actionBar .primary")
            msg=sync()[-1]
            assert msg["cmd"]=="recheckChat" and "text" not in msg
            assert page.get_attribute("#send","aria-label")==("停止读取" if locale=="zh-CN" else "Stop reading")
            assert page.locator("#actionBar").is_hidden() and hint not in page.inner_text("#feed")
            finish()
            assert page.input_value("#entry")=="draft during recovery"
            assert hint not in page.inner_text("#feed")
            assert "Recovered reply" in page.inner_text("#feed")
            assert page.inner_text("#feed").count("read this once")==1
            assert desktop.converse.call_count==3 and desktop.recover_chat_reply.call_count==1
            page.fill("#entry","cancel this turn")
            page.click("#send")
            thread=sync()[-1]["thread"]
            page.fill("#entry","keep my draft")
            page.click("#send")
            commands=sync()
            assert len(commands)==1 and commands[0]["cmd"]=="stopChat" and commands[0]["thread"]==thread
            assert page.locator("#actionBar").is_hidden() and page.locator(".chat-progress").count()==0
            assert page.locator("#send svg").is_visible() and page.locator("#send").is_enabled()
            assert page.input_value("#entry")=="keep my draft"
            assert desktop.converse.call_count==3 and not codex.mock_calls
            page.fill("#entry","unsent")
            page.click("#new")
            assert page.input_value("#entry")==""
            def generate(text,target,last,stop,progress,**opts):
                progress("open")
                progress("send")
                progress("wait")
                progress("wait","","thinking")
                progress("wait","","image")
                if not stop.wait(8) or not stop.manual:
                    raise AssertionError("The stop click did not reach the active adapter.")
                raise StoppedReply((chat+"-picture","d",""))
            desktop.converse.side_effect=generate
            page.fill("#entry","生成一张夕阳下的德国牧羊犬照片" if locale=="zh-CN" else "Generate a photo of a German shepherd at sunset")
            page.click("#send")
            sync()
            deadline=time.monotonic()+4
            while app.current.chat_trace[-1][0]!="image":
                assert time.monotonic()<deadline
                app.pulse()
                time.sleep(.015)
            sync()
            assert page.inner_text(".chat-current")==("正在生成图片" if locale=="zh-CN" else "Generating an image")
            assert page.locator("#actionBar").is_hidden()
            if "--screenshots" in sys.argv:
                # Simulate a longer generation for the UI preview, without
                # changing the controller's real stop target or clock.
                sample=app.snapshot()
                sample["chatStarted"]-=12000
                sample["chatTrace"]=[["open",0],["send",1],["wait",2],["thinking",3],["image",7]]
                app.emit("state",**sample)
            page.click(".chat-progress summary")
            assert page.locator(".chat-progress[open] .chat-steps li").last.is_visible()
            if "--screenshots" in sys.argv:
                page.wait_for_function("""()=>document.querySelector('.chat-progress').getBoundingClientRect().bottom
                    <=document.getElementById('thread').getBoundingClientRect().bottom+1""")
            shot("chat-image-progress")
            sync()
            page.click("#send")
            assert sync()[0]["cmd"]=="stopChat"
            assert page.locator("#send").is_disabled()
            finish()
            assert page.locator(".chat-progress").count()==0 and page.locator("#send svg").is_visible()
            assert ("已停止生成" if locale=="zh-CN" else "Stopped generating") in page.inner_text("#feed")
            assert page.locator("#actionBar").is_hidden()
            # An image-only turn stays with its question when another reply follows.
            picture=BytesIO()
            Image.new("RGB",(540,720),"orange").save(picture,"PNG")
            tiny=picture.getvalue()
            desktop.converse.side_effect=[(chat+"-picture","e","",[("png",tiny)]),
                                          (chat+"-picture","f","Next text reply")]
            def await_image():
                deadline=time.monotonic()+4
                while not page.locator(".answer .image-card:visible").count():
                    assert time.monotonic()<deadline
                    sync()
                    app.pulse()
                    page.wait_for_timeout(40)
            page.fill("#entry","image reply")
            page.click("#send")
            sync()
            finish()
            await_image()
            page.click("#feed .image-frame")
            assert page.locator("#modal .image-download").is_visible()
            page.keyboard.press("Escape")
            page.fill("#entry","next question")
            page.click("#send")
            sync()
            finish()
            await_image()
            assert page.locator(".answer").first.locator("img").count()==1
            assert page.locator(".answer").last.locator("img").count()==0
            assert "Next text reply" in page.locator(".answer").last.inner_text()
            assert desktop.converse.call_args.args[:3]==("next question",chat+"-picture","e")
            def preflight_error(text,target,last,stop,progress,**opts):
                progress("open")
                raise RuntimeError("Wait for Gemini to finish, then clear the draft and try again.")
            desktop.converse.side_effect=preflight_error
            page.fill("#entry","你好")
            page.click("#send")
            sync()
            finish()
            assert page.inner_text("#actionBar .primary")==("重新发送" if locale=="zh-CN" else "Send again")
            desktop.converse.side_effect=[(chat+"-picture","g","Hello again")]
            page.fill("#entry","keep this draft")
            page.click("#actionBar .primary")
            command=sync()[-1]
            assert command["cmd"]=="retryChat" and "text" not in command
            assert page.get_attribute("#send","aria-label")==("停止生成" if locale=="zh-CN" else "Stop generating")
            finish()
            assert desktop.converse.call_args.args[:3]==("你好",chat+"-picture","f")
            assert page.input_value("#entry")=="keep this draft"
            assert page.inner_text("#feed").count("你好")==1
            assert page.locator("#feed .issue").count()==0
            assert "Hello again" in page.inner_text("#feed")
            # A verified extension keeps the event id and the user's draft.
            longer=app.snapshot()
            longer["events"][-1]["text"]="Hello again, how can I help?"
            app.emit("state",**longer)
            assert "Hello again, how can I help?" in page.inner_text("#feed")
            assert page.input_value("#entry")=="keep this draft"
            sync()
            await_image()
            page.wait_for_function("""() => {
                const el=document.querySelector('#thread');
                return el.scrollHeight-el.scrollTop-el.clientHeight<3;
            }""")
            assert page.locator(".answer").last.evaluate("""el=>
                el.getBoundingClientRect().bottom<=document.querySelector('#thread').getBoundingClientRect().bottom+1""")
            page.locator(".task").filter(has_text="hello").click()
            assert page.input_value("#entry")=="unsent"
            page.click("#workMode")
            sync()
            page.click("#send")
            msg=sync()[-1]
            assert msg["cmd"]=="submit" and msg["text"]=="work draft"
            assert msg["model"]=="Neon" and msg["permission"]=="ask"
            assert app.store.read()["phase"]=="queued"
            page.locator(".task").filter(has_text="hello").click()
            sync()
            assert page.input_value("#entry")=="unsent"
            assert page.locator("#returnLive").is_visible()
            page.click("#returnLive")
            sync()
            assert page.get_attribute("#workMode","aria-pressed")=="true"
            assert page.locator("#rights").is_visible() and not errors,errors

            # A first send interrupted before its echo needs an explicit
            # confirmation, with the exact candidate retained by the backend.
            page.click("#chatMode")
            sync()
            page.click("#new")
            sync()
            desktop.converse.side_effect=RuntimeError("unknown delivery")
            page.fill("#entry","verify first chat")
            page.click("#send")
            sync()
            finish()
            receipt=FirstTurn("/app",chat+"-verify","query-one")
            desktop.recover_chat_reply.side_effect=[ChatMatchRequired(receipt,"Original Gemini chat"),
                                                    (receipt.chat,"ok","Recovered the first turn")]
            page.fill("#entry","keep this draft")
            page.click("#actionBar .primary")
            assert sync()[-1]["cmd"]=="recheckChat"
            finish()
            assert page.inner_text("#actionBar .primary")==("核对对话" if locale=="zh-CN" else "Review chat")
            page.click("#actionBar .primary")
            assert "Original Gemini chat" in page.inner_text("#modalBody")
            page.keyboard.press("Escape")
            assert not sync()
            page.click("#actionBar .primary")
            page.click("#modalFoot .primary")
            confirm=sync()[-1]
            assert confirm["cmd"]=="recheckChat" and confirm["match"] and "url" not in confirm
            finish()
            assert desktop.recover_chat_reply.call_args.kwargs["receipt"]==receipt
            assert page.input_value("#entry")=="keep this draft"
            assert "Recovered the first turn" in page.inner_text("#feed")
            assert not errors,errors
            print("PASS",locale,width,height)
        finally:
            page.close()
            app.close()


if __name__=="__main__":
    with sync_playwright() as pw:
        browser=pw.chromium.launch(headless=True)
        try:
            for locale in ("zh-CN","en"):
                for size in ((1170,800),(688,490)):
                    exercise(browser,locale,*size)
        finally:
            browser.close()
