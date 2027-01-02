"""Map the original /cx bridge's Chinese status messages to the English UI.
User text, model answers, filenames and existing SQLite records stay untouched.
"""
import json
import re
from . import knowledge, reports
from .adapters import CHAT_CHANGED, CHAT_UNREAD
from .state import unsent_chat

AUTHORS = {
    "控制台":("user","You",""),"命令行":("user","You","CLI"),
    "用户补充":("user","You","Reply"), "用户指令":("user","You","Task instruction"),
    "Antigravity":("user","You","Antigravity"),
    "人工摘要":("user","You","Reviewed summary"),
    "Gemini":("user","You","Gemini Desktop"),
    "Gemini · 只读":("gemini","Gemini","Read-only request"),
    "Gemini · 申请写入":("gemini","Gemini","Edit request"),
    "Gemini · 项目修改":("gemini","Gemini","Project edits"),
    "Gemini · 方案":("gemini","Gemini","Plan and acceptance criteria"),
    "Gemini · 提问":("gemini","Gemini","Question"),
    "Gemini · 结论":("gemini","Gemini","Summary"),
    "Gemini · 对话":("gemini","Gemini","Summary"),
    "系统":("system","GCX",""),"需检查":("issue","GCX",""),
    "Codex":("codex","Codex","Execution report"),
}

MESSAGES = {
    "已保留原回执，将仅发送文字":"GCX kept the original report. Gemini will review the text only.",
    "正在请 Gemini 补齐方案和验收条件":"Asking Gemini for the missing plan and acceptance criteria before editing.",
    "正在请 Gemini 展示方案":"Asking Gemini to present a proposal before editing.",
    "Gemini 回复格式异常":"Asking Gemini to reformat its reply once. No action has been taken.",
    "Gemini 已回复，但格式无效":"Gemini replied in an invalid format. No action was taken. Check the original reply.",
    "已拦截重复验收，正在":"GCX blocked a duplicate check and asked Gemini to review the existing report.",
    "已拦截重复验收，保留":"GCX blocked a duplicate check. The original report is available. Codex did not run again.",
    "Gemini 未提供方案和验收条件":"Gemini did not provide a plan and acceptance criteria. Edits were blocked.",
    "正在核对原派单并提交本地回执":"Checking the original request and submitting the saved report.",
    "已连接":"Connected", "已同步":"Synced", "已断开":"Disconnected",
    "Gemini 正在回答":"Gemini is responding", "正在核对新消息":"Reading the reply",
    "任务已更新":"Task updated", "等待检查":"Review required", "已停止":"Stopped",
    "已回传状态":"Status sent", "发送待检查":"Check the last message",
    "正在确认发送":"Checking delivery in Gemini",
    "正在核对原消息":"Checking the original message without resending it.",
    "已提交给 Gemini":"Sent to Gemini", "派单待检查":"Check the last request",
    "Codex 已返回":"Codex finished", "后续步骤已暂停":"Paused",
    "Gemini 中有草稿":"There is a draft in Gemini. Clear it to continue.",
    "当前项目有未结束":"Finish or cancel the current task first.",
    "当前任务已变化":"The task changed. Review it again.",
    "当前状态无法执行":"This action is no longer available.",
    "没有运行中的任务":"No task is running.",
    "请填写":"Enter a task or a reply of up to 2,800 characters.",
    "请选择有效":"Choose an existing project folder.",
    "已暂停后续步骤":"Paused. Any request already in progress will finish.",
    "已继续":"Resumed.", "等待当前调用返回":"Cancelling after the current request finishes.",
    "已取消":"Cancelled. Existing edits are preserved.",
    "已撤回补充指令":"Instruction withdrawn.",
    "已批准本轮":"Approved edits for this step only.",
    "无效的任务权限":"Choose a valid task permission.",
    "仅本次任务可修改":"Project edits are allowed for this task only. No further prompts are required.",
    "本次任务只读":"This task is read only. File edits are blocked.",
    "只读任务已拦截":"GCX blocked an edit in read-only mode. Start a new task with editing enabled to make changes.",
    "该 Gemini 对话已绑定":"This chat belongs to another project. Open a new chat in Gemini.",
    "报告可能含敏感":"The report needs review. Check /cx, then enter a short summary that is safe to share.",
    reports.EMPTY:"Codex returned an empty report. Check /cx before sharing a summary.",
    reports.LONG:"The report is long or incomplete. Check /cx before sharing a summary.",
    reports.SENSITIVE:"The report may contain private information. Remove it before sharing a summary.",
    reports.CODE:"The report contains a code block. Review it and enter a plain text summary.",
    reports.STATUS:"Codex finished this step. Review the local result and enter a summary. No new request was sent.",
    "版本查询需要本机":"The version requires a local read. GCX rejected an unverified answer.",
    "已保留 Codex 实测版本":"GCX kept the local version report above without repeating the check.",
    "Gemini 回复格式":"Gemini returned an unexpected response. No task was dispatched.",
    "Codex 已返回报告，Gemini 验收回复不完整":"Codex returned its report. The Gemini review is incomplete. Check the original reply without rerunning the task.",
    "Gemini 的轮次":"Could not verify the Gemini reply. No task was dispatched.",
    "已达到":"Step limit reached. Review the results before starting a follow-up.",
    "上次在外部":"The last request was interrupted. Check Gemini and /cx before retrying.",
    "请先在 Gemini":"Open a dedicated chat in Gemini Desktop first.",
    "请切回原对话":"Reopen the original chat or cancel the pending task before switching.",
    "请切回项目":"Switch back to this project's chat in Gemini Desktop.",
    "请在 Gemini 切回":"Switch back to this project's chat in Gemini Desktop.",
    "等待 Gemini 回答超过 5 分钟，未自动重发。":"Gemini timed out. GCX did not resend the request.",
    "等待 Gemini 超时，未自动重发。":"Gemini timed out. GCX did not resend the request.",
    "等待 Gemini":"Gemini timed out. Check the chat before retrying.",
    "Gemini 当前问题":"The active message changed. GCX stopped to avoid mixing tasks.",
    "本轮写入":"This edit request was not approved. GCX stopped.",
    "发送未确认":"Delivery could not be verified. Check the Gemini chat before trying again.",
    "/cx 调用失败。You’ve hit your usage limit":"Codex reached its usage limit. This step did not finish.",
    "/cx 调用失败。You've hit your usage limit":"Codex reached its usage limit. This step did not finish.",
    "/cx 调用失败":"Codex could not finish this step. Check the /cx session for details.",
    "当前目录暂时":"No external progress is available for this project.",
    "/cx 返回的项目":"The external progress belongs to a different project.",
    "请只打开一个":"Open a task in a single Gemini Desktop window.",
    "未识别到 Gemini":"Open a chat in Gemini Desktop and try again.",
    "有多个输入框":"Keep just one Gemini chat open.",
    "存在多个发送":"More than one Send button was found. Open a Gemini task.",
    "请等回答":"Wait for Gemini to finish and clear any unsent draft.",
    "当前对话尚未":"This thread is not ready. Open a task in Gemini Desktop.",
    "请关闭临时":"Exit temporary mode and open a Gemini task.",
    "无法核对":"Could not verify the new chat. Return to the GCX chat in Gemini and reconnect.",
    "握手超时":"Connection timed out. Check Gemini Desktop and try again.",
    "未找到":"Could not locate the local bridge. Check your /cx and oil-delegate installation.",
    "工作区已":"The project folder is no longer available.",
}


