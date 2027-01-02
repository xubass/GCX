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
WRITE = re.compile(r"dispatch\(workspace-write(?:,[^)]*)?\)")
TRUNCATED_TAIL = re.compile(r"\.\.\.\((?:内容较长|已截断)")
HISTORY_SUMMARY_CAP = 400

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
            if not row.get("superseded_by"):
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
    if not item["suggest"] or item.get("manual_only"):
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


def _clean_history_entry(raw):
    """Strip mid-line 400-char slices and truncation markers from recent_history."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    if len(raw) >= HISTORY_SUMMARY_CAP and not raw.endswith(("。", ".", "！", "!", "\n")):
        raw = raw.rsplit("\n", 1)[0].strip() if "\n" in raw else ""
    lines = [line for line in raw.splitlines()
             if line.strip() and not TRUNCATED_TAIL.search(line)]
    cleaned = "\n".join(lines).strip()
    if not cleaned:
        return ""
    if not knowledge.safe_note(cleaned):
        raise ValueError(UNSAFE)
    return cleaned


def _history_increments(history, latest_summary, prior, excluded):
    """Collect unconsumed external execution summaries after the last GCX turn."""
    if len(history) < 2:
        return []
    start = 0
    for index, row in enumerate(history):
        if isinstance(row, dict) and MARKER.fullmatch(str(row.get("action", ""))):
            start = index + 1
    increments = []
    for row in history[start:-1]:
        if not isinstance(row, dict):
            continue
        sender = row.get("sender")
        action = str(row.get("action", ""))
        if sender not in SOURCES or MARKER.fullmatch(action):
            continue
        if action != "push" and not WRITE.fullmatch(action):
            continue
        entry_at = _date(row.get("time"))
        if prior and (not entry_at or entry_at <= prior):
            continue
        raw = row.get("summary")
        # A /cx push with no summary can store its goal as the history text.
        if not isinstance(raw, str) or not raw.strip() or raw.strip() in excluded:
            continue
        if raw.strip() == latest_summary or raw == latest_summary[:HISTORY_SUMMARY_CAP]:
            continue
        cleaned = _clean_history_entry(raw)
        if cleaned:
            increments.append(cleaned)
    return increments


def preview(data, state):
    """Only an attributable external update may generate a proactive suggestion."""
    history = data.get("recent_history") or []
    if not isinstance(history, list) or any(not isinstance(row, dict)
            or not isinstance(row.get("action", ""), str)
            or not isinstance(row.get("sender", ""), str)
            or not isinstance(row.get("summary") or "", str) for row in history):
        raise ValueError(UNSAFE)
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
    excluded = {(data.get(k) or "").strip()[:HISTORY_SUMMARY_CAP] for k in ("goal","commander_note")}
    earlier = [] if (state.get("session") and data.get("codex_session_id")==state["session"]
                     and action!="push") else _history_increments(history, summary, prior, excluded)

    fields = []
    for key,label in FIELDS:
        value = (data.get(key) or "").strip()
        if key == "latest_summary":
            current = "" if own else value
            if current and (not knowledge.safe_note(current) or data.get("detail_path")):
                raise ValueError(UNSAFE)
            # Retain the full latest update even if an older batch would
            # otherwise exceed the preview limit. Never split a summary.
            parts = [current] if current else []
            for entry in reversed(earlier):
                if compaction.size(describe(dict([*fields, (label, "\n".join([entry, *parts]))]))) > 1800:
                    break
                parts.insert(0, entry)
            if not parts:
                continue
            fields.append((label, "\n".join(parts)))
            continue
        if not value:
            continue
        if not knowledge.safe_note(value):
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
    result = dict(id=token,source=source,at=updated.isoformat(timespec="seconds") if updated else "",fields=novel,
                  suggest=bool(fresh and attributed and token!=state.get("progress_dismissed")))
    # A plan can advance updated_at while retaining an old latest_summary.
    # Keep ambiguous sources available for manual review only.
    if action != "push" and not WRITE.fullmatch(action):
        result["manual_only"] = True
    return result


def attach(state, item):
    """Recheck the reviewed material when a queued task becomes active."""
    fields = _new_fields(item["fields"].items(),state)
    if fields and item["id"] not in state.get("progress_used", []):
        state["external_progress"] = dict(source=item["source"], at=item["at"], text=describe(fields))
        if not item.get("partial"):
            state["progress_id"] = item["id"]
        state["pending_progress_lines"] = [_fingerprint(_fact(line))
                                           for value in fields.values() for line in _lines(value)]
