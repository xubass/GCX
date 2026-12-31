"""Bounded, project-local history of reviewed work. Never read raw conversations."""
from __future__ import annotations

import json
import re
import unicodedata


# Gemini Desktop enforces a UTF-16 string limit. Count the actual JSON sent
# across the bridge, including escapes and surrogate pairs, not guessed tokens.
RECENT_LIMIT = 6
RECENT_UNITS = 2400
KEEP_RECENT = 2
CHECKPOINT_LIMIT = 12
CHECKPOINT_UNITS = 2048
RECALL_LIMIT = 3
RECALL_UNITS = 800
ISSUE_REFERENCE = re.compile(r"(?<![a-zA-Z0-9_])I[1-9]\d*(?![a-zA-Z0-9_])")
FOLLOW_UP = re.compile(r"继续|上次|刚才|接着|下一步|之前|上一步|接下来|\b(?:continue|resume|previous|last time|next step)\b", re.I)
CHECK_PREFIX = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百千零两\d]+\s*[次轮]\s*|本轮|本次|再次|重新|重复|已|只读|静态|"
    r"复查|抽查|检查|核实|核对|复核|确认|验证|[，,:：、\s]|(?:rechecked|verified|confirmed|check\s*#?\d+)\b)+",re.I)
# Never collapse different versions, dimensions, code identifiers or polarity.
IDENTIFIERS = re.compile(r"[a-z0-9_]+(?:[./\\-][a-z0-9_]+)*|未|不|无|尚|否|失败|通过|增加|删除|移除|关闭|启用|禁用|[+<>=%-]")


def units(text):
    return len(text.encode("utf-16-le")) // 2


def size(data):
    return units(json.dumps(data, ensure_ascii=False, separators=(",", ":")))


def key(text):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", text).casefold()).rstrip("。.")


def identity(text):
    """Normalise verification phrasing only. Preserve the original evidence for display."""
    value = unicodedata.normalize("NFKC", text).casefold().strip()
    # Do not strip the first character of a substantive word (e.g. 已售罄).
    cleaned = CHECK_PREFIX.sub("", value)
    if len(cleaned) >= 5 and re.search(r"核实|核对|复核|复查|抽查|检查|确认|验证|rechecked|verified|confirmed|check\b",
                                      value[:len(value)-len(cleaned)]):
        value = cleaned
    return key(value).replace("已存在的","已有的").replace("存储于","保存在").replace("位于","在")


def equivalent(left, right):
    """Conservative local fallback for reworded checks, never a source of new facts."""
    a,b = identity(left),identity(right)
    if a==b:
        return True
    if min(len(a),len(b))<14 or IDENTIFIERS.findall(a)!=IDENTIFIERS.findall(b):
        return False
    x,y = terms(a),terms(b)
    return min(len(x),len(y))>=8 and len(x & y)>=.9*max(len(x),len(y))


def archival_text(text):
    """Keep the evidence in a resolved milestone without reissuing its ticket IDs."""
    if not ISSUE_REFERENCE.search(text):
        return text
    parts = []
    for part in re.split(r"[；;。]",text):
        if ISSUE_REFERENCE.search(part):
            if not re.search(r"已完成|已修复|已解决|验收通过",part) or re.search(r"未解决|仍待|待处理|未完成",part):
                continue
            part = re.sub(r"\s*I[1-9]\d*(?:\s*[-–—~至、,，]\s*I[1-9]\d*)*\s*", "", part)
            part = re.sub(r"^已(?:完成|解决|修复)[，,]", "", part)
            part = re.sub(r"\s+"," ",part).strip(" ：:，,")
        if part and not ISSUE_REFERENCE.search(part):
            parts.append(part)
    return "；".join(parts)


def terms(value):
    # Chinese bigrams and code identifiers work offline, including file names.
    text = unicodedata.normalize("NFKC", value).casefold()
    return (set(re.findall(r"(?=([\u3400-\u9fff]{2}))", text))
            | set(re.findall(r"[a-z0-9_]{2,}", text)))


