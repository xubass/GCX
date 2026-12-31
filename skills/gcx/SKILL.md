---
name: gcx
description: "用户输入 /gcx，或明确要求由 Windows 版 Gemini 桌面端规划、调度本地 Codex 时，向该项目的 GCX 控制台提交需求和查询进度。原有 /cx 仍由 cx 技能处理。"
---

# GCX 桌面调度

用当前项目根目录运行下列 PowerShell 命令。GCX 通过已绑定的 Gemini 桌面对话负责规划，复用本机 cx 和 oil-delegate。不要再启动另一份 Codex 或把当前项目切换到最近的其他会话。

## 开发与验收

- Gemini 负责规划和最终验收。应尽量在一次派单内完成开发，按原始需求和 Codex 回执给出结论，不另派重复检查。
- Codex 开发过程中不穿插测试、截图对比、试跑或反复构建。实现完成后只做一次集中检查，报告结果和未验证项。检查失败如实反馈，不自行循环修复、重测。用户明确要求的特定测试优先。
- GCX 只转交任务、回执和验收结论，展示文件链接及状态。不得自行启动测试、判断作品合格或在验收异常时重发原任务。
- 用户可在输入框选择 Codex 模型、推理强度和执行策略。终端提交也可在 submit 后添加 `--codex-model 模型名`、`--effort auto|low|medium|high|xhigh|max` 和 `--strategy fast|standard|deep`。默认跟随本机模型，自动推理强度，标准策略。三种策略都只在最后检查一次。

```powershell
$gcx = "@GCXCTL@"
$project = (Get-Location).Path
$OutputEncoding = [System.Text.UTF8Encoding]::new($false)
python $gcx --workspace $project status
```

- `/gcx` 或 `/gcx 打开` 执行 `python $gcx --workspace $project open`。若未连接，请用户在 GCX 中核对项目并连接对应的 Gemini 专用对话。
- `/gcx 状态` 使用 status，简报任务号、状态、当前步骤及最新结论。需要检查旧 cx 进展时用 `cx` 代替 `status`，仅本地查看。
- `/gcx 暂停`、`/gcx 继续`、`/gcx 取消` 分别使用 pause、resume、cancel。正在执行的调用会先返回。
- `/gcx <需求>` 使用以下命令。只提交用户要求转交给 Gemini 的内容，不附加对话历史、凭据、文件或日志。用完整的单引号 here-string 传递正文。若正文出现独立的结束分隔行，改用安全的标准输入传递方式。

```powershell
@'
在这里填写用户本次需求
'@ | python $gcx --workspace $project submit --source antigravity -
```

当状态是 question 或 held 且用户提供补充时，用 reply 替换 submit。写入授权只在 GCX 控制台中由用户按轮确认。任务入队后告知任务号和状态，提示可用 `/gcx 状态` 查询。让 GCX 执行后续步骤，无需反复调用模型轮询。若状态为 error，展示原因并停止，不重复派单。
