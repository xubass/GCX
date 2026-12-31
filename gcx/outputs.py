"""Local task results. A failed /cx exit does not roll back completed file writes."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import time

from .codex_model import session_model
from .previews import WRITE, project_file, result_rows
from .state import SOURCES


OPEN = frozenset("html htm png jpg jpeg webp gif bmp pdf txt md csv mp3 wav m4a mp4 mov webm ogg".split())
# Source files and archives have a folder action only. Never run code from a report.
SHOW = OPEN | set("svg json yaml yml toml css scss js ts jsx tsx vue py rs go cpp c h java sql xml "
                  "docx xlsx pptx zip rar 7z epub avif ico flac glb woff2 ttf".split())
EXT = r"\.(?:"+"|".join(sorted(SHOW,key=len,reverse=True))+r")"
ACTION = r"(?:保存为|生成|新建|创建|写入|更新)"
REF = re.compile(
    rf'''(?:^|\s)(?:[-*]\s*)?(?:保存路径|相对路径|输出路径|文件名|path|file|output)\s*[:：]\s*(.+?{EXT})\s*$'''
    rf'''|(?:['"‘“\x60]|\]\()((?:[^'"‘’“”\x60\r\n]|(?<=\w)'(?=\w)){{1,512}}?{EXT})(?=['"’”\x60)])'''
    rf'''|(?:(?:^|[\s：，、（(【\[])(?:(?:请帮我|请|帮我)?{ACTION})?|{ACTION})'''
    rf'''((?:[a-z]:[\\/][\w./\\ '()-]{{1,510}}?|[\w./\\'-]+){EXT})(?![\w/\\?#]|\.[\w])''', re.I|re.M)
MAX_FILES = 24


def relative(root, name):
    if not isinstance(name,str) or not name or len(name)>512:
        return ""
    name = name.replace("\\","/").removeprefix("./")
    if not name or name.startswith("//") or ".." in name.split("/"):
        return ""
    path = Path(name)
    if path.is_absolute():
        if not path.is_relative_to(root):
            return ""
        path = path.relative_to(root)
    if path.drive or path.root or ":" in path.as_posix():
        return ""
    return path.as_posix() if path.suffix[1:].lower() in SHOW else ""


def _writes(rows):
    """Pair each write dispatch with its outcome. An edit proposal is not a write."""
    goal = plan = ""
    start = None
    for event_id,at,_,author,text in rows:
        if not goal and author in SOURCES.values():
            goal = text
        if author in ("Gemini · 申请写入","Gemini · 项目修改"):
            plan = text
        if author=="系统" and WRITE.fullmatch(text):
            start = datetime.fromisoformat(at).timestamp()
        elif start is not None and (author in ("Codex","需检查") or
                                    (author=="系统" and text.startswith("已取消。"))):
            yield start,datetime.fromisoformat(at).timestamp(),goal,plan,event_id
            start = None


def _run(root,start,end,goal,plan):
    """Match oil-delegate's local run even if /cx never returned a session ID."""
    if not goal or not plan:
        return None
    home = Path(os.environ.get("OIL_DELEGATE_HOME") or Path.home()/".oil-delegate")
    expected = f"用户目标：{goal}\n本步骤：{plan}\n".replace("\r\n","\n")
    matches = []
    # Only consider launches close to the recorded dispatch, including minute rollover.
    prefixes = {datetime.fromtimestamp(t,timezone.utc).strftime("%Y%m%dT%H%M")
                for t in (start,start+60)}
    for prefix in prefixes:
        for directory in (home/"runs").glob(prefix+"*-*"):
            try:
                meta = json.loads((directory/"result.json").read_text("utf-8-sig"))
                if (meta.get("runner")!="codex" or meta.get("mode")!="workspace-write"
                        or Path(meta["workspace"])!=root):
                    continue
                begin = datetime.fromisoformat(meta["started_at"]).timestamp()
                finish = datetime.fromisoformat(meta["finished_at"]).timestamp()
                if not (start<=begin<=start+60 and begin<=finish<=end+1):
                    continue
                with (directory/"prompt.txt").open(encoding="utf-8-sig") as prompt:
                    if prompt.read(len(expected))==expected:
                        matches.append(directory/"events.jsonl")
            except (ValueError,TypeError,AttributeError,OSError,KeyError,OverflowError):
                continue
    return matches[0] if len(matches)==1 else None


