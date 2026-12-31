"""The only process boundaries. Both accept argument arrays, never shell commands."""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import secrets
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from .chat_images import SUGGESTIONS, awaiting_image_card, collect_images
from .storage import location

ROOT = Path(__file__).resolve().parents[1]
DISPATCH = ROOT/"gcx_dispatch.py"
DATA = location()
CX = Path.home() / ".agents/skills/cx/scripts/bridge.py"
DELEGATE = Path.home() / ".agents/skills/oil-delegate/scripts/delegate.py"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
PYTHON = Path(sys.executable)
if PYTHON.name.lower() == "pythonw.exe":
    PYTHON = PYTHON.with_name("python.exe")


def run_json(args, stdin="", timeout=30):
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run(args, input=stdin, cwd=ROOT, env=env, capture_output=True,
                            encoding="utf-8", errors="replace", timeout=timeout,
                            creationflags=NO_WINDOW)
    try:
        data = json.loads(result.stdout.lstrip("\ufeff"))
    except ValueError:
        raise RuntimeError(f"{Path(args[0]).name} 未返回 JSON。{result.stderr[-280:]}") from None
    if not isinstance(data, dict):
        raise RuntimeError("适配器没有返回对象。")
    if result.returncode or data.get("error"):
        raise RuntimeError(str(data.get("error") or data.get("status") or "调用失败")[:500])
    return data


def build(*, directory=None):
    if (ROOT/"release.json").is_file():
        return ROOT/"native/GeminiWindow.exe"
    src = ROOT / "desktop/GeminiWindow.cs"
    importer = ROOT / "desktop/ImportAutomation.cs"
    background = ROOT / "desktop/BackgroundWindow.cs"
    draft = ROOT / "desktop/ChatDraft.cs"
    usage = ROOT / "desktop/GeminiUsage.cs"
    upload = ROOT / "desktop/Upload.cs"
    digest = hashlib.sha256(b"".join(p.read_bytes() for p in (src,importer,background,draft,usage,upload))).hexdigest()[:16]
    dest = (directory or ROOT / ".build") / ("GeminiWindow-" + digest + ".exe")
    if dest.is_file():
        return dest
    dest.parent.mkdir(exist_ok=True)
    fw = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET/Framework64/v4.0.30319"
    files = ("UIAutomationClient", "UIAutomationTypes", "WindowsBase")
    compiler = [fw/"csc.exe", "/nologo", "/target:exe", "/platform:x64", "/codepage:65001"]
    # The desktop user and build process can be different Windows identities.
    # Keep the final binary under the project's inherited access rules.
    tmp = dest.with_name("uia-" + secrets.token_hex(8) + ".exe")
    with tempfile.TemporaryDirectory(dir=dest.parent,prefix="uia-") as stage:
        stage = Path(stage)
        for args in ([*compiler,"/out:import.exe",importer], [stage/"import.exe"],
                     [*compiler, f"/out:{tmp}", "/link:GCX.Automation.dll", "/r:System.Web.Extensions.dll",
                      "/r:System.Windows.Forms.dll", "/r:System.Drawing.dll", "/r:System.Security.dll",
                      *(f"/r:{fw}/WPF/{f}.dll" for f in files), src,background,draft,usage,upload]):
            cp = subprocess.run(args, cwd=stage, capture_output=True, timeout=40, creationflags=NO_WINDOW)
            if cp.returncode:
                raise RuntimeError("编译桌面适配器失败 " + (cp.stdout+cp.stderr).decode(errors="replace")[:800])
        tmp.replace(dest)
    return dest


PROBE = "GCX 连接测试，请只回复 READY "
UNCONFIRMED = "Gemini has not confirmed this message. Check the chat before resending."
CHAT_UNREAD = "Could not read the reply. Open the original conversation in Gemini and check again. Nothing was resent."
CHAT_CHANGED = "This Gemini conversation changed. Start a new chat in GCX."
SAVED_CHAT_MISSING = "Open the saved project chat in Gemini and retry."
USAGE_OPEN = "Gemini is showing usage limits. Switch back to the conversation and try again."
SIDEBAR_TIMEOUT = 35
DEFAULT_MODEL = "Neon"
TASK_MODELS = ("Neon", "Helium", "Carbon")
CHAT_MODELS = ("Auto", "Helium", "Neon", "Carbon")


def check_chat_model(model):
    # An empty preference preserves the client's selection. Auto is a specific
    # menu item in Gemini and must be selected and verified explicitly.
    if model != "" and model not in CHAT_MODELS:
        raise ValueError("Choose a supported Gemini chat model.")
    return model
NOT_TASK = "Open a Gemini task thread or connect a new task. Nothing was sent."
MODE_ERRORS = ("Gemini Task mode is unavailable.", "The selected Gemini model is unavailable.",
               "Gemini requires an upgrade for this model.")


TASK_DRAFT = "Gemini has an unsent draft. Save or clear the draft before reconnecting."
TASK_ATTACHMENTS = "Gemini has unsent attachments. Check the original conversation and remove any unwanted attachments before reconnecting."


class GeminiBusy(RuntimeError):
    """The client is still generating. No task was submitted."""
    def __init__(self):
        super().__init__("Gemini is still replying.")


class WindowLoading(RuntimeError):
    """A bounded, read-only wait ended before the editor became available."""


def transient_desktop_error(exc):
    """Retry observations, never an ambiguous send, account change or draft."""
    if isinstance(exc, (WindowLoading, subprocess.TimeoutExpired, BrokenPipeError, EOFError)):
        return True
    message = str(exc)
    return (message.startswith(("未识别到 Gemini 输入框", "Gemini 已切换对话，稍后重试。"))
            or message.endswith("发现可用对话数 0")
            or any(code in message for code in
                   ("0x80040200", "0x80040201", "0x800706BA", "0x80010108", "Element not available")))


def task_chat_url(target):
    return bool(re.fullmatch(r"https://gemini\.google\.com/(?:u/\d+/)?app/[a-zA-Z0-9_-]+",target))


def idle_home(view, target):
    """Only the empty editor of the saved account, away from the user's focus."""
    return (task_chat_url(target) and view.get("chat")==target.rsplit("/",1)[0]
            and view.get("foreground") is False and view.get("blank") is True
            and view.get("editorEnabled") is True and view.get("draft") is False
            and view.get("busy") is False and not any(view.get(key) for key in
                ("last","hasQuery","hasAnswer","hasStop","hasAttachments","temporary","cloaked","pendingHint")))


class DeliveryPending(RuntimeError):
    """A click may have reached Gemini. Only look for the original echo."""


def check_model(model):
    if model not in TASK_MODELS:
        raise ValueError("Choose a supported Gemini model.")
    return model


def require_task(view):
    if view.get("taskMode") is not True:
        raise RuntimeError(NOT_TASK)


def partial_reply(view, asked):
    """A frozen accessibility frame can contain just a prefix of the GCX JSON."""
    if (not asked.startswith("[GCX/") or view.get("draft") or not view.get("last")
            or view.get("question","").split()!=asked.split()):
        return False
    tag = asked[5:].partition("]")[0]
    raw = view.get("response","").strip()
    if raw.startswith("`"*3):
        raw = raw.removesuffix("`"*3).rstrip()
    if not tag or len(raw)>12000:
        return False
    # A frozen prefix can stop before the tag. Never repaint a different tag.
    raw = re.sub(r"^(?:\x60{3}\s*)?(?:json\s*)?", "", raw, count=1)
    prefix = '{"gcx":"' + tag + '"'
    compact = re.sub(r"\s+", "", raw)
    if not compact or not (prefix.startswith(compact) or compact.startswith(prefix)):
        return False
    # During repaint the accessibility tree may already expose the final
    # brace while an earlier list or string is still missing. Only wait for
    # our own reply. This never supplies missing content to the parser.
    if raw.endswith("}"):
        try:
            json.loads(raw, strict=False)
        except ValueError:
            return True
        return False
    return True


