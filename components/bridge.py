#!/usr/bin/env python3
"""Bidirectional session & progress bridge between Antigravity and Codex."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

HOME = Path.home()
BRIDGE_DIR = HOME / ".oil-delegate" / "bridge"
CODEX_DIR = HOME / ".codex"
DELEGATE_SCRIPT = HOME / ".agents" / "skills" / "oil-delegate" / "scripts" / "delegate.py"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def norm_ws(ws: str) -> str:
    return str(Path(ws).expanduser().resolve())


def ws_key(ws: str) -> str:
    norm = os.path.normcase(norm_ws(ws))
    base = re.sub(r"[^a-z0-9._-]+", "-", Path(norm).name.lower()).strip("-") or "root"
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:8]
    return f"{base}-{digest}"


def state_file_for(ws: str) -> Path:
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    return BRIDGE_DIR / f"{ws_key(ws)}.json"


def latest_pointer_file() -> Path:
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    return BRIDGE_DIR / "latest.json"


def detail_file_for(ws: str) -> Path:
    BRIDGE_DIR.mkdir(parents=True, exist_ok=True)
    return BRIDGE_DIR / f"{ws_key(ws)}-detail.md"


def store_tiered_text(ws: str, text: str, limit: int = 1200) -> dict[str, Any]:
    """Keep stdout summary compact while persisting full large reports with a line-numbered TOC."""
    text = (text or "").strip()
    if len(text) <= limit:
        return {"preview": text, "truncated": False, "detail_path": None, "detail_toc": []}
    dpath = detail_file_for(ws)
    dpath.write_text(text, encoding="utf-8")
    lines = text.splitlines()
    toc = []
    for idx, line in enumerate(lines, start=1):
        s = line.strip()
        if s.startswith("#") or re.match(r"^(?:[一二三四五六七八九十]+、|\d+\.\s+\*\*)", s):
            toc.append(f"L{idx}: {s[:80]}")
    return {
        "preview": text[:limit] + "\n...(内容较长，完整全文已自动转存至 detail_path，可按 detail_toc 行号按需读取局部)",
        "truncated": True,
        "total_chars": len(text),
        "total_lines": len(lines),
        "detail_path": str(dpath),
        "detail_toc": toc[:30],
    }


def load_json(path: Path) -> dict[str, Any] | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return None


def save_state(state: dict[str, Any]) -> Path:
    ws = norm_ws(state["workspace"])
    state["workspace"] = ws
    state["project_slug"] = ws_key(ws)
    state["updated_at"] = now_iso()
    target = state_file_for(ws)
    payload = json.dumps(state, ensure_ascii=False, indent=2)
    target.write_text(payload, encoding="utf-8")
    latest_pointer_file().write_text(
        json.dumps(
            {
                "workspace": ws,
                "project_slug": state["project_slug"],
                "state_path": str(target),
                "codex_session_id": state.get("codex_session_id"),
                "updated_at": state["updated_at"],
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    return target


def resolve_workspace(explicit_ws: str | None) -> str | None:
    if explicit_ws:
        return norm_ws(explicit_ws)
    ptr = load_json(latest_pointer_file())
    if ptr and ptr.get("workspace"):
        return norm_ws(ptr["workspace"])
    return None


def load_or_init_state(ws: str) -> dict[str, Any]:
    ws = norm_ws(ws)
    existing = load_json(state_file_for(ws))
    if existing:
        return existing
    return {
        "workspace": ws,
        "project_slug": ws_key(ws),
        "codex_session_id": None,
        "thread_name": None,
        "goal": "",
        "commander_note": "",
        "latest_summary": "",
        "last_sender": None,
        "milestones": [],
        "history": [],
        "created_at": now_iso(),
        "updated_at": now_iso(),
    }


def read_text_arg(val: str | None) -> str:
    if val is None:
        return ""
    if val == "-":
        return sys.stdin.read().strip()
    return val.strip()


def load_thread_names() -> dict[str, str]:
    idx = CODEX_DIR / "session_index.jsonl"
    names: dict[str, str] = {}
    if not idx.is_file():
        return names
    try:
        with idx.open("r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                    if obj.get("id") and obj.get("thread_name"):
                        names[obj["id"]] = obj["thread_name"]
                except Exception:
                    continue
    except Exception:
        pass
    return names


def extract_rollout_info(rollout_path: Path, max_chars: int = 1200) -> dict[str, Any] | None:
    sid = None
    cwd = None
    originator = None
    started_ts = None
    last_final_text = ""
    last_any_text = ""
    try:
        with rollout_path.open("r", encoding="utf-8", errors="replace") as fh:
            for idx, line in enumerate(fh):
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except Exception:
                    continue
                rtype = obj.get("type")
                if rtype == "session_meta":
                    p = obj.get("payload") or {}
                    sid = p.get("id") or sid
                    cwd = p.get("cwd") or cwd
                    originator = p.get("originator") or originator
                    started_ts = obj.get("timestamp") or started_ts
                elif rtype == "response_item":
                    p = obj.get("payload") or {}
                    if p.get("role") == "assistant":
                        chunks = [
                            c.get("text", "")
                            for c in (p.get("content") or [])
                            if isinstance(c, dict) and c.get("type") in ("output_text", "text")
                        ]
                        txt = "\n".join(t for t in chunks if t).strip()
                        if txt:
                            last_any_text = txt
                            if p.get("phase") == "final_answer":
                                last_final_text = txt
    except Exception:
        return None
    if not sid:
        return None
    chosen = last_final_text or last_any_text
    if len(chosen) > max_chars:
        chosen = chosen[:max_chars] + "\n...(已截断，详见原会话)"
    return {
        "session_id": sid,
        "cwd": norm_ws(cwd) if cwd else None,
        "originator": originator,
        "started_at": started_ts,
        "mtime": rollout_path.stat().st_mtime,
        "last_assistant_message": chosen,
        "rollout_path": str(rollout_path),
    }


def discover_codex_session(target_ws: str | None = None, max_scan: int = 30, max_chars: int = 1200) -> dict[str, Any] | None:
    sessions_root = CODEX_DIR / "sessions"
    if not sessions_root.is_dir():
        return None
    files = sorted(
        sessions_root.rglob("rollout-*.jsonl"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )[:max_scan]
    want_norm = os.path.normcase(norm_ws(target_ws)) if target_ws else None
    names = load_thread_names()
    for f in files:
        info = extract_rollout_info(f, max_chars=max_chars)
        if not info:
            continue
        if want_norm:
            if not info.get("cwd") or os.path.normcase(info["cwd"]) != want_norm:
                continue
        info["thread_name"] = names.get(info["session_id"])
        return info
    return None


def git_snapshot(ws: str, max_lines: int = 35) -> dict[str, Any]:
    p = Path(ws)
    if not p.is_dir():
        return {"exists": False}
    try:
        inside = subprocess.run(
            ["git", "-C", ws, "rev-parse", "--is-inside-work-tree"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
        if inside.returncode == 0 and inside.stdout.strip() == "true":
            st = subprocess.run(
                ["git", "-C", ws, "status", "--short", "--branch"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            df = subprocess.run(
                ["git", "-C", ws, "diff", "--stat"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=5,
            )
            st_lines = [l for l in st.stdout.splitlines() if l.strip()]
            df_lines = [l for l in df.stdout.splitlines() if l.strip()]
            return {
                "is_git": True,
                "status_short": "\n".join(st_lines[:max_lines]),
                "status_truncated": len(st_lines) > max_lines,
                "diff_stat": "\n".join(df_lines[:max_lines]),
            }
    except Exception:
        pass
    # Fallback for non-git folders: list top recently modified files
    items = []
    for child in sorted(p.iterdir(), key=lambda x: x.stat().st_mtime, reverse=True)[:15]:
        items.append(
            {
                "name": child.name + ("/" if child.is_dir() else ""),
                "size": child.stat().st_size if child.is_file() else None,
            }
        )
    return {"is_git": False, "recent_entries": items}


def append_history(state: dict[str, Any], sender: str, action: str, summary: str) -> None:
    hist = list(state.get("history") or [])
    hist.append(
        {
            "time": now_iso(),
            "sender": sender,
            "action": action,
            "summary": summary[:400],
        }
    )
    state["history"] = hist[-12:]


def parse_milestones_spec(spec: str) -> list[dict[str, str]]:
    spec = spec.strip()
    if not spec:
        return []
    if spec.startswith("["):
        return json.loads(spec)
    out = []
    for part in spec.split("|"):
        part = part.strip()
        if not part:
            continue
        if "=" in part:
            title, status = part.rsplit("=", 1)
        else:
            title, status = part, "pending"
        out.append({"title": title.strip(), "status": status.strip()})
    return out


def cmd_push(args: argparse.Namespace) -> int:
    ws = norm_ws(args.workspace or os.getcwd())
    state = load_or_init_state(ws)
    summary = read_text_arg(args.summary)
    sid = args.session or os.environ.get("CODEX_THREAD_ID")
    discovered = discover_codex_session(target_ws=ws, max_chars=args.max_chars)
    if not sid and discovered:
        sid = discovered["session_id"]
    if sid:
        state["codex_session_id"] = sid
    if discovered and discovered.get("thread_name"):
        state["thread_name"] = discovered["thread_name"]
    if not summary and discovered and discovered.get("last_assistant_message"):
        summary = discovered["last_assistant_message"]
    if summary:
        tiered = store_tiered_text(ws, summary, limit=args.max_chars)
        state["latest_summary"] = tiered["preview"]
        state["detail_path"] = tiered["detail_path"]
        state["detail_toc"] = tiered["detail_toc"]
    if args.goal:
        state["goal"] = args.goal.strip()
    if args.note:
        state["commander_note"] = read_text_arg(args.note)
    state["last_sender"] = args.sender
    append_history(state, args.sender, "push", summary or args.goal or "state updated")
    saved = save_state(state)
    print(
        json.dumps(
            {
                "status": "BRIDGE_PUSHED",
                "workspace": ws,
                "codex_session_id": state.get("codex_session_id"),
                "thread_name": state.get("thread_name"),
                "last_sender": args.sender,
                "state_path": str(saved),
                "next_step": (
                    "切到 Antigravity 输入“接单”或“/cx”即可立即拉取该会话并开始规划指挥。"
                    if args.sender == "codex"
                    else "已同步到桥接站，Codex 端也可通过 pull 查看最新规划。"
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_pull(args: argparse.Namespace) -> int:
    ws = resolve_workspace(args.workspace)
    discovered = None
    if args.auto_discover:
        discovered = discover_codex_session(target_ws=args.workspace, max_chars=args.max_chars)
        if discovered and discovered.get("cwd") and not args.workspace:
            # Prefer newer live Codex session if no bridge exists yet or if user asks to attach latest
            ptr = load_json(latest_pointer_file())
            if not ws or args.prefer_latest_codex or not ptr:
                ws = discovered["cwd"]
    if not ws and discovered and discovered.get("cwd"):
        ws = discovered["cwd"]
    if not ws:
        print(
            json.dumps(
                {
                    "status": "NO_ACTIVE_BRIDGE",
                    "hint": "尚未发现桥接记录，请传入 --workspace 或加 --auto-discover 自动挂载最近的 Codex 会话。",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1

    state = load_or_init_state(ws)
    if args.auto_discover:
        ws_disc = discover_codex_session(target_ws=ws, max_chars=args.max_chars) or discovered
        if ws_disc and ws_disc.get("cwd") and os.path.normcase(ws_disc["cwd"]) == os.path.normcase(ws):
            if not state.get("codex_session_id") or args.prefer_latest_codex:
                state["codex_session_id"] = ws_disc["session_id"]
                state["thread_name"] = ws_disc.get("thread_name")
            if (not state.get("latest_summary") or args.prefer_latest_codex) and ws_disc.get("last_assistant_message"):
                state["latest_summary"] = ws_disc["last_assistant_message"]
                state["last_sender"] = state.get("last_sender") or "codex(auto-discovered)"
            save_state(state)

    out = {
        "status": "CONNECTED" if state.get("codex_session_id") else "WORKSPACE_ONLY",
        "workspace": state["workspace"],
        "codex_session_id": state.get("codex_session_id"),
        "thread_name": state.get("thread_name"),
        "last_sender": state.get("last_sender"),
        "goal": state.get("goal"),
        "commander_note": state.get("commander_note"),
        "milestones": state.get("milestones"),
        "latest_summary": state.get("latest_summary"),
        "detail_path": state.get("detail_path"),
        "detail_toc": state.get("detail_toc") or [],
        "git_snapshot": git_snapshot(state["workspace"]),
        "recent_history": (state.get("history") or [])[-5:],
        "updated_at": state.get("updated_at"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    ws = resolve_workspace(args.workspace)
    if not ws:
        print(json.dumps({"status": "ERROR", "error": "Missing --workspace and no active bridge."}, ensure_ascii=False))
        return 1
    state = load_or_init_state(ws)
    if args.goal:
        state["goal"] = args.goal.strip()
    if args.milestones:
        state["milestones"] = parse_milestones_spec(args.milestones)
    if args.note is not None:
        state["commander_note"] = read_text_arg(args.note)
    state["last_sender"] = "antigravity"
    append_history(state, "antigravity", "plan", state.get("commander_note") or state.get("goal") or "milestones updated")
    saved = save_state(state)
    print(
        json.dumps(
            {
                "status": "PLAN_SAVED",
                "workspace": ws,
                "codex_session_id": state.get("codex_session_id"),
                "goal": state.get("goal"),
                "milestones": state.get("milestones"),
                "commander_note": state.get("commander_note"),
                "state_path": str(saved),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    ws = resolve_workspace(args.workspace)
    if not ws:
        print(json.dumps({"status": "ERROR", "error": "Missing --workspace and no active bridge."}, ensure_ascii=False))
        return 1
    state = load_or_init_state(ws)
    print(
        json.dumps(
            {
                "status": "OK",
                "workspace": ws,
                "codex_session_id": state.get("codex_session_id"),
                "milestones": state.get("milestones"),
                "git_snapshot": git_snapshot(ws),
                "updated_at": state.get("updated_at"),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def cmd_dispatch(args: argparse.Namespace) -> int:
    ws = resolve_workspace(args.workspace)
    if not ws:
        print(json.dumps({"status": "ERROR", "error": "Missing --workspace and no active bridge."}, ensure_ascii=False))
        return 1
    Path(ws).mkdir(parents=True, exist_ok=True)
    state = load_or_init_state(ws)
    prompt = read_text_arg(args.prompt)
    if not prompt:
        print(json.dumps({"status": "ERROR", "error": "Empty --prompt"}, ensure_ascii=False))
        return 1

    sid = None if args.new_session else (args.session or state.get("commander_session_id") or state.get("codex_session_id"))

    def run_delegate(target_sid: str | None, effective_prompt: str) -> tuple[subprocess.CompletedProcess[str], dict[str, Any] | None]:
        cmd = [
            sys.executable,
            str(DELEGATE_SCRIPT),
            "run",
            "--runner",
            "codex",
            "--mode",
            args.mode,
            "--workspace",
            ws,
            "--prompt",
            effective_prompt,
            "--json",
        ]
        if target_sid:
            cmd.extend(["--session", target_sid])
        for f in args.file or []:
            cmd.extend(["--file", f])
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            return p, json.loads(p.stdout)
        except Exception:
            return p, None

    proc, res = run_delegate(sid, prompt)

    # Codex Desktop GUI holds an exclusive writer lock on its open tab thread even while idle.
    # Automatically fork a persistent headless commander_session_id seeded with the handoff summary
    # so the user can keep Codex Desktop open without lock conflicts while sharing the same bridge state!
    err_text = str((res or {}).get("error") or "")
    if sid and "already has an active writer" in err_text:
        state["desktop_session_id"] = sid
        seed_ctx = state.get("latest_summary") or ""
        seeded_prompt = (
            f"【桥接上下文继承（来自 Codex 桌面会话 {sid}）】\n{seed_ctx}\n\n{prompt}"
            if seed_ctx
            else prompt
        )
        sid = None
        proc, res = run_delegate(None, seeded_prompt)

    if res is None:
        print(
            json.dumps(
                {
                    "status": "DELEGATE_PARSE_ERROR",
                    "exit_code": proc.returncode,
                    "stdout_tail": proc.stdout[-1500:],
                    "stderr_tail": proc.stderr[-1500:],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return proc.returncode or 1

    new_sid = res.get("session_id") or sid
    if new_sid:
        state["commander_session_id"] = new_sid
        state["codex_session_id"] = new_sid
    tiered_resp = store_tiered_text(ws, res.get("response") or "", limit=1500)
    if res.get("response"):
        state["latest_summary"] = tiered_resp["preview"]
        state["detail_path"] = tiered_resp["detail_path"]
        state["detail_toc"] = tiered_resp["detail_toc"]
    state["last_sender"] = "codex"
    tag = f"dispatch({args.mode}" + (f",{args.milestone}" if args.milestone else "") + ")"
    append_history(state, "codex", tag, res.get("response") or str(res.get("error") or ""))
    save_state(state)

    out = {
        "status": res.get("status"),
        "exit_code": res.get("exit_code"),
        "workspace": ws,
        "mode": args.mode,
        "resumed_existing_session": bool(sid),
        "codex_session_id": new_sid,
        "milestone": args.milestone,
        "elapsed_seconds": res.get("elapsed_seconds"),
        "codex_response": tiered_resp["preview"],
        "response_truncated": tiered_resp["truncated"],
        "detail_path": tiered_resp["detail_path"],
        "detail_toc": tiered_resp["detail_toc"],
        "error": res.get("error"),
        "git_snapshot": git_snapshot(ws),
        "output_path": res.get("output_path"),
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0 if res.get("exit_code") == 0 else (res.get("exit_code") or 1)


def main() -> int:
    ap = argparse.ArgumentParser(description="Antigravity <-> Codex bidirectional bridge")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_push = sub.add_parser("push", help="Push project summary & session_id into bridge")
    p_push.add_argument("--workspace", help="Project directory (defaults to cwd)")
    p_push.add_argument("--sender", default="codex", choices=["codex", "antigravity"])
    p_push.add_argument("--session", help="Explicit Codex session_id (auto-detected if omitted)")
    p_push.add_argument("--goal", help="Current user goal or question")
    p_push.add_argument("--summary", help="Summary text, or '-' to read from stdin")
    p_push.add_argument("--note", help="Commander note, or '-' for stdin")
    p_push.add_argument("--max-chars", type=int, default=1500)
    p_push.set_defaults(func=cmd_push)

    p_pull = sub.add_parser("pull", help="Pull active connection, summary, plan, and git snapshot")
    p_pull.add_argument("--workspace", help="Project directory (defaults to latest active bridge)")
    p_pull.add_argument("--auto-discover", action="store_true", help="Auto-discover latest Codex session if needed")
    p_pull.add_argument("--prefer-latest-codex", action="store_true", help="Refresh session_id/summary from newest Codex rollout")
    p_pull.add_argument("--max-chars", type=int, default=1500)
    p_pull.set_defaults(func=cmd_pull)

    p_plan = sub.add_parser("plan", help="Save Commander plan & milestones to shared bridge")
    p_plan.add_argument("--workspace", help="Project directory (defaults to latest active bridge)")
    p_plan.add_argument("--goal", help="Overall goal")
    p_plan.add_argument("--milestones", help="Pipe-separated 'M1:title=done|M2:title=in_progress' or JSON array")
    p_plan.add_argument("--note", help="Commander instruction/review note, or '-' for stdin")
    p_plan.set_defaults(func=cmd_plan)

    p_disp = sub.add_parser("dispatch", help="Command connected Codex session & return report + git progress")
    p_disp.add_argument("--workspace", help="Project directory (defaults to latest active bridge)")
    p_disp.add_argument("--mode", default="read", choices=["read", "workspace-write", "write"])
    p_disp.add_argument("--session", help="Override session_id")
    p_disp.add_argument("--new-session", action="store_true", help="Start a new Codex session instead of resuming")
    p_disp.add_argument("--milestone", help="Current milestone label")
    p_disp.add_argument("--file", action="append", help="Relative entry file hint (repeatable)")
    p_disp.add_argument("--prompt", required=True, help="Task prompt, or '-' to read from stdin")
    p_disp.set_defaults(func=cmd_dispatch)

    p_chk = sub.add_parser("check", help="Lightweight git & milestone progress check")
    p_chk.add_argument("--workspace", help="Project directory (defaults to latest active bridge)")
    p_chk.set_defaults(func=cmd_check)

    args = ap.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