def _read_prompt(run):
    try:
        if run:
            with run.with_name("prompt.txt").open(encoding="utf-8-sig") as f:
                prompt = f.read(16385)
                if len(prompt)<=16384:
                    return prompt
    except (OSError,ValueError):
        pass
    return ""


def original_prompt(workspace,goal,plan,started,ended):
    """Use the actual request for an older failed write, even after prompt edits."""
    try:
        return _read_prompt(_run(Path(workspace),datetime.fromisoformat(started).timestamp(),
                                 datetime.fromisoformat(ended).timestamp(),goal,plan))
    except (OSError,TypeError,ValueError,OverflowError):
        return ""


def _changes(root,run):
    if not run or run.stat().st_size>64*1024*1024:
        return
    with run.open("rb") as events:
        for line in events:
            if b'file_change' not in line[:512] or len(line)>1024*1024:
                continue
            try:
                record = json.loads(line)
                item = record.get("item",{})
                if (record.get("type")!="item.completed" or item.get("type")!="file_change"
                        or item.get("status")!="completed"):
                    continue
                for change in item.get("changes",[]):
                    name = relative(root,change.get("path"))
                    if name and change.get("kind") in ("add","update","delete"):
                        yield name,change["kind"]
            except (ValueError,AttributeError,TypeError):
                continue


def fingerprint(meta):
    return meta.st_dev,meta.st_ino,meta.st_size,meta.st_mtime_ns


def watch_targets(workspace,job):
    """Snapshot only declared names. A path in a plan alone proves nothing."""
    before = {}
    if job.get("mode")!="workspace-write":
        return before
    root = Path(workspace)
    for text in (job.get("request",""),job.get("goal","")):
        for match in REF.finditer(text):
            name = relative(root,match[match.lastindex])
            if not name or name in before:
                continue
            try:
                found = project_file(root,name)
                if found:
                    before[name] = fingerprint(found[1])
            except FileNotFoundError:
                before[name] = None
            except (OSError,ValueError,RuntimeError):
                continue
            if len(before)>=MAX_FILES:
                return before
    return before


def changed_targets(workspace,before):
    """A program run by Codex may write a file without a file_change event."""
    changes = []
    for name,previous in before.items():
        try:
            found = project_file(workspace,name)
            if found:
                current = fingerprint(found[1])
                if current!=previous:
                    changes.append([name,"add" if previous is None else "update",current])
        except (OSError,ValueError,RuntimeError):
            continue
    return changes


class LiveOutputs:
    """Observe the approved step's named files while /cx still owns its process."""
    def __init__(self, workspace, job, before):
        self.workspace, self.before = workspace, before
        self.job, self.step = job["job"], job["step"]
        self.future = None
        self.next_sample = self.revision = 0
        self.previous = {}
        self.files = []

    def poll(self, pool):
        # Only the console thread consumes samples. No disk I/O on that thread,
        # and no repeated syntax checks while a generator may be writing.
        if self.future is not None:
            if not self.future.done():
                return
            sample = [] if self.future.exception() else self.future.result()
            self.future = None
            # Two consecutive identical observations exclude empty placeholders
            # and hide a link again if a later edit starts changing the file.
            files = [dict(name=name,kind=kind,size=identity[2],identity=identity,
                          modified=identity[3]//1_000_000,
                          check="pending",open=Path(name).suffix[1:].lower() in OPEN)
                     for name,kind,identity in sample
                     if identity[2] and self.previous.get(name)==identity]
            self.previous = {name:identity for name,_,identity in sample}
            if files!=self.files:
                self.files = files
                self.revision += 1
            self.next_sample = time.monotonic()+1.5
        if time.monotonic()>=self.next_sample:
            self.future = pool.submit(changed_targets,self.workspace,self.before)


def public_result(result):
    """File identities stay inside the desktop controller."""
    return {**result,"files":[{k:v for k,v in f.items() if k!="identity"} for f in result["files"]]}


