"""Limit what crosses from local execution into the conversation."""
from __future__ import annotations

import re

# These are filters for common accidental disclosures, not a general secret detector.
PRIVATE = re.compile(
    r"(?i)-----BEGIN [^\n-]*PRIVATE KEY|(?:sk-|gh[pousr]_|github_pat_|AIza|AKIA)[\w-]{12,}"
    r"|(?:password|passwd|api[_-]?key|access[_-]?token|authorization|cookie|secret|密码|密钥)\s*[:=：]"
    r"|bearer\s+\S+|\b[A-Z]:[\\/]|[\w.+-]+@[\w.-]+\.[a-z]{2,}|https?://[^/\s]+:[^/\s]+@")

# Only a complete, one-line tool version is safe to unwrap. Never remove
# arbitrary Markdown fences and then assume the contents are safe to send.
VERSION_NUMBER = r"[0-9]{1,6}(?:\.[0-9]{1,6}){2,3}(?:-(?:alpha|beta|rc)(?:\.[0-9]{1,6}){0,3})?"
VERSION_LINE = rf"codex-cli[ \t]+{VERSION_NUMBER}"
FENCED_VERSION = re.compile(
    r"^[ \t]*\x60{3}(?:text|plaintext|console)?[ \t]*\n"
    rf"[ \t]*({VERSION_LINE})[ \t]*\n[ \t]*\x60{{3}}[ \t]*$", re.MULTILINE)
FENCE = re.compile(r"\x60{3}|^[ \t]*~{3}", re.MULTILINE)
LIMIT = 1200

EMPTY = "执行报告为空。请在 /cx 核对结果，再填写可分享的摘要。"
LONG = "执行报告过长或被截断。请在 /cx 核对结果，再填写可分享的摘要。"
SENSITIVE = "执行报告可能含敏感信息，未发送给 Gemini。请去掉敏感内容后填写摘要。"
CODE = "执行报告包含代码块，未发送给 Gemini。请核对结果后填写纯文字摘要。"
STATUS = "Codex 已执行，报告等待人工核对。请填写可分享的结果摘要，查询进度不会重复执行。"

# A follow-up about progress is not a manually checked result.
PROGRESS = re.compile(
    r"(?:请问|现在|已经|怎么)?\s*(?:有|出|收到|拿到|看到|返回|好|查到|完成|执行完|"
    r"运行完|结束|输出|发出|发送|显示|处理完|查完|进度|状态|结果|回执|报告)"
    r"(?:了|完|到|出|来|结果|输出|回答|回复|报告|回执|进度|没有|没|吗|么|呢|嘛|啊|怎么样|如何|在哪[里儿]?){0,6}"
    r"|status|progress|done|(?:any\s+)?(?:updates?|results?|output)|is it done", re.I)


def is_progress(text):
    text = text.strip(" \r\n\t?？!！.。…")
    return not text or bool(PROGRESS.fullmatch(text))


def prepare_report(text, truncated=False):
    """Return shareable text or a reason. Never include rejected bytes in errors."""
    text = text.strip().replace("\r\n", "\n").replace("\r", "\n")
    if truncated or len(text) > LIMIT:
        return "", LONG
    if not text:
        return "", EMPTY
    if "\0" in text or PRIVATE.search(text):
        return "", SENSITIVE
    text = FENCED_VERSION.sub(r"\1", text)
    if FENCE.search(text):
        return "", CODE
    return text, ""
