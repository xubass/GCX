"""End-to-end local deployment test. The TRIAL build cannot register the real app."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def exercise(test):
    home = test / "UserData"
    app = test / "Programs/GCX"
    launcher = app / "GCX.exe"
    env = dict(os.environ, GCX_TRIAL=str(test), GCX_HOME=str(home))
    home.mkdir()
    (home/"drafts").mkdir()
    (home/"drafts/example").write_bytes(b"opaque draft")
    (home/"recent.txt").write_text(str(test), "utf-8")
    (home/"WebView2").mkdir()
    (home/"WebView2/preferences").write_text("dark", "utf-8")
    db = home / "projects.sqlite3"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE data(value TEXT)")
        conn.execute("INSERT INTO data VALUES ('中文 🐈')")
        conn.commit()

    def history(path=db):
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            return conn.execute("SELECT * FROM data").fetchall()

    def run(*command, success=True):
        result = subprocess.run(command, cwd=ROOT, capture_output=True, encoding="utf-8", errors="replace",
                                timeout=180, env=env)
        if (result.returncode == 0) != success:
            raise AssertionError((command, result.returncode, result.stdout, result.stderr))
        return result.stdout + result.stderr

    def publish(version=None, install=True):
        run(sys.executable, "-I", "-B", "-X", "utf8", ROOT / "release/publish.py",
            "--trial", "--quiet", *(["--version", version] if version else []),
            *(["--install"] if install else []))

    def active():
        return json.loads((app/"active.json").read_text("utf-8-sig"))

    def release():
        return app/"versions"/active()["Current"]

    # A clean checkout must build the version in release/VERSION by default.
    # Keep the simulated upgrade above that floor for the local republish test.
    baseline = (ROOT/"release/VERSION").read_text("utf-8-sig").strip()
    prefix, patch = baseline.rsplit(".", 1)
    upgrade = f"{prefix}.{int(patch)+1}"
    publish()
    first = active()
    assert first["Current"].startswith(baseline+"-") and not first["Previous"]
    assert launcher.is_file() and (test/"Desktop/GCX.lnk").is_file() and (test/"Menu/GCX.lnk").is_file()
    original = [("中文 🐈",)]
    assert history()==original
    backup, = (home/"backups").iterdir()
    assert history(backup/db.name)==original
    assert (backup/"drafts/example").read_bytes()==b"opaque draft"
    assert (backup/"recent.txt").read_bytes()==(home/"recent.txt").read_bytes()
    print("PASS initial install and SQLite, recent project and draft backups", flush=True)
    run(release()/"runtime/python.exe", "-B", "-X", "utf8", "-c", """
import sys
from gcx import installation, updater
installed = installation.Release()
assert installed.version == installed.info()["current"] == sys.argv[1]
for file in ("ui/updates.js", "ui/updates.css", "ui/local-update.js", "ui/local-update.css", "gcx/maintenance.py"):
    assert (installed.root/file).is_file()
new = sys.argv[2]
data = dict(draft=False, prerelease=False, tag_name="v"+new,
            assets=[dict(name="GCX-Setup-"+new+".exe", state="uploaded",
                         size=1024, digest="sha256:"+"a"*64,
                         browser_download_url=updater.download_url(new))])
assert updater.parse_release(data, installed.version)["status"] == "available"
""", baseline, upgrade)
    print("PASS packaged update check and dialog assets", flush=True)
    run(release()/"runtime/python.exe", "-B", "-X", "utf8", "-c", """
import os
from pathlib import Path
profile=Path(os.environ["GCX_TRIAL"])/"isolated-user"
profile.mkdir()
for key in ("USERPROFILE","APPDATA","LOCALAPPDATA","PATH"):
    os.environ[key]=str(profile)
