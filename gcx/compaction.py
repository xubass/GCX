"""Bounded, project-local history of reviewed work. Never read raw conversations."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import unicodedata

from .previews import project_file


# Gemini Desktop enforces a UTF-16 string limit. Count the actual JSON sent
# across the bridge, including escapes and surrogate pairs, not guessed tokens.
RECENT_LIMIT = 6
RECENT_UNITS = 2400
KEEP_RECENT = 2
# Keep a wider local candidate pool. The prompt still receives only the small
# ranked slice below, so this raises recall without raising the model budget.
CHECKPOINT_LIMIT = 64
CHECKPOINT_UNITS = 16384
RECALL_LIMIT = 3
RECALL_UNITS = 800
MAX_TRACKED_FILES = 3
MAX_HASH_BYTES = 2 * 1024 * 1024
STOPWORDS = frozenset({"项目", "继续", "之前", "优化", "修改", "完成", "已完", "检查", "功能",
                       "the", "and", "html", "css", "js", "ts", "py"})
FILE_PATH = re.compile(
    r"(?<![a-zA-Z0-9_:/\\.-])"
    r"([a-zA-Z0-9_][\w.-]*(?:[/\\][\w.-]+)*\.[a-zA-Z][a-zA-Z0-9]{0,9})"
    r"(?![a-zA-Z0-9_./\\-])"
)
ISSUE_REFERENCE = re.compile(r"(?<![a-zA-Z0-9_])I[1-9]\d*(?![a-zA-Z0-9_])")
CHECKPOINT_ID = re.compile(r"^C([1-9]\d*)$")
FOLLOW_UP = re.compile(r"继续|上次|刚才|接着|下一步|之前|上一步|接下来|\b(?:continue|resume|previous|last time|next step)\b", re.I)
TROUBLESHOOT = re.compile(
    r"排查|排障|修复|故障|报错|失败|异常|未通过|回退|兼容|阻塞|原因|为什么|坑|"
    r"\b(?:fix|bug|error|fail|failed|debug|issue|broken|why)\b", re.I)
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


def fts_text(value):
    """Pre-tokenize CJK bigrams and code identifiers for FTS5 unicode61 BM25."""
    if not isinstance(value, str) or not value:
        return ""
    text = unicodedata.normalize("NFKC", value).casefold()
    tokens = re.findall(r"(?=([\u3400-\u9fff]{2}))", text)
    tokens.extend(re.findall(r"[a-z0-9_]{2,}", text))
    return " ".join(tokens)


def _fts_query(value):
    """Build a safe FTS5 query supporting 2-char Chinese terms and code identifiers."""
    if not isinstance(value, str):
        return ""
    tokens = [token for token in dict.fromkeys(fts_text(value).split())
              if token not in STOPWORDS]
    return " OR ".join(f'"{token}"' for token in tokens)


def row_key(source, index, row):
    """Stable key shared by the SQLite projection and the in-memory state."""
    return f"{source}:{index}:{row.get('job', '')}"


def _fts_scores(connection, workspace, goal, limit):
    """Return FTS5 relevance ranks, with a safe fallback when unavailable."""
    if connection is None or not workspace or limit <= 0:
        return {}
    query = _fts_query(goal)
    if not query:
        return {}
    try:
        rows = connection.execute(
            """SELECT row_key FROM memory_fts
               WHERE workspace=? AND memory_fts MATCH ?
               ORDER BY bm25(memory_fts, 0.0, 0.0, 0.0, 1.0, 2.0), rowid DESC LIMIT ?""",
            (workspace, query, limit)).fetchall()
    except (sqlite3.Error, AttributeError, TypeError, ValueError):
        # Older databases and Python builds without FTS5 use the lexical
        # scorer below. Retrieval must never make a task fail to start.
        return {}
    total = len(rows)
    return {row[0]: total - index for index, row in enumerate(rows) if row[0]}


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
    """Prefer recent verified changes; evict superseded records first under pressure."""
    if row.get("superseded_by"):
        return -1
    if row.get("milestone"):
        return 2
    text = _checkpoint(row)
    return int(bool(re.search(r"入口|架构|依赖|约束|验收|迁移|阻塞|未解决|[a-zA-Z0-9_]+[/\\]",text)))


def _next_checkpoint_id(s):
    last = s.get("checkpoint_counter", 0)
    if type(last) is not int or last < 0:
        last = 0
    for group in ("recent_work", "checkpoints"):
        for row in s.get(group, ()):
            if isinstance(row, dict) and (match := CHECKPOINT_ID.fullmatch(str(row.get("id", "")))):
                last = max(last, int(match[1]))
    last += 1
    s["checkpoint_counter"] = last
    return f"C{last}"


def supersede(s, ids, by_job):
    """Soft-invalidate recalled checkpoints superseded by a verified new result."""
    if not ids or not by_job:
        return False
    targets = {cid for cid in ids if isinstance(cid, str) and CHECKPOINT_ID.fullmatch(cid)}
    if not targets:
        return False
    changed = False
    for group in ("checkpoints", "recent_work"):
        entries = s.get(group)
        if not entries:
            continue
        updated = []
        group_changed = False
        for row in entries:
            if (isinstance(row, dict) and row.get("id") in targets
                    and row.get("job") != by_job and not row.get("superseded_by")):
                row = dict(row, superseded_by=by_job)
                group_changed = changed = True
            updated.append(row)
        if group_changed:
            s[group] = updated
    return changed


def _file_signature(root, rel):
    try:
        found = project_file(root, rel)
        if not found:
            return None
        path, meta = found
        if meta.st_size > MAX_HASH_BYTES:
            return [meta.st_size, f"mtime:{meta.st_mtime_ns}"]
        with path.open("rb") as stream:
            if not os.path.samestat(meta, os.fstat(stream.fileno())):
                return None
            data = stream.read(meta.st_size + 1)
            if len(data) != meta.st_size:
                return None
            digest = hashlib.sha256(data).hexdigest()[:16]
        return [meta.st_size, digest]
    except OSError:
        return None


def track_files(workspace, *texts):
    """Fingerprint up to three existing workspace files referenced in a fact."""
    if not workspace:
        return {}
    try:
        root = Path(workspace).expanduser().resolve(strict=True)
        if not root.is_dir():
            return {}
    except (OSError, RuntimeError, TypeError, ValueError):
        return {}
    tracked = {}
    seen = set()
    for text in texts:
        if not isinstance(text, str) or not text:
            continue
        for match in FILE_PATH.finditer(text):
            rel = match.group(1).replace("\\", "/").removeprefix("./")
            folded = rel.casefold()
            if not rel or folded in seen:
                continue
            seen.add(folded)
            signature = _file_signature(root, rel)
            if signature is not None:
                tracked[rel] = signature
                if len(tracked) >= MAX_TRACKED_FILES:
                    return tracked
    return tracked


def _drift_note(workspace_path, row):
    """Verify tracked files lazily for a recalled candidate only."""
    tracked = row.get("files")
    if not workspace_path or not isinstance(tracked, dict) or not tracked:
        return ""
    try:
        root = Path(workspace_path).expanduser().resolve(strict=True)
        if not root.is_dir():
            return ""
    except (OSError, RuntimeError, TypeError, ValueError):
        return ""
    missing, changed = [], []
    for rel, expected in list(tracked.items())[:MAX_TRACKED_FILES]:
        if (not isinstance(rel, str) or not FILE_PATH.fullmatch(rel)
                or not isinstance(expected, list) or len(expected) != 2):
            continue
        current = _file_signature(root, rel)
        if current is None:
            missing.append(rel)
        elif current[0] != expected[0] or (expected[1] and current[1] != expected[1]):
            changed.append(rel)
    parts = []
    if missing:
        parts.append(f"{'、'.join(missing)} 当前不存在")
    if changed:
        parts.append(f"{'、'.join(changed)} 已变更")
    if not parts:
        return ""
    return f"（注意：关联文件 {'；'.join(parts)}，请以当前工作区为准）"


def record(s, progress, checkpoint, verdict, *, job=None, milestone=False, checkpointable=True, workspace=None):
    """Fold the answered prefix into attributable facts, leaving a recent tail."""
    # Only the current issue registry may supply actionable I-numbers.
    progress,checkpoint = archival_text(progress),archival_text(checkpoint)
    if not (progress or checkpoint):
        return
    target_job = job or s["job"]
    existing = next((r for r in s.get("recent_work", ()) if r.get("job") == target_job), None)
    item = {"job": target_job}
    if checkpointable:
        item["id"] = (existing.get("id") if existing and CHECKPOINT_ID.fullmatch(str(existing.get("id", "")))
                      else _next_checkpoint_id(s))
        files = track_files(workspace, checkpoint, progress)
        if files:
            item["files"] = files
        elif existing and isinstance(existing.get("files"), dict):
            item["files"] = existing["files"]
    if progress:
        item["progress"] = progress
    if checkpoint and not equivalent(checkpoint,progress):
        item["checkpoint"] = checkpoint
    if not checkpointable:
        item["checkpointable"] = False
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
        if row.get("checkpointable") is False:
            continue
        text = _checkpoint(row)
        if not key(text):
            continue
        superseded = bool(row.get("superseded_by"))
        prior = next((f for f in candidates
                      if bool(f.get("superseded_by")) == superseded and equivalent(text, f["checkpoint"])), None)
        if prior:
            if row.get("milestone") and not superseded:
                prior["milestone"] = True
            if not prior.get("files") and isinstance(row.get("files"), dict):
                prior["files"] = row["files"]
            continue
        cid = row.get("id") if CHECKPOINT_ID.fullmatch(str(row.get("id", ""))) else _next_checkpoint_id(s)
        fact = dict(id=cid, job=row["job"], checkpoint=text)
        if row.get("verdict"):
            fact["verdict"] = row["verdict"]
        if row.get("milestone"):
            fact["milestone"] = True
        if row.get("superseded_by"):
            fact["superseded_by"] = row["superseded_by"]
        if isinstance(row.get("files"), dict) and row["files"]:
            fact["files"] = row["files"]
        candidates.append(fact)
    for fact in sorted(candidates,key=_priority,reverse=True):
        if size([*archive, fact]) <= CHECKPOINT_UNITS:
            archive.append(fact)
        if len(archive) == CHECKPOINT_LIMIT:
            break
    s["checkpoints"] = [fact for fact in reversed(candidates) if fact in archive]
    s["recent_work"] = recent[-KEEP_RECENT:]


def recall(s, goal, current, *, connection=None, workspace=None, workspace_path=None):
    """Rank a bounded evidence pool with SQLite BM25 when available.

    The JSON state remains the source of truth. ``memory_fts`` is only a local
    projection used to improve ranking, so a missing or stale index falls back
    to the previous lexical and recency rules without changing the result
    shape. Superseded checkpoints are excluded from active recall, and failed
    attempts yield priority to accepted facts on ordinary feature tasks while
    remaining available for troubleshooting.
    """
    query = terms(goal) - STOPWORDS
    tail = KEEP_RECENT if FOLLOW_UP.search(goal) else 1
    troubleshooting = bool(TROUBLESHOOT.search(goal))
    seen = list(current)
    rows = []
    checkpoints = s.get("checkpoints", [])
    recent = s.get("recent_work", [])
    for index, row in enumerate(reversed([*checkpoints, *recent])):
        source = "recent" if index < len(recent) else "checkpoint"
        source_index = (len(recent) - index - 1 if source == "recent"
                        else len(checkpoints) - (index - len(recent)) - 1)
        if row.get("superseded_by"):
            continue
        rows.append((index, source, source_index, row))
    fts = _fts_scores(connection, workspace, goal, max(RECALL_LIMIT * 8, len(rows)))
    ranked = []
    for index, source, source_index, row in rows:
        # Use at most one line per job. A current progress note is already in
        # the snapshot, but its complementary technical finding may be useful.
        candidates = [row[k] for k in ("checkpoint", "progress") if k in row
                      and not any(equivalent(row[k],v) for v in seen)]
        if not candidates:
            continue
        lexical, text = max(((len(query & terms(t)), t) for t in candidates), key=lambda pair:pair[0])
        # A hit on the already-shared progress field must not promote an
        # unrelated checkpoint from the same row.
        fts_rank = fts.get(row_key(source, source_index, row), 0) if lexical else 0
        failed = row.get("verdict") == "未通过"
        if not lexical and not fts_rank:
            if index >= tail or (failed and not troubleshooting):
                continue
        # A BM25 hit dominates common words. Recency remains a tie breaker so
        # a recent follow-up can still be recalled when it has no query terms.
        # Failed attempts stay behind accepted facts unless troubleshooting.
        tier = 0 if (failed and not troubleshooting) else 1
        score = fts_rank * 100 + lexical * 10 + max(0, tail - index)
        ranked.append((tier, score, -index, row, text))
    result = []
    verified = 0
    jobs = set()
    check_root = workspace_path or workspace
    for _, _, _, row, text in sorted(ranked, key=lambda item:(-item[0], -item[1], -item[2])):
        if row["job"] in jobs or any(equivalent(text,v) for v in seen):
            continue
        verdict = row.get("verdict")
        if verdict == "未通过":
            line = f"{text}（当时验收：未通过，非当前实现）"
        elif verdict:
            line = f"{text}（当时验收：{verdict}）"
        else:
            line = text
        cid = row.get("id") if CHECKPOINT_ID.fullmatch(str(row.get("id", ""))) else ""
        display = f"{cid} {line}" if cid else line
        lines = [r["text"] for r in result]
        if size([*lines, display]) > RECALL_UNITS:
            continue
        if row.get("files") and check_root:
            if verified >= RECALL_LIMIT:
                continue
            verified += 1
            note = _drift_note(check_root, row)
            if note and size([*lines, display + note]) > RECALL_UNITS:
                note = "（关联文件已变化，请复核当前源码）"
                if size([*lines, display + note]) > RECALL_UNITS:
                    continue  # Never send stale evidence without its warning.
            display += note
        seen.append(text)
        jobs.add(row["job"])
        entry = dict(job=row["job"], text=display)
        if cid:
            entry["id"] = cid
        result.append(entry)
        if len(result) == RECALL_LIMIT:
            break
    return result
