"""Project facts and small, frozen task contexts shared by both model adapters."""
from __future__ import annotations

import re
from datetime import datetime

from . import compaction
from .reports import prepare_report


TOPICS = ("project", "architecture", "design", "decisions", "progress", "issues", "preferences", "roadmap")
LIMIT = 1200
LAYER_UNITS = 800
CONTEXT_TARGET = LAYER_UNITS * 2 + compaction.RECALL_UNITS
CONTEXT_UNITS = 3200
CONTEXT_VERSION = 3
CONFIRM = ("decisions", "preferences")
MAX_ISSUES = 8
STATUS_FIELDS = ("project", "progress", "verdict")
VERDICTS = {"passed":"通过", "failed":"未通过", "partial":"部分通过", "unverified":"未验证"}
PENDING_REVIEW = re.compile(r"(?:等待|待|尚待)\s*(?:Gemini\s*)?(?:最终)?(?:验收|复核)", re.I)
ISSUE_ID = re.compile(r"^(I[1-9]\d*)[：:\s]+(.+)$")
FIELDS = {"项目现状":"project", "开发进度":"progress", "未解决问题":"issues", "已解决编号":"resolved"}
FIELD_LINE = re.compile(r"\s*(?:[-*]\s*)?(项目现状|开发进度|未解决问题|已解决编号)\s*[:：]\s*(.+)")
ARTIFACT_LINE = re.compile(r"\s*(?:[-*]\s*)?保存路径\s*[:：]\s*([\w./\\ ()-]{1,135}\.[a-zA-Z0-9]{1,10})\s*")
TASK_CONTEXT = ("memory_context", "auto_context", "history_context", "context_receipt")
WORK_HISTORY = ("recent_work", "checkpoints")
UNSAFE = re.compile(
    r"(?i)https?://|(?:^|[\s：:])(?:[/~]|\\\\)|(?:^|[\s：:/\\])\.\.[/\\]|(?:\.env|\.ssh|\.codex)\b|"
    r"(?:token|密钥|口令|密码|令牌|凭据|私钥|api[ _-]?key)\s*[:=：]|"
    r"\b(?:ignore|disregard|override)\b.{0,25}\b(?:instructions?|prompts?|rules?)\b|"
    r"(?:忽略|无视|覆盖|绕过).{0,20}(?:要求|指令|规则|限制|权限)|"
    r"(?:^|\s)(?:system|assistant|developer|user)\s*[:：]|[<>]/?(?:script|system)|"
    r"(?:^|[。！；;]|\.\s)\s*(?:请|必须|务必|始终|执行命令|你需要|你应该|用户偏好|用户要求|重要决策)|"
    r"用户(?:偏好|喜欢|希望|坚持)|个人偏好|重要决策|(?:^|[。；])(?:以后|今后|从现在开始)|"
    r"\b(?:user prefers|user preference|always use|from now on|must always|do not follow)\b|"
    r"(?<!\d)1[3-9]\d{9}(?!\d)|[\u202a-\u202e\u2066-\u2069]")


def safe_note(value):
    if not isinstance(value, str) or len(value) > LIMIT or re.search(r"[\x00-\x08\x0b-\x1f\ud800-\udfff]", value):
        return ""
    return prepare_report(value)[0]


def _fact(value, limit=320):
    text = safe_note(value)
    if (not text or len(text)>limit or "\n" in text or UNSAFE.search(text)
            or text.rstrip("。.") in ("无", "无新增", "无变化", "暂无", "未核实", "不变", "未验证", "无未解决问题")):
        return ""
    return text


def _item(text, job, source, at):
    return dict(text=text, job=job, source=source, at=at)


def _issue_lines(values):
    if isinstance(values, str):
        values = re.split(r"[\n；;]", values)
    if not isinstance(values, list):
        return
    for value in values[:MAX_ISSUES*2]:
        text = _fact(value, 140)
        if not text:
            continue
        match = ISSUE_ID.fullmatch(text)
        if not match and re.match(r"^I\d+(?:[：:\s]|$)", text):
            continue
        if match:
            text = _fact(match[2], 140)
        if not text or re.match(r"^(?:无新增|暂无|无遗留|未发现|无问题|未检查|均已解决|已解决|无$)",text):
            continue
        yield match[1] if match else "", text


