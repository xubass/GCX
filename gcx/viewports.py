"""Select the views to capture without starting a browser or probing other projects."""
from __future__ import annotations

from html.parser import HTMLParser
import os
import posixpath
import re

from .previews import project_file


MODES = {"auto": "按本次交付判断", "desktop": "仅电脑端", "mobile": "仅手机端",
         "both": "电脑端和手机端", "images": "仅成品图片，不截取页面"}
SIZES = {"desktop": (1440, 900), "mobile": (390, 844)}
NAMES = {"desktop": "电脑端", "mobile": "手机端"}
VIEWS = {"desktop": ("desktop",), "mobile": ("mobile",), "both": ("desktop", "mobile"), "images": ()}
DECLARED = {"电脑端": "desktop", "桌面端": "desktop", "PC": "desktop", "手机端": "mobile",
            "移动端": "mobile", "双端": "both", "仅图片": "images", "无界面": "images"}


def validate(value):
    if not isinstance(value, str) or value not in MODES:
        raise ValueError("Unknown screenshot target.")
    return value


_ENDPOINT = re.compile(
    r"(?P<desktop>电脑(?:端|版|网页|视图|截图|浏览器|(?=[，。、和与或及\s]|$))|桌面(?:端|版|应用|软件|网页|视图|截图)|大屏|"
    r"(?<![a-z0-9])(?:pc|desktop)(?![a-z0-9]))|"
    r"(?P<mobile>手机(?:端|版|网页|页面|视图|样式|截图|浏览器|(?=[，。、和与或及\s]|$))|移动(?:端|版|网页|视图)|小程序|"
    r"(?<![a-z0-9])(?:mobile|phone|android|iphone|ios|h5)(?![a-z0-9]))|"
    r"(?P<both>响应式|双端|两端|(?<![a-z])responsive(?![a-z]))", re.I)
_NEGATIVE = re.compile(r"(?:不(?:用|必|要|需要|做|支持|适配|考虑|验收)|无需|排除|跳过|\bwithout|\bno|\bnot)"
                       r"\s*(?:做|开发|适配|验收|截取|看|检查|处理|考虑|管|支持)?\s*$", re.I)
_SKIP = re.compile(r"\s*(?:不用|不做|不改|不动|不要|不需要|不验收|无需|跳过|保持不变)")
_ONLY = re.compile(r"(?:只|仅|仅需|只需|only)\s*(?:做|改|适配|验收|截取|看|检查|处理|支持|针对)?\s*$", re.I)


def requested(state):
    """User choices take precedence over Codex's report and page heuristics."""
    choice = validate(state.get("visual_target", "auto"))
    if choice != "auto":
        return choice
    for text in reversed([state.get("goal", ""), *state.get("instructions", [])]):
        if re.search(r"不(?:用|要|需要)?截图|无需截图|仅(?:看|验收)?成品图|只(?:做|改)后端|纯后端|无界面", text):
            return "images"
        wanted, excluded = set(), set()
        single = False
        responsive = False
        for match in _ENDPOINT.finditer(text):
            prefix = text[max(0, match.start()-18):match.start()]
            mode = match.lastgroup
            if mode=="both":
                responsive = not _NEGATIVE.search(prefix)
            elif _NEGATIVE.search(prefix) or _SKIP.match(text, match.end()):
                excluded.add(mode)
            else:
                wanted.add(mode)
                if _ONLY.search(prefix) or re.match(r"[- ]?only\b", text[match.end():], re.I):
                    single = True
        if responsive and not single:
            wanted.update(SIZES)
        if wanted or excluded:
            views = (wanted or set(SIZES)) - excluded
            return "both" if len(views)==2 else next(iter(views), "images")
    return "auto"


def declared(report):
    modes = {DECLARED[m] for m in re.findall(
        r"^[ \t]*(?:[-*][ \t]*)?验收视图[ \t]*[:：][ \t]*(\S+)[ \t]*\r?$", report, re.M)
        if m in DECLARED}
    return modes.pop() if len(modes)==1 else "auto"


# A viewport meta tag is also found in fixed desktop templates. Look for a width
# breakpoint between the two actual capture sizes, never print or theme rules alone.
_WIDTH = re.compile(r"(?:\b(?:min-|max-)?width\s*(?::|[<>]=?)\s*(\d+(?:\.\d+)?)(px|r?em)"
                    r"|(\d+(?:\.\d+)?)(px|r?em)\s*[<>]=?\s*width\b)", re.I)


def _breakpoint(query):
    for part in query.split(","):
        if re.search(r"\bprint\b", part, re.I):
            continue
        for value, unit, reverse, other in _WIDTH.findall(part):
            width = float(value or reverse) * (1 if (unit or other).lower()=="px" else 16)
            if SIZES["mobile"][0] <= width <= SIZES["desktop"][0]:
                return True
    return False


def _responsive(css):
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    return any(_breakpoint(q) for q in re.findall(r"@media\s*([^{};]{1,512})\{", css, re.I))


class _Markup(HTMLParser):
    def __init__(self):
        super().__init__()
        self.styles = []
        self.responsive = False
        self.in_style = False

    def handle_starttag(self, tag, attrs):
        if tag not in ("link", "style", "source"):
            return
        values = dict(attrs)
        if tag=="link" and "stylesheet" not in (values.get("rel") or "").lower().split():
            return
        media = values.get("media") or ""
        if re.fullmatch(r"\s*print\s*", media, re.I):
            return
        self.in_style = tag=="style"
        self.responsive |= _breakpoint(media)
        if tag=="link" and len(self.styles)<8:
            self.styles.append(values.get("href") or "")

    def handle_data(self, data):
        if self.in_style:
            self.responsive |= _responsive(data)

    def handle_endtag(self, tag):
        if tag=="style":
            self.in_style = False


def _text(root, name):
    # Limit inspection to regular local files, with the same link guards as previews.
    try:
        file = project_file(root, name)
        if file and file[1].st_nlink==1:
            with file[0].open("rb") as stream:
                if os.path.samestat(file[1], os.fstat(stream.fileno())):
                    return stream.read(512 * 1024).decode("utf-8", "replace")
    except (OSError, ValueError, RuntimeError):
        pass
    return ""


def detect(root, page):
    """Return one fixed view by default. Never infer another native app or URL."""
    parts = re.split(r"[/._-]", page.lower().rsplit(".",1)[0])
    for part in reversed(parts):
        if part in ("mobile", "phone", "h5", "m", "手机端", "移动端"):
            return "mobile"
        if part in ("desktop", "pc", "电脑端", "桌面端"):
            return "desktop"
    markup = _Markup()
    try:
        markup.feed(_text(root, page))
        markup.close()
    except (ValueError, AssertionError):
        return "desktop"
    if markup.responsive:
        return "both"
    for href in markup.styles:
        href = re.split(r"[?#]", href, 1)[0]
        if not href.lower().endswith(".css") or href.startswith("//") or ":" in href or "\\" in href:
            continue
        name = posixpath.normpath(posixpath.join(posixpath.dirname(page), href)).lstrip("/")
        if _responsive(_text(root, name)):
            return "both"
    return "desktop"
