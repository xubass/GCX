"""Build a disposable, isolated copy and test Windows form and WebView handlers."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]


def check(test):
    env = dict(os.environ, GCX_TRIAL=str(test), GCX_HOME=str(test/"UserData"))
    app = test/"Programs/GCX"
    subprocess.run([sys.executable, "-I","-B","-X","utf8",ROOT/"release/publish.py",
                    "--trial","--install","--quiet","--version","1.0.1"],check=True,env=env,cwd=ROOT)
    active = json.loads((app/"active.json").read_text("utf-8-sig"))
    host = app/"versions"/active["Current"]/"native/gcx-host"
    # Exercise the real WinForms code without loading chat UI or submitting any tasks.
    page = test/"offline"
    page.mkdir()
    (page/"index.html").write_text("""<!doctype html><input value="draft-123"><script>
      const app = window.chrome.webview;
      app.addEventListener('message', ({data})=>{
        if(data.type==='startup')window.currentStartup=data;
        if(data.type==='closeRequest'){window.exitRequested=true;app.postMessage({cmd:'showWindow'});}
      });
      app.postMessage({cmd:'ready',autoConnect:false,autoUsage:false,language:'en'});
      app.postMessage({cmd:'startup',enabled:true});
    </script>""","utf-8")
    (test/"UserData").mkdir(exist_ok=True)
    (test/"UserData/recent.txt").write_text(str(test),"utf-8")
    (host.parent.parent/"ui/index.html").write_bytes((page/"index.html").read_bytes())
    exe = host/"GCX.exe"
    compiler=Path(os.environ["WINDIR"])/"Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    subprocess.run([compiler, "/nologo", "/platform:x64", "/codepage:65001", "/define:TRIAL",
                    "/main:TrayChecks", "/target:winexe", "/r:System.Web.Extensions.dll",
                    "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                    *[f"/r:{lib}" for lib in host.glob("Microsoft.*.dll")],
                    f"/win32icon:{ROOT/'ui/gcx.ico'}", f"/out:{exe}",
                    *(ROOT/"desktop"/src for src in ("Tray.cs","TrayMenu.cs","Shell.cs","ImageDownload.cs","Snapshot.cs")),
                    ROOT/"release/Links.cs",ROOT/"tests/TrayChecks.cs"],check=True,env=env)
    subprocess.run([exe,"exit-early"],env=env,check=True,timeout=45,capture_output=True)
    print("PASS quit before first activation",flush=True)
    for args in ([exe],[exe,"visible-login"]):
        with subprocess.Popen(args,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,encoding="utf-8",errors="replace") as child:
            lines = []
            for line in child.stdout:
                lines.append(line)
                if line.startswith("PASS"):
                    child.stdin.write("!close\n")
                    child.stdin.flush()
                    break
            result = child.wait(timeout=15)
            assert result==0 and any(s.startswith("PASS") for s in lines),(result,lines,child.stderr.read())
            assert not (test/"Startup/GCX.lnk").exists()
            print(lines[-1].strip(),flush=True)


if __name__ == "__main__":
    # WebView2 may release its profile after the WinForms process exits.
    with tempfile.TemporaryDirectory(dir=ROOT/".build",prefix="tray test ") as folder:
        try:
            check(Path(folder))
        finally:
            lock = Path(folder)/"test-profile/EBWebView/lockfile"
            for _ in range(80):
                try:
                    lock.unlink(missing_ok=True)
                    break
                except PermissionError:
                    time.sleep(0.1)
            time.sleep(0.5)