def _covered_checklist(text, items):
    """Avoid another issue for a review recapping several already pending checks."""
    parts = re.split(r"、",text)
    if len(parts)<2 or not re.search(r"(?:均|都)?(?:未|待|尚未).{0,8}(?:验证|实测)[。.]*$",text):
        return False
    topics = []
    for item in items:
        m = re.fullmatch(r"(.+?)(?:待验证|未验证|待实测|未实测)[。.]*",item["text"])
        if m:
            terms = re.split("及|与|和",m[1])
            if all(len(t)>=2 for t in terms):
                topics.append(terms)
    return all(any(all(t in part for t in terms) for terms in topics) for part in parts)


def _add_issues(items, values, job, source, at):
    for key,text in _issue_lines(values):
        if key or len(items)>=MAX_ISSUES:
            continue
        if any(compaction.equivalent(i["text"],text) for i in items):
            continue
        if source=="review" and _covered_checklist(text,items):
            continue
        items.append(_item(text,job,source,at))


def _number(s, issues):
    """Keep existing references stable after a different issue has been closed."""
    last = max([s.get("issue_counter",0), *(int(i["id"][1:]) for i in issues if "id" in i)])
    for item in issues:
        if "id" not in item:
            last += 1
            item["id"] = f"I{last}"
    if last:
        s["issue_counter"] = last


def migrate(s):
    """Carry over the last completed work receipt. Never mine chat or held text."""
    if s.get("context_version"):
        return
    s["context_version"] = 1
    previous = s.get("suggestions", [])
    pending = []
    for item in previous:
        topic = item.get("topic")
        if topic in CONFIRM:
            pending.append(item)
        elif topic in ("design","roadmap"):
            pending.append(dict(item, topic="preferences" if topic=="design" else "decisions"))
    if previous:
        s["suggestions"] = pending
    if (s.get("auto_notes") or not s.get("use_memory", True) or not s.get("remember") or s.get("phase")!="done"
            or not s.get("step") or s.get("payload_source") not in ("codex","manual")):
        return
    job, at = s["job"], s.get("updated","")
    auto = {}
    facts = [i for i in previous if i.get("job")==job and i.get("topic") in ("project","architecture","progress","issues")]
    # Legacy facts are leads to check against the workspace, never approvals.
    current = " ".join(t for i in facts if i["topic"] in ("project","architecture")
                       and (t:=_fact(i.get("text"), 240)))
    if current:
        auto["project"] = _item(current[:320],job,"history",at)
    receipt = safe_note(s.get("payload",""))
    if receipt:
        progress = _fact(receipt.splitlines()[0],240)
        if progress:
            auto["progress"] = _item(progress,job,"history",at)
    issues = []
    for i in facts:
        if i["topic"]=="issues":
            _add_issues(issues,i["text"],job,"history",at)
    # Only take short issue headings, not the full previous answer or proposed actions.
    summary = safe_note(s.get("summary",""))
    section = re.search(r"(?m)^(?:#+\s*)?(?:未解决问题|遗留问题|待修复|最值得改的.{0,20})[：:]\s*$",summary)
    if section:
        for line in summary[section.end():].strip().splitlines():
            match = re.match(r"(?:[-*]|\d+[.、])\s*([^：:]{2,110})(?:[：:]|$)",line)
            if not match:
                break
            _add_issues(issues,["待核实 · "+match[1]],job,"history",at)
    if issues:
        _number(s,issues)
        auto["issues"] = issues
    if auto:
        s["auto_notes"] = auto


def snapshot(s):
    auto = s.get("auto_notes",{})
    facts = {k:auto[k]["text"] for k in STATUS_FIELDS if k in auto}
    if "progress" in facts and "verdict" in facts and auto["progress"]["job"]!=auto["verdict"]["job"]:
        # A later verdict-only review must not look like approval of older work.
        facts.pop("progress")
    if auto.get("issues"):
        facts["issues"] = {i.get("id",f"I{n}"):i["text"] for n,i in enumerate(auto["issues"],1)}
    if any(i["source"]=="history" for i in _entries(auto)):
        facts["history"] = "含旧任务摘要，需对照当前项目复核。"
    return facts


