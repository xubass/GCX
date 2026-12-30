"""Import a Gemini image exported by the desktop client, never a path in model text."""
from __future__ import annotations

import io
import os
from pathlib import Path
import re
import time

from .previews import MAX_BYTES, MAX_IMAGES, project_file


EXPORT_FAILED = "Gemini created an image, but GCX could not retrieve it. Keep the original chat open and read the reply again."
# Export starts only after a confirmed reply. Cancelling it must leave the
# same read-only recovery path as cancelling a re-read, never a new send.
READ_STOPPED = "Reading stopped."
SUGGESTIONS = re.compile(r"(?:^|\n)\s*(?:你也可以|您还可以|你還可以|You can also)\s*[:：]\s*$",re.I)


def awaiting_image_card(response):
    return bool(SUGGESTIONS.fullmatch(response) or
                SUGGESTIONS.sub("",response).strip() in
                {"你的图片已准备就绪。","您的图片已准备就绪。","Your image is ready."})


# Some Windows builds emit a complete JPEG under a UUID until the user
# confirms a destination. Never rename, remove or overwrite that download.
EXPORTED = re.compile(
    r"(?:[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}\.tmp|"
    r"Gemini[ _-]Generated[ _-]Image[ _-][\w ()-]{1,160}\.(?:jpg|jpeg|png|webp))", re.I)


def downloads():
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key) as reg:
        raw = winreg.QueryValueEx(reg,"{374DE290-123F-4565-9164-39C4925E467B}")[0]
    folder = Path(os.path.expandvars(raw))
    if (not folder.is_absolute() or str(folder).startswith("\\\\") or
            folder.resolve(strict=True)!=folder or not folder.is_dir()):
        raise ValueError("Expected a local download folder")
    return folder


def validate_image(data, width, height):
    from PIL import Image
    if not 0<len(data)<=MAX_BYTES or min(width,height)<48:
        raise ValueError("Invalid image size")
    with Image.open(io.BytesIO(data),formats=("JPEG","PNG","WEBP")) as image:
        w,h=image.size
        if (min(w,h)<48 or w*h>40_000_000 or
                abs(w*height-h*width)>max(w,h)*3):
            raise ValueError("Image does not match its Gemini card")
        image.load()
        return image.format.lower(),data


def candidates(folder):
    return {p.name for p in folder.iterdir() if EXPORTED.fullmatch(p.name)}


def wait_image(folder, before, started, box, remaining, stopped, timeout=20):
    deadline=time.monotonic()+timeout
    stable=None
    while not stopped.wait(.25) and time.monotonic()<deadline:
        new=candidates(folder)-before
        if len(new)>1:
            raise ValueError("Ambiguous export")
        if not new:
            stable=None
            continue
        try:
            file=project_file(folder,next(iter(new)))
            if not file:
                raise ValueError("Invalid export")
            path,meta=file
            created=getattr(meta,"st_birthtime_ns",meta.st_ctime_ns)
            if created<started-100_000_000 or meta.st_nlink!=1 or meta.st_size>remaining:
                raise ValueError("Unexpected export")
            sample=(path,meta.st_ino,meta.st_size,meta.st_mtime_ns)
            if stable!=sample or not meta.st_size:
                stable=sample
                continue
            with path.open("rb") as stream:
                if not os.path.samestat(meta,os.fstat(stream.fileno())):
                    raise ValueError("Export changed")
                data=stream.read(meta.st_size+1)
                end=os.fstat(stream.fileno())
            if len(data)!=meta.st_size or end.st_mtime_ns!=meta.st_mtime_ns:
                continue
            return validate_image(data,box["width"],box["height"])
        except OSError:
            # The client can still be flushing the image or changing its name.
            stable=None
    if stopped.is_set():
        raise RuntimeError(READ_STOPPED)
    raise RuntimeError(EXPORT_FAILED)


def verify_reply(desktop,msg):
    current=desktop.read(msg["chat"])
    if (current["busy"] or current.get("temporary") or
            any(current.get(k)!=msg.get(k) for k in
                ("chat","last","queryId","previousId","question","taskMode","imageCount"))):
        raise RuntimeError(EXPORT_FAILED)


def collect_images(desktop,msg,stopped):
    """Only called after two matching completed reads of the same question."""
    count=msg["imageCount"]
    if (type(count) is not int or not 1<=count<=MAX_IMAGES or not msg.get("queryId") or
            msg.get("taskMode") is not False or msg.get("temporary") or msg.get("busy") or
            (not msg.get("previousId") and msg.get("hasPrevious") is not False)):
        raise RuntimeError(EXPORT_FAILED)
    result=[]
    remaining=MAX_BYTES
    try:
        folder=downloads()
        for index in range(count):
            for attempt in range(2):
                before=candidates(folder)
                if stopped.is_set():
                    raise RuntimeError(READ_STOPPED)
                started=time.time_ns()
                box=desktop.call("export_image",chat=msg["chat"],after=msg["last"],
                                 previousId=msg.get("previousId",""),queryId=msg["queryId"],
                                 body=msg["question"],plain=True,imageIndex=index)
                if box.get("downloaded") is True:
                    # Do not accept a file created while waiting for the menu.
                    started=max(started,box.get("invokedMs",0)*1_000_000)
                    break
                # A missing or disabled control can finish rendering after restore.
                # Never repeat a click, even when its outcome is unknown.
                if attempt or box.get("downloaded") is not False or box.get("retryable") is not True:
                    raise RuntimeError(EXPORT_FAILED)
                if stopped.is_set():
                    raise RuntimeError(READ_STOPPED)
                desktop._refresh_frame(initial=True)
                if stopped.wait(.65):
                    raise RuntimeError(READ_STOPPED)
                verify_reply(desktop,msg)
            kind,data=wait_image(folder,before,started,box,remaining,stopped)
            if stopped.is_set():
                raise RuntimeError(READ_STOPPED)
            verify_reply(desktop,msg)
            if stopped.is_set():
                raise RuntimeError(READ_STOPPED)
            result.append((kind,data))
            remaining-=len(data)
    except Exception as exc:
        if stopped.is_set():
            raise RuntimeError(READ_STOPPED) from exc
        raise RuntimeError(EXPORT_FAILED) from exc
    return result
