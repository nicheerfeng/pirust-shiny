# Pi Rust Shiny 工作台

单渠道（pi-rust）的本地 Agent 对话工作台。服务端生成 HTML，`chat_renderer.js` 只做 `hydrate / append / token / finalize / remove / switch` 增量补丁；底层 Agent 是项目自带的 pi-rust 可执行文件。

## 启动

```powershell
cd D:\software\pirust_shiny
python -m pip install -r requirements.txt
python -m shiny run --host 127.0.0.1 --port 8000 app.py
```

打开 `http://127.0.0.1:8000`。从侧栏添加、重命名、排序和移除项目。「设置」包含运行器、模型服务商、模型和外观四个分区。

运行器二进制不入库（`pi-rust/bin/` 已忽略），首次运行前按下面「平台」一节把对应文件放进去。

## 目录

`app.py` 只做装配，业务按层放在 `workbench/` 下，依赖方向单向：

```
kernel ← config / data ← agent ← transcript / ui ← state ← handlers / settings ← app.py
```

| 文件 | 职责 |
| --- | --- |
| `app.py` | 装配页面与事件、启动服务（约 80 行，无业务） |
| `workbench/kernel.py` | 路径、配置文件原子读写、子进程监护（Windows Job / POSIX 进程组）、按行 JSON 通道 |
| `workbench/config.py` | 平台与运行器发现、模型服务商、项目列表、偏好、密钥擦除 |
| `workbench/data.py` | SQLite 会话索引、原生 JSONL 读取/分页/分叉、附件校验与落盘、用量统计 |
| `workbench/agent.py` | pi-rust 会话客户端、事件归一化、进程池（上限 3、空闲 30 分钟回收） |
| `workbench/transcript.py` | 聊天条目模型与 HTML 渲染（气泡、过程卡、代码块、复制按钮） |
| `workbench/ui.py` | 页面骨架、侧栏、设置面板、输入区、网页目录选择器 |
| `workbench/state.py` | 一次浏览器会话的全部响应式状态与回合操作 |
| `workbench/handlers.py` | 会话与聊天事件登记 |
| `workbench/settings.py` | 设置、服务商与项目事件登记 |
| `workbench/workspace.py`、`workbench/project_files.py` | 会话分支、输入补全与项目文件访问 |
| `www/chat_renderer.js` | 消息渲染的增量补丁：hydrate / append / token / finalize / remove / switch |
| `www/app.js` | 前端交互：模型选择器、发送接管、行内重命名 |
| `www/*.css` | 聊天、输入区、侧栏与设置面板样式 |
| `pi-rust/manifest.json` | 固定版本的运行器清单（0.12.40），二进制需自行放置 |
| `runtime-data/` | 私有模型配置、会话存档、附件（不入版本控制） |

## 交互