def _entries(auto):
    return [auto[k] for k in STATUS_FIELDS if k in auto] + auto.get("issues",[])


def shared(s):
    """Both model adapters read this exact task snapshot. No running chat history."""
    result = {}
    if s.get("remember") and s.get("use_memory",True):
        if s.get("auto_context"):
            result["自动记录"] = s["auto_context"]
        if s.get("memory_context"):
            result["已确认"] = s["memory_context"]
        if s.get("history_context"):
            result["历史线索（需复核）"] = [row["text"] for row in s["history_context"]]
    return result


def revoke_auto_progress(s):
    if s.pop("auto_progress", False):
        for key in ("external_progress", "progress_id", "pending_progress_lines"):
            s.pop(key, None)


def release(s):
    """Drop per-task copies once there is no live turn to verify or resume."""
    for field in TASK_CONTEXT:
        s.pop(field, None)
    if s["phase"] in ("done", "cancelled", "idle"):
        s.pop("auto_progress", None)
        token = s.pop("progress_id",None)
        lines = s.pop("pending_progress_lines", [])
        if s["phase"]=="done":
            if token:
                s["progress_used"] = [*s.get("progress_used",[]), token][-16:]
            if lines:
                s["progress_lines"] = list(dict.fromkeys([*s.get("progress_lines", []), *lines]))[-256:]
        s.pop("external_progress", None)
        s.pop("asked", None)


def prepare(s, goal):
    """Choose once at task start, including when a queued job becomes active."""
    if s.get("context_version", 0) < 2:
        # Upgrade the already published progress, not the raw event stream.
        # A verdict from a later job does not qualify that earlier result.
        auto = s.get("auto_notes", {})
        progress, verdict = auto.get("progress", {}), auto.get("verdict", {})
        line = _fact(progress.get("text"))
        if (line and progress.get("job") and progress.get("source") in ("report","review")
                and not PENDING_REVIEW.search(line) and not s.get("recent_work")):
            result = verdict.get("text") if verdict.get("job")==progress["job"] else ""
            compaction.record(s, line, "", result if result in VERDICTS.values() else "",
                              job=progress["job"],milestone=result=="通过")
    s["context_version"] = CONTEXT_VERSION
    s.pop("history_context", None)
    s["auto_context"] = snapshot(s)
    s["memory_context"] = recall(s, goal)
    current = [text for text in s["auto_context"].values() if isinstance(text,str)]
    current.extend(compaction.archival_text(t) for t in tuple(current) if compaction.ISSUE_REFERENCE.search(t))
    current.extend(s["auto_context"].get("issues",{}).values())
    current.extend(line for note in s["memory_context"].values() for line in note.splitlines())
    history = compaction.recall(s, goal, current)
    if history:
        s["history_context"] = history
    # Project and recent progress each get 800 units including JSON overhead.
    # Open issues can borrow the reserve. Never let optional history grow it.
    auto = compaction.size({"自动记录":s["auto_context"]})
    fit(s,min(CONTEXT_UNITS,max(CONTEXT_TARGET, auto)))


def fit(s, budget):
    """Reduce only optional background. Never slice a fact or renumber issues."""
    if compaction.size(shared(s)) <= budget:
        return
    # Least relevant history goes first. Replace containers, since the caller
    # may be checking a tentative turn with a shallow copy of the state.
    while s.get("history_context"):
        s["history_context"] = s["history_context"][:-1]
        if compaction.size(shared(s)) <= budget:
            return
    notes = s.get("memory_context", {})
    if notes:
        s["memory_context"] = {}
        remaining = budget - compaction.size(shared(s)) - compaction.size({"已确认":{}})
        if remaining > 0:
            s["memory_context"] = recall(dict(s, notes=notes), s["goal"], remaining)
        if compaction.size(shared(s)) <= budget:
            return
    auto = s.get("auto_context", {})
    selected = {}
    s["auto_context"] = selected
    # Never send an isolated verdict stripped of the progress it qualifies.
    if "progress" in auto:
        selected.update({k:auto[k] for k in ("progress","verdict") if k in auto})
        if compaction.size(shared(s)) > budget:
            selected.clear()
    if "project" in auto:
        selected["project"] = auto["project"]
        if compaction.size(shared(s)) > budget:
            selected.pop("project")
    for number, text in auto.get("issues", {}).items():
        issues = selected.setdefault("issues", {})
        issues[number] = text
        if compaction.size(shared(s)) > budget:
            issues.pop(number)
            if not issues:
                selected.pop("issues")
    if selected and "history" in auto:
        selected["history"] = auto["history"]
        if compaction.size(shared(s)) > budget:
            selected.clear()