def task_files(store,job):
    root = Path(store.path)
    history = store.events(-1,with_models=True,job=job)
    rows = [row[:5] for row in history]
    writes = list(_writes(rows))
    snapshots = store.output_snapshots(job) if writes else {}
    changes = {}
    interrupted_model = None
    for start,end,goal,plan,event_id in writes:
        try:
            run = _run(root,start,end,goal,plan)
            # After the next job starts, only history identifies an interrupted
            # step. Never use the active project's model for an older task.
            if (run and event_id==rows[-1][0] and not history[-1][5]
                    and rows[-1][3]=="需检查" and rows[-1][4].startswith("/cx 调用失败")):
                interrupted_model = session_model(str(root),prompt=_read_prompt(run),
                    started=datetime.fromtimestamp(start,timezone.utc).isoformat(),ended=rows[-1][1])
            for name,kind in _changes(root,run):
                key = os.path.normcase(name)
                if kind=="update" and key in changes and changes[key][1]=="add":
                    kind = "add"
                changes[key] = (name,kind,start,end,None)
        except OSError:
            pass
        for name,kind,identity in snapshots.get(event_id,[]):
            if not relative(root,name):
                continue
            key = os.path.normcase(name)
            if key in changes and changes[key][1]=="add":
                kind = "add"
            changes[key] = (name,kind,start,end,tuple(identity))
    # Reports can also describe files created by a program rather than apply_patch.
    for _,_,_,author,text in result_rows(rows,job):
        if author not in ("Codex","Gemini · 结论","人工摘要"):
            continue
        for match in REF.finditer(text):
            name = relative(root,match[match.lastindex])
            if name:
                changes.setdefault(os.path.normcase(name),(name,"reference",0,0,None))
    files = []
    for name,kind,start,end,saved in changes.values():
        if len(files)>=MAX_FILES:
            break
        if kind=="delete":
            continue
        try:
            resolved = project_file(root,name)
            if not resolved:
                continue
            path,meta = resolved
        except FileNotFoundError:
            if kind!="reference":
                files.append(dict(name=name,kind=kind,check="missing",size=0,open=False))
            continue
        except (ValueError,OSError,RuntimeError):
            continue
        if saved:
            if fingerprint(meta)!=saved:
                kind = "changed"
        elif kind=="reference":
            if any(begin<=meta.st_mtime<finish+1 for begin,finish,*_ in writes):
                kind = "reported"
        elif not start<=meta.st_mtime<end+1:
            kind = "changed"
        check = kind if kind in ("changed","reference") else "exists" if meta.st_size else "empty"
        files.append(dict(name=name,kind=kind,check=check,size=meta.st_size,
                          open=path.suffix[1:].lower() in OPEN and check not in ("empty","changed"),
                          identity=fingerprint(meta)))
    generated = [f for f in files if f["kind"]!="reference"]
    reviewed = bool(generated and writes and rows[-1][3]=="Gemini · 结论"
                    and any(r[3] in ("Codex","人工摘要") for r in rows))
    if not generated and writes and rows[-1][3]=="需检查" and rows[-1][4].startswith("/cx 调用失败"):
        status = "failed"
    elif not generated:
        status = "reference"
    elif any(f["check"] in ("missing","empty","changed") for f in generated):
        status = "attention"
    elif reviewed:
        status = "reviewed"
    else:
        status = "written"
    result = dict(files=files,status=status,reviewed=reviewed)
    if interrupted_model:
        result["interruptedModel"] = interrupted_model
    return result


def open_output(workspace,item,folder):
    """Resolve again on click. Only a cached controller item can supply a path."""
    try:
        found = project_file(workspace,item["name"])
        if not found or fingerprint(found[1])!=item.get("identity"):
            return "stale"
        path = found[0]
        if folder:
            os.startfile(str(path.parent))
        elif item["open"] and path.suffix[1:].lower() in OPEN:
            os.startfile(str(path),"open")
        else:
            return "blocked"
    except (FileNotFoundError,ValueError,RuntimeError):
        return "stale"
    except OSError:
        return "failed"
    return "opened"
