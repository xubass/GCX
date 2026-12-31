# GCX

**GCX 是一款 Windows 桌面编程助手。** 选一个本地项目，用中文说出需求。Gemini 制定方案，Codex 按你的授权检查或修改代码，最后由 Gemini 根据执行报告核对结果。

## [⬇️ 下载 GCX 1.0.33 安装包](https://github.com/xubass/GCX/releases/download/v1.0.33/GCX-Setup-1.0.33.exe)

**Windows 64 位（x64） · 16.8 MiB**

只需下载这一个文件。双击 `GCX-Setup-1.0.33.exe` 完成安装，然后从桌面或开始菜单打开 **GCX**。

## GCX 能帮你做什么

先用 Gemini 讨论方案，再让 Codex 写代码时，常常要在聊天窗口和终端之间来回复制需求、报错和测试结果。GCX 自动传递任务和执行报告，让你在同一个窗口里看方案、确认修改、追踪进度。

| 你想做什么 | 可以直接这样说 |
| --- | --- |
| 接手陌生项目 | 这个项目怎么启动？测试命令写在哪里？先别改文件。 |
| 排查问题 | 搜索框清空后列表没有恢复，帮我找出原因，先给出修复方案。 |
| 开发新功能 | 给登录页加一个显示密码的按钮，保持现有布局。 |

## 第一次使用

安装版已内置 Python。首次启动时，GCX 会自动检查环境。环境就绪时直接进入主界面，缺少组件时点击 **一键安装缺失组件**，再按提示用自己的账号登录。

- **只想聊天或讨论方案**　登录 Gemini 桌面端，切到 **对话** 就能连续追问。首次设置时可选 **仅使用对话**，无需配置 Codex。
- **想让 AI 检查或修改项目**　按引导补齐组件，登录 Gemini 桌面端和 Codex CLI。确认 Gemini 账号可使用任务模式。点击左侧 **项目** 旁的 **＋**，选择项目文件夹，切到 **工作**。

[安装与登录图解](docs/getting-started.md#首次启动) · [连接遇到问题](docs/troubleshooting.md#连接与换绑) · [从旧版升级](docs/getting-started.md#更新和回退)

## 试一次只读检查

在 **工作** 模式下，确认输入框左下角的项目名称，将权限设为 **只读**。复制下面的要求，点击 **↑** 提交。

```text
找出这个项目的启动入口和测试命令。
列出依据的文件路径，说明哪些命令还没验证。
不要修改文件。
```

展开 **处理过程** 可以查看 Codex 的执行报告。任务结束后，Gemini 会说明哪些检查通过了、哪些失败了、哪些还没验证。

## 试着给项目加一个功能

以书架项目为例，新建任务，保留默认的 **修改前确认**，提交「给书架加一个搜索框，支持按书名或作者筛选」。

1. 在 **Gemini 方案** 中查看实现步骤和验收条件。
2. 点击 **查看修改请求**，核对范围后选择 **仅允许这一步**。
3. 任务进行中，可以补充「再加一个清空按钮，按 Esc 也能清空」。补充指令显示 **待发送** 时仍可 **撤回**。

![GCX 工作模式示例。Gemini 列出书架搜索功能的方案和验收条件，Codex 正在执行，右侧有一条待发送的补充指令。](docs/images/work.png)

*GCX 1.0.33 工作模式，图中使用示例项目和模拟额度。*

## 使用指南

| 想进一步了解 | 相关操作 |
| --- | --- |
| [对话与图片](docs/chat.md) | [找回回复](docs/chat.md#重新读取与重新发送) · [使用图片和草稿](docs/chat.md#图片和草稿) |
| [工作任务](docs/work.md) | [补充要求或停止任务](docs/work.md#执行中补充要求) · [并行处理多个项目](docs/work.md#项目队列与并行) |
| [数据与隐私](docs/data.md) | [哪些内容会发给模型](docs/data.md#哪些内容会发送给模型) · [备份与迁移](docs/data.md#备份与迁移) |
| [常见问题](docs/troubleshooting.md) | [补装组件](docs/getting-started.md#组件与登录) · [排查验收中断](docs/troubleshooting.md#已执行但未验收) |

**提交前请检查内容。** GCX 在本机保存历史。任务文本、选中的项目背景、参考图或执行摘要可能发送给对应的模型服务。请勿提交密钥、账号凭据或无权分享的代码。

<details>
<summary>版本说明、源码与开发指南</summary>

[查看 1.0.33 发布说明](https://github.com/xubass/GCX/releases/tag/v1.0.33) · [下载对应源码（ZIP）](https://github.com/xubass/GCX/archive/refs/tags/v1.0.33.zip) · [开发与命令行](docs/development.md)

安装版对应 [`v1.0.33` 标签](https://github.com/xubass/GCX/tree/v1.0.33)。仓库根目录的 `GCX.exe` 是开发版启动器，运行前请按[开发指南](docs/development.md#从源码启动)配置环境。

</details>

<details>
<summary>文件校验与构建指纹（可选）</summary>

**安装包 SHA-256** · [下载校验文件](https://github.com/xubass/GCX/releases/download/v1.0.33/GCX-Setup-1.0.33.exe.sha256)

在安装包所在目录打开 PowerShell，运行以下命令，将输出与下方校验值比较，忽略字母大小写。若不一致，请勿运行该文件。

```powershell
(Get-FileHash -Algorithm SHA256 -LiteralPath ".\GCX-Setup-1.0.33.exe").Hash
```

```text
e60ea9cdff40b732c9e23a42ee08f5af1e07787f03bba9d94a5706b26f0a5f6a
```

**源码构建指纹** · [核对 1.0.33 构建指纹](https://github.com/xubass/GCX/blob/v1.0.33/docs/development.md#核对-1033-构建指纹)

此值对应安装包内 `release.json` 的 `sourceHash`，用于核对构建所用的源码。

```text
928cccdc6e1279ab065394fab06eb6de6c9a0bde8d5017475747af6d65d20087
```

</details>
