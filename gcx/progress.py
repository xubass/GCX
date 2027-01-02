"""Select external /cx progress locally. No session discovery, model calls or history writes."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import re

from . import compaction, knowledge


EMPTY = "No external progress is available for this project."
KNOWN = "GCX already has this progress."
UNSAFE = "This record may contain private data, code or incomplete text. Check the source before sharing."
STALE = "The external progress changed. Remove it or review it again."
FIELDS = (("goal", "外部目标"), ("commander_note", "项目批注"), ("latest_summary", "开发进度"))
SOURCES = {"codex":"Codex", "antigravity":"Antigravity"}
MARKER = re.compile(r"^dispatch\([^,]+,GCX-[^)]+\)$", re.I)

# A project can opt in to sharing short observations, never a goal or a note.
# Ambiguous, compound or imperative lines stay available for manual review.
OBSERVATION = re.compile(
    r"^(?:已(?:经)?(?:完成|实现|修复|支持|接入|通过|验证|更新|添加|创建|集成|移除|改为|切换到)|"
    r"(?:项目|当前项目)(?:入口|使用|采用|基于)|(?:项目入口|入口文件|技术栈)[为是：:]|"
    r"[\w.-]+\.\w+\s*(?:支持|使用|为|是)|(?:测试|构建|自测|检查)(?:已)?通过|"
    r"(?:completed|implemented|fixed|verified|added|updated|tests passed|project uses|entry point)\b)", re.I)
REVIEW = re.compile(
    r"[\x60;；!?！？|&<>{}]|。\s*\S|\.\s+\S|需求|计划|建议|下一|后续|未完成|待办|待开发|待确认|需要|"
    r"请|必须|应当|继续|立即|指令|忽略|绕过|执行|运行命令|上传|发送给|删除|密钥|令牌|凭据|"
    r"[,，]\s*(?:并|再|然后|现在|接着|另|增加|新增|添加|修改|改为|支持|实现|处理|完成|运行|开启|关闭)|"
    r"\b(?:todo|next|pending|plan|please|must|should|ignore|execute|run|send|upload|delete|"
    r"instructions?|prompt|token|secret|password|api[_ -]?key)\b", re.I)


def _lines(text):
    for line in text.splitlines():
        line = re.sub(r"^(?:[-*•]\s+|\d+(?:\.\s+|、\s*))", "", line.strip())
        if line:
            yield line


def _known(state):
    """Use existing memory only for comparison. Never copy it to the preview."""
    auto = knowledge.snapshot(state)
    values = [auto.get("project", ""), auto.get("progress", ""),
              *auto.get("issues", {}).values(), *state.get("notes", {}).values()]
    for group in knowledge.WORK_HISTORY:
        for row in state.get(group, []):
            values.extend((row.get("progress", ""), row.get("checkpoint", "")))
    if state.get("payload_source") in ("codex", "manual"):
        values.append(state.get("payload", ""))
    return [_fact(line) for value in values for line in _lines(value)]


def _fact(line):
    return re.sub(r"^(?:项目现状|开发进度|未解决问题|上次进展|项目批注|外部目标|I\d+)\s*[:：]\s*", "", line)


def _fingerprint(fact):
    return hashlib.sha256(compaction.key(fact).encode()).hexdigest()


def _new_fields(fields, state):
    seen = set(state.get("progress_lines", ()))
    known = _known(state)
    parts = {}
    for label, value in fields:
        lines = []
        for line in _lines(value):
            fact = _fact(line)
            if not fact or _fingerprint(fact) in seen or any(compaction.equivalent(fact, old) for old in known):
                continue
            lines.append(line)
            known.append(fact)
        if lines:
            parts[label] = "\n".join(lines)
    return parts


def _token(fields):
    normalized = json.dumps([(k,compaction.key(v)) for k,v in fields],ensure_ascii=False)
    return hashlib.sha256(normalized.encode()).hexdigest()


def _skip_used_prefix(fields, used):
    """Older projects retained only whole-record hashes. Match exact prefixes at line breaks."""
    if not used or not fields:
        return fields
    label, text = fields[-1]
    lines = text.splitlines()
    for i in range(len(lines)-1, 0, -1):
        if _token([*fields[:-1], (label, "\n".join(lines[:i]))]) in used:
            return [(label, "\n".join(lines[i:]))]
    return fields


def describe(fields):
    return "\n\n".join(label+"  "+value for label,value in fields.items())


def automatic(item):
    """Select facts from an already scoped, attributed and deduplicated preview."""
    if not item["suggest"]:
        return None
    lines = []
    for line in item["fields"].get("开发进度", "").splitlines():
        fact = _fact(line)
        if (len(line)<=320 and OBSERVATION.match(fact) and not REVIEW.search(fact)
                and not knowledge.UNSAFE.search(line)):
            lines.append(line)
    if not lines:
        return None
    fields = {"开发进度": "\n".join(lines)}
    return dict(item, fields=fields, partial=fields!=item["fields"])


def _date(value):
    try:
        return datetime.fromisoformat(value).astimezone()
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def preview(data, state):
    """Only an attributable external update may generate a proactive suggestion."""
    history = data.get("recent_history") or []
    last = history[-1] if history else {}
    action = last.get("action", "")
    summary = (data.get("latest_summary") or "").strip()
    if MARKER.fullmatch(action):
        raise ValueError(KNOWN)
    # A plan may have changed the goal or note while retaining GCX's old receipt.
    own = any(MARKER.fullmatch(row.get("action", "")) and row.get("summary")
              and summary==row["summary"].strip() for row in history)
    if state.get("session") and data.get("codex_session_id")==state["session"] and action!="push":
        own = True
    sender = last.get("sender")
    attributed = (sender in SOURCES and sender==data.get("last_sender") and
                  (action in ("push","plan") or action.startswith("dispatch(")))
    source = SOURCES[sender] if attributed else "/cx"
    updated = _date(data.get("updated_at"))
    prior = _date(state.get("auto_notes", {}).get("progress", {}).get("at"))
    fresh = updated and (not prior or updated>prior)

    fields = []
    for key,label in FIELDS:
        value = (data.get(key) or "").strip()
        if not value:
            continue
        if key=="latest_summary" and own:
            continue
        if not knowledge.safe_note(value) or (key=="latest_summary" and data.get("detail_path")):
            raise ValueError(UNSAFE)
        fields.append((label, value))
    used = state.get("progress_used", [])
    token = _token(fields)
    if token in used:
        raise ValueError(KNOWN)
    novel = _new_fields(_skip_used_prefix(fields, used), state)
    if not novel:
        raise ValueError(KNOWN if fields or summary else EMPTY)
    if compaction.size(describe(novel))>1800:
        raise ValueError(UNSAFE)
    return dict(id=token,source=source,at=updated.isoformat(timespec="seconds") if updated else "",fields=novel,
                suggest=bool(fresh and attributed and token!=state.get("progress_dismissed")))


def attach(state, item):
    """Recheck the reviewed material when a queued task becomes active."""
    fields = _new_fields(item["fields"].items(),state)
    if fields and item["id"] not in state.get("progress_used", []):
        state["external_progress"] = dict(source=item["source"], at=item["at"], text=describe(fields))
        if not item.get("partial"):
            state["progress_id"] = item["id"]
        state["pending_progress_lines"] = [_fingerprint(_fact(line))
                                           for value in fields.values() for line in _lines(value)]