def english(value):
    text = str(value)
    if not re.search(r"[\u4e00-\u9fff]", text):
        return text
    step = re.fullmatch(r"第 (\d+) 步已交给 /cx · (.*)",text)
    if step:
        mode = "read-only" if step[2] == "read" else "workspace edits"
        return f"Step {step[1]} sent to Codex for {mode}."
    for key, message in MESSAGES.items():
        if text.startswith(key):
            return message
    return "The Gemini chat changed or could not be read. Check the window before reconnecting."


def as_events(rows):
    previous={}
    for row in rows:
        event=as_event(row,previous.get(row[2],""))
        previous[event["job"]]=event["text"] if event.get("notSent") else ""
        yield event


def as_event(row, previous=""):
    key, at, job, who, message, *model = row
    role, author, kind = AUTHORS.get(who,("user",who,""))
    approval = who=="控制台" and message=="已批准本轮工作区写入。" and not job.startswith("chat-")
    body = english(message) if role in ("system","issue") or approval else message
    if who=="Codex":
        body = knowledge.public_report(message)
    if approval:
        role, author = "system","GCX"
    event = dict(id=key, at=at, job=job, role=role, author=author, kind=kind, text=body)
    if model and model[0]:
        event["codexModel"] = dict(name=model[0], effort=model[1])
    if len(model)>2 and model[2] and job.startswith("chat-"):
        event["chatTrace"] = json.loads(model[2])
        reason=unsent_chat(event["chatTrace"],message,previous)
        if role=="issue" and reason:
            event["notSent"]=True
            event["text"]=english(reason)
        elif role=="issue" and message==CHAT_CHANGED and any(stage=="wait" for stage,_ in event["chatTrace"]):
            # Older records also used the pre-send warning for a failed read.
            event["text"]=CHAT_UNREAD
    if len(model)>3 and model[3] and job.startswith("chat-"):
        event["imageCount"]=model[3]
    return event
