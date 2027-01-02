"""Codex choices are fixed at submission and never change the CLI preferences."""
from __future__ import annotations

import json
import re
from .codex_model import _home, cli_default


EFFORTS = ("low","medium","high","xhigh","max")
STRATEGIES = ("standard", "deep")
# Older tasks and saved report drafts require their exact original prompts.
LEGACY_STRATEGIES = {
    "fast": "快速。直接完成必要改动，最后只检查最关键的使用路径。",
    "standard": "标准。按用户目标实现，在交付前集中检查核心功能。",
    "deep": "深度。先考虑架构、风险和边界，交付前将必要的边界检查合并到同一轮。",
}
CHECK_ROUND = ("全部实现后只做一次集中检查。同一轮的独立检查分开执行，分别设置超时，逐项记录结果。"
               "单项失败或超时时保留已完成的结果，继续其余独立检查，依赖失败项的检查注明未验证。")
FINAL_CHECK = ("执行期间不穿插测试、截图对比、试跑或反复构建。"
               f"{CHECK_ROUND}非交互命令避免等待标准输入，语法检查和浏览器检查分开运行。"
               "失败或无法检查时如实报告，不自行循环修复、复测或追加检查。"
               "若用户明确要求特定测试，按其要求执行。")


def model_catalog():
    """Use the local Codex catalog. Never send credentials or run a model to enumerate it."""
    models = {}
    try:
        data = json.loads((_home()/"models_cache.json").read_text(encoding="utf-8-sig"))
        for entry in data.get("models",[]):
            slug = entry.get("slug")
            if (entry.get("visibility")!="list" or entry.get("supported_in_api") is False
                    or not isinstance(slug,str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:/+-]{0,99}",slug)):
                continue
            levels = [v.get("effort") for v in entry.get("supported_reasoning_levels",[])]
            models[slug] = [v for v in EFFORTS if v in levels]
    except (OSError, ValueError, AttributeError, TypeError, RecursionError):
        pass
    return models


def options(value=None, *, saved=False):
    if value is None:
        value = {}
    if not isinstance(value,dict) or set(value)-{"model","effort","strategy"}:
        raise ValueError("Invalid Codex options.")
    model, effort, strategy = (value.get("model","auto"),value.get("effort","auto"),
                               value.get("strategy","standard"))
    if (not isinstance(model,str) or not isinstance(strategy,str)
            or (strategy not in STRATEGIES and not (saved and strategy=="fast"))
            or effort not in ("auto",*EFFORTS)):
        raise ValueError("Invalid Codex options.")
    catalog = model_catalog()
    if model!="auto" and model not in catalog:
        raise ValueError("This Codex model is no longer available. Select another model.")
    name = (cli_default() or {}).get("name") if model=="auto" else model
    if effort!="auto" and name in catalog and effort not in catalog[name]:
        raise ValueError("Choose a supported reasoning effort for this model.")
    return dict(model=model,effort=effort,strategy=strategy)


def resolve(job):
    choice = options(job.get("execution"), saved=True)
    model = choice["model"]
    level = choice["effort"]
    if level=="auto":
        suggested = job.get("suggested_effort")
        default = "low" if job["mode"]=="read" else "medium"
        standard = suggested if suggested in ("low","medium","high") else default
        level = {"fast":"low","standard":standard,"deep":"xhigh"}[choice["strategy"]]
        name = (cli_default() or {}).get("name") if model=="auto" else model
        supported = model_catalog().get(name,EFFORTS)
        level = min(supported,key=lambda v:abs(EFFORTS.index(v)-EFFORTS.index(level)),default="")
    return ("" if model=="auto" else model),level