from gcx import onboarding, setup_install
import gcx_dispatch
assert gcx_dispatch.CX.is_relative_to(profile) and gcx_dispatch.DELEGATE.is_relative_to(profile)
assert onboarding.check()==dict(gemini="missing",codex="missing",bridge="missing")
setup_install.install("bridge")
assert onboarding.check()==dict(gemini="missing",codex="missing",bridge="ready")
assert gcx_dispatch.load(gcx_dispatch.CX).DELEGATE_SCRIPT==gcx_dispatch.DELEGATE
delegate=gcx_dispatch.load(gcx_dispatch.DELEGATE)
gcx_dispatch.configure(delegate,"","")
cmd,stdin,env=delegate.build_invocation("codex","offline",profile,"text",None,"read",None)
assert "read-only" in cmd and stdin=="text" and not env
""")
    print("PASS clean profile detection and offline GCX adapters in isolated Python", flush=True)
    publish(upgrade, install=False)
    package = test/f"artifacts/GCX-Setup-{upgrade}.exe"
    for origin, target in [(upgrade+"-"+"c"*16,upgrade+"-"+"b"*16),(first["Current"],baseline+"-"+"d"*16)]:
        assert "重新检查更新" in run(package, "--quiet", "--update-from", origin, target, success=False)
        assert active()==first and history()==original
    print("PASS in-app setup refuses changed installation or mismatched target",flush=True)
    corrupt = test/"damaged.exe"
    payload = bytearray(package.read_bytes())
    index = payload.index(b"PK\x03\x04") + 140
    payload[index] ^= 1
    corrupt.write_bytes(payload)
    assert "校验失败" in run(corrupt, "--quiet", success=False)
    assert active()==first and history()==original
    print("PASS damaged package rejected, active version unchanged", flush=True)

    first_dir = release()
    with subprocess.Popen([first_dir/"runtime/python.exe", "-B", "-c", "import sys;sys.stdin.read()"],
                          stdin=subprocess.PIPE, env=env) as running:
        try:
            run(package, "--quiet")
            second = active()
            assert second["Current"].startswith(upgrade+"-") and second["Previous"] == first["Current"]
            assert running.poll() is None and (first_dir/"native/gcx-host/GCX.exe").is_file()
            assert history()==original
            assert "较新" in run(test/f"artifacts/GCX-Setup-{baseline}.exe", "--quiet", success=False)
            assert active()==second
            print("PASS live update, old process preserved and stale setup refused", flush=True)
            with closing(sqlite3.connect(db)) as conn:
                conn.execute("INSERT INTO data VALUES ('latest')")
                conn.commit()
            run(launcher, "--rollback", "--quiet")
            assert active()["Current"]==first["Current"] and active()["Previous"]==second["Current"]
            assert history()==original+[("latest",)]
            run(launcher, "--rollback", "--quiet")
            assert active()==second
            print("PASS rollback in both directions, most recent records preserved", flush=True)
            maintenance = test/"maintenance.exe"
            shutil.copyfile(launcher, maintenance)
            assert "使用中" in run(maintenance, "--uninstall", "--quiet", success=False)
        finally:
            running.stdin.close()
    # Drive the actual packaged Settings worker and consume its native progress
    # pipe. Both installed runtimes use the trial directory, with no live AI.
    run(launcher, "--rollback", "--quiet")
    assert release() == first_dir
    marker = run(first_dir/"runtime/python.exe", "-B", "-X", "utf8", "-c", """
import json,os,sys,time
from pathlib import Path
from gcx.gui import Console
from gcx.state import enqueue, queue_followup
work=Path(os.environ["GCX_TRIAL"])/"测试项目"
work.mkdir()
c=Console(work)
m=c.maintenance
messages=[]
c.emit=lambda kind,**data:messages.append(data)
def send(action,**args):c.handle(dict(cmd="maintenance",action=action,**args))
try:
    send("publish")
    send("confirmPublish",token=messages[-1]["token"])
    assert m.worker, messages
    stages=[]
    while m.worker:
        m.poll_build()
        if not stages or stages[-1]!=m.build["stage"]:
            stages.append(m.build["stage"])
        if len(stages)==1 and not c.store.read()["job"]:
            with c.store.update() as s:
                enqueue(s,"打包中提交的任务","console")
                queue_followup(s,"打包中排队的任务")
                s.update(step=4,phase="report",payload="保存这条回执",payload_source="codex")
        time.sleep(.02)
    assert stages==["pack","verify","install","ready"],(stages,m.build)
    assert m.build["version"]==sys.argv[1] and c.store.read()["step"]==4
    send("restart",version=sys.argv[1])
    assert messages[-1]["event"]=="pause" and not c.store.read()["paused"], messages
    send("confirmRestart",version=sys.argv[1],token=messages[-1]["token"])
    for i in range(400):
        c.pulse()
        if m.relaunch or not m.restart:break
        time.sleep(.02)
    assert m.relaunch and c.store.read()["paused"], messages
    print(m.relaunch)
