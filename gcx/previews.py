"""Resolve local image references from a project's own saved output, never WebView paths."""
from __future__ import annotations

import base64
import os
from pathlib import Path, PureWindowsPath
import re
import stat


# Previews travel once over the private controller pipe, never in task state or model input.
MAX_BYTES = 16 * 1024 * 1024
MAX_IMAGES = 6
READ = re.compile(r"第 \d+ 步已交给 /cx · read")
WRITE = re.compile(r"第 \d+ 步已交给 /cx · workspace-write")
EXT = r"\.(?:png|jpe?g|gif|webp)"
REFERENCE = re.compile(
    rf'''(?:[`"'<“‘]|\]\()(?P<quoted>[^`"'<>“”‘’\r\n]{{1,512}}?{EXT})(?=[`"'>”’)])'''
    rf'''|(?:^|[\s：，、（(【\[])((?:\.[\\/])?[\w.-]+(?:[\\/][\w.-]+)*{EXT})(?![\w/\\?#]|\.[\w])''',
    re.I | re.M)
LABEL = re.compile(rf"^(?:[-*]\s*)?(?:保存路径|相对路径|输出路径|文件名|path|file|output)\s*[:：]\s*(.+?{EXT})\s*$",
                   re.I | re.M)


def result_rows(rows, job):
    """Keep inventory from a read step out of a subsequent write's results."""
    rows = [row for row in rows if row[2]==job]
    mixed = any(who=="系统" and WRITE.fullmatch(text) for _,_,_,who,text in rows)
    reading = False
    for row in rows:
        who, text = row[3:5]
        if mixed and who=="系统":
            if READ.fullmatch(text):
                reading = True
            elif WRITE.fullmatch(text):
                reading = False
        if reading and who in ("Codex","人工摘要"):
            continue
        yield row


def references(rows, job):
    seen = set()
    for _, _, _, author, message in result_rows(rows,job):
        if author not in {"Codex", "Gemini · 结论"}:
            continue
        for pattern in (LABEL, REFERENCE):
            for match in pattern.finditer(message):
                name = match[match.lastindex].replace("\\","/")
                if name.startswith("./"):
                    name = name[2:]
                if not name or len(name)>512 or name.casefold() in seen:
                    continue
                seen.add(name.casefold())
                yield name
                if len(seen)>=32:
                    return


def project_file(root, name):
    # Reject network/drive paths, device names, alternate streams and links
    # before opening anything. Check each component before descending into it.
    root = Path(root)
    if (not name or len(name)>512 or str(root).startswith(("\\\\","//"))
            or re.search(r'[\x00-\x1f:<>"?*|\u202a-\u202e\u2066-\u2069]',name)):
        return None
    path = root
    for part in name.split("/"):
        if (not part or part.startswith(".") or part.endswith((" ",".")) or "\\" in part
                or "\0" in part or (os.path.isreserved(part) if hasattr(os.path,"isreserved")
                                    else PureWindowsPath(part).is_reserved())):
            return None
        path /= part
        meta = path.lstat()
        if (stat.S_ISLNK(meta.st_mode) or
                getattr(meta,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            return None
    if not stat.S_ISREG(meta.st_mode) or not path.resolve(strict=True).is_relative_to(root):
        return None
    return path,meta


def local_image(root, name, remaining):
    if remaining<=0:
        return None
    file = project_file(root,name)
    if not file:
        return None
    path,meta = file
    if not 0<meta.st_size<=remaining:
        return None
    with path.open("rb") as stream:
        if not os.path.samestat(meta,os.fstat(stream.fileno())):
            return None
        data = stream.read(meta.st_size+1)
    if len(data)!=meta.st_size:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        kind = "png"
    elif data.startswith(b"\xff\xd8\xff"):
        kind = "jpeg"
    elif data.startswith((b"GIF87a",b"GIF89a")):
        kind = "gif"
    elif data.startswith(b"RIFF") and data[8:12]==b"WEBP":
        kind = "webp"
    else:
        return None
    return dict(name=name, size=len(data),
                src=f"data:image/{kind};base64,"+base64.b64encode(data).decode("ascii"))


def task_images(store, job, focus=0):
    result = []
    if job.startswith("chat-"):
        for event,position,kind,data in store.chat_images(job,focus,MAX_IMAGES,MAX_BYTES):
            if kind not in {"png","jpeg","webp"}:
                continue
            suffix="jpg" if kind=="jpeg" else kind
            result.append(dict(event=event,name=f"Gemini-{event}-{position+1}.{suffix}",
                size=len(data),src=f"data:image/{kind};base64,"+base64.b64encode(data).decode("ascii")))
        return result
    remaining = MAX_BYTES
    for name in references(store.events(-1,job=job),job):
        try:
            item = local_image(store.path,name,remaining)
        except (OSError,ValueError,RuntimeError):
            continue
        if item:
            result.append(item)
            remaining -= item["size"]
            if len(result)==MAX_IMAGES or not remaining:
                break
    return result
