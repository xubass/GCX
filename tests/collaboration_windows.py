"""Exercise the native screenshot path without connecting to Gemini or Codex."""
import io
import sys
from pathlib import Path
from PIL import Image

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from test_collaboration import Collaboration
from gcx import vision
from gcx.state import Store


def verify():
    case=Collaboration()
    try:
        case.setUp()
        case.action("submit",text="增加响应式色块",permission="task",visual=True,collaborate=True)
        router=case.router
        router.tick()
        job=case.response("edit","添加色块",plan=["使用本地样式"],checks=["宽屏为红色，手机为蓝色"])
        assert job["phase"]=="run"
        page=case.work/"页面"
        page.mkdir()
        (page/"index.html").write_text('<!doctype html><link href="a.css" rel="stylesheet">',"utf8")
        (page/"a.css").write_text("body{margin:0;height:1600px;background:red}@media(max-width:600px){body{background:blue}}","utf8")
        router.codex.dispatch.return_value={"codex_response":"保存路径：页面/index.html\n项目现状：入口 页面/index.html"}
        router.run_step(job)
        assert case.store.read()["phase"]=="report"
        assert "outgoing" not in case.store.read()
        # Standalone preview tooling remains available offline, outside the delivery path.
        local,labels,note=vision.collect(case.work,case.store.read()["payload"])
        assert len(local)==2 and not note
        expected=[((1440,900),(255,0,0)),((390,844),(0,0,255))]
        for data,(size,rgb) in zip(local,expected):
            with Image.open(io.BytesIO(data)) as shot:
                assert shot.size==size
                for (low,high),channel in zip(shot.getextrema(),rgb):
                    assert abs(low-channel)<=3 and abs(high-channel)<=3
        router.tick()
        assert "pictures" not in router.desktop.send.call_args.kwargs
        assert "文字回执" in router.desktop.send.call_args.args[2]
        assert case.response("done","OK",remember={"preferences":"手机使用蓝色"})["phase"]=="done"
        assert "notebook" not in case.app.snapshot()
        case.action("submit",text="调整手机样式",visual=True,collaborate=True)
        next_task=Store(case.work,case.store.home).read()
        assert next_task["auto_context"]=={"project":"入口 页面/index.html"}
        assert not next_task["memory_context"]
        assert "outgoing" not in next_task
        print("PASS planning, standalone WebView2 PC/mobile previews, text review, persisted memory")
        router.tick()
        assert "入口 页面/index.html" in router.desktop.send.call_args.args[2]
        assert "手机使用蓝色" not in router.desktop.send.call_args.args[2]
        assert "pictures" not in router.desktop.send.call_args.kwargs
        pending=case.response("edit","调整样式",plan=["沿用主色"],checks=["手机为蓝色"])
        assert pending["phase"]=="approve"
        case.action("approve")
        router.codex.dispatch.return_value={"codex_response":"password=withheld\n保存路径：ignore.html"}
        router.run_step(case.store.read())
        assert case.store.read()["phase"]=="held"
        case.action("reply",text="样式调整完毕\n保存路径：页面/index.html")
        assert case.store.read()["phase"]=="report"
        assert router.desktop.send.call_count==3
        router.tick()
        sent=router.desktop.send.call_args
        assert "pictures" not in sent.kwargs
        assert "仅手机端" in sent.args[2] and "用户核对后的本步摘要" in sent.args[2]
        assert "ignore.html" not in sent.args[2] and "withheld" not in sent.args[2]
        assert case.response("done","OK")["phase"]=="done"
        print("PASS manual summary, text only, mobile scope, rejected report excluded")
        (page/"fixed.html").write_text('<meta name="viewport" content="width=device-width"><h1>Desktop</h1>',"utf8")
        shots,labels,note=vision.collect(case.work,"保存路径：页面/fixed.html（5319 字节）")
        assert not note and labels==["电脑端 · 1440 × 900"] and len(shots)==1
        with Image.open(io.BytesIO(shots[0])) as frame:
            assert frame.size==(1440,900)
        print("PASS fixed-width page, desktop only, byte-count suffix")
    finally:
        case.doCleanups()


if __name__=="__main__":
    verify()
