# 开发、构建与命令行

[返回首页](../README.md) · [安装版首次使用](getting-started.md) · [数据与隐私](data.md) · [常见问题](troubleshooting.md)

## 从源码启动

要使用与 Windows 安装版 1.0.40 对应的源码，请[下载源码 ZIP](https://github.com/xubass/GCX/archive/refs/tags/v1.0.40.zip) 并解压，或在 PowerShell 中检出发布标签。

```powershell
git clone --branch v1.0.40 --single-branch https://github.com/xubass/GCX.git
Set-Location GCX
```

在 Windows x64 上准备 **Python 3.12 x64**、**Pillow**、**.NET Framework 64 位编译器**和 **WebView2 Runtime**。以下命令在源码根目录中运行。

```powershell
python.exe -VV
python.exe -m pip install Pillow
python.exe -B -X utf8 gcxctl.py doctor
.\GCX.cmd
```

如果需要隔离开发数据，请在执行上面的 `doctor` 和启动命令之前，给当前 PowerShell 会话设置环境变量。

```powershell
$env:GCX_HOME = Join-Path (Get-Location) ".build\dev-data"
```

`GCX_HOME` 隔离 GCX 的历史、设置和锁，不会给 Gemini 或 Codex 创建独立账号。请避免同时用开发版和安装版向相同项目派发任务。

首次启动会编译 [桌面窗口](../desktop/Shell.cs)，连接 Gemini 时会编译 [桌面适配器](../desktop/GeminiWindow.cs)。生成文件位于 `.build`。仓库中的 [GCX.exe](../GCX.exe) 和 [GCX.cmd](../GCX.cmd) 调用本机 Python 启动 [console.pyw](../console.pyw)。直接用浏览器打开 HTML 无法访问本地任务。

### 手动检查依赖

首次使用可按[环境检查引导](getting-started.md#首次启动)安装缺失组件。手动配置时，先安装并登录 [Gemini 桌面端](https://gemini.google/desktop/)。只使用普通对话可以跳过下面的工作模式检查。

```powershell
codex --version
codex login status
Test-Path -LiteralPath (Join-Path $HOME ".agents\skills\cx\scripts\bridge.py")
Test-Path -LiteralPath (Join-Path $HOME ".agents\skills\oil-delegate\scripts\delegate.py")
```

工作模式需要[Codex CLI](https://github.com/openai/codex) 和上面两个脚本。未登录时运行 `codex login`。如果缺少脚本，使用支持[环境检查](getting-started.md#组件与登录)的安装版补齐，或配置本机已信任的 cx、oil-delegate。`install-skill` 只配置 Antigravity 的 GCX 入口。

## 命令行与其他入口

从源码目录执行 [gcxctl.py](../gcxctl.py) 时，如果该目录与本机安装记录绑定，命令默认交给当前安装版执行。设置 `GCX_HOME` 时使用当前源码。`install-skill` 始终从当前目录安装技能。

### 诊断命令

将示例路径替换为实际项目根目录。`doctor` 检查桥接脚本、桌面适配器和可选的 Antigravity 技能。添加 `--desktop` 会检查 Gemini 窗口控件，需要先打开客户端。`cx` 可能显示本机摘要，请勿直接把原始输出贴到公开问题里。

```powershell
python.exe gcxctl.py --help
python.exe gcxctl.py doctor
python.exe gcxctl.py doctor --desktop
python.exe gcxctl.py --workspace "D:\Projects\Bookshelf" status
python.exe gcxctl.py --workspace "D:\Projects\Bookshelf" cx
python.exe gcxctl.py usage
```

若希望在工作模式中查看本机版本，在 GCX 输入「查看 Codex 版本」，或在已连接的 Gemini 对话发送 `gcx 查看 Codex 版本`。GCX 会请求一次只读核对，分别列出命令行 `codex --version`、可能指向另一份安装的 `codex.exe --version` 和 Windows 桌面应用的包版本。只想查某个入口时，可明确写「只查 Codex CLI 版本」或「只查 Codex 桌面应用版本」。

版本查询的执行回执也交给 Gemini 总结。GCX 保留原始结果，拦截重复的版本查询，不替 Gemini 生成结论。

### 提交与恢复

下面是**会启动实际任务**的提交示例。命令行提交默认使用 **修改前确认**。若需强制只读，请在桌面控制台选择 **只读**。

```powershell
python.exe gcxctl.py --workspace "D:\Projects\Bookshelf" submit "只读检查搜索框入口和测试命令" --model Neon --codex-model auto --effort medium --strategy standard
```

- `--strategy` 可选 `standard`（默认）或 `deep`。模型和推理强度只影响所提交的任务，不会改写本机 Codex 配置。
- 遇到提案时，`status` 会返回 `proposal_tag`。普通 `reply` 继续讨论。确定方向时运行 `reply "采用 B，保留搜索框" --confirm-plan 当前提案编号`，把编号换成最新的 `proposal_tag`。过期答复不能确认新方案。写入仍需在控制台单独批准。
- `submit` 和 `reply` 支持 `--no-open`，只写入本地状态，不主动打开控制台。已有窗口仍可处理请求。
- 子命令 `pause`、`resume`、`cancel` 分别用于暂停、继续和取消。已启动的调用可能先返回，已经发生的文件修改会保留。
- 只有原任务显示 **提交回执** 时，才使用 `python.exe gcxctl.py --workspace "D:\Projects\Bookshelf" submit-report --job 任务编号 --tag 回执轮次`。替换两个占位参数，GCX 窗口会核对原对话并补交已执行步骤的报告。

如需严格限制恢复条件，可运行 `pythonw.exe console.pyw "D:\项目目录" --resume-chat`。此模式仅在项目空闲、对话标识及最后一条消息均与记录一致、没有草稿并且 Gemini 已停止生成时恢复。不会导航到其他对话，也不会创建对话或发验证消息。平时直接双击 GCX.exe 即可。

### 在其他客户端使用 GCX

| 入口 | 提交任务 | 查询进度 |
| --- | --- | --- |
| Antigravity | `/gcx 只读检查项目的测试入口` | `/gcx 状态` |
| Gemini 桌面端 | 在已绑定的对话里发 `gcx 只读检查项目的测试入口` | `gcx 状态` |
| 独立控制台 | 在输入框写需求，按 Enter 或 Ctrl + Enter | 查看左侧项目下的任务和主区域的对话 |

在 Gemini 中，只有用户消息以 `gcx ` 或 `/gcx ` 开头才会成为本地指令。第一条普通回答可能先出现，控制台在它完成后再发送正式的规划请求。中间会看见包含 `gcx`、`action`、`text` 的 JSON，便于程序区分轮次和操作。普通聊天内容不会作为任务提交。生成期间请等待当前回合结束。如需取消后续步骤，可在 GCX 中点击 **■ 停止任务** 并确认。

- Gemini 需要补充时，在控制台填写答复或在已绑定对话发送 `gcx 答复内容`。在 Antigravity 可使用 `/gcx 回复 你的补充`。
- `/gcx 暂停`、`/gcx 继续`、`/gcx 取消` 在 Antigravity 使用。Gemini 端可用相同文字去掉开头的斜杠。暂停和取消作用于后续步骤，已启动的调用会先返回，已经发生的修改会保留。

运行 `python.exe gcxctl.py install-skill` 可以从[技能模板](../skills/gcx/SKILL.md)安装 Antigravity 入口。目标为 `~/.gemini/config/skills/gcx/SKILL.md`。命令只新增缺失的文件，不覆盖已有的不同内容。移动开发目录后，请核对已安装技能的 `$gcx` 路径。原有 `/cx` 仍可独立使用。

## 构建安装包

发布使用本机的 64 位 Python 3.12、Pillow 和 .NET Framework 64 位编译器。构建会检查 Python 语法，检测到 Node.js 时也会检查脚本语法，然后在内置运行环境中检查组件、图片编解码、SQLite 和 WebView2。程序按文件清单打包，不包含用户历史、密钥、测试项目或开发缓存。

```powershell
# 只打包，在 dist 目录生成 GCX-Setup-<版本>.exe
python.exe -I -B -X utf8 release\publish.py

# 打包并安装到当前 Windows 用户
python.exe -I -B -X utf8 release\publish.py --install
```

[一键更新 GCX.cmd](../一键更新%20GCX.cmd) 和已绑定开发目录的 **设置 → 版本与更新 → 更新** 都会打包本机开发目录里的内容。请先核对目录和改动。这个操作不会从 GitHub 拉取源码，也不会上传安装包。发布脚本见 [release/publish.py](../release/publish.py)。

首次构建的默认版本由 [release/VERSION](../release/VERSION) 指定。本机已有相同或更高版本时，发布内容变化会自动增加补丁版本号，未改变时复用现有版本号。需要指定新的主版本或次版本时，可传入 `--version 1.1.0` 等更高的版本号。更换开发目录后，从新目录运行一次本地发布脚本以更新绑定。直接在新电脑运行安装包不会绑定开发目录，仍可使用应用内在线更新。

从 1.0.35 开始，设置里的本地更新由已安装版本的后台进程执行。GCX 根据发布脚本返回的打包、校验和安装阶段显示进度。安装完成后只切换版本指针，不中断旧窗口。检查重启和恢复流程时，可运行以下离线测试。

~~~powershell
python.exe -B -X utf8 -m unittest discover -s tests -p "test_maintenance.py"
python.exe -B -X utf8 tests\local_update_browser.py --screenshots
python.exe -B -X utf8 tests\release_windows.py
~~~

最后一个脚本使用隔离的 Windows 安装目录和两个版本的内置运行环境，验证后台发布、重启前备份、逐项目恢复及回退。运行 `python.exe -B -X utf8 tests\restart_windows.py` 可额外检查真实的 Windows 启动器和 WebView2 窗口。它会短暂打开两个临时窗口，用本次代码模拟升级过程并自动退出。测试不会向模型提交请求。

运行 `python.exe -B -X utf8 tests\restart_windows.py --online` 可离线验证应用内升级。脚本用两个独立的 TRIAL 安装包模拟新旧版本，替换 GitHub 的网络响应，实际执行下载写入、校验、静默安装、备份、重启和项目恢复。TRIAL 包与普通安装包不能互相在线升级。

### 发布可被客户端发现的更新

1. 确定一个高于已发布版本的三段数字版本号。同步修改 [release/VERSION](../release/VERSION)，从待发布的源码构建，公开发布时显式传入版本号，例如 `python.exe -I -B -X utf8 release\publish.py --version 1.0.40`，避免本机已安装版本影响编号。
2. 在 GitHub 为同一份源码创建 Release 草稿，标签使用 `v1.0.40` 这样的格式。将 [更新日志示例](../release/notes/1.0.40.md) 的内容放入发布正文。客户端识别「本次更新」下的 Markdown 列表，以及下一级的「新增功能」「体验优化」「问题修复」标题。每条写一行，安装说明放在下一个同级标题下。
3. 上传 `GCX-Setup-1.0.40.exe` 和对应的 `.sha256` 文件，确认版本和文件名一致，测试通过后再发布为最新正式版。Git 提交、单独推送标签、草稿和预发布均不会触发正式版提醒。

1.0.34 起，安装版通过 [GitHub 最新正式版接口](https://api.github.com/repos/xubass/GCX/releases/latest) 检查更新。手动检查会跳过缓存。从 1.0.37 起，安装版可在应用内完成后续更新。源码启动时可以手动检查并复制安装包链接。绑定开发目录的本地打包流程保持独立。

发布前请核对 GitHub 返回的[发行附件元数据](https://docs.github.com/en/rest/releases/assets)。安装包状态必须是 `uploaded`，大小须在 128 MiB 以内，`digest` 须为与本地文件匹配的 `sha256:…`。应用内更新在用户点击后重新读取最新正式版，核对版本、固定下载地址、大小及摘要。下载后检查安装包的 SHA-256 和内置 `release.json`，再调用安装程序的 `--quiet --update-from` 模式。安装程序在同一个安装锁内核对原版本和目标版本。单独上传的 `.sha256` 供手工核对使用。

### 核对 1.0.40 构建指纹

发布时使用 Windows x64 官方 Python 3.12.5 和 Pillow 12.2.0。以下命令读取构建所用的源码和依赖文件，计算安装包内 `release.json` 记录的 `sourceHash`。

```powershell
python.exe -I -B -X utf8 -c "import sys; sys.path.insert(0, 'release'); import publish; print(publish.fingerprint())"
```

预期值为 `2f77af510524af027873eda786b4766a80c634d569b327dbfdd41b1a2358241c`。指纹包含 Python 的完整版本信息、Pillow 版本、构建文件路径和原始字节，换行符变化也会影响结果。核对下载的安装包本身请使用[安装包 SHA-256 校验文件](https://github.com/xubass/GCX/releases/download/v1.0.40/GCX-Setup-1.0.40.exe.sha256)。

## 测试

使用独立的测试数据目录。运行单元测试前准备 Node.js，界面文案测试会调用它。请在单独的 PowerShell 会话中设置 `GCX_HOME`，避免后续命令误用测试数据。

```powershell
$env:GCX_HOME = Join-Path (Get-Location) ".build\tests-data"
python.exe -B -X utf8 -m unittest discover -s tests -p "test_*.py"
```

**浏览器交互测试**使用本地模拟消息，需先安装 Playwright 和 Chromium。以下命令会运行当前检出版本中存在的浏览器测试，失败时会指出对应脚本。

```powershell
python.exe -m pip install playwright
python.exe -m playwright install chromium
foreach ($test in Get-ChildItem -Path "tests\*_browser.py" -File) {
    python.exe -B -X utf8 $test.FullName
    if ($LASTEXITCODE -ne 0) { throw "Failed $($test.Name)" }
}
```

**Windows 安装与托盘测试**使用临时目录，托盘测试会短暂显示测试窗口。协作测试覆盖项目记忆和参考图。

```powershell
python.exe -B -X utf8 tests\release_windows.py
python.exe -B -X utf8 tests\tray_windows.py
python.exe -B -X utf8 tests\collaboration_windows.py
```

## 组件来源与图标

GCX 内置的 Codex 调用组件位于 [components](../components/delegate.py)。其中 `delegate.py` 附带 [oil-delegate 的 MIT 许可证](../components/oil-delegate.LICENSE)。

WebView2 SDK 的三个运行组件来自 [Microsoft.Web.WebView2 1.0.3537.50](https://www.nuget.org/packages/Microsoft.Web.WebView2/1.0.3537.50)，附带[许可证](../desktop/webview2/LICENSE.txt)与[声明](../desktop/webview2/NOTICE.txt)。界面操作图标使用 Lucide 0.468.0，附带[图标许可证](../ui/lucide-LICENSE.txt)。

GCX 应用图标的源文件是 [ui/gcx.svg](../ui/gcx.svg)。更新图标时，在装有 Node.js 和 sharp 的开发环境中运行 `node desktop/build-icon.cjs` 生成 [ui/gcx.ico](../ui/gcx.ico)，再按 [desktop/Launcher.cs](../desktop/Launcher.cs) 文件开头的命令重新编译 GCX.exe。下次打开时桌面窗口会自动重新编译。日常使用无需安装 Node.js 或 sharp。