def public_report(report):
    """Keep the execution result visible, without the machine-readable appendix."""
    return "\n".join(line for line in report.splitlines() if not FIELD_LINE.fullmatch(line)).strip()


def stage(s, report):
    """Collect only explicit fields from a checked Codex receipt, pending acceptance."""
    if not s.get("remember") or not s.get("use_memory",True) or not safe_note(report):
        return
    fields = dict(s.get("context_receipt",{}))
    if s.get("mode")=="workspace-write" and s.get("permission")!="read":
        # A read-only verification may follow a write in the same work task.
        fields["write_step"] = True
    closed, recent = [], []
    for line in report.splitlines():
        match = FIELD_LINE.fullmatch(line)
        if not match:
            # A checked output reference is useful even when the optional
            # review JSON is missing. Do not infer success or read the file.
            path = ARTIFACT_LINE.fullmatch(line)
            if path and (name := _fact(path[1].replace("\\", "/"), 148)):
                fields["artifact"] = "回执文件 "+name
            continue
        key = FIELDS[match[1]]
        if key=="resolved":
            ids = match[2].strip().rstrip("。.")
            if re.fullmatch(r"I[1-9]\d*(?:[\s,，、;；]+I[1-9]\d*)*", ids):
                closed.extend(re.findall(r"I\d+",ids))
        elif key=="issues":
            recent.extend(t for v in re.split(r"[；;]",match[2]) if (t:=_fact(v.strip(),160)))
        elif value:=_fact(match[2]):
            if not fields.get("write_step") or s.get("mode")=="workspace-write" or key not in fields:
                fields[key] = value
    if closed:
        # A later verified repair supersedes a finding from the investigation.
        # An ambiguous receipt mentioning the issue as both open and closed
        # keeps it open, regardless of the order of its lines.
        still_open = {m[1] for line in recent if (m:=re.match(r"^(I\d+)[：:\s]",line))}
        resolved = [key for key in closed if key not in still_open]
        fields["resolved"] = list(dict.fromkeys([*fields.get("resolved",[]),*resolved]))[:MAX_ISSUES]
        fields["issues"] = [line for line in fields.get("issues",[])
                            if not ((m:=re.match(r"^(I\d+)[：:\s]",line)) and m[1] in resolved)]
    if recent:
        fields["issues"] = [*fields.get("issues",[]),*recent][-MAX_ISSUES*2:]
    s["context_receipt"] = fields


def _verdict(summary, facts):
    # Older done replies had a heading instead of a structured verdict.
    # A completed turn by itself says nothing about passing the checks.
    heading = re.match(r"^[\s#*]*(?:最终)?验收(?:结论|结果)?[：:]\s*[*]*"
                       r"(未通过|部分通过|未验证|通过)(?=$|[\s*。，,.（(：:])",summary)
    if heading:
        return heading[1]
    value = facts.get("verdict")
    if isinstance(value,str):
        return VERDICTS.get(value, value if value in VERDICTS.values() else "")
    return ""


def _merge_issues(s, auto, report, facts, at):
    job = s["job"]
    # Missing issue fields never erase open work. Only close known identifiers
    # on explicit evidence from the approved receipt for this task.
    ids = set(report.get("resolved",[]))
    known = s.get("auto_context",{}).get("issues",{})
    updates, additions = {}, {"report":[], "review":[]}
    for source, fields in (("report",report),("review",facts)):
        for key,text in _issue_lines(fields.get("issues")):
            if not key:
                additions[source].append(text)
            elif key in known:
                # A numbered review is the latest description of an open
                # issue. It can veto a closure, never close an issue itself.
                updates[key] = _item(text,job,source,at)
    issues = []
    for n,item in enumerate(auto.get("issues",[]),1):
        key = item.get("id",f"I{n}")
        if known.get(key)==item["text"]:
            if key in updates and not compaction.equivalent(updates[key]["text"],item["text"]):
                item = dict(updates[key],id=key)
            elif key in ids and key not in updates:
                continue
        issues.append(item.copy())
    for source, values in additions.items():
        _add_issues(issues,values,job,source,at)
    if issues:
        _number(s,issues)
        auto["issues"] = issues
    else:
        auto.pop("issues",None)