finally:
    c.close()
""", upgrade).strip()
    assert active()["Current"]==second["Current"]
    assert json.loads(marker)[0] == second["Current"]
    env["GCX_REOPEN"] = marker
    run(release()/"runtime/python.exe","-B","-X","utf8","-c","""
from gcx import gui
def check(c):
    c.startup()
    assert not c.current.pending
    assert c.maintenance.restored["projects"][0]["step"]==4
    s=c.store.read()
    assert s["paused"] and s["payload"]=="保存这条回执" and s["queue"][0]["text"]=="打包中排队的任务"
    c.automatic=False
    c.handle(dict(cmd="maintenance",action="continueProject",project=c.store.path))
    now=c.store.read()
    assert not now["paused"] and now["phase"]=="report" and now["job"]==s["job"]
    assert now["queue"]==s["queue"] and len(c.store.events())>=3
gui.main_loop=check
gui.run()
""")
    del env["GCX_REOPEN"]
    print("PASS local background publish, live progress, safe pause and resume in the new runtime", flush=True)

    # Test both real subprocess boundaries with fixture scripts instead of a live AI call.
    profile = test/"fixture"
    bridge = profile/".agents/skills/cx/scripts/bridge.py"
    delegate = profile/".agents/skills/oil-delegate/scripts/delegate.py"
    bridge.parent.mkdir(parents=True)
    delegate.parent.mkdir(parents=True)
    bridge.write_text("""import subprocess,sys
from pathlib import Path
DELEGATE_SCRIPT=Path.home()/'.agents/skills/oil-delegate/scripts/delegate.py'
def main():
    result=subprocess.run([sys.executable,str(DELEGATE_SCRIPT),'run',sys.stdin.read()],capture_output=True,check=True)
    sys.stdout.buffer.write(result.stdout)
    return 0
""", "utf-8")
    delegate.write_text("""import sys,json
def build_invocation(*args): raise AssertionError()
def main():
    print(json.dumps(dict(exit_code=0,mode='read',codex_response=sys.argv[2]),ensure_ascii=False))
    return 0
""", "utf-8")
    env["USERPROFILE"]=str(profile)
    code = ("from gcx.adapters import Codex,CX; from pathlib import Path; "
            "import os; assert CX.is_relative_to(Path(os.environ['USERPROFILE'])); "
            "print(Codex('.').dispatch('read','中文 🐈','sample')['codex_response'])")
    assert run(release()/"runtime/python.exe","-B","-X","utf8","-c",code).strip()=="中文 🐈"
    print("PASS offline UTF-8 roundtrip through bundled Python, cx and delegate", flush=True)
    run(maintenance, "--uninstall", "--quiet")
    assert not launcher.exists() and not (test/"Desktop/GCX.lnk").exists() and not (test/"Menu/GCX.lnk").exists()
    assert not app.exists(), list(app.rglob("*"))[:10]
    assert history()==original+[("latest",)] and (home/"WebView2/preferences").read_text()=="dark"
    assert (home/"drafts/example").read_bytes()==b"opaque draft"
    print("PASS uninstall while busy refused, clean uninstall keeps data", flush=True)


if __name__ == "__main__":
    (ROOT/".build").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT/".build",prefix="GCX 测试's ") as temp:
        exercise(Path(temp))
