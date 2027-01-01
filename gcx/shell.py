"""Build the small Windows host and exchange JSON over inherited pipes."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import secrets
import threading
import time

from .adapters import NO_WINDOW, ROOT


def build_shell(*, directory=None, trial=False):
    if (ROOT/"release.json").is_file():
        return ROOT/"native/gcx-host/GCX.exe"
    src = ROOT / "desktop/Shell.cs"
    downloads = ROOT / "desktop/ImageDownload.cs"
    snapshot = ROOT / "desktop/Snapshot.cs"
    tray = ROOT / "desktop/Tray.cs"
    tray_menu = ROOT / "desktop/TrayMenu.cs"
    links = ROOT / "release/Links.cs"
    icon = ROOT / "ui/gcx.ico"
    sdk = ROOT / "desktop/webview2"
    libs = list(sorted(sdk.glob("*.dll")))
    digest = hashlib.sha256(src.read_bytes())
    digest.update(downloads.read_bytes())
    digest.update(snapshot.read_bytes())
    digest.update(tray.read_bytes())
    digest.update(tray_menu.read_bytes())
    digest.update(links.read_bytes())
    if trial:
        digest.update(b"TRIAL")
    digest.update(icon.read_bytes())
    for lib in libs:
        digest.update(lib.read_bytes())
    folder = (directory or ROOT / ".build") / ("gcx-" + digest.hexdigest()[:16])
    exe = folder / "GCX.exe"
    if exe.is_file():
        return exe
    folder.parent.mkdir(exist_ok=True)
    fw = Path(os.environ["WINDIR"]) / "Microsoft.NET/Framework64/v4.0.30319"
    # Use the project's normal inherited access rules. Windows temp directories
    # can be private to the build account even after being renamed.
    stage = folder.with_name("stage-" + secrets.token_hex(10))
    stage.mkdir()
    try:
        for lib in libs:
            shutil.copyfile(lib,stage/lib.name)
        args = [fw/"csc.exe", "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                "/codepage:65001", "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll",
                "/r:System.Web.Extensions.dll", *(f"/r:{lib}" for lib in libs if lib.name.startswith("Microsoft.")),
                f"/win32icon:{icon}", f"/out:{stage/exe.name}", src, downloads, snapshot, tray, tray_menu, links]
        if trial:
            args.append("/define:TRIAL")
        cp = subprocess.run(args, capture_output=True,timeout=45,creationflags=NO_WINDOW)
        if cp.returncode:
            raise RuntimeError("Could not build the GCX window.\n"+(cp.stdout+cp.stderr).decode(errors="replace")[:1100])
        try:
            stage.rename(folder)
        except FileExistsError:
            if not exe.is_file():
                raise
    finally:
        if stage.exists():
            for artifact in (stage / exe.name, *(stage / lib.name for lib in libs)):
                artifact.unlink(missing_ok=True)
            stage.rmdir()
    return exe


def native_image_message(name,src,chinese):
    # Only the private controller pipe can trigger the native file dialog.
    # Keep large base64 data outside the .NET JSON parser.
    header = json.dumps(dict(name=name,chinese=chinese),ensure_ascii=False)
    return "!saveImage "+header+"\t"+src


# The host signals this code only from Shell.Start before the ready handshake.
_RETRY_STARTUP = 75
_START_DELAYS = (0, .4, 1.2, 2.5)
_START_FAILURE = re.compile(r"GCX_WEBVIEW_START (environment|controller|settings|navigate) (0x[\dA-F]{8})")
_SHUTDOWN = re.compile(r"GCX_WEBVIEW_EXIT (released|shared-or-pending|disposed|0x[\dA-F]{8})")


def _window_log(home, attempt, pid, event):
    """Keep bounded lifecycle metadata only. Never log pipe contents or paths."""
    try:
        path = home/"window-startup.log"
        mode = "w" if path.exists() and path.stat().st_size >= 65536 else "a"
        with path.open(mode, encoding="utf-8") as out:
            out.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} pid={pid} attempt={attempt} {event}\n")
    except OSError:
        pass  # Diagnostics must not affect startup or shutdown.


def main_loop(console):
    """Recreate only the WebView2 process. Keep the same project and lock."""
    host = build_shell()
    for attempt, delay in enumerate(_START_DELAYS, 1):
        if delay:
            time.sleep(delay)
        failure = _run_window(console,host,attempt)
        if not failure:
            return
        if failure == "missing-runtime":
            from .setup_install import ensure_webview
            ensure_webview(host, not getattr(console, "start_in_tray", False))
    raise RuntimeError("GCX 窗口初始化失败，任务和设置已保留。请稍后重新打开 GCX。"
                       f"\nWebView2 · {failure}")


def _run_window(console,host,attempt):
    args = [host,ROOT/"ui",console.home/"WebView2",console.store.path]
    if getattr(console, "start_in_tray", False):
        args.append("--tray")
    proc = subprocess.Popen(args,
                            cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                            text=True,encoding="utf-8",errors="replace",creationflags=NO_WINDOW)
    commands = queue.Queue()
    pipe_lock = threading.Lock()
    received = threading.Event()

    def read():
        try:
            for line in proc.stdout:
                received.set()
                commands.put(line)
        finally:
            commands.put(None)

    def write(message):
        with pipe_lock:
            proc.stdin.write(message+"\n")
            proc.stdin.flush()

    def notify(kind,**payload):
        if kind=="allowUpload":
            write("!allowUpload "+str(payload["pid"]))
            return
        if kind=="saveImage":
            write(native_image_message(**payload))
            return
        write(json.dumps(dict(type=kind,**payload),ensure_ascii=False,separators=(",",":")))

    console.emit = notify
    console.scheduler.wake = lambda: commands.put("")
    reader = threading.Thread(target=read,daemon=True)
    reader.start()
    workspace, previous = console.store.path, None
    ready = False
    next_update = 0
    # Every project uses this database. Compare data_version on the same
    # connection so preview ticks do not regroup the entire saved history.
    observer = console.store.connect()
    sidebar_key = None
    sent_chats = None
    try:
        while proc.poll() is None:
            try:
                line = commands.get(timeout=0.12)
            except queue.Empty:
                line = ""
            if line is None:
                break
            try:
                if line:
                    msg = json.loads(line)
                    if msg["cmd"] == "ready":
                        first_ready = not ready
                        ready, previous = True, None
                        if first_ready:
                            _window_log(console.home,attempt,proc.pid,"ready")
                        console.usage.automatic = msg.get("autoUsage") is True
                        if first_ready and "parallelLimit" in msg:
                            console.scheduler.set_limit(msg["parallelLimit"])
                        if first_ready and console.automatic:
                            console.automatic = msg.get("autoConnect") is not False
                            # A startup shortcut to a task or an existing queue should
                            # always go straight to the project, even on a new profile.
                            state = console.store.read()
                            if (msg.get("checkSetup") is True and not console.initial_task and not console.maintenance.restored
                                    and state["phase"] == "idle" and not state.get("queue")):
                                console.setup.begin(console)
                            elif console.automatic:
                                console.startup()
                    elif msg["cmd"] == "close":
                        if console.can_close():
                            write("!close")
                            break
                        write("!show")
                        notify("error",message="GCX is finishing a request. Please wait before trying to exit again.")
                    elif ready:
                        console.handle(msg)
                        if msg["cmd"]=="storageCommit" and console.storage_change:
                            write("!close")
                            break
                if not ready:
                    # A failed window must never advance the work queue,
                    # connect to Gemini, or touch an outstanding reply.
                    continue
                changed = console.pulse()
                if console.maintenance.relaunch:
                    write("!close")
                    break
                if changed and commands.empty():
                    # Give a ready follow-up its scheduling pass immediately.
                    commands.put("")
                if ready and (line or changed or time.monotonic()>=next_update):
                    view = console.snapshot()
                    paths = tuple(p["path"] for p in view["projects"])
                    key = paths, observer.execute("PRAGMA data_version").fetchone()[0]
                    if key!=sidebar_key:
                        threads = console.store.sidebar_threads(paths)
                        chats = console.store.sidebar_chats()
                        sidebar_key = key
                    view["threads"] = threads
                    # A streaming preview can refresh several times per second.
                    # Send the global title index only on first paint or an actual change.
                    if previous is None or chats != sent_chats:
                        notify("state",**view,chatIndex=chats)
                        sent_chats = chats
                        previous = view
                    elif view != previous:
                        notify("state",**view)
                        previous = view
                    if workspace != console.store.path:
                        workspace = console.store.path
                        write("!project " + workspace)
                    next_update = time.monotonic()+(.16 if console.current.chat_turn else .55)
            except (BrokenPipeError, OSError) as e:
                if isinstance(e, BrokenPipeError) or proc.poll() is not None:
                    break
                notify("error",message=str(e))
            except Exception as e:
                notify("error",message=console.error_text(e))
    finally:
        observer.close()
        try:
            proc.stdin.close()
        except BrokenPipeError:
            pass
    status = proc.wait(timeout=12)
    reader.join(timeout=1)
    with proc.stderr as errors:
        report = errors.read(2048)
    if not reader.is_alive():
        proc.stdout.close()
    diagnostic = ""
    details = []
    for line in report.splitlines():
        start, shutdown = _START_FAILURE.fullmatch(line), _SHUTDOWN.fullmatch(line)
        if start:
            diagnostic = " ".join(start.groups())
            _window_log(console.home,attempt,proc.pid,"failed "+diagnostic)
        elif shutdown:
            _window_log(console.home,attempt,proc.pid,"exit "+shutdown[1])
        else:
            details.append(line)
    if status==76 and not ready and not received.is_set() and attempt==1:
        return "missing-runtime"
    if (status==_RETRY_STARTUP and diagnostic and not ready and not received.is_set()
            and not reader.is_alive()):
        return diagnostic
    if status:
        raise RuntimeError("\n".join(details)[:700] or diagnostic or
                           "The GCX window could not open. Check Microsoft Edge WebView2 Runtime.")