def probe_matches(screen, msg, expected=None):
    """An automatic connection requires the exact nonce issued by this attempt.
    Explicitly selected existing chats can also display a verified previous probe.
    """
    if (msg.get("busy") or msg.get("last",screen["last"]) != screen["last"]
            or msg.get("chat",screen["chat"]) != screen["chat"]):
        return False
    question = msg["question"].strip()
    if expected is None:
        match = re.fullmatch(re.escape(PROBE)+r"([a-f0-9]{16})",question)
        if not match:
            return False
        expected = match[1]
    response = msg["response"].strip(" \r\n\t*`")
    return question == PROBE + expected and response.split() == ["READY", expected]


@dataclass
class BackgroundTurn:
    chat: str
    previous: str
    question: str
    observed: tuple = ()
    started: float = field(default_factory=time.monotonic)
    progress: tuple = ()
    plain: bool = False


class ChatReader:
    """One desktop worker serializes calls. A reply always comes from a fresh UIA scan."""
    def __init__(self, binary, chat):
        self.chat = chat
        self.replies = queue.Queue()
        self.proc = subprocess.Popen(
            [binary, "--observe"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", creationflags=NO_WINDOW)
        thread = threading.Thread(target=self._receive, daemon=True)
        thread.start()
        self.proc.stdin.write(chat+"\n")

    def _receive(self):
        try:
            with self.proc.stdout as stream:
                for line in stream:
                    self.replies.put(line)
        except (OSError, UnicodeError):
            pass
        finally:
            self.replies.put(None)

    def read(self):
        self.proc.stdin.write("read\n")
        self.proc.stdin.flush()
        try:
            line = self.replies.get(timeout=20)
        except queue.Empty:
            raise subprocess.TimeoutExpired("GeminiWindow --observe",20) from None
        if not line:
            raise EOFError
        data = json.loads(line.lstrip("\ufeff"))
        if not isinstance(data,dict) or data.get("error") or data.get("chat")!=self.chat:
            reason = data.get("error") if isinstance(data,dict) else None
            raise RuntimeError(str(reason or "请切回项目绑定的 Gemini 会话。")[:500])
        return data

    def close(self):
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            # This process can only observe. The separate --turn guard
            # owns window restoration and must never be killed here.
            self.proc.kill()
            self.proc.wait()


class ChatCancel(threading.Event):
    """Closing GCX only stops local polling. Only the stop button can request a native stop."""
    manual = False


class StoppedReply(RuntimeError):
    def __init__(self, result):
        super().__init__("Gemini response stopped.")
        self.result = result


class NotSubmitted(RuntimeError):
    """The native worker confirmed that it never invoked the Send control."""


class EditorNotReady(NotSubmitted):
    """The editor disappeared before any attempt to write or change a draft."""


@dataclass(frozen=True)
class FirstTurn:
    """Evidence for an unbound chat, kept separate from the last completed turn."""
    home: str
    chat: str = ""
    query_id: str = ""


class ChatMatchRequired(RuntimeError):
    """A matching first question alone cannot prove which chat received the send."""
    def __init__(self, turn, title):
        super().__init__("The first message was not verified. Confirm the original Gemini chat before reading its reply.")
        self.turn = turn
        self.title = title or ""


@dataclass
class ChatVisit:
    """Scoped to one regular message under the desktop lock. No draft content."""
    origin: str = ""
    previous: str = ""
    destination: str = ""
    expected: str = ""


class Desktop:
    _background = None
    _paint = None
    _next_frame = 0
    _woken = None

    _reader = None
    _reuse_reads = False

    _known_chat_turn = None
    _allow_upload = None

    def __init__(self, *, reuse_reads=False, known_chat_turn=None, allow_upload=None):
        self.binary = build()
        self._reuse_reads = reuse_reads
        self._known_chat_turn = known_chat_turn
        self._allow_upload = allow_upload

    def _close_reader(self):
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def _observe(self, chat):
        if self._reader and (self._reader.chat!=chat or self._reader.proc.poll() is not None):
            self._close_reader()
        if not self._reader:
            self._reader = ChatReader(self.binary,chat)
        try:
            return self._reader.read()
        except Exception:
            self._close_reader()
            raise

    def close(self):
        """EOF releases the original window placement, even on controller exit."""
        self._release_turn()
        self._close_reader()
        # A later, explicit recovery has its own right to refresh the same turn.
        self._woken = None

    def _release_turn(self):
        self._background = None
        proc, self._paint = self._paint, None
        if proc is None:
            return
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            # Never kill a helper while it is restoring another window.
            # Its own watchdog and the closed pipe also end the operation.
            pass

    def _refresh_frame(self, *, initial=False):
        """Ask for a fresh accessibility frame, never a second input action."""
        if self._paint is None or (not initial and time.monotonic() < self._next_frame):
            return
        now = time.monotonic()
        short_turn = self._background and now-self._background.started<30
        self._next_frame = now + (1.6 if initial or short_turn else 4)
        try:
            self._paint.stdin.write("refresh\n")
            self._paint.stdin.flush()
        except (OSError, ValueError):
            self.close()

    def _start_turn(self, body, timeout=25, *, upload=False):
        """Keep the native window guard alive only if a renderer needs it."""
        self._release_turn()
        proc = self._paint = subprocess.Popen(
            [self.binary, "--turn"], cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="utf-8", creationflags=NO_WINDOW)
        result = queue.Queue(maxsize=1)

        def receive():
            with proc.stdout:
                try:
                    result.put(proc.stdout.readline())
                except (OSError, UnicodeError):
                    result.put("")

        keep = False
        try:
            threading.Thread(target=receive, daemon=True).start()
            if upload and self._allow_upload:
                # The foreground app is the WebView host, not this controller.
                # Only the new, still waiting adapter may open a file picker.
                self._allow_upload(proc.pid)
            proc.stdin.write(body+"\n")
            proc.stdin.flush()
            try:
                data = json.loads(result.get(timeout=timeout).lstrip("\ufeff"))
            except (queue.Empty, ValueError):
                raise RuntimeError(UNCONFIRMED) from None
            if not isinstance(data, dict):
                raise RuntimeError("适配器没有返回对象。")
            if data.get("error"):
                if data.get("beforeSend") is True:
                    if data.get("beforeWrite") is True and (data.get("stale") is True or
                            data["error"] in {"Gemini editor is unavailable. Nothing was sent.",
                                              "Gemini could not open in the background. Nothing was sent."}):
                        raise EditorNotReady(str(data["error"])[:500])
                    raise NotSubmitted(str(data["error"])[:500])
                if data.get("beforeSend") is False:
                    request = json.loads(body)
                    if request.get("op")=="send" and not request.get("plain"):
                        raise DeliveryPending(UNCONFIRMED)
                raise RuntimeError(str(data["error"])[:500])
            keep = data.get("background") is True
            if keep and (data.get("sent") or data.get("opened") or data.get("sourcePending")):
                self._refresh_frame(initial=True)
            return data
        finally:
            if not keep:
                self._release_turn()

    def call(self, op, **payload):
        body = json.dumps(dict(op=op, **payload), ensure_ascii=False)
        if op=="send" and payload.get("pictures"):
            return self._start_turn(body,timeout=65,upload=True)
        if op in {"send", "wake_echo", "wake_reply", "refresh_saved", "restore_chat", "new_chat", "resume_usage"}:
            return self._start_turn(body)
        try:
            chat = payload.get("chat","")
            if (self._reuse_reads and op=="read" and
                    re.fullmatch(r"https://gemini\.google\.com/(?:u/\d+/)?app/[a-zA-Z0-9_-]+",chat)):
                try:
                    return self._observe(chat)
                except (EOFError, OSError, json.JSONDecodeError):
                    # An idle reader can expire between poll() and the write.
                    # Only an observation may fall back to the one-shot process.
                    pass
            return run_json([self.binary],body,20)
        except RuntimeError as exc:
            # Chromium may refresh a node during a read. A second sample is
            # safe only for observation, never for input or navigation.
            if op not in {"inspect","read"} or not any(item in str(exc) for item in
                    ("0x80040200","0x80040201","调用失败","Element not available")):
                raise
            time.sleep(0.25)
            return run_json([self.binary],body,20)

    def inspect(self):
        return self.call("inspect")

    def exited(self):
        """Only a confirmed process exit permits an idle observer to launch Gemini."""
        return self.call("client_status").get("running") is False

    def chat_status(self):
        """Inspect the live regular chat without opening a window or changing tabs."""
        return self._regular_status(self.inspect())

    def _regular_status(self, v):
        ready = (v.get("taskMode") is False and not v.get("temporary") and
                 (v.get("editorEnabled") or v.get("busy")) and
                 (v.get("chatSelected") if self.blank(v["chat"]) else bool(v.get("last") or v.get("busy"))))
        model = v.get("model")
        return bool(ready), model if ready and model in CHAT_MODELS else ""

    def startup_chat(self, stopped, *, saved=None):
        """Open Chat once at startup. Do not disturb a regular chat or send a test."""
        try:
            if stopped.is_set():
                return False,""
            target,last=saved or ("","")
            view = self._open_window(stopped,target,last)
            if not view or stopped.is_set():
                return False,""
            ready,model = self._regular_status(view)
            if ready:
                return ready,model
            view = self._blank_from(view,stopped,lambda _:None)
            if not view or stopped.is_set():
                return False,""
            self.call("prepare_chat",chat=view["chat"],after="",plain=True)
            return self.chat_status()
        finally:
            self.close()

    def wake_reply(self, view, asked):
        """Refresh the renderer at most once for a verified, already submitted turn."""
        if self._background and self._paint and self._paint.poll() is None:
            # A fast observation can catch the existing guard mid-refresh.
            return False
        stale = not view["busy"] and (partial_reply(view,asked) or (view.get("staleReply") and view["last"]))
        query = view.get("queryId","")
        probe = (view["busy"] and query and not query.endswith("-undefined")
                 and re.fullmatch(re.escape(PROBE)+r"[a-f0-9]{16}",asked)
                 and view["question"]==asked and view.get("taskMode") is True)
        key = (view["chat"], asked, view["last"] if stale else "")
        if (self._woken == key or not view.get("minimized") or not (view["busy"] or stale) or view["draft"]
                or view.get("temporary") or view.get("taskMode") is False
                or not (asked.startswith("[GCX/") or probe) or view["question"].split() != asked.split()):
            return False
        identity = {"after":view["last"]} if stale else {}
        if query and not query.endswith("-undefined"):
            identity["queryId"] = query
        result = self.call("wake_reply",chat=view["chat"],body=view["question"],**identity)
        if not result.get("restored"):
            return False
        self._woken = key
        previous = view["last"] if view.get("staleReply") and view["response"].strip() else ""
        self._background = BackgroundTurn(view["chat"], previous, asked)
        return True

    def read(self, chat):
        view = self.call("read", chat=chat)
        pending = self._background
        if not pending:
            return view
        if (view["chat"] != chat or (pending.chat != chat and not self.blank(pending.chat))
                or (view["draft"] and not pending.plain)):
            self.close()
            return view
        if (view["busy"] or not view["last"] or view["last"] == pending.previous
                or not view["response"].strip() or partial_reply(view,pending.question)
                or (pending.plain and awaiting_image_card(view["response"]))):
            pending.observed = ()
            # If Chromium is already publishing changes, don't wake its
            # window. Only ask for a frame when the visible output stalls.
            progress = (view["last"],view["response"])
            if view["response"] and progress!=pending.progress:
                self._next_frame = max(self._next_frame,time.monotonic()+1.6)
            else:
                self._refresh_frame()
            pending.progress = progress
            return view
        if view["question"].split() != pending.question.split():
            # In plain chat the question text can lag behind the response
            # node. The turn verifier owns the guard until it accepts or exits.
            if not pending.plain:
                self.close()
            return view
        # The router waits for two matching samples. Minimize only after that
        # point so an incomplete response cannot get frozen in the UIA tree.
        turn = (view["last"], view["question"], view["response"])
        if pending.observed != turn:
            pending.observed = turn
            return view
        # Chat confirms the final frame independently. Releasing its guard
        # here can freeze a streamed text prefix or an image placeholder.
        if not pending.plain and not view.get("imageCount"):
            self._release_turn()
        return view

    def matches_task_draft(self, chat, after, text):
        if not task_chat_url(chat) or not after or not re.match(r"^\[GCX/[0-9a-f]{16}\] ",text):
            return False
        return self.call("check_task_draft",chat=chat,after=after,body=text).get("matches") is True

    def send(self, chat, after, text, *, model=None, plain=False, preserve_draft=False, pictures=None,
             reuse_report=False):
        try:
            if reuse_report and (plain or preserve_draft or pictures is not None or not after or
                                 not task_chat_url(chat) or not re.match(r"^\[GCX/[0-9a-f]{16}\] ",text)):
                raise NotSubmitted(CHAT_CHANGED)
            if plain:
                mode = {"plain":True}
                if preserve_draft:
                    if not after or self.blank(chat):
                        raise RuntimeError(CHAT_CHANGED)
                    mode["preserveDraft"]=True
                if model is not None and check_chat_model(model):
                    mode["model"]=model
            else:
                mode = {"model":check_model(DEFAULT_MODEL if model is None else model)}
                if reuse_report:
                    mode["reuseReport"] = True
            try:
                if pictures is not None:
                    if (plain or not (task_chat_url(chat) if after else self.blank(chat)) or not 1<=len(pictures)<=4 or
                            not re.match(r"^\[GCX/[a-f0-9]{16}\] ",text)):
                        raise NotSubmitted(CHAT_CHANGED)
                    with tempfile.TemporaryDirectory(prefix="gcx-images-",ignore_cleanup_errors=True) as folder:
                        paths = []
                        prefix = secrets.token_hex(6)
                        for index, data in enumerate(pictures):
                            path = Path(folder) / f"g{prefix}{index+1}.jpg"
                            path.write_bytes(data)
                            paths.append(str(path))
                        sent = self.call("send", chat=chat, after=after, body=text, pictures=paths,
                                         digests=[hashlib.sha256(b).hexdigest() for b in pictures], **mode)
                else:
                    sent = self.call("send", chat=chat, after=after, body=text, **mode)
            except EditorNotReady:
                if (reuse_report or pictures is not None or plain or not after or not task_chat_url(chat) or
                        not re.match(r"^\[GCX/[a-f0-9]{16}\]\s+\S",text)):
                    raise
                # UIA may replace the editor as the model picker closes. The
                # native worker has not set any value. Re-check the cursor,
                # then let a fresh worker verify the same guards once more.
                time.sleep(0.25)
                view = self.call("read",chat=chat)
                if (view["chat"]!=chat or view["last"]!=after or view["busy"] or view["draft"]
                        or view.get("temporary") or view.get("taskMode") is not True
                        or view.get("queryId","").endswith("-undefined")
                        or view["question"].split()==text.split()):
                    raise
                sent = self.call("send", chat=chat, after=after, body=text, **mode)
            if not sent.get("sent"):
                raise RuntimeError("发送结果不确定，请检查对话。")
            if sent.get("background"):
                self._background = BackgroundTurn(chat, after, text, plain=plain)
            # New-chat probes have a separate nonce check and a changing chat URL.
            if not plain and sent.get("verify") and after and text.startswith("[GCX/"):
                self._confirm_turn(chat, after, text, sent.get("echoQuery"))
        except DeliveryPending:
            # The router keeps polling this same conversation. Keep the
            # renderer guard until a stable reply, cancellation or timeout.
            raise
        except Exception:
            self.close()
            raise

    def _confirm_turn(self, chat, after, text, previous_query=None):
        """After one click, read only. An unavailable button is not proof of failure."""
        # Faster reads shouldn't shorten the time available for a delayed
        # renderer to echo our question. Only a slow echo needs the last scan.
        deadline = time.monotonic() + 3.35
        view = None
        for pause in (0.15, 0.35, 0.65, 1.0, None):
            if pause is None:
                pause = deadline - time.monotonic()
                if not self._reuse_reads or pause <= 0:
                    break
            time.sleep(pause)
            try:
                view = self.call("read", chat=chat)
            except (RuntimeError, OSError, subprocess.TimeoutExpired):
                view = None
                continue
            if view["chat"] != chat:
                raise RuntimeError(UNCONFIRMED)
            if view["last"] != after and view["question"].split() == text.split():
                return
            self._refresh_frame()
        # A successful Invoke is irreversible. If the exact pre-click frame
        # is still on screen, ask only for a repaint. Leave confirmation to
        # the normal echo verifier even when the repaint fails.
        if (self._paint is None and previous_query and view and view.get("queryId")==previous_query
                and view["last"]==after and view.get("taskMode") is True and not view.get("busy")
                and not view.get("temporary") and task_chat_url(chat)):
            try:
                wake=self.call("wake_echo",chat=chat,after=after,queryId=previous_query,body=text)
                if wake.get("restored") and wake.get("background"):
                    self._background = BackgroundTurn(chat,after,text)
            except (RuntimeError,OSError,subprocess.TimeoutExpired):
                pass
        raise DeliveryPending(UNCONFIRMED)

    @staticmethod
    def blank(chat):
        return urlsplit(chat).path.rstrip("/").endswith("/app")

    @staticmethod
    def _ready(view):
        if view.get("temporary"):
            raise RuntimeError("请关闭临时聊天模式并新建任务。")
        if view.get("hasAttachments"):
            raise RuntimeError(TASK_ATTACHMENTS)
        if view["draft"]:
            raise RuntimeError(TASK_DRAFT)
        if view["busy"]:
            raise GeminiBusy()

    def _inspect_loading_window(self):
        try:
            return self.inspect()
        except RuntimeError as exc:
            # The window can precede its Chromium controls during startup or tab restore.
            if ("发现可用对话数 0" in str(exc) or str(exc).startswith("未识别到 Gemini")
                    or str(exc)=="Gemini 已切换对话，稍后重试。"):
                return None
            raise

    def _open_window(self, stopped, target="", last="", *, work=False):
        """Leave a background limits page only for a known, exact conversation."""
        self.call("open")
        try:
            return self._wait_for_window(stopped)
        except RuntimeError as exc:
            if str(exc)!=USAGE_OPEN or not target:
                raise
        if stopped.is_set():
            return None
        try:
            restored = self.call("resume_usage",target=target,**({"work":True} if work else {}))
            if work and restored.get("occupied"):
                raise WindowLoading(USAGE_OPEN)
            if not restored.get("opened"):
                raise RuntimeError(USAGE_OPEN)
            view=self._wait_for_window(stopped,target=target)
            if view and last and (view["last"]!=last or view.get("taskMode") is not False):
                raise RuntimeError(CHAT_CHANGED)
            return view
        finally:
            self.close()

    def _wait_for_window(self, stopped, previous=None, *, target=None, returning=False, allow_busy=False):
        deadline = time.monotonic() + (35 if target or not previous else 20)
        delay = 0.35 if previous or target else 0
        missing = 0
        target_frame = None
        while not stopped.wait(delay) and time.monotonic() < deadline:
            prior_frame, target_frame = target_frame, None
            delay = 0.35
            self._refresh_frame()
            try:
                view = self._inspect_loading_window()
            except RuntimeError as exc:
                # After a single navigation the old limits page may still be
                # visible. Only observe it until the exact chat loads.
                if target is not None and str(exc)==USAGE_OPEN:
                    continue
                raise
            if view is None:
                missing += 1
                if (missing==4 and not previous and not target and self._paint is None
                        and not stopped.is_set()):
                    # Cold launch can suspend before the first Document.
                    # The user can bring the window forward during this optional
                    # repaint. Keep observing until the original deadline.
                    try:
                        self.call("warm_start")
                    except (RuntimeError,subprocess.TimeoutExpired):
                        pass
                continue
            if target is not None:
                if view["chat"] != target:
                    if view["chat"] == previous:
                        continue
                    raise RuntimeError(SAVED_CHAT_MISSING)
                if view["draft"] and not returning:
                    # The URL can update before the task editor is rendered.
                    view = self._settle_restore(view, target, stopped)
                    if view is None:
                        break
                if view.get("temporary"):
                    self._ready(view)
                if allow_busy and view.get("taskMode") and view["busy"]:
                    # The exact task URL is loaded. reconnect() checks the
                    # current question, even when a reply ID is still missing.
                    return view
                if (not view["last"] or view["busy"] or
                        (view.get("taskMode") is False and view.get("hasQuery") is False)):
                    continue
                if (previous and allow_busy and view.get("taskMode") and
                        (self._paint is not None or "hasQuery" in view)):
                    # The new URL can precede the content. Do not release
                    # the renderer on the previous conversation's answer.
                    frame = (view["chat"],view["last"],view.get("model"))
                    if prior_frame!=frame:
                        target_frame = frame
                        continue
                return view
            if previous is None:
                return view
            if view["chat"] == previous:
                continue
            home = urlsplit(previous).path.rstrip("/").rsplit("/", 1)[0]
            if not self.blank(view["chat"]) or urlsplit(view["chat"]).path.rstrip("/") != home:
                raise RuntimeError("The Gemini chat changed or has a draft. Nothing was sent.")
            if view["blank"] and not view["last"]:
                return view
        if stopped.is_set():
            return None
        if target is not None:
            raise RuntimeError(SAVED_CHAT_MISSING)
        if previous:
            raise RuntimeError("A blank Gemini chat could not be verified. Nothing was sent.")
        raise WindowLoading("Open a regular Gemini Desktop window, sign in if needed, and try again.")

    def _settle_restore(self, view, target, stopped):
        """A cold start can expose a draft on a blank page during tab restore."""
        home = target.rsplit("/", 1)[0]
        for _ in range(8):
            if (view["chat"] not in (home, target)
                    or (not view.get("pendingHint") and (not view.get("blank") or view["last"]))
                    or not view["draft"] or view["busy"] or view.get("temporary")):
                break
            # Observe only. A persistent draft still blocks all navigation.
            if stopped.wait(0.65):
                return None
            previous = view["chat"]
            self._refresh_frame()
            current = self._inspect_loading_window()
            if current is None:
                continue
            view = current
            if view["chat"] not in (previous, target):
                raise RuntimeError(SAVED_CHAT_MISSING)
        if view["draft"]:
            self._ready(view)
        return view

    def _navigation_draft(self, view, visit):
        if visit is None or not view.get("draft"):
            self._ready(view)
            return {}
        if view.get("busy"):
            raise NotSubmitted("Gemini is still replying in the current chat. Nothing was sent.")
        if (view.get("temporary") or view.get("taskMode") is not False or not view.get("plainDraft")
                or not view.get("last") or self.blank(view["chat"]) or not self._known_chat_turn
                or not self._known_chat_turn(view["chat"],view["last"])):
            raise NotSubmitted("Cannot safely switch away from this Gemini draft. Nothing was sent.")
        visit.origin,visit.previous=view["chat"],view["last"]
        if not visit.destination:
            visit.destination=visit.origin.rsplit("/",1)[0]
        return dict(plain=True,preserveDraft=True)

    def _work_source(self, view, target, stopped):
        """Wait out an incomplete editor before pinning the source reply."""
        origin, previous = view["chat"], view["last"]
        home = target.rsplit("/",1)[0]
        if origin!=home and origin.rsplit("/",1)[0]!=home:
            raise RuntimeError(SAVED_CHAT_MISSING)
        if (origin!=home and view.get("blank") and not previous and not view["busy"]
                and not view["draft"] and not view.get("temporary") and not view.get("cloaked")
                and (view.get("minimized") or view.get("foreground") is False)):
            if stopped.is_set():
                return None
            # The old thread can be frozen with just the URL and editor.
            # Repaint without navigation, then pin the actual source reply.
            try:
                self.call("refresh_saved",chat=origin,work=True)
                view=self._wait_for_window(stopped,target=origin)
                if view is None:
                    return None
            finally:
                self.close()
        for _ in range(8):
            if view is not None:
                if view["chat"]==target:
                    return view
                if view["chat"]!=origin or (previous and view["last"] and view["last"]!=previous):
                    raise RuntimeError(SAVED_CHAT_MISSING)
                previous = previous or view["last"]
                if view.get("temporary") or view["busy"] or (view["draft"] and not view.get("pendingHint")):
                    self._ready(view)
                # An existing Work thread can expose the answer without its
                # question. Only the account home may have no reply cursor.
                if not view["draft"] and (origin==home or view["last"]):
                    return view
            if stopped.wait(.35):
                return None
            self._refresh_frame()
            view=self._inspect_loading_window()
        if view and view["draft"]:
            raise RuntimeError(TASK_DRAFT)
        raise RuntimeError(SAVED_CHAT_MISSING)

    def _navigate_sidebar(self, view, stopped, visit, *, target=None, work=False, idle_only=False):
        """Wait for a unique link. Only 'loading' proves no click occurred."""
        origin, previous = view["chat"], view["last"]
        if target:
            home = target.rsplit("/",1)[0]
            if origin!=home and origin.rsplit("/",1)[0]!=home:
                raise RuntimeError(SAVED_CHAT_MISSING)
        missing = SAVED_CHAT_MISSING if target else "Open the Gemini sidebar so GCX can find New chat."
        options = self._navigation_draft(view,visit)
        request = dict(chat=origin,after=previous,**options)
        if target:
            request["target"]=target
            if work:
                request["work"]=True
            if idle_only:
                request["idleHome"]=True
        deadline = time.monotonic()+SIDEBAR_TIMEOUT
        delay = .45
        while not stopped.is_set() and time.monotonic()<deadline:
            try:
                nav = self.call("restore_chat" if target else "new_chat",**request)
                if nav.get("opened"):
                    # The URL can lag behind the click. Observe it, never click again.
                    return self._wait_for_window(stopped,origin,target=target,
                                                 allow_busy=bool(target and visit is None))
                if nav.get("loading") is not True:
                    raise RuntimeError(missing)
                # The native guard reported a changing frame *before* Invoke.
                # Only another pair of clean samples at the same cursor may
                # authorize a new lookup. Never retry an ambiguous invocation.
                pending = work and nav.get("sourcePending") is True
                stable = 0
                # The editor may appear seconds before the sidebar. Let a
                # minimized renderer paint while waiting for a fresh sample.
                while time.monotonic()<deadline:
                    if stopped.wait(delay):
                        return None
                    delay = min(2,delay*1.5)
                    if work:
                        self._refresh_frame()
                    current = self._inspect_loading_window()
                    if current is None:
                        stable = 0
                        continue
                    if (target and (current.get("blank") or current.get("pendingHint"))
                            and current["draft"] and current["chat"] in (home,target)):
                        current = self._settle_restore(current,target,stopped)
                        if current is None:
                            return None
                    if target and current["chat"]==target:
                        return current
                    if idle_only and not idle_home(current,target):
                        raise RuntimeError(missing)
                    if work and current["chat"]==origin and not current.get("temporary"):
                        if current["last"] and current["last"]!=previous:
                            raise RuntimeError(missing)
                        incomplete = previous and not current["last"]
                        if current.get("pendingHint") or (incomplete and not current["draft"] and not current.get("hasStop")):
                            stable = 0
                            continue
                    if (current["chat"]!=origin or current["last"]!=previous
                            or self._navigation_draft(current,visit)!=options):
                        raise RuntimeError(missing if target else "The Gemini chat changed or has a draft. Nothing was sent.")
                    stable += 1
                    if not pending or stable==2:
                        break
            finally:
                self.close()
        if stopped.is_set():
            return None
        raise RuntimeError(missing)

    def restore_idle(self, target, source):
        """One guarded navigation. The observer still has to verify the exact Work turn."""
        if not task_chat_url(target) or source not in ("home","usage"):
            return None
        try:
            if source=="usage":
                opened = self.call("resume_usage",target=target,work=True)
            else:
                opened = self.call("restore_chat",chat=target.rsplit("/",1)[0],after="",
                                   target=target,work=True,idleHome=True)
            if not opened.get("opened"):
                return None
            # Keep a minimized renderer painting until the target frame is
            # readable. A delayed response must never result in a second click.
            deadline = time.monotonic()+5
            while time.monotonic()<deadline:
                time.sleep(.3)
                self._refresh_frame()
                try:
                    view = self._inspect_loading_window()
                except RuntimeError as exc:
                    if str(exc)==USAGE_OPEN:
                        continue
                    raise
                if not view:
                    continue
                if view["chat"]==target:
                    if view.get("last") or view.get("busy") or view.get("hasAttachments"):
                        return view
                elif not idle_home(view,target):
                    return None
        finally:
            self.close()

    def reconnect(self, target, stopped, *, asked="", visit=None, work=True, report_draft=None, idle_only=False):
        """Restore a saved conversation. This path never creates a chat or sends a probe."""
        if not task_chat_url(target):
            raise RuntimeError(SAVED_CHAT_MISSING)
        if stopped.is_set():
            return None
        view = self._open_window(stopped,target,work=work and visit is None)
        if view is None:
            return None
        if idle_only and view["chat"]!=target and not idle_home(view,target):
            raise RuntimeError(SAVED_CHAT_MISSING)
        if (view.get("blank") or view.get("pendingHint")) and view["draft"] and view["chat"] in (target,target.rsplit("/",1)[0]):
            view = self._settle_restore(view, target, stopped)
            if view is None:
                return None
        work = work and visit is None
        if work and view["chat"] != target:
            view = self._work_source(view,target,stopped)
            if view is None:
                return None
        if view["chat"] != target:
            view = self._navigate_sidebar(view,stopped,visit,target=target,work=work,idle_only=idle_only)
            if view is None:
                return None
        partial=view.get("hasQuery") is False and view.get("taskMode") is False and bool(view["last"])
        covered = work and view.get("foreground") is False and not view.get("cloaked")
        if ((view.get("minimized") or covered) and (partial or (view.get("blank") and not view["last"]))
                and not view["busy"] and view["chat"]==target and not stopped.is_set()):
            self._ready(view)
            try:
                refresh = {"plain":True,"after":view["last"]} if partial else {}
                if covered:
                    refresh["work"]=True
                self.call("refresh_saved",chat=target,**refresh)
                view = self._wait_for_window(stopped,target=target,allow_busy=visit is None)
                if view is None:
                    return None
            finally:
                self.close()
        if view["busy"] and asked.startswith("[GCX/") and not stopped.is_set():
            # Attach as an observer only. The router owns the deadline and
            # decides when it is safe to refresh the exact pending turn.
            turn = self.read(target)
            if (turn["chat"] == target and turn.get("taskMode") is True
                    and not turn.get("temporary") and not turn["draft"] and turn["busy"]
                    and turn["question"].split() == asked.split()):
                return {**view, **turn}
        if view["busy"] or not view["last"]:
            view = self._wait_for_window(stopped,target=target,allow_busy=visit is None)
            if view is None:
                return None
        # A verified receipt can remain in the editor across a failed
        # background refresh. Reconnect only observes it. The router checks
        # the original instruction and the native sender checks again.
        if (work and report_draft and view["draft"] and view["chat"]==target
                and not view["busy"] and not view.get("temporary") and view.get("taskMode") is True
                and view["last"]==report_draft[0] and not stopped.is_set()
                and self.matches_task_draft(target,*report_draft)):
            return None if stopped.is_set() else view
        self._ready(view)
        if stopped.is_set():
            return None
        # Check the actual read path before making the queue eligible to run.
        turn = self.read(target)
        self._ready(turn)
        if turn["chat"] != target or not turn["last"] or turn["last"] != view["last"]:
            raise RuntimeError(SAVED_CHAT_MISSING)
        return view

    def auto_connect(self, stopped, progress, *, previous=None):
        """Open the app once and verify a new, empty conversation before binding it."""
        current = self.open_blank(stopped,progress,previous=previous)
        if current:
            return self.bind(current,stopped,progress)

    def open_blank(self, stopped, progress, *, previous=None, visit=None):
        """Navigate without choosing a mode, typing, or probing."""
        progress("open")
        if stopped.is_set():
            return None
        self.call("open")
        current = self._wait_for_window(stopped)
        return self._blank_from(current,stopped,progress,previous=previous,visit=visit)

    def _blank_from(self, current, stopped, progress, *, previous=None, visit=None):
        """Verify the original view again at the native boundary before navigating."""
        if current is None:
            return None
        if self.blank(current["chat"]) and current["draft"]:
            current = self._settle_restore(current,current["chat"],stopped)
            if not current:
                return None
        if previous and (current["chat"],current["last"])!=previous:
            raise RuntimeError("The Gemini chat changed or has a draft. Nothing was sent.")
        progress("new")
        if not self.blank(current["chat"]):
            current = self._navigate_sidebar(current,stopped,visit)
            if current is None:
                return None
            if current["draft"]:
                current = self._settle_restore(current,current["chat"],stopped)
                if not current:
                    return None
        # A launch into an already empty regular chat needs no extra navigation.
        if not current["blank"] or current["last"] or not self.blank(current["chat"]):
            raise RuntimeError("A blank Gemini chat could not be verified. Nothing was sent.")
        self._ready(current)
        return current

    def connect_chat(self, target, last, stopped):
        """Explicitly restore a regular chat or prepare the blank editor. Never submit."""
        try:
            if target:
                view=self.reconnect(target,stopped,work=False)
                if not view or view["chat"]!=target or view["last"]!=last or view.get("taskMode") is not False:
                    raise RuntimeError(CHAT_CHANGED)
            else:
                view=self.open_blank(stopped,lambda _:None)
                if not view or stopped.is_set():
                    raise RuntimeError("Chat stopped.")
                self.call("prepare_chat",chat=view["chat"],after="",plain=True)
            return self.chat_status()
        finally:
            self.close()

    def _resume_chat(self, target, stopped, visit):
        # Read the exact URL via the existing observation pipe. The native
        # sender still rechecks the URL, previous turn, mode and editor.
        if self._reuse_reads and not stopped.is_set():
            try:
                view=self.read(target)
            except (RuntimeError,OSError,subprocess.TimeoutExpired):
                pass  # Desktop is closed, loading or showing another chat.
            else:
                if (view.get("temporary") is False and view.get("last") and view.get("question","").strip()
                        and not view["busy"]):
                    return view
        return self.reconnect(target,stopped,visit=visit,work=False)

    def _restore_chat_draft(self,target):
        """This native operation can only restore to the original, empty editor."""
        try:
            self.close()
            return self.call("restore_draft",chat=target,plain=True).get("restored") is True
        except (RuntimeError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
            return False

    def _return_chat_draft(self,visit):
        """Leave only our exact destination. Never replace another draft or follow the user."""
        try:
            self.close()
            if not self._known_chat_turn(visit.origin,visit.previous):
                return False
            current=self.inspect()
            if current.get("temporary") or current.get("busy"):
                return False
            if current["chat"]!=visit.origin:
                if (current["chat"]!=visit.destination or current["last"]!=visit.expected
                        or current.get("draft") or (current.get("taskMode") and not current.get("blank"))):
                    return False
                nav=self.call("restore_chat",chat=current["chat"],after=current["last"],target=visit.origin)
                if not nav.get("opened"):
                    return False
                # Manual stop cancels generation, not restoration of the saved editor.
                current=self._wait_for_window(threading.Event(),visit.destination,
                                              target=visit.origin,returning=True)
            if (current["chat"]!=visit.origin or current["last"]!=visit.previous
                    or current.get("taskMode") is not False):
                return False
            return self._restore_chat_draft(visit.origin)
        except (RuntimeError,OSError,subprocess.TimeoutExpired,json.JSONDecodeError):
            return False
        finally:
            self.close()

    def converse(self, text, target, last, stopped, progress, *, model=""):
        """A regular chat turn. Match the native echo and stable answer, never parse work commands."""
        check_chat_model(model)
        visit=ChatVisit(destination=target,expected=last)
        entering_send=False
        preserve=False
        restored=False
        try:
            if target:
                progress("open")
                screen = self._resume_chat(target,stopped,visit)
                if screen and (screen["chat"]!=target or not last or
                               screen.get("taskMode") is not False or screen["last"]!=last):
                    raise RuntimeError(CHAT_CHANGED)
            else:
                screen = self.open_blank(stopped,progress,visit=visit)
            if not screen or stopped.is_set():
                raise RuntimeError("Chat stopped.")
            if target and screen.get("draftSaved"):
                if not self._restore_chat_draft(target):
                    raise NotSubmitted("A saved Gemini draft could not be restored. Nothing was sent.")
                screen=self.read(target)
                if screen["chat"]!=target or screen.get("taskMode") is not False or screen["last"]!=last:
                    raise RuntimeError(CHAT_CHANGED)
            keep=bool(target and last and screen.get("draft") and screen.get("plainDraft") is True)
            if (screen.get("draft") and not keep) or screen.get("busy") or screen.get("temporary"):
                self._ready(screen)
            home = urlsplit(screen["chat"]).path.rstrip("/")
            if target:
                home = home.rsplit("/",1)[0]
                progress("send")
            else:
                # Record the account route before the first click. An interrupted
                # send must never be recovered from another account's /app page.
                progress("send",receipt=FirstTurn(home))
            if stopped.is_set():
                raise RuntimeError("Chat stopped.")
            preserve=keep
            entering_send=True
            self.send(screen["chat"],last,text,plain=True,model=model,**({"preserve_draft":True} if keep else {}))
            progress("wait")
            result=self._wait_chat_reply(text,target,last,stopped,home=home,progress=progress)
            visit.destination,visit.expected=result[:2]
        except StoppedReply as stopped_reply:
            visit.destination,visit.expected=stopped_reply.result[:2]
            raise
        except (RuntimeError,OSError,subprocess.TimeoutExpired,json.JSONDecodeError) as exc:
            if visit.origin and not entering_send and not stopped.is_set():
                raise NotSubmitted(str(exc)) from exc
            raise
        finally:
            if preserve:
                progress("restoreDraft")
                restored=self._restore_chat_draft(target)
                progress("draftRestored" if restored else "draftSaved")
            if visit.origin:
                progress("restoreDraft")
                returned=self._return_chat_draft(visit)
                progress("draftRestored" if returned else "draftSaved")
            self.close()
        if restored and len(result)==3 and not stopped.is_set():
            # Restoring an editor repaints a previously occluded renderer.
            # Accept only a strict extension from the exact same response.
            try:
                current=self.read(target)
                if self._extends_reply(current,result,text,last):
                    return target,result[1],current["response"]
            except (RuntimeError,OSError,subprocess.TimeoutExpired,json.JSONDecodeError):
                pass  # A failed final observation must not lose a confirmed answer.
            finally:
                self.close()
        return result

    @staticmethod
    def _extends_reply(view, result, question, previous):
        target,answer_id,body=result
        return (bool(body) and bool(answer_id) and view["chat"]==target and view["last"]==answer_id
                and view.get("previousId")==previous and view.get("taskMode") is False
                and not view.get("temporary") and not view["busy"] and not view.get("imageCount")
                and view["question"].split()==question.split() and view["response"]!=body
                and view["response"].startswith(body))

    def recover_chat_reply(self, text, target, last, stopped, progress=None, *, receipt=None):
        """Read the currently open conversation only. Never navigate, edit or submit."""
        try:
            if bool(target)!=bool(last) or (target and receipt):
                raise RuntimeError(CHAT_UNREAD)
            return self._wait_chat_reply(text,target,last,stopped,progress=progress,receipt=receipt)
        finally:
            self.close()

    @staticmethod
    def _same_chat_turn(msg, target, last, text, query_id, *, reading=False):
        return (msg["chat"]==target and msg.get("taskMode") is False and
                not msg.get("temporary") and (reading or not msg.get("draft")) and
                msg.get("previousId")==last and (bool(last) or msg.get("hasPrevious") is False) and
                msg["question"].split()==text.split() and msg.get("queryId") and
                not msg["queryId"].endswith("-undefined") and
                (not query_id or msg["queryId"]==query_id))

    def _stop_chat_response(self, target, last, text, query_id):
        """Stop this exact regular turn once. Sync the cursor only after a stable stopped reply."""
        msg=self.read(target)
        if (not self._same_chat_turn(msg,target,last,text,query_id)
                or not msg["busy"] or (last and msg["last"]==last)):
            return None
        query_id=msg["queryId"]
        requested=self.call("stop_chat",chat=target,body=text,after=last,plain=True,queryId=query_id)
        if requested.get("requested") is not True:
            return None
        return self._confirm_chat_stop(target,last,text,query_id)

    def _confirm_chat_stop(self, target, last, text, query_id):
        # Chromium may keep showing Stop on the last frame until the hidden
        # window repaints. Only refresh the renderer, never invoke Stop again.
        stable=None
        woke=False
        for attempt in range(8):
            refresh=attempt in (0,4) and self._paint is not None and stable is None
            if refresh:
                self._refresh_frame(initial=True)
            time.sleep(.6 if refresh else .18)
            msg=self.read(target)
            if not self._same_chat_turn(msg,target,last,text,query_id):
                return None
            if msg.get("minimized") and not self._paint and not woke:
                woke=True
                if self.call("wake_reply",chat=target,body=msg["question"],queryId=query_id,
                             after=last,plain=True).get("restored"):
                    stable=None
                    continue
            if msg["busy"] or not msg["last"] or msg["last"]==last:
                stable=None
                continue
            # If a completed image won the race, keep Read again available.
            if msg.get("imageCount"):
                return None
            reply=(target,msg["last"],msg["response"])
            if reply==stable:
                return reply
            stable=reply
        return None

    def _wait_chat_reply(self, text, target, last, stopped, *, home=None, progress=None, receipt=None):
        # A first send changes /app to /app/<id>. During this transition even
        # Document() or View() can fail while Chromium replaces the UIA tree.
        # Retry observations only, and never switch an already observed URL.
        recovering = home is None
        require_first = not target
        expected_query = ""
        if receipt:
            home, target, expected_query = receipt.home, receipt.chat, receipt.query_id
            if bool(target)!=bool(expected_query):
                raise RuntimeError(CHAT_UNREAD)
        route = r"/(?:u/\d+/)?app"
        if home is not None:
            if not re.fullmatch(route,home):
                raise RuntimeError(CHAT_UNREAD)
            route = re.escape(home)
        allowed = re.compile(r"https://gemini\.google\.com"+route+r"/[a-zA-Z0-9_-]+")
        started = time.monotonic()
        deadline = started+(25 if recovering else 300)
        stable = None
        failures = 0
        shown = ""
        query_id = expected_query
        activity = ""
        refreshed = False
        stale_samples = 0
        unmatched = 0
        confirmed_frame = None
        heading_since = None
        delay = .10
        def observe(fetch, *args):
            nonlocal failures, stable
            try:
                return fetch(*args)
            except (RuntimeError, OSError, subprocess.TimeoutExpired, json.JSONDecodeError) as exc:
                stable = None
                failures += 1
                if failures >= 6:
                    raise RuntimeError(CHAT_UNREAD) from exc
                return None

        while not stopped.wait(delay) and time.monotonic()<deadline:
            delay = .32
            if not recovering or refreshed:
                self._refresh_frame()
            # Once the new URL is known, one scoped read provides both status
            # and text. Don't launch a separate inspector for every sample.
            direct = target and self._reuse_reads
            view = observe(self.read,target) if direct else observe(self.inspect)
            if view is None:
                continue
            chat = view["chat"]
            if (not recovering and not view["busy"] and view.get("draft") and
                    (not view["last"] or view["last"]==last) and time.monotonic()-started>8):
                raise RuntimeError(UNCONFIRMED)
            if not recovering and not target and chat=="https://gemini.google.com"+home:
                stable = None
                continue
            if (view.get("temporary") or view.get("taskMode") is not False or
                    (target and chat!=target) or not allowed.fullmatch(chat)):
                raise RuntimeError(CHAT_UNREAD if recovering else CHAT_CHANGED)
            target = chat
            # Public tool status may appear before the first response node.
            pending_body = view["busy"] and not view["last"]
            if not pending_body and (not view["last"] or view["last"]==last):
                stable = None
                if recovering and not view["busy"]:
                    # The minimized desktop can expose the *old* turn even
                    # after submission. Repaint that exact conversation once.
                    if (not refreshed and not self._paint and not require_first and last
                            and view["last"]==last and view.get("minimized") and view.get("queryId")
                            and view.get("question") and "previousId" in view and not stopped.is_set()):
                        refreshed=True
                        observe(lambda: self.call("wake_reply",chat=target,plain=True,
                                body=view["question"],queryId=view["queryId"],after=view["previousId"]))
                    if refreshed and stale_samples<3:
                        stale_samples+=1
                        continue
                    raise RuntimeError(CHAT_UNREAD)
                continue
            msg = view if direct else observe(self.read,target)
            if msg is None:
                continue
            failures = 0
            if (msg["chat"]!=target or msg.get("taskMode") is not False or msg.get("temporary")
                    or (require_first and msg.get("hasPrevious") is not False)):
                raise RuntimeError(CHAT_UNREAD if recovering else CHAT_CHANGED)
            if (recovering and not require_first and not refreshed and not self._paint and not msg.get("draft")
                    and msg.get("minimized") and not msg["busy"] and not msg.get("queryId")
                    and msg["last"] and not msg["question"].strip() and not stopped.is_set()):
                refreshed=True
                self.call("refresh_saved",chat=target,plain=True,after=msg["last"])
                stable=None
                continue
            if msg["last"]!=view["last"]:
                stable = None
                continue
            observed_query=msg.get("queryId") or ""
            signal=msg.get("activity","") if msg["busy"] else ""
            images=msg.get("imageCount",0)
            if not require_first:
                # UIA caches IDs and reads text separately. A single repaint
                # can mix two turns, even after Stop disappears. Discard the
                # entire sample, including any preview, and only read again.
                if not self._same_chat_turn(msg,target,last,text,query_id,reading=True):
                    stable=confirmed_frame=None
                    if msg["busy"] and not msg["last"] and (not observed_query or observed_query.endswith("-undefined")):
                        continue
                    unmatched+=1
                    if unmatched>=5:
                        raise RuntimeError(CHAT_UNREAD)
                    continue
                unmatched=0
            else:
                if msg.get("draft") and not self._same_chat_turn(msg,target,last,text,query_id,reading=True):
                    raise RuntimeError(CHAT_UNREAD if recovering else CHAT_CHANGED)
                if not msg["question"].strip():
                    stable=None
                    continue
                if (msg["question"].split()!=text.split()
                        or ((images or "previousId" in msg) and msg.get("previousId")!=last)):
                    if msg["busy"] and not images:
                        stable=None
                        continue
                    raise RuntimeError(CHAT_UNREAD if recovering else CHAT_CHANGED)
                if observed_query.endswith("-undefined") or (not observed_query and msg["busy"]):
                    stable=None
                    continue
                if not observed_query or (expected_query and observed_query!=expected_query):
                    raise RuntimeError(CHAT_UNREAD if recovering else CHAT_CHANGED)
                if not expected_query:
                    turn=FirstTurn(urlsplit(target).path.rsplit("/",1)[0],target,observed_query)
                    if recovering:
                        # No echo was saved before the interruption. Only expose a
                        # candidate. Read the exact same turn again after approval.
                        raise ChatMatchRequired(turn,view.get("title",""))
                    expected_query=observed_query
                    if progress:
                        progress("wait",receipt=turn)
            query_id=observed_query
            heading_only=not images and awaiting_image_card(msg["response"])
            if ((msg["busy"] or images or heading_only or msg["response"].strip()) and not refreshed and msg.get("minimized")
                    and query_id and msg.get("previousId")==last
                    and not stopped.is_set() and not self._paint):
                refreshed=True
                if self.call("wake_reply",chat=target,body=msg["question"],queryId=query_id,after=last,plain=True).get("restored"):
                    stable=None
                    continue
            # The suggestion label sometimes paints before the generated-image
            # card. Never commit that bare heading as a finished reply.
            if heading_only and not msg["busy"]:
                heading_since=heading_since or time.monotonic()
                if time.monotonic()-heading_since>8:
                    raise RuntimeError(CHAT_UNREAD)
            else:
                heading_since=None
            has_body=msg["last"] and msg["last"]!=last and not heading_only and (msg["response"].strip() or images)
            if images and msg["busy"]:
                signal="image"
            if signal not in {"thinking","search","image","code","file"} and not (signal=="processing" and not has_body):
                signal=""
            if progress and not images and has_body and shown!=msg["response"]:
                shown=msg["response"]
                if signal:
                    progress("wait",shown,signal)
                else:
                    progress("wait",shown)
            elif progress and signal!=activity:
                if signal:
                    progress("wait","",signal)
                elif shown:
                    progress("wait",shown)
                else:
                    progress("wait")
            activity=signal
            if not has_body:
                stable=None
                continue
            if msg["busy"] or view["busy"]:
                stable = None
                confirmed_frame = None
                continue
            answer = (target,msg["last"],msg["response"])
            observation=(answer,images,query_id)
            if stable==observation:
                if not images:
                    # Two UIA reads can be the same frozen Chromium frame,
                    # even after the Stop control disappears. Request a fresh
                    # frame while the hidden window is still guarded. No input.
                    if self._paint and confirmed_frame!=observation:
                        self._refresh_frame(initial=True)
                        confirmed_frame=observation
                        delay=.85
                        continue
                    return answer
                if progress:
                    progress("wait","","importImage")
                attachments=collect_images(self,msg,stopped)
                # Gemini sometimes exposes the suggestion heading without its buttons.
                body=SUGGESTIONS.sub("",msg["response"]).strip()
                return target,msg["last"],body,attachments
            stable = observation
            delay = .55 if query_id and not images and not self._paint else .20
        if stopped.is_set():
            if not recovering and getattr(stopped,"manual",False) is True:
                reply=None
                try:
                    # Before observing the first echo there is no known URL
                    # or query ID. Never stop another chat with the same text.
                    if target and (not require_first or expected_query):
                        reply=self._stop_chat_response(target,last,text,query_id)
                except (RuntimeError,OSError,subprocess.TimeoutExpired,json.JSONDecodeError):
                    pass  # Never retry a native stop or assume it succeeded.
                if reply:
                    raise StoppedReply(reply)
                raise RuntimeError("GCX stopped waiting. Gemini may still be generating.")
            raise RuntimeError("Chat stopped.")
        raise RuntimeError("Gemini timed out. Check the original chat. Nothing was resent.")

    def verify_existing(self, tag):
        """Recover an interrupted test against its original code without writing any text."""
        if not re.fullmatch(r"[0-9a-f]{16}",tag):
            raise ValueError("Invalid connection test code.")
        view = self.inspect()
        self._ready(view)
        if self.blank(view["chat"]) or view["blank"] or not view["last"]:
            raise RuntimeError("Open the Gemini chat with the matching test reply.")
        require_task(view)
        msg = self.read(view["chat"])
        if msg.get("draft") or not probe_matches(view,msg,tag):
            raise RuntimeError("Gemini did not return the matching test code. No new chat was linked.")
        return view

    def bind(self, initial, stopped, progress=None):
        current = self.inspect()
        if initial["chat"] != current["chat"] or initial["last"] != current["last"]:
            raise RuntimeError("The Gemini chat changed or has a draft. Nothing was sent.")
        self._ready(current)
        if not self.blank(current["chat"]):
            if progress is not None:
                raise RuntimeError("A blank Gemini chat could not be verified. Nothing was sent.")
            if not current["last"]:
                raise RuntimeError("当前对话尚未就绪，请在 Gemini 新建任务。")
            require_task(current)
            if current.get("hasAnswer"):
                last = self.read(current["chat"])
                if (last["last"] != current["last"] or last["chat"] != current["chat"]
                        or last["busy"] or last["draft"]):
                    raise RuntimeError("The Gemini chat changed or has a draft. Nothing was sent.")
                current = {**current, "verified":probe_matches(current,last)}
            return current
        if not current["blank"] or current["last"]:
            raise RuntimeError("A blank Gemini chat could not be verified. Nothing was sent.")
        if stopped.wait(0):
            return None
        if progress:
            progress("send")
        tag = secrets.token_hex(8)
        # No project name, paths, history or model task belong in this probe.
        hello = PROBE + tag
        # There is deliberately no send retry, including on an uncertain result.
        try:
            self.send(current["chat"], "", hello)
        except DeliveryPending:
            # The nonce is already unique. Observe the same turn only.
            pass
        except (RuntimeError,subprocess.TimeoutExpired) as exc:
            if str(exc).startswith(MODE_ERRORS):
                raise
            if str(exc)!=UNCONFIRMED:
                raise RuntimeError("Delivery could not be verified. Check the Gemini chat before trying again.") from exc
        if progress:
            progress("wait")
        try:
            return self.wait_for_reply(current, tag, stopped)
        finally:
            self.close()

    def wait_for_reply(self, current, tag, stopped):
        """Read the response to an already-sent probe. Never resend the question."""
        limit = time.monotonic() + 100
        home = urlsplit(current["chat"]).path.rstrip("/")
        target = None
        while not stopped.wait(1.2) and time.monotonic() < limit:
            self._refresh_frame()
            try:
                screen = self.inspect()
            except Exception as exc:
                if transient_desktop_error(exc):
                    continue
                raise
            chat = screen["chat"]
            if self.blank(chat) and not target:
                continue
            if (screen.get("temporary") or urlsplit(chat).path.rstrip("/").rsplit("/",1)[0] != home
                    or (target and chat != target)):
                raise RuntimeError("The active Gemini chat changed during verification. No new chat was linked.")
            target = chat
            if screen.get("draft"):
                raise RuntimeError(TASK_DRAFT)
            if screen["busy"] and not screen.get("minimized"):
                continue
            if not screen["busy"] and not screen["last"]:
                continue
            try:
                msg = self.read(chat)
                if screen["busy"]:
                    if msg.get("chat")==chat and msg.get("busy"):
                        self.wake_reply(msg,PROBE+tag)
                    continue
            except Exception as exc:
                if transient_desktop_error(exc):
                    continue
                raise
            if msg.get("busy") or not msg["response"].strip() or not msg["question"].strip():
                continue
            if msg.get("draft"):
                raise RuntimeError(TASK_DRAFT)
            require_task(screen)
            if not probe_matches(screen,msg,tag):
                raise RuntimeError("Gemini did not return the matching test code. No new chat was linked.")
            return screen
        if stopped.is_set():
            return None
        raise RuntimeError("The connection test timed out. Check Gemini before trying again.")


class Codex:
    def __init__(self, workspace):
        self.workspace = str(Path(workspace).resolve())

    def call(self, action, *args, prompt="", model="", effort=""):
        if not CX.is_file() or not DELEGATE.is_file():
            raise RuntimeError("未找到 ~/.agents/skills 下的 cx 或 oil-delegate。")
        wrapped = model or effort or (ROOT/"release.json").is_file()
        route = [DISPATCH,action,model,effort] if action=="dispatch" and wrapped else [CX,action]
        return run_json([PYTHON, *route, "--workspace", self.workspace, *args],
                        prompt, timeout=None if action == "dispatch" else 30)

    def pull(self):
        return self.call("pull")

    def handoff(self):
        """Return a local draft only. Never include file lists, Git output or a session ID."""
        data = self.pull()
        if Path(data["workspace"]).resolve() != Path(self.workspace):
            raise RuntimeError("/cx 返回的项目与所选目录不一致。")
        parts = []
        for key, label, limit in (("goal","上次目标",320),("commander_note","项目批注",320),
                                  ("latest_summary","上次进展",1000)):
            value = (data.get(key) or "").strip()
            if value:
                parts.append(f"{label}  {value[:limit]}" + ("…" if len(value)>limit else ""))
        if not parts:
            raise RuntimeError("当前目录暂时没有 /cx 项目摘要。")
        return "\n".join(parts)

    def dispatch(self, mode, prompt, label, *, session=None, model="", effort=""):
        if mode not in {"read", "workspace-write"}:
            raise ValueError("不支持的执行权限。")
        if not Path(self.workspace).is_dir():
            raise RuntimeError("工作区已不可用，已停止。")
        # A GCX job starts its own thread. Only its own returned session can
        # continue the next step, regardless of the bridge's latest pointer.
        thread = () if session is None else ("--session", session) if session else ("--new-session",)
        data = self.call("dispatch", "--mode", mode, "--milestone", label, *thread, "--prompt", "-",
                         prompt=prompt,model=model,effort=effort)
        if session is not None and (not data.get("workspace")
                or Path(data["workspace"]).resolve()!=Path(self.workspace) or data.get("milestone")!=label):
            raise RuntimeError("/cx 返回的项目或任务编号不匹配。")
        if (data.get("exit_code") != 0 or data.get("mode") != mode
                or not isinstance(data.get("codex_response"), str)):
            raise RuntimeError("Codex 没有返回可验收的执行结果，请检查 /cx。")
        return data
