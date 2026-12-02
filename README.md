# Pi Rust Shiny 工作台

单渠道（pi-rust）的本地 Agent 对话工作台。服务端生成 HTML，`chat_renderer.js` 只做 `hydrate / append / token / finalize / remove / switch` 增量补丁；底层 Agent 是项目自带的 pi-rust 可执行文件。

## 启动

```powershell
cd D:\software\pirust_shiny
python -m pip install -r requirements.txt
python -m shiny run --host 127.0.0.1 --port 8000 app.py
```

打开 `http://127.0.0.1:8000`。侧栏「项目」区块负责工作目录的增删与折叠，右上「设置」只管运行器与模型服务商。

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
| `workbench/ui.py` | 页面骨架、侧栏、设置面板、输入区、系统目录选择器 |
| `workbench/state.py` | 一次浏览器会话的全部响应式状态与回合操作 |
| `workbench/handlers.py` | 会话与聊天事件登记 |
| `workbench/settings.py` | 设置、服务商与项目事件登记 |
| `www/chat_renderer.js` | 消息渲染的增量补丁：hydrate / append / token / finalize / remove / switch |
| `www/app.js` | 前端交互：模型选择器、发送接管、行内重命名 |
| `www/*.css` | 聊天、输入区、侧栏与设置面板样式 |
| `pi-rust/manifest.json` | 固定版本的运行器清单（0.12.40），二进制需自行放置 |
| `runtime-data/` | 私有模型配置、会话存档、附件（不入版本控制） |

规模：`app.py` 82 行；层内最大的 `ui.py` 868 行（页面 + 设置面板 + Windows 目录对话框），
其余 400–630 行。新增能力只加到 `ui.py`、`transcript.py` 与事件层；`kernel.py` / `agent.py`
的改动需要说明理由。

## 交互

- 侧栏：新建会话、搜索、按项目分组的会话列表、状态徽章（RUN / LOAD / Done）。鼠标悬停某一行时右侧出现五个图标：重命名（行内直接改，Enter 提交、Esc 取消）、从末尾分叉、导出 Markdown、归档、删除（目录进回收站）；另有“显示其余 N 个”、归档分组，以及底部设置与刷新。
- 搜索：输入两个字符以上会同时过滤标题并检索会话正文，命中按片段列在“正文命中”分组下，点击直接跳到该会话。
- 聊天：用户右侧蓝气泡、助手左侧灰气泡，过程步骤折叠卡片并显示耗时，深色代码块带复制按钮，支持表格与回链预览。
- 工具调用：每次 `tool_execution_start/end` 折成一张卡——工具名、命令行摘要、状态（执行中/完成/失败）、耗时，展开看参数与去 ANSI 的输出；本轮 `write` / `edit` 写过的文件在回答下方列成可点击复制的标签。
- 输入区：单一卡片，底部一行放附件、模型、思考等级、上下文占用百分比与圆形发送按钮；百分比紧挨发送按钮显示，取自该会话最近一次请求的实际占用。Enter 发送，Shift+Enter 换行；支持拖放与粘贴图片。
- 标题栏只显示会话名称；分叉入口放在侧栏行内图标。
- 添加项目：点侧栏「项目」右侧的 `＋` 打开进程内目录浏览器（与 pi-web 同思路）——盘符 / 子目录列表、路径输入与「前往」、「上一级」、「新建文件夹」、底部「选择此目录」。不再调用系统对话框，跨平台一致且不阻塞页面。
- 设置弹窗按「运行器 / 模型服务商」分节，一行一项、左名称右控件。服务商为卡片列表：状态点、名称、地址 · 协议 · 模型数、模型标签；右侧铅笔编辑、剪贴板复制地址、垃圾桶二次确认删除；顶部「添加服务商」进入表单，表单内「返回列表」。设置里不再有默认模型/思考等级。
- 运行器：最多同时保留 3 个进程，空闲 3 分钟释放；关闭浏览器会结束本页面拥有的进程。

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