def _checkpoint(item):
    # Prefer the reviewer's self-contained handoff. Older clients may only
    # supply progress. Keep whole statements, never a cut-off claim or path.
    if item.get("checkpoint"):
        return item["checkpoint"]
    progress = item.get("progress", "")
    if len(progress) <= 160:
        return progress
    parts = re.split(r"[。；;]|(?<=\.)\s+", progress)
    candidates = [p.strip() for p in parts if 3 <= len(p.strip()) <= 160]

    def signal(line):
        return (bool(re.search(r"失败|未通过|未验证|阻塞|未解决|failed|blocked", line, re.I)),
                bool(re.search(r"[/\\]|\.\w{1,8}\b|\d|依赖|入口|约束|验证", line)), len(line))

    return max(candidates, key=signal, default="")


def _priority(row):
    """Prefer recent verified changes to incidental observations under pressure."""
    if row.get("milestone"):
        return 2
    text = _checkpoint(row)
    return int(bool(re.search(r"入口|架构|依赖|约束|验收|迁移|阻塞|未解决|[a-zA-Z0-9_]+[/\\]",text)))


def record(s, progress, checkpoint, verdict, *, job=None, milestone=False):
    """Fold the answered prefix into attributable facts, leaving a recent tail."""
    # Only the current issue registry may supply actionable I-numbers.
    progress,checkpoint = archival_text(progress),archival_text(checkpoint)
    if not (progress or checkpoint):
        return
    item = {"job":job or s["job"]}
    if progress:
        item["progress"] = progress
    if checkpoint and not equivalent(checkpoint,progress):
        item["checkpoint"] = checkpoint
    if milestone:
        item["milestone"] = True
    if verdict:
        item["verdict"] = verdict
    recent = [r for r in s.get("recent_work", []) if r["job"] != item["job"]]
    recent.append(item)
    s["recent_work"] = recent
    if len(recent) < RECENT_LIMIT and size(recent) < RECENT_UNITS:
        return

    # Each fact retains one origin so deleting a task never needs a model
    # call or a replay of the full project log. Newer duplicates supersede old.
    archive = []
    candidates = []
    for row in reversed([*s.get("checkpoints", []), *recent[:-KEEP_RECENT]]):
        text = _checkpoint(row)
        if not key(text):
            continue
        prior = next((f for f in candidates if equivalent(text,f["checkpoint"])),None)
        if prior:
            if row.get("milestone"):
                prior["milestone"] = True
            continue
        fact = dict(job=row["job"], checkpoint=text)
        if row.get("verdict"):
            fact["verdict"] = row["verdict"]
        if row.get("milestone"):
            fact["milestone"] = True
        candidates.append(fact)
    for fact in sorted(candidates,key=_priority,reverse=True):
        if size([*archive, fact]) <= CHECKPOINT_UNITS:
            archive.append(fact)
        if len(archive) == CHECKPOINT_LIMIT:
            break
    s["checkpoints"] = [fact for fact in reversed(candidates) if fact in archive]
    s["recent_work"] = recent[-KEEP_RECENT:]


def recall(s, goal, current):
    """Prefer matching evidence, then recency. Do not replay stale issue lists."""
    query = terms(goal) - {"项目", "继续", "之前", "优化", "修改", "完成", "已完", "检查", "功能",
                           "the", "and", "html", "css", "js", "ts", "py"}
    tail = KEEP_RECENT if FOLLOW_UP.search(goal) else 1
    seen = list(current)
    ranked = []
    for index, row in enumerate(reversed([*s.get("checkpoints", []), *s.get("recent_work", [])])):
        # Use at most one line per job. A current progress note is already in
        # the snapshot, but its complementary technical finding may be useful.
        candidates = [row[k] for k in ("checkpoint", "progress") if k in row
                      and not any(equivalent(row[k],v) for v in seen)]
        if not candidates:
            continue
        score, text = max(((len(query & terms(t)), t) for t in candidates), key=lambda pair:pair[0])
        if not score and index >= tail:
            continue
        ranked.append((score, row, text))
    result = []
    for _, row, text in sorted(ranked, key=lambda item:-item[0]):
        if any(equivalent(text,v) for v in seen):
            continue
        line = f"{text}（当时验收：{row['verdict']}）" if row.get("verdict") else text
        if size([r["text"] for r in result] + [line]) <= RECALL_UNITS:
            seen.append(text)
            result.append(dict(job=row["job"], text=line))
        if len(result) == RECALL_LIMIT:
            break
    return result