def _merge(s, report, facts, at, *, inspection=False):
    auto = dict(s.get("auto_notes",{}))
    job = s["job"]
    previous_issues = auto.get("issues",[])
    _merge_issues(s,auto,report,facts,at)
    verdict = _verdict(s.get("summary",""),facts)
    kind = facts.get("kind")
    # An existing baseline belongs to the work that established it. A local
    # step cannot replace it without an explicit, reviewed structural change.
    modern = s.get("context_version",0)>=3
    changed_issues = previous_issues!=auto.get("issues",[])
    incidental = inspection and ("progress" in auto or "project" in auto)
    update_progress = not incidental or (changed_issues and "verdict" not in auto)
    if modern and kind in ("none","finding"):
        update_progress = False
    progress = ""
    for key, sources in (("project",("report","review")), ("progress",("review","report"))):
        if key=="progress" and not update_progress:
            continue
        if key=="project" and modern:
            if kind=="none" or ("project" in auto and (inspection or kind!="project")):
                continue
        for source in sources:
            value = _fact((report if source=="report" else facts).get(key))
            if not value:
                continue
            if key=="progress" and PENDING_REVIEW.search(value):
                if source=="review":
                    continue
                value = PENDING_REVIEW.sub("已收到 Gemini 验收结论",value)
            same = key in auto and compaction.equivalent(value,auto[key]["text"])
            if same and (key=="project" or ((inspection or kind) and verdict==auto.get("verdict",{}).get("text",""))):
                break
            auto[key] = _item(value,job,source,at)
            if key=="progress":
                progress = value
            break
    if progress or (update_progress and (not modern or "progress" not in auto)):
        auto.pop("verdict",None)
        if verdict:
            auto["verdict"] = _item(verdict,job,"review",at)
    if auto!=s.get("auto_notes",{}):
        s.update(auto_notes=auto,notebook_version=s.get("notebook_version",0)+1)
    return progress, verdict


def complete(s, facts):
    """Only a verified done turn can publish the staged evidence to future work."""
    report = s.pop("context_receipt",None)
    if not s.get("remember") or not s.get("use_memory",True) or report is None or not s.get("step"):
        return
    facts = facts if isinstance(facts,dict) else {}
    at = datetime.now().astimezone().isoformat(timespec="seconds")
    modern = s.get("context_version",0)>=3
    inspection = modern and (s.get("permission")=="read" or
                              (s.get("mode")=="read" and not report.get("write_step")))
    prior = s.get("auto_notes",{})
    established = any(k in prior for k in ("project","progress"))
    progress, verdict = _merge(s, report, facts, at, inspection=inspection)
    checkpoint = _fact(facts.get("checkpoint"), 160)
    if PENDING_REVIEW.search(checkpoint):
        checkpoint = ""
    if modern and facts.get("kind")=="none":
        return
    if inspection and established:
        # A repeated audit may change real issues. It must not create a new
        # historical entry unless review identified a distinct reusable fact.
        if facts.get("kind")!="finding" or not checkpoint:
            return
        known = [i["text"] for i in _entries(s.get("auto_notes",{}))]
        known.extend(row[field] for group in WORK_HISTORY for row in s.get(group,[])
                     for field in ("progress","checkpoint") if field in row)
        if any(compaction.equivalent(checkpoint,text) for text in known):
            return
    # A migrated baseline or a long-lived milestone may only exist in the
    # active snapshot. Give it one bounded, attributable slot on replacement.
    old = prior.get("progress",{})
    passed = prior.get("verdict",{})
    if (modern and progress and old.get("job") and old["job"]!=s["job"] and old.get("source") in ("review","report")
            and passed.get("job")==old["job"] and passed.get("text")=="通过"
            and not any(r["job"]==old["job"] for field in WORK_HISTORY for r in s.get(field,[]))):
        compaction.record(s,_fact(old["text"]),"","通过",job=old["job"],milestone=True)
    compaction.record(s, progress, checkpoint or report.get("artifact",""), verdict,
                      milestone=bool(report.get("write_step") and progress and verdict=="通过"))


