"""Run the real launcher, controller and two WebView2 windows in a TRIAL install.

Inject only an offline click driver into the temporary UI directories. Do not
touch registered shortcuts, user profiles, Gemini, Codex or a real project.
"""
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
DRIVER = """
localStorage.gcxAutoConnect="0";
localStorage.gcxAutoUpdates="0";
localStorage.gcxAutoUsage="0";
localStorage.gcxSetupV1="ready";
(() => {
  const bridge=window.chrome.webview;
  const close=()=>bridge.postMessage({cmd:"close"});
  setTimeout(close,65000);
  let state=null, stage=0;
  bridge.addEventListener("message",({data})=>{if(data.type==="state")state=data});
  const click=selector=>document.querySelector(selector).click();
  setInterval(()=>{
    if(!state)return;
    const screen=document.querySelector("#modal[open] #localUpdate")?.dataset.screen;
    if(state.release.version==="1.0.34"){
      if(stage===0){
        stage++;
        click("[data-do=settings]");
        click("#settings-tab-updates");
        click("#installActions button");
      }else if(stage===1&&screen==="source"){
        stage++;
        click("#modalFoot .primary");
      }else if(stage===2&&screen==="progress"){
        stage++;
        click("#modalFoot .primary");
      }else if(stage===3&&screen==="ready"){
        stage++;
        // Allow the test harness to add this same driver to the new window.
        setTimeout(()=>click("#modalFoot .primary"),1500);
      }else if(stage===4&&screen==="pause"&&document.querySelectorAll(".local-project").length===2){
        stage++;
        click("#modalFoot .primary");
      }
    }else if(screen==="finished"){
      if(stage===0&&document.querySelectorAll(".local-project button").length===2){
        stage++;
        click(".local-project button");
      }else if(stage===1&&state.release.restored.projects.length===1){
        stage++;
        click("#modalFoot .primary");
        close();
      }
    }
  },100);
})();
"""


def test_windows(folder):
    home, app = folder/"UserData", folder/"Programs/GCX"
    env = dict(os.environ, GCX_TRIAL=str(folder), GCX_HOME=str(home))
    home.mkdir()
    subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", ROOT/"release/publish.py",
                    "--trial", "--install", "--quiet", "--version", "1.0.34"],
                   env=env, cwd=ROOT, timeout=150, check=True)

    def release():
        name=json.loads((app/"active.json").read_text("utf-8-sig"))["Current"]
        path=(app/"versions"/name).resolve(strict=True)
        assert path.parent==app/"versions"
        return path

    def driver(version):
        index=version/"ui/index.html"
        (index.parent/"trial-clicks.js").write_text(DRIVER, "utf-8")
        index.write_text(index.read_text("utf-8").replace("<title>GCX</title>",
            '<title>GCX</title><script src="trial-clicks.js"></script>'), "utf-8")

    old=release()
    driver(old)
    test="""
from pathlib import Path
import os
from gcx import gui
from gcx.state import enqueue,queue_followup
folder=Path(os.environ["GCX_TRIAL"])
work=folder/"商城前端"
other=folder/"订单服务"
work.mkdir()
other.mkdir()
loop=gui.main_loop
def prepare(c):
    c.automatic=False
    for path in (other,work):
        c.select(path)
        with c.store.update() as s:
            enqueue(s,path.name,"console")
            queue_followup(s,"后续任务")
            s.update(phase="report",step=3,payload="最近的回执",payload_source="codex")
    loop(c)
gui.main_loop=prepare
gui.run(work)
"""
    log=home/"window-startup.log"
    with subprocess.Popen([old/"runtime/python.exe","-B","-X","utf8","-c",test],env=env,cwd=old) as first:
        deadline=time.monotonic()+90
        while release()==old and first.poll() is None and time.monotonic()<deadline:
            time.sleep(.08)
        new=release()
        if new!=old:
            driver(new)
        assert first.wait(timeout=75)==0
        assert new!=old, log.read_text("utf-8")
    print("PASS real Settings → background publish → ready → confirm two projects → exit",flush=True)
    for _ in range(280):
        text=log.read_text("utf-8")
        if text.count(" exit ")>=2:
            break
        time.sleep(.25)
    assert text.count(" ready")==2 and text.count(" exit ")==2,text
    with closing(sqlite3.connect((home/"projects.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
        states=[json.loads(data) for data, in db.execute("SELECT data FROM projects")]
        assert sorted(s["paused"] for s in states)==[False,True]
        for s in states:
            assert (s["phase"],s["step"],s["payload"])==("report",3,"最近的回执")
            assert [q["text"] for q in s["queue"]]==["后续任务"]
        events=[text for text, in db.execute("SELECT message FROM events")]
        assert events.count("已继续。")==1 and sum("已暂停" in line for line in events)==2
    print("PASS stable launcher → new WebView2 → resume one project, keep the other paused",flush=True)


if __name__=="__main__":
    (ROOT/".build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT/".build",prefix="restart-trial-") as temp:
        try:
            test_windows(Path(temp))
        finally:
            # WebView2 can hold its profile briefly after the native host closes.
            lock=Path(temp)/"UserData/WebView2/EBWebView/lockfile"
            for _ in range(200):
                if not lock.exists():
                    break
                time.sleep(.1)
            time.sleep(1)
