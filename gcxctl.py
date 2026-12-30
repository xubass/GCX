"""Local Antigravity/terminal entry point. No background model calls."""
from __future__ import annotations

import argparse
import json
import sys
import os
from pathlib import Path

def installed_cli():
    """Keep an existing Antigravity entry on the release paired with this checkout."""
    root = Path(__file__).resolve().parent
    if (root/"release.json").exists() or os.getenv("GCX_HOME") or "install-skill" in sys.argv[1:]:
        return None
    app = Path(os.environ.get("LOCALAPPDATA", Path.home()))/"Programs/GCX"
    try:
        state = json.loads((app/"active.json").read_text("utf-8-sig"))
        if not state.get("Source") or Path(state["Source"]) != root:
            return None
        import re
        if not re.fullmatch(r"\d+\.\d+\.\d+-[a-f0-9]{16}", state["Current"]):
            return None
        release = app/"versions"/state["Current"]
        if (release/"release.json").is_file() and (release/"runtime/python.exe").is_file():
            return release
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        pass
    return None


if __name__ == "__main__" and (release := installed_cli()):
    import subprocess
    sys.exit(subprocess.call([release/"runtime/python.exe", "-B", "-X", "utf8",
                              release/"gcxctl.py", *sys.argv[1:]]))


from gcx.state import Store, control, enqueue
from gcx.adapters import CX, DELEGATE, ROOT, DEFAULT_MODEL, TASK_MODELS, Codex, Desktop, build
from gcx.instance import launch
from gcx.execution import EFFORTS, STRATEGIES
from gcx.outputs import public_result, task_files
from gcx.router import submit_report

SKILL_DIR = Path.home()/".gemini/config/skills/gcx"


def install():
    body = (ROOT/"skills/gcx/SKILL.md").read_text(encoding="utf-8")
    body = body.replace("@GCXCTL@", str(ROOT/"gcxctl.py"))
    dest = SKILL_DIR/"SKILL.md"
    if dest.exists():
        if dest.read_text(encoding="utf-8") == body:
            return {"skill":str(dest), "state":"已安装"}
        raise ValueError(f"{dest} 已存在且内容不同，未覆盖。")
    SKILL_DIR.mkdir(parents=True, exist_ok=True)
    with dest.open("x", encoding="utf-8") as f:
        f.write(body)
    return {"skill":str(dest), "state":"已安装"}


def main():
    parser = argparse.ArgumentParser(description="GCX · Windows 版 Gemini、Antigravity 和 Codex 的项目控制台")
    parser.add_argument("--workspace", default=os.getcwd())
    ops = parser.add_subparsers(dest="op", required=True)
    ops.add_parser("doctor").add_argument("--desktop", action="store_true", help="检查桌面端控件，不返回消息内容")
    ops.add_parser("usage", help="只读查询 Gemini 桌面端和 Codex CLI 的账号额度，不发送消息")
    for op in ("open", "status", "pause", "resume", "cancel", "install-skill", "cx"):
        ops.add_parser(op)
    report = ops.add_parser("submit-report", help="在 GCX 工作模式下提交已确认未发出的本地回执")
    report.add_argument("--job", required=True, help="原任务编号")
    report.add_argument("--tag", required=True, help="原回执轮次")
    for op in ("submit", "reply"):
        sub = ops.add_parser(op)
        sub.add_argument("text", nargs="?", default="-", help="任务内容，- 从 UTF-8 stdin 读取")
        sub.add_argument("--source", choices=["antigravity", "cli"], default="cli")
        if op == "submit":
            sub.add_argument("--model", choices=TASK_MODELS, default=DEFAULT_MODEL, help="Gemini 任务模型")
            sub.add_argument("--codex-model", default="auto",help="本机可选的 Codex 模型名称")
            sub.add_argument("--effort",choices=("auto",*EFFORTS),default="auto")
            sub.add_argument("--strategy",choices=STRATEGIES,default="standard")
        sub.add_argument("--no-open", action="store_true", help="仅入队，不启动控制台")
    args = parser.parse_args()
    if args.op == "usage":
        from gcx.usage import READERS, sample
        return {name:sample(reader) for name, reader in READERS.items()}
    if args.op == "install-skill":
        return install()
    if args.op == "doctor":
        result = dict(python=sys.executable, cx=CX.is_file(), oil_delegate=DELEGATE.is_file(),
                    desktop_adapter=str(build()), antigravity_skill=(SKILL_DIR/"SKILL.md").is_file())
        if args.desktop:
            result["controls"] = {k:v for k,v in Desktop().inspect().items() if k not in ("title","chat","last")}
        return result
    store = Store(args.workspace)
    if args.op == "cx":
        data = Codex(store.path).pull()
        return {k:data.get(k) for k in ("workspace","codex_session_id","goal","milestones","latest_summary")}
    if args.op == "open":
        return {"console":launch(store), "workspace":store.path}
    if args.op=="submit-report":
        # Only update the local queue. The GCX window owns the desktop,
        # connection checks and the actual delivery to Gemini.
        with store.update() as s:
            submit_report(s,args.job,args.tag)
        return {"console":launch(store),"job":args.job,"phase":"report"}
    if args.op == "status":
        result = store.status()
        if result["job"] and result["phase"] in ("done","error","cancelled","held","report"):
            output = public_result(task_files(store,result["job"]))
            if output["files"] or output["status"]=="failed":
                result["output"] = output
        return result
    if args.op in {"submit", "reply"}:
        text = sys.stdin.buffer.read().decode("utf-8-sig") if args.text == "-" else args.text
        with store.update() as s:
            if args.op == "submit":
                enqueue(s, text, args.source, model=args.model,
                        execution=dict(model=args.codex_model,effort=args.effort,strategy=args.strategy))
            else:
                control(s, "reply", text)
        if not args.no_open:
            return {**store.status(), "console":launch(store)}
    elif args.op != "status":
        with store.update() as s:
            control(s, args.op)
    return store.status()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    try:
        print(json.dumps(main(), ensure_ascii=False, indent=2))
    except Exception as exc:
        print(json.dumps({"error":str(exc)}, ensure_ascii=False))
        sys.exit(1)