- 侧栏会话支持行内重命名、从末尾分叉、导出 Markdown 或结构化会话、归档。归档只改索引标记：存档与附件保留，会话从项目分组移到下方「已归档（N）」分组，悬停行即可恢复。界面不再提供删除会话入口。
- 搜索面板带范围开关「进行中 / 含已归档 / 仅已归档」，标题过滤与正文命中都按范围生效，命中片段可点击定位到消息。
- 工具卡显示执行状态、参数、耗时与输出。包含修改前后文本的编辑会显示差异。点击回答下方的写入文件可在项目文件面板打开。
- 输入区按会话保留本机浏览器草稿。运行中按 Enter 可排队，停止当前回合会取消队列。用 `/` 查看当前运行器公布的命令，用 `@` 补全项目文件路径，用 `#` 引用会话摘录。标题栏可引用选中的对话文字。悬停上下文比例可查看本轮用量、累计用量、压缩次数和可用的费用数据。
- 会话行的运行态只用动效表达：运行中是竖向滑动条，载入中是呼吸点，空闲不占位，不再显示 RUN/LOAD/Done 文字。聊天区跟随底部；用户上滚后停止跟随并浮出「↓ 有新内容」，点击回到最新。
- 标题栏只显示会话名称；右侧一个图标打开「会话分支」，列出存档节点，可从指定节点继续或编辑历史用户消息，两项操作都会生成独立会话。
- 侧栏底部的文件夹图标打开「项目文件」：多标签、文本与 Markdown、图片、音频、PDF 或 Word 文档预览、文件下载、Git 状态与差异。PDF 的页内呈现由浏览器提供。
- 在对话里选中文字会浮出「引用到输入框」，把选区以引用块插入草稿，不再占用标题栏。
- 项目目录通过网页面板选择，支持盘符、子目录、路径输入和新建文件夹。同一 Git 仓库或工作树的项目会归在同一组，支持拖动排序和移至顶部。
- 设置面板是单列手风琴：运行器、模型、外观三节，一次展开一节，标题右侧显示该节摘要（如「就绪 · pi.exe」「8 个服务商」）。运行器与外观在卡片底行保存；模型的每张服务商卡片都是一行摘要，点行展开模型芯片；点铅笔在同一张卡片内切换成编辑表单，行不消失、位置不变。
- 按钮统一为一套自定义样式（主按钮 / 轻按钮 / 图标按钮），不再使用框架默认按钮外观。
- 页面按 `100dvh` 满屏填充：侧栏、会话区、设置面板各自内部滚动，页面本身不出现滚动条。
- 运行器最多同时保留 3 个客户端，空闲 30 分钟回收，关闭浏览器页面时释放该页面拥有的客户端。

## 平台

进程层分两条实现：Windows 用 Job Object 保证进程树一起退出，Linux/macOS 用 `start_new_session` + 进程组信号。运行器路径按当前平台解析，优先 `pi-rust/bin/<目标三元组>/`，其次 `pi-rust/bin/` 下的扁平放置。

| 平台 | 目标三元组 | 文件名 |
| --- | --- | --- |
| Windows x64 / ARM64 | `x86_64-pc-windows-msvc` / `aarch64-pc-windows-msvc` | `pi.exe` |
| Linux x86_64 | `x86_64-unknown-linux-musl` | `pi` |
| Linux ARM64 | `aarch64-unknown-linux-musl` | `pi` |
| Linux ARMv7 | `armv7-unknown-linux-musleabihf` | `pi` |
| macOS Intel / Apple Silicon | `x86_64-apple-darwin` / `aarch64-apple-darwin` | `pi` |

二进制不随仓库分发，放到下面的位置即可被自动发现：

```
pi-rust/bin/pi.exe                               # Windows x86_64
pi-rust/bin/x86_64-unknown-linux-musl/pi         # Linux x86_64（musl 静态）
```

「设置 → 运行器」可以在两者之间切换，或保留“自动（按当前系统）”。切到非本机平台的运行器时，设置页与侧栏会直接提示不能在当前系统运行，发送时会给出明确错误而不是崩溃。放到 Linux 上后执行一次 `chmod +x pi-rust/bin/x86_64-unknown-linux-musl/pi` 即可。

其他平台（Linux aarch64/armv7、macOS）从 <https://github.com/yannelli/pi-rust/releases/tag/v0.12.40> 下载对应压缩包，解压到 `pi-rust/bin/<目标三元组>/` 即可被识别。

## 说明

- 附件会保存到 `runtime-data/attachments/`，图片按文件头校验类型，超出大小上限会被拒绝。
- 模型配置使用项目内独立副本，密钥只存在于 `runtime-data`。部分已配置地址使用 HTTP。
- 只监听本机回环地址，文件工具按当前 Windows 用户权限运行，请只打开信任的工作目录。
- 图标使用 [`yannelli/pi-rust` 的原始标识](https://github.com/yannelli/pi-rust/blob/v0.12.40/docs/assets/pi-rust-logo.svg)。
