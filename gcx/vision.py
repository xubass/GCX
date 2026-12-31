"""Explicitly selected task images. No clipboard access, desktop capture or URL fetching."""
from __future__ import annotations

import base64
import io
from pathlib import Path
import re
import secrets
import stat
import subprocess
import tempfile

from . import viewports
from .previews import MAX_BYTES, local_image, project_file


MAX_PICTURES = 4
INVALID = "Choose up to four PNG, JPEG or WebP images under 16 MiB in total."
STALE = "The preview changed. Reopen the image and try again."
VISUAL_LABEL = re.compile(
    r"^[ \t]*(?:[-*][ \t]*)?(保存路径|相对路径|输出路径|页面入口|截图|path|file|output|"
    r"(?:电脑|桌面|手机|移动)端?(?:入口|截图))[ \t]*[:：][ \t]*(`?)([^\r\n`]{1,512}\.(?:html?|png|webp|jpe?g))\2"
    r"[ \t]*(?:[（(][ \t]*[\d,]+[ \t]*(?:字节|bytes?)[ \t]*[）)])?[ \t]*\r?$",
    re.M | re.I)
VIEW_LABELS = {key: f"{viewports.NAMES[key]} · {w} × {h}" for key,(w,h) in viewports.SIZES.items()}
DEVICE_PREFIX = {"电脑":"desktop", "桌面":"desktop", "手机":"mobile", "移动":"mobile"}


def decode(value):
    if not isinstance(value, str) or not re.match(r"^data:image/(?:png|jpeg|webp);base64,", value):
        raise ValueError(INVALID)
    try:
        return base64.b64decode(value.split(",",1)[1],validate=True)
    except ValueError:
        raise ValueError(INVALID) from None


def normalize(data):
    """Share a bounded, single-frame copy without EXIF, embedded text or original filenames."""
    from PIL import Image, ImageOps
    try:
        if not 0 < len(data) <= MAX_BYTES:
            raise ValueError(INVALID)
        with Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP")) as im:
            if im.width * im.height > 32_000_000 or getattr(im, "is_animated", False):
                raise ValueError(INVALID)
            im.thumbnail((1920,1920),Image.Resampling.LANCZOS)
            picture = ImageOps.exif_transpose(im).convert("RGBA")
            flat = Image.new("RGB", picture.size, "white")
            flat.paste(picture, mask=picture.getchannel("A"))
            stream = io.BytesIO()
            flat.save(stream, "JPEG", quality=90)
            return stream.getvalue()
    except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
        raise ValueError(INVALID) from None


def references(values):
    if not isinstance(values, list) or len(values)>MAX_PICTURES:
        raise ValueError(INVALID)
    total = 0
    pictures = []
    for value in values:
        data = decode(value)
        total += len(data)
        if total > MAX_BYTES:
            raise ValueError(INVALID)
        pictures.append(normalize(data))
    return pictures


def batch(s, pictures, labels):
    token = secrets.token_hex(16)
    s["_batch"] = token, pictures
    return dict(batch=token, positions=list(range(len(pictures))), labels=labels)


def capture(root, name, mode):
    """Dedicated WebView2 with no GCX bridge, a fresh profile and local-only resources."""
    from .shell import build_shell
    from .adapters import NO_WINDOW
    if mode not in ("desktop", "mobile", "both"):
        raise ValueError("Invalid capture mode")
    host = build_shell()
    with tempfile.TemporaryDirectory(prefix="gcx-snapshot-", ignore_cleanup_errors=True) as profile:
        result = subprocess.run([host,"--snapshot",root,name,profile,mode], creationflags=NO_WINDOW,
                                timeout=32, capture_output=True, stdin=subprocess.DEVNULL)
        frames = result.stdout.splitlines()
        if result.returncode or len(frames)!=len(viewports.VIEWS[mode]):
            raise ValueError("Snapshot unavailable")
        return [normalize(base64.b64decode(line,validate=True)) for line in frames]


def collect(root, report, target="auto"):
    """Only consider explicitly labelled products, never arbitrary paths mentioned in prose."""
    viewports.validate(target)
    if target=="auto":
        target = viewports.declared(report)
    images, seen, pages, shots = [], set(), {}, {}
    # A receipt may list both an inventory and explicit screenshot/entry labels.
    # Resolve the latter first so one file can never bypass a device filter.
    entries = VISUAL_LABEL.findall(report)[:24]
    entries.sort(key=lambda item: (item[0][:2] not in DEVICE_PREFIX, item[0]!="页面入口"))
    for label, _, name in entries:
        name = name.strip().replace("\\","/").removeprefix("./")
        device = DEVICE_PREFIX.get(label[:2])
        try:
            file = project_file(root,name)
            if not file or file[1].st_nlink != 1:
                continue
            if name.lower().endswith((".html",".htm")):
                if not label.endswith("截图") and (device or name.casefold() not in seen):
                    pages.setdefault(device, name)
                    seen.add(name.casefold())
                continue
            if label.endswith("入口") or name.casefold() in seen:
                continue
            seen.add(name.casefold())
            if device and (device in shots or target!="auto" and device not in viewports.VIEWS[target]):
                continue
            if not device and (len(images)>=MAX_PICTURES or target=="images" and label=="截图"):
                continue
            item = local_image(root,name,MAX_BYTES)
            if item:
                data = normalize(decode(item["src"]))
                if device:
                    shots.setdefault(device, data)
                else:
                    images.append((data, name))
        except (OSError,ValueError,RuntimeError):
            continue
    if target=="auto":
        specified = set(shots) | (set(pages) - {None})
        if specified:
            target = "both" if len(specified)==2 else next(iter(specified))
        elif None in pages:
            target = viewports.detect(root, pages[None])
        else:
            target = "images"
    views = viewports.VIEWS[target]
    # A supplied Codex screenshot is already a view. Do not render it a second
    # time, and never resize a device-specific entry as a substitute for another.
    jobs = {}
    for key in views:
        page = pages.get(key, pages.get(None))
        if key not in shots and page:
            jobs.setdefault(page, []).append(key)
    note = ""
    labels = dict(viewports.NAMES)
    for page, keys in jobs.items():
        try:
            frames = capture(root, page, "both" if len(keys)==2 else keys[0])
            for key, frame in zip(keys, frames):
                shots[key] = frame
                labels[key] = VIEW_LABELS[key]
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            note = "Could not capture the page. Add screenshots or continue without them."
    if not note and any(k not in shots for k in views):
        note = "A requested view is missing. Add a screenshot or review only the available views."
    items = ([(shots[k],labels[k]) for k in views if k in shots] + images)[:MAX_PICTURES]
    return [data for data,_ in items], [label for _,label in items], note


def import_asset(root, item):
    """Save exactly one retrieved chat image with a generated, non-overwriting name."""
    name = item["name"]
    if not re.fullmatch(r"Gemini-\d+-\d+\.(jpg|png|webp)",name):
        raise ValueError(STALE)
    data = decode(item["src"])
    root = Path(root)
    if str(root).startswith(("\\\\","//")) or root.resolve(strict=True)!=root or not 0<len(data)<=MAX_BYTES:
        raise ValueError(STALE)
    folder = root
    for component in ("assets","gemini"):
        folder = folder / component
        folder.mkdir(exist_ok=True)
        meta = folder.lstat()
        if (not stat.S_ISDIR(meta.st_mode) or folder.resolve(strict=True)!=folder
                or getattr(meta,"st_file_attributes",0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise ValueError(STALE)
    dest = folder/name
    with dest.open("xb") as stream:
        stream.write(data)
    return dest.relative_to(root).as_posix()
