# Pi Rust Shiny 工作台

本机单用户的 Agent 对话工作台：Python + Shiny 负责界面，[pi-rust](https://github.com/yannelli/pi-rust) 负责实际推理与工具执行。

服务端直接生成 HTML，前端 `chat_renderer.js` 只做增量补丁（`hydrate / append / token / finalize / remove / switch`），因此对话流式输出不依赖前端框架，也没有构建步骤。

---

## 目录

- [快速开始](#快速开始)
- [放置运行器](#放置运行器)
- [配置模型与密钥](#配置模型与密钥)
- [数据存放在哪里](#数据存放在哪里)
- [界面与操作](#界面与操作)
- [项目结构](#项目结构)
- [架构与约定](#架构与约定)
- [常见问题](#常见问题)
- [安全说明](#安全说明)

---

## 快速开始

### 环境要求

| 项目 | 要求 |
| --- | --- |
| Python | 3.11 及以上（使用了 `asyncio.timeout`、`match` 之外的现代语法） |
| 依赖 | `shiny >= 1.9, < 2`、`markdown-it-py >= 3, < 5` |
| 运行器 | 对应平台的 pi-rust 可执行文件，见下一节 |

### 安装与启动

```powershell
cd D:\software\pirust_shiny
python -m pip install -r requirements.txt
python -m shiny run --host 127.0.0.1 --port 8000 app.py
```

浏览器打开 <http://127.0.0.1:8000>。

- 只监听回环地址，不对局域网暴露。
- 端口被占用时换一个 `--port`；同时只能有一个实例写同一份 `runtime-data/` 会话索引。

### 首次使用三步

1. **放运行器**：把 pi-rust 二进制放到 `pi-rust/bin/`（见下节）。
2. **配模型**：打开「设置 → 模型」，添加服务商并填入服务地址、协议、密钥与模型定义。
3. **加项目**：点侧栏「项目」右侧的 `＋`，用内置目录浏览器选中一个工作目录。

---

## 放置运行器

二进制不进版本库（`pi-rust/bin/` 已在 `.gitignore` 中）。按当前平台放到对应路径即可被自动发现：

| 平台 | 目标三元组 | 文件名 |
| --- | --- | --- |
| Windows x64 | `x86_64-pc-windows-msvc` | `pi.exe` |
| Windows ARM64 | `aarch64-pc-windows-msvc` | `pi.exe` |
| Linux x86_64 | `x86_64-unknown-linux-musl` | `pi` |
| Linux ARM64 | `aarch64-unknown-linux-musl` | `pi` |
| Linux ARMv7 | `armv7-unknown-linux-musleabihf` | `pi` |
| macOS Intel | `x86_64-apple-darwin` | `pi` |
| macOS Apple Silicon | `aarch64-apple-darwin` | `pi` |

两种放置方式都支持：

```text
pi-rust/bin/pi.exe                              # Windows：直接平铺
pi-rust/bin/x86_64-unknown-linux-musl/pi        # Linux：放在三元组目录下
```

- 从 <https://github.com/yannelli/pi-rust/releases> 下载 `v0.12.40` 压缩包解压后放入即可，`pi-rust/manifest.json` 记录了固定版本信息。
- Linux/macOS 需要执行一次 `chmod +x <路径>`，否则设置页会提示「没有执行权限」。
- 「设置 → 运行器」可以在多个已放置的二进制之间切换，或保留「自动（按当前系统）」。选到非本机平台的运行器时，设置页与侧栏会直接提示不可运行，发送消息时给出明确错误而不是崩溃。

子进程启动参数固定为：

```text
pi --mode rpc --session-dir <会话目录> (--session <存档> | --session-id <id>)
   --no-extensions --no-mcp --no-skills --no-prompt-templates --no-themes
   --no-approve --extension-runtime quickjs
```

即：不加载扩展、MCP、技能、提示模板与主题，只走纯 RPC 通道；子进程环境变量经白名单过滤（保留 `PATH`、`HOME`、代理与证书相关变量，剔除 `PYTHON*`）。

---

## 配置模型与密钥

### 密钥存在哪里

```text
runtime-data/profiles/default/models.json
```

- 明文 JSON，结构为 `{"providers": {"<服务商标识>": {..., "apiKey": "sk-..."}}}`，**没有加密**。
- 这是唯一副本：界面读取它，pi-rust 子进程也通过环境变量 `PI_CODING_AGENT_DIR=runtime-data/profiles/default` 使用同一份配置。
- 该目录已被 `.gitignore` 忽略，不会进入版本库；提交前另有密钥扫描。
- 界面不回显密钥：设置里的密钥框是密码输入，留空表示「保留原密钥」；日志与错误信息中的密钥会被 `[凭据已隐藏]` 替换。

### 界面配置（推荐）

「设置 → 模型」：

1. 点「添加服务商」，或在已有卡片上点铅笔就地展开表单。
2. 填写五项：

| 字段 | 说明 |
| --- | --- |
| 标识 | 服务商名，仅字母、数字、点、下划线、短横线；出现在模型下拉的 `服务商/模型` 里 |
| 协议 | `openai-completions` / `openai-responses` / `anthropic-messages`，必须与服务端实现一致 |
| 服务地址 | 不含凭据、查询参数、片段的 `http(s)` 地址；以 `/v1` 结尾与否取决于服务端 |
| 密钥 | 明文保存在上述 `models.json`；留空编辑时保留原值 |
| 模型定义 | JSON 数组，至少一项，字段见下 |

模型定义每一项支持的字段：

```json
[
  {
    "id": "deepseek-flash",
    "name": "DeepSeek Flash",
    "contextWindow": 1000000,
    "maxTokens": 384000,
    "input": ["text", "image"],
    "reasoning": true,
    "thinkingLevelMap": {"minimal": "minimal", "high": "high"}
  }
]
```

- `id` 必填且同一服务商内不可重复；`contextWindow` 用于输入区的上下文占用百分比。
- `input` 含 `image` 表示该模型可接收图片，否则上传图片会被拒绝。
- `reasoning` 与 `thinkingLevelMap` 决定思考等级是否可选。

保存后模型立即出现在输入区的模型选择器里；新会话使用最近一次实际使用的模型与思考等级。

### 手工编辑配置

直接编辑 `models.json` 也可以，程序按文件 mtime 感知变化，无需重启：

```json
{
  "providers": {
    "my-gateway": {
      "api": "openai-completions",
      "baseUrl": "https://api.example.com/v1",
      "apiKey": "sk-替换成你的密钥",
      "models": [
        {"id": "gpt-5", "name": "GPT-5", "contextWindow": 200000}
      ]
    }
  }
}
```

从另一个 pi 环境导入时，把它的 `models.json` 覆盖到本项目同名路径即可（会连同密钥一起带过来，注意别误提交）。

### 偏好文件

```text
runtime-data/settings.json
```

| 字段 | 含义 |
| --- | --- |
| `projects` | 侧栏挂载的项目列表 `[{path, name}]`，顺序即侧栏顺序 |
| `recent` | 最近使用的 `{model, thinking}`，新会话沿用 |
| `runner` | 显式选择的运行器 id；缺省表示按平台自动 |
| `appearance` | `{language, density, font}` 界面偏好 |

---

## 数据存放在哪里

全部私有数据在 `runtime-data/`（已在 `.gitignore`），备份或迁移时整个目录拷走即可：

| 路径 | 内容 |
| --- | --- |
| `settings.json` | 项目列表、最近模型、运行器选择、外观偏好 |
| `profiles/default/models.json` | 服务商与**明文密钥**、模型定义 |
| `threads.sqlite3` | 会话索引：标题、工作目录、模型、思考等级、归档标记 |
| `sessions/<会话 uuid>/*.jsonl` | pi-rust 原生会话存档（含分支树），由运行器写入 |
| `attachments/<会话>/` | 上传的附件与图片，单张图片 ≤ 4 MiB、单个文件 ≤ 20 MiB |
| `workspace/` | 默认工作目录，未挂载项目时的落点 |

删除与清理的原则：

- **归档**只改索引标记 `archived`，存档、附件、项目目录一律保留；归档的会话在侧栏「已归档（N）」里，点恢复即回到项目分组。
- 界面上不提供「删除会话」入口。确实要清理时，停止应用后手动删除 `sessions/<uuid>/` 与 `threads.sqlite3` 中的对应行（或整体删除 `runtime-data/` 重置）。
- 所有删除操作都建议走系统回收站，便于还原。

---

## 界面与操作

### 侧栏

- **＋ 新会话**、**搜索**（范围：进行中 / 含已归档 / 仅已归档，同时过滤标题与正文，命中可点击跳到该条消息）。
- 项目分组：文件夹名即项目，行内提供「新建会话」「项目设置（改名、上移、置顶）」「移出列表」。同一 Git 仓库或其工作树下的项目会自动归到一组。
- 会话行：悬停出现动作图标——重命名（行内改名，Enter 提交、Esc 取消）、从末尾分叉、导出 Markdown、导出结构化会话、归档。
- 运行态不用文字表达：运行中是竖向滑动条，载入中是呼吸点，空闲不占位。
- 底部：设置、项目文件、刷新；项目区在首屏为空时显示骨架占位，不会让底部按钮上下跳。

### 对话区

- 工具调用折成卡片：工具名、命令摘要、状态、耗时，展开看参数与去 ANSI 的输出；`edit` 类工具会显示修改前后差异。
- 本轮 `write` / `edit` 写过的文件列在回答下方，点击直接用项目文件面板打开。
- 流式输出时自动跟随底部；你主动上滚即停止跟随，右下浮出「↓ 有新内容」，点击回到最新。
- 选中对话里的文字会浮出「引用到输入框」，以引用块插入草稿。

### 输入区

- 按会话保存草稿（浏览器本地），切换会话不丢；运行中按 Enter 会排队，最多五条，停止当前回合即取消队列。
- `/` 补全当前运行器公布的内置命令；`@` 补全当前项目的文件路径；`#` 引用其他会话（发送时把该会话最近几条消息的摘录带给模型，最多三个）。
- 附件支持图片与常见文本/文档扩展名，图片会校验文件头。
- 悬停上下文百分比可看本轮用量、累计用量、压缩次数。

### 会话分支

标题栏右侧图标打开「会话分支」，列出当前会话的存档节点：

- **从这里继续**：以该节点为末尾生成独立会话（原会话保留）。
- **编辑这条消息**：截断到该条用户消息之前，生成独立会话并把原文填回输入框。

### 项目文件

侧栏底部文件夹图标打开，只读访问当前挂载项目：

- 多标签预览：文本、Markdown、图片、音频、PDF（浏览器内嵌）、Word 文档（提取正文）。
- 文件下载、「项目变更」（`git status`）、「文件差异」（该文件相对 HEAD 的 diff）。
- 访问边界：必须位于已挂载项目内，跳过隐藏目录、`node_modules`、`__pycache__`、密钥类文件与符号链接。

### 设置

左侧分区、右侧单页，一次只显示一个分区：

| 分区 | 内容 |
| --- | --- |
| 运行器 | 当前平台、运行器选择、可用状态 |
| 模型 | 服务商卡片；点行展开模型芯片，点铅笔在同一卡片内切换成编辑表单 |
| 外观 | 界面语言（简/繁/英）、信息密度、对话字号 |

---

## 项目结构

```text
pirust_shiny/
├─ app.py                     # 装配与启动，约 85 行，无业务
├─ workbench/
│  ├─ kernel.py               # 路径、配置原子读写、进程监护、按行 JSON 通道、目录浏览
│  ├─ config.py               # 运行器发现、服务商、项目、偏好、密钥擦除（带 mtime 缓存）
│  ├─ data.py                 # 会话索引、JSONL 读取与分叉、附件、用量、检索、导出
│  ├─ agent.py                # pi-rust 客户端、事件归一化、进程池
│  ├─ transcript.py           # 聊天条目模型与 HTML 渲染
│  ├─ ui.py                   # 页面、侧栏、设置、输入区、目录选择面板
│  ├─ state.py                # 一次浏览器会话的响应式状态与回合操作
│  ├─ handlers.py             # 会话与聊天事件
│  ├─ settings.py             # 设置、服务商、项目事件
│  ├─ workspace.py            # 会话分支、输入补全、项目文件面板
│  └─ project_files.py        # 项目内文件的安全读取与预览
├─ www/
│  ├─ chat_renderer.js        # 对话增量补丁（六个动作）
│  ├─ app.js                  # 模型选择器、发送接管、行内重命名
│  ├─ workspace.js            # 草稿、排队、补全、引用、拖拽排序、设置面板反馈
│  └─ *.css                   # chat / app / settings / workspace 四套样式
├─ pi-rust/                   # 运行器二进制（不入库）与许可证、manifest
├─ runtime-data/              # 私有数据（不入库）
└─ requirements.txt
```

## 架构与约定

依赖方向单向，不允许反向引用：

```text
kernel ← config / data ← agent ← transcript / ui ← state ← handlers / settings / workspace ← app.py
```

四个核心契约：

1. `kernel.PiConnection` —— 子进程 + 按行 JSON 请求应答 + 超时 + 关闭；`ProcessGuard` 负责进程树终止（Windows Job Object / POSIX 进程组）。
2. `agent.PirustService.stream_turn_items` —— 把运行器事件压成三种载荷：`event`（过程）、`delta`（增量文本）、`final`（最终回答）；工具事件单独走 `tool` 载荷。
3. `agent.RuntimePool` —— 会话到客户端的映射，上限 3 个进程、空闲 30 分钟回收、排队时不淘汰运行中的进程、页面关闭整体释放。
4. 渲染六动作 —— 服务端只产出 HTML 片段，前端只认 `hydrate / append / token / finalize / remove / switch`。

其他约定：

- 配置读取按文件 mtime 缓存，界面渲染期不读磁盘；写入后 mtime 变化自动失效。
- 单文件规模：`app.py` ≤ 100 行，层内文件 300–900 行；新增能力优先落在 `ui.py`、`transcript.py` 与事件层。
- 界面按钮统一使用 `wbtn`（`primary` / `ghost` / `icon` / `danger`），不使用框架默认按钮样式。
- 作为常驻悬浮 AI 窗嵌入其他 Shiny 多页应用时，见 [`examples/float_embed/`](examples/float_embed/README.md)（可独立拷贝的 `float_widget.{py,js,css}` 与最小双 Tab 演示壳 `demo_app.py`，主 `app.py` 保持零改动）。

---

## 常见问题

**启动后侧栏提示「缺少运行器」**
二进制没放到 `pi-rust/bin/` 对应位置，或 Linux 上没有执行权限。按「放置运行器」一节处理后，点侧栏刷新。

**选择了非本机平台的运行器**
设置页与侧栏会提示不可运行。切回「自动（按当前系统）」，或在对应系统上使用。

**点击发送没有反应**
先看侧栏状态栏的提示：常见原因是运行器不可用、当前模型不支持图片、或该会话正在返回中（会提示排队或等待）。

**「会话恢复失败」**
存档被移动、损坏，或工作目录已不存在。检查 `runtime-data/sessions/<uuid>/` 与项目目录；必要时把该项目重新挂载到原路径。

**上下文百分比不显示**
只有产生过一次回答且有 usage 记录后才显示；纯草稿会话没有用量。

**模型下拉里没有刚加的模型**
服务商保存后立即生效；若是手工改的 `models.json`，确认 JSON 合法且 `id` 不重复。

**端口被占用**
换端口启动：`python -m shiny run --port 8010 app.py`。

**能否在局域网访问**
默认只监听 `127.0.0.1`。要改需自行承担风险：本应用没有登录鉴权，且能读取项目文件与执行工具。

---

## 安全说明

- 只监听本机回环地址；无账号体系，任何能打开该地址的进程都等同本机用户权限。
- 工具调用以当前系统用户身份运行，请只挂载信任的项目目录。
- 密钥以明文存在 `runtime-data/profiles/default/models.json`；不要把它复制进仓库、聊天记录或共享盘。要更强保护，只能依赖磁盘加密或系统凭据库，本项目未实现。
- 项目文件面板为只读，且严格限制在已挂载项目内；聊天里的工具调用不受此限制（受运行器自身的审批策略约束，本项目以 `--no-approve` 启动，即不弹审批）。
- 附件按扩展名与文件头双重校验，超限直接拒绝；`runtime-data/` 整体不进版本库。

---

## 致谢

- 运行器：[`yannelli/pi-rust`](https://github.com/yannelli/pi-rust)，图标沿用其原始标识（见 `runtime-data` 之外的 `www/pi-rust-logo.svg`）。
- Markdown 渲染依赖 [`markdown-it-py`](https://github.com/executablebooks/markdown-it-py)；消息气泡与过程卡的最初版式参考 `codex-pi-webagent`。
