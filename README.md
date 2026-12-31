# GCX

**在 Windows 上用 Gemini 规划任务，用 Codex 修改本地项目，再回到 Gemini 核对结果。**

## [下载 GCX 1.0.33 安装包（Windows x64，16.8 MiB）](https://github.com/xubass/GCX/releases/download/v1.0.33/GCX-Setup-1.0.33.exe)

直接运行 `GCX-Setup-1.0.33.exe`，首次启动时按提示配置环境。

[查看发布说明](https://github.com/xubass/GCX/releases/tag/v1.0.33) · [下载 SHA-256 校验文件](https://github.com/xubass/GCX/releases/download/v1.0.33/GCX-Setup-1.0.33.exe.sha256) · [下载 1.0.33 对应源码（ZIP）](https://github.com/xubass/GCX/archive/refs/tags/v1.0.33.zip)

[安装与登录](docs/getting-started.md) · [对话](docs/chat.md) · [工作任务](docs/work.md) · [数据与隐私](docs/data.md) · [常见问题](docs/troubleshooting.md) · [开发与命令行](docs/development.md)

GCX 把对话、项目文件夹、修改授权和执行记录放在一个窗口中。你可以先让它只读检查项目，确认方案后再决定允许哪一步写入。只想和 Gemini 聊天时，可以跳过 Codex。

![GCX 工作模式示例，左侧是项目和对话，中间显示 Gemini 方案、验收条件和可撤回的补充指令](docs/images/work.png)

*图中为 1.0.33 界面，使用虚构的书架项目和示例额度。*

## 从哪里开始

| 你手头有 | 第一步 |
| --- | --- |
| Windows 安装包 | 运行 [GCX-Setup-1.0.33.exe](https://github.com/xubass/GCX/releases/download/v1.0.33/GCX-Setup-1.0.33.exe)，打开 GCX，按[首次使用引导](docs/getting-started.md#首次启动)补齐缺失组件 |
| 已安装的 GCX | 打开 **设置 → 版本与更新** 查看运行版本。升级后从托盘退出，再打开 GCX |
| GitHub 源码 | 按[开发指南](docs/development.md#从源码启动)准备 Python、Pillow 和 WebView2，再运行仓库根目录的 `GCX.cmd` |

> **Windows 安装版 1.0.33** 对应 [`v1.0.33` 标签下的源码](https://github.com/xubass/GCX/tree/v1.0.33)。仓库根目录的 `GCX.exe` 是开发版启动器，运行前请按[开发指南](docs/development.md#从源码启动)配置环境。

## 选对模式

| 模式 | 适合做什么 | 需要什么 |
| --- | --- | --- |
| **对话** | 讨论方案、连续追问、接收 Gemini 生成的图片 | 已登录的 Gemini 桌面端 |
| **工作** | 检查代码、修改文件、查看执行报告和验收结果 | Gemini 桌面端的任务模式、已登录的 Codex CLI、cx 和 oil-delegate |

## 试一次只读检查

1. 点击左侧 **项目** 旁的 **＋**，选择一个项目根目录。
2. 切到 **工作**，确认输入框左下角的项目名称，在权限菜单中选 **只读**。
3. 输入下面的需求，按 **Enter** 提交。

> 找出这个项目的启动入口和测试命令。列出依据的文件路径，标明哪些命令还没有验证。不要修改文件。

在 **处理过程** 中查看执行报告，再读 Gemini 的结论。如果需要修改文件，新建任务并保留默认的 **修改前确认**。可以在[工作指南](docs/work.md#执行中补充要求)查看如何补充要求、撤回待发送内容或停止后续步骤。

## 常用操作

| 我想做什么 | 去哪里 |
| --- | --- |
| 补装组件或重新检查登录状态 | [设置 → 连接 → 环境检查](docs/getting-started.md#组件与登录) |
| 找回 Gemini 已经生成的回复 | [重新读取与重新发送](docs/chat.md#重新读取与重新发送) |
| 启动多个项目并调整并行数 | [项目、队列与并行](docs/work.md#项目队列与并行) |
| 查看哪些内容会发给模型 | [数据流向](docs/data.md#哪些内容会发送给模型) |
| 备份、迁移或清理数据 | [数据与存储](docs/data.md#备份与迁移) |
| 处理断线、卡在验收或更新未生效 | [常见问题](docs/troubleshooting.md) |

**提交前请检查内容。** GCX 在本机保存历史，任务文本、选中的项目背景、参考图或执行摘要可能发送给对应的模型服务。请勿提交密钥、账号凭据或无权分享的代码。