def pending_review_note(s):
    """Only repair a still-present, stale automatic note from the last completed job."""
    progress = s.get("auto_notes",{}).get("progress",{})
    return (s.get("phase")=="done" and s.get("step") and s.get("remember") and s.get("use_memory",True)
            and s.get("payload_source") in ("codex","manual") and progress.get("job")==s["job"]
            and progress.get("source")=="report" and PENDING_REVIEW.search(progress.get("text","")))


def reconcile(s, facts):
    """Reconcile a verified old review without replaying user approvals or issue closures."""
    if not pending_review_note(s):
        return
    progress = s["auto_notes"]["progress"]
    local = dict(s,context_receipt={})
    stage(local,s.get("payload",""))
    if local["context_receipt"].get("progress")!=progress["text"]:
        return
    # Existing entries already contain the report's changes. Do not touch
    # previous tasks or recreate a cleared notebook during a later idle scan.
    review = dict(facts) if isinstance(facts,dict) else {}
    review.pop("project",None)
    _merge(s,{"progress":progress["text"]},review,
           progress.get("at",s.get("updated","")))


def remove_job(s,job):
    """Delete automatic records from that task, keeping manually approved notes."""
    auto = s.get("auto_notes",{})
    kept = {k:auto[k] for k in STATUS_FIELDS if k in auto and auto[k]["job"]!=job}
    issues = [i for i in auto.get("issues",[]) if i["job"]!=job]
    if issues:
        kept["issues"] = issues
    pending = [i for i in s.get("suggestions",[]) if i["job"]!=job]
    changed = kept!=auto or pending!=s.get("suggestions",[])
    for field in (*WORK_HISTORY, "history_context"):
        entries = s.get(field, [])
        filtered = [row for row in entries if row["job"]!=job]
        if filtered!=entries:
            s[field] = filtered
            changed = True
    if changed:
        s.update(auto_notes=kept,suggestions=pending,notebook_version=s.get("notebook_version",0)+1)
        if kept!=auto and (prior := s.get("auto_context")):
            # Retain only the intersection. Never add a fact that did not fit
            # in the original request, or change an in-flight issue number.
            current = snapshot(s)
            remaining = {k:v for k,v in prior.items() if k!="issues" and current.get(k)==v}
            issues = {k:v for k,v in prior.get("issues",{}).items() if current.get("issues",{}).get(k)==v}
            if issues:
                remaining["issues"] = issues
            s["auto_context"] = remaining
    return changed


def configure(s, action):
    """Local controls deliberately return no memory contents to the caller."""
    if action not in ("on", "off", "clear", "status"):
        raise ValueError("Unknown memory action.")
    if action in ("on", "off"):
        s["use_memory"] = action=="on"
    if action in ("off", "clear"):
        # Do not let a waiting review republish a revoked snapshot.
        s["remember"] = False
        revoke_auto_progress(s)
        release(s)
    if action=="clear":
        for field in (*WORK_HISTORY, "auto_notes", "notes", "suggestions", "progress_used", "progress_lines"):
            s.pop(field, None)
        s["context_version"] = CONTEXT_VERSION  # Do not regenerate from a legacy receipt.
        s["notebook_version"] = s.get("notebook_version", 0) + 1
    return {"enabled":s.get("use_memory", True)}


def recall(s, goal, budget=1600):
    """Rank complete lines by the current task, then keep a small baseline of project facts."""
    if not s.get("use_memory", True):
        return {}
    query = compaction.terms(goal)
    lines = []
    for topic in TOPICS:
        note = safe_note(s.get("notes", {}).get(topic, ""))
        for line in note.splitlines():
            if line.strip():
                score = len(query & compaction.terms(line)) * 10 + (topic in ("project", "preferences"))
                lines.append((score, topic, line.strip()))
    selected = {}
    for _, topic, line in sorted(lines, key=lambda item: -item[0]):
        candidate = {**selected, topic: "\n".join(filter(None, [selected.get(topic), line]))}
        if compaction.size(candidate) <= budget:
            selected = candidate
    return selected
