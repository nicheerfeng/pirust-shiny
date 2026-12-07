# Pirust-Shiny Issues #2 & #3 对标 Codev 执行规划

> **依据来源**
> - GitHub Issues: `nicheerfeng/pirust-shiny` — **Issue #2**（优化线程标题右侧的若干按钮）、**Issue #3**（优化聊天页面的若干功能）
> - 对标参考仓库：`D:\software\codev-dev`（React + Vite + Radix/Shadcn + Tauri Rust `agent_host`）
> - 运行器实测基线：`D:\software\pirust_shiny\pi-rust\bin\pi.exe`（RPC 模式实测结果已纳入规划）
> - 目标：将全部交互、后端语义与视觉风格重构为高一致性方案，同时严格遵守 `pirust-shiny` 自身架构红线。

---

## 1. 对齐总览与架构约束

### 1.1 任务清单总览

| 来源 | 子项 | 核心现状问题 | Codev 对标与本仓库增强策略 |
| :--- | :--- | :--- | :--- |
| **#2.1** | 线程右侧按钮收敛为右键菜单 | `ui.py:thread_row` 在标题右侧渲染 4~5 个行内按钮；`app.css` 强行压缩标题宽度 | 移除 `.thread-row-actions` 占位；复用 `#pr-ft-context-menu` 浮层体系新增 `#pr-thread-context-menu`（归档/非归档双菜单项集合） |
| **#2.2** | 双击线程标题行内重命名 | `.thread-main` 单击立即触发 `pr_thread_select`，重渲染直接销毁任何行内输入框 | 对齐 `AgentSidebar.tsx`：**220ms 单击防抖**、`dblclick`/`F2` 取消防抖并调用已有 `PiRustAgent.startInlineRename`，增加重渲染期间的输入框保护 |
| **#3.1** | 终轮信息支持回撤编辑 | 仅能复制，无法把最后一条消息连带附件退回输入框修改 | 对标 `AgentTranscript.tsx:handleEditToComposer` + **优于 Codev 的持久化闭环**：真实重写 JSONL active leaf / 断开热连接 + 还原文本/文件/图片草稿 |
| **#3.2** | Slash (`/`) 命令原生支持 | `ISOLATED_FLAGS` 禁用了 skills/prompts；冷会话返回空；无描述分组/键盘导航；`/context` 等 `command_output` 被静默丢弃 | 放开 `--no-skills`/`--no-prompt-templates`；支持冷会话/草稿本地预发现；菜单上浮、分组高亮、上下键导航；本地拦截 `/compact`/`/fork`；展示 `command_output` |
| **#3.3** | 技能可视化渲染 + 右侧 Skill 管理 | `chat.css` 与 `chat_renderer.js` 残留空壳 `skills-panel`；`ui.py` 未渲染；输入/聊天无 `$skill` 胶囊 | 对标 `skillMention.ts` + `SkillMentionInput/Text`（输入高亮、提交展开、气泡胶囊可点读）；右侧抽屉按实测机制实现 **临时重命名注销/恢复** |
| **#3.4** | 全面去除原生 Shiny Modal 关闭按钮 | `workspace.py:open_branches` 仍用 `ui.modal_show` + Bootstrap `.btn-close`；自定义弹层关闭按钮与 Notify 关闭按钮风格不统一 | 移除全项目所有 `ui.modal`；`分支管理` 迁入 `.pr-modal.branch-panel`；统一 `.pr-dialog-close` 与 Esc 关闭；CSS 图标化 `.shiny-notification-close` |
| **#3.5** | 输入信息流宽度修复与 Copy / Fork | `.nb-msg-body` 写了 `min-width: 180px` 导致短消息呈现固定宽；`.nb-thread` 为 `80%`；气泡仅左侧孤立复制图标，无 Fork | 去掉 `min-width: 180px`；对齐 Codev 自适应贴右布局（`max-width: 90%`）与 `.nb-thread`/`max-width: 820px`；底部统一 `.nb-msg-actions`（时间戳 + 复制反馈 + 终轮回撤 + 按 `entry_id` Fork） |

### 1.2 不可违背的仓库架构红线

依据 `workbench/__init__.py` 与 `tests/test_timeline_and_images.py`：
1. **单向依赖 DAG**：
   `kernel ← config / data (+ 新增 skills) ← agent ← transcript / ui ← state ← handlers / settings / workspace ← app.py`
   禁止反向 import 或同层环形引用。
2. **纯 Morandi Token 体系（零裸 Hex）**：
   `www/chat.css`、`www/app.css`、`www/settings.css`、`www/workspace.css` 中**禁止出现 `#xxx` / `#xxxxxx` 字面量颜色**；所有新增颜色（如 Skill 高亮浅蓝、弹层遮罩阴影等）必须先收敛到 `www/tokens.css` 的 `--td-*` 变量，并通过测试脚本扫描校验。
3. **零外部 CDN**：
   全部新增图标（如 `ArrowTurnBackward` / `GitFork` / `Chevron` / `Toggle` 等）统一以紧凑 SVG 形式加入 `workbench/icons.py`。
4. **本地进程隔离**：
   `workbench/kernel.py` 的环境策略必须在保持 `--no-extensions --no-mcp --no-themes --no-approve` 安全隔离的同时，精准放开技能与模板发现。

---

## 2. 运行器实测事实（规划关键前提）

在制定方案前已直接对 `D:\software\pirust_shiny\pi-rust\bin\pi.exe --mode rpc` 进行实测，以下结论直接决定 #3.2 与 #3.3 的实现边界：

1. **为什么之前输入 `/` 没有任何技能和模板**：
   - `workbench/kernel.py:84-93` 的 `ISOLATED_FLAGS` 带有 `--no-skills` 与 `--no-prompt-templates`。实测开启这两个开关后，`get_commands` 仅返回 9 个内置命令（`usage`, `context`, `extensions`, `fast`, `reload`, `session`, `changelog`, `export`, `name`）。
   - 仅保留 `--no-extensions --no-mcp --no-themes --no-approve` 后，`get_commands` 立即返回 **39 条命令**（包含用户目录 `~/.pi/agent/skills/*`、`~/.agents/skills/*` 与已注册包内技能，附带 `source="skill"`、`description` 与 `sourceInfo.path`）。
2. **为什么 `/context` / `/usage` 等非 LLM 命令发出去没反应**：
   - 实测发送 `{"type": "prompt", "message": "/context"}` 时，`pi.exe` 先下发：
     `{"type": "command_output", "text": "```text\nContext Usage\n...```"}`
     随后紧跟：
     `{"type": "response", "command": "prompt", "success": true, "data": {"disposition": "handled", "agentInvoked": false}}`。
   - `workbench/agent.py:480-485` 目前只监听了 `agentInvoked == False` 并 `break`，**完全没有消费 `command_output` 帧**，导致用户发送 `/context`、`/usage`、`/extensions`、`/name` 后前端毫无反馈。
3. **临时重命名注销技能的实测规则（至关重要）**：
   实测对 `pi.exe` 验证了四种常见禁用命名：
   - `SKILL.md` → `SKILL.md.disabled`：**成功被 `pi.exe` 忽略**（推荐：保留目录结构与附带脚本，文件管理器可见，无隐藏文件歧义）。
   - `<name>.md`（单文件技能）→ `<name>.md.disabled`：**成功被 `pi.exe` 忽略**。
   - `.folder-name/`（点号前缀目录）：**被 `pi.exe` 忽略**。
   - `folder.disabled/SKILL.md`（仅目录后缀，目录名无前导点）：**仍然会被 `pi.exe` 加载！禁止采用。**
4. **项目本地技能（`<cwd>/.pi/skills`）发现边界**：
   - 实测 `pi.exe` 默认主要自动发现 `$PI_CODING_AGENT_DIR/skills`、`~/.agents/skills` 与 `settings.json` 中的 `packages`。若要确保项目级 `<cwd>/.pi/skills` 与 `<cwd>/.agents/skills` 在任意会话里也能被 `pi-rust` 消费，需在新建/连接进程时按存在目录显式追加 `--skill <project_skills_dir>`（若目录存在可用技能文件），或在 UI 层明确区分「全局技能（可直接对 `pi-rust` 生效）」与「项目级技能（通过 `--skill` 注入）」。

---

## 3. 分阶段实施路线图（依赖拓扑）

```text
Phase 0 (基础设施打底)
  ├── P0.1 workbench/icons.py 补充新图标 + www/tokens.css 补充交互色 Token
  ├── P0.2 kernel.py ISOLATED_FLAGS 调整 + agent.py 消费 command_output & 公开 reload/compact
  └── P0.3 data.py & ChatRuntime 实时补齐 entry_id（热消息立即可 Fork / Rollback）
          │
          ├──▶ Phase 1: Issue #2（侧栏线程右键菜单 + 双击重命名）— 独立低风险，可最先交付
          │
          ├──▶ Phase 2: Issue #3.4 & #3.5（去原生 Modal + 气泡宽度修复 + Copy/Fork 操作栏）
          │
          ├──▶ Phase 3: Issue #3.1 & #3.2（终轮回撤编辑 + 原生 Slash 命令体系）
          │
          └──▶ Phase 4: Issue #3.3（workbench/skills.py + $skill 渲染 + 右侧 Skill 抽屉与重命名注销）
```

---

## 4. Issue #2 详细执行方案：线程标题交互收敛与重构

### 4.1 将线程右侧按钮全面收敛至右键菜单

#### 现状诊断
- `workbench/ui.py:152-211` (`thread_row`) 在每个 `.thread-row` 右侧渲染 `.thread-row-actions` 容器（非归档含 `rename`, `fork`, `export`, `export_json`, `archive` 5 个按钮；归档含 `unarchive`, `export`, `export_json` 3 个按钮）。
- `www/app.css:521-588` 覆盖 `www/chat.css:549-564`，悬停或选中态将 Grid 切换为 `minmax(0, 1fr) auto auto`，强行挤压 `.thread-title-text` 约 `118px`，导致长标题频繁闪烁与截断。
- `workbench/data.py:787-795` 已存在 `delete_thread` 与 `app.css:571` 预留 `.thread-row-action-delete:hover`，但尚未接入菜单。

#### 对标 Codev (`AgentSidebar.tsx:648-886` & `ArchivedSessionsSection.tsx:60-106`) 的改造设计
1. **清理 `workbench/ui.py` 中的 `thread_row`**：
   - 删除 `.thread-row-actions` DOM 及行内 `thread_action_btn` 渲染（保留在 `data-thread-sid`、`data-archived="0|1"`、`data-title` 属性上，供 JS 上下文菜单读取）。
   - 新增全屏复用浮层菜单 `#pr-thread-context-menu`（结构与层级完全对齐 `#pr-ft-context-menu`，见 `ui.py:1402-1436`），避免每次交互向服务端往返请求。
   - **保留触控/无障碍兜底**：如仅在 `@media (hover: none)` 或小屏时于右键不可用场景允许长按触发 `contextmenu`，桌面端彻底零右侧占位。
2. **菜单项清单（对齐 Codev 与现有功能）**：
   - **常规线程 (`archived == False`)**：
     1. `重命名`（触发前端 `PiRustAgent.startInlineRename(row)`，等价 `F2` / 双击）
     2. `分叉线程`（发送 `pr_thread_fork` Shiny input；运行中禁用）
     3. 分隔线
     4. `导出 Markdown`（触发 `pr_thread_export`）
     5. `导出 JSON`（触发 `pr_thread_export_json`）
     6. 分隔线
     7. `归档线程`（触发 `pr_thread_archive`；运行中禁用，对齐 Codev `isBusy` 保护）
   - **归档线程 (`archived == True`)**：
     1. `恢复线程`（触发 `pr_thread_unarchive`）
     2. `导出 Markdown` / `导出 JSON`
     3. 分隔线
     4. `彻底删除`（接入 `data.delete_thread` + 内置轻量确认弹层，**绝不使用 `window.confirm` 或 `ui.modal`**，支持归档清理）。
3. **CSS 样式收敛 (`www/app.css` & `www/chat.css`)**：
   - 删除 `app.css:521-588` 与 `chat.css:549-564` 中 `.thread-row-actions` 挤压规则，固定 `.thread-row { grid-template-columns: minmax(0, 1fr) auto; }`（仅保留标题与可能的运行状态圆点/时间角标）。
   - 新增 `.pr-thread-context-menu` 复用 `.pr-ft-context-menu` 样式（来自 `workspace.css:144-187`，统一抽离到 `app.css` 公共菜单类或共同继承 `--td-surface` / `border-radius: 12px` / `shadow-md`）。

### 4.2 双击线程标题支持行内重命名

#### 关键时序冲突（必须解决）
目前 `www/app.js` 点击 `.thread-main` 会立即触发 `Shiny.setInputValue("pr_thread_select", ...)`，服务端 `handlers.py` 会调用 `wb.activate()` -> `touch_sidebar()` -> 重新下发侧栏 HTML 并 Morph DOM。若不做时序隔离，双击的第一下 `click` 就会切会话并把刚创建的 `.thread-rename-input` 销毁。

#### 对标 Codev (`AgentSidebar.tsx:229, 645-716`) 的精确改造
1. **220ms 单击防抖隔离 (`www/app.js`)**：
   - 在 `app.js` 维护 `let selectTimer = null; let pendingSelectSid = "";`。
   - 点击 `.thread-main` 时：
     - 若点击来自右键、已处于 `.thread-rename-input` 内、或存在修饰键，直接忽略或透传。
     - 清除旧 `selectTimer`，启动 `220ms` 定时器后才调用 `Shiny.setInputValue("pr_thread_select", sid, {priority: "event"})`。
   - 在 `.thread-main` 上监听 `dblclick` 与 `keydown` (`F2`)：
     - 立即 `clearTimeout(selectTimer)`、`e.preventDefault()`、`e.stopPropagation()`。
     - 调用已有的 `startInlineRename(rowEl)`（需重构 `startInlineRename` 的参数签名：从只接受 `.thread-action-btn` 改为支持传入 `.thread-row` / `.thread-main` / 菜单项三者之一）。
2. **行内编辑态与 Shiny 重渲染保护 (`www/app.js`)**：
   - 当某 `.thread-row` 正在重命名（存在 `.thread-rename-input`）时，记录 `activeRenamingSid` 与草稿文本。
   - 若服务端恰好在该窗口期推送了 `pr_sidebar_threads` HTML 刷新，前端补丁函数应在更新列表前跳过正在编辑的节点，或在更新后自动恢复该行的 `.thread-rename-input` 与光标选区，防止输入被打断。
   - **提交/取消键盘契约**：`Enter` 或 `blur` 提交（若文本去除首尾空白后为空或与原标题一致，则无副作用退出；否则触发 `pr_thread_rename` 同步更新 `data.update` 与 RPC `set_session_name`）；`Escape` 取消编辑并恢复原标题。

---

## 5. Issue #3 详细执行方案（全面对标 Codev）

### 5.1 终轮信息支持回撤编辑（真实持久化版）

#### 与 Codev 的差异判断
Codev 的 `handleEditToComposer` (`AgentTranscript.tsx:1229-1295`) **仅在前端内存对 `views[session.id].messages.slice(0, idx)` 做切片**，并未修改底层 JSONL；一旦刷新页面或重连会话，被撤回的消息会重新出现，且正在运行/冷启动的子进程上下文里依然残留该回合。
`pirust-shiny` 作为原生控制 `pi-rust` JSONL 的工作台，应当实现**前端状态 + 后端 JSONL 双同步的真回撤**：

1. **前置前提 — 实时 `entry_id` 同步 (`workbench/data.py` & `workbench/transcript.py` & `workbench/state.py`)**：
   - 目前只有从磁盘重新 `read_thread_messages()` 读取的历史消息才有 `entry_id`；实时通过 `ChatRuntime.append_user_message()` 追加的用户消息缺少 `entry_id`。
   - **改造方案**：
     - 回合结算时（`agent.py:487-492` 在 `get_state` 之后）或 `state.py` 发送前，通过读取活动会话 JSONL 尾部新增的 `user`/`assistant` 条目 `id`，回填当前 `ChatRuntime.messages` 对应条目的 `entry_id`。
     - `transcript.py:_render_msg` 在消息容器 `.nb-msg` 稳定输出 `data-entry-id="..."` 与 `data-msg-index="..."`（含是否最后一条用户消息标记 `data-is-last-user="1"`）。
2. **后端真实回撤原语 (`workbench/data.py` + `workbench/agent.py` + `workbench/state.py`)**：
   - 在 `data.py` 新增 `rollback_last_user_turn(thread_id: str, user_entry_id: str = "") -> dict`:
     - **安全性校验**：仅允许在线程非运行态（`wb.is_running(sid)` 为 False）时执行。
     - **提取载荷**：在裁剪前先用 `message_items()` 提取最后一条用户消息的 `{text, attachments(files), images(dataUri/mime)}` 供恢复到输入框。
     - **JSONL 分支头/裁剪策略（兼容 `pi-rust` 树状结构）**：
       - 读取该 JSONL 全部分行节点，定位最后一个 `role == "user"`（且匹配 `user_entry_id`）节点的 `parentId`。
       - **方案 A（推荐，干净无死分支堆积）**：备份最后回合前备份路径 -> 重写会话 JSONL，仅保留该 `user_entry` 之前（按拓扑祖先链或物理行截断到该 user 条目之前，同时保留前置 `compaction` / `model_change` / `session` 头）的所有条目 -> 更新本地 SQLite/metadata 时间戳与预览文本（退回到上一轮标题或保留人工重命名标题）。
       - **关闭并重置热连接**：调用 `await wb.pool.disconnect(sid)`，强制销毁已缓存旧上下文的 `pi.exe` 子进程；下次发送时，工作台自动从更新后的 JSONL 重新 `--session` 恢复，确保 LLM 彻底“忘记”被回撤的回合！
3. **前端恢复到输入框 (`workbench/ui.py` + `workbench/handlers.py` + `www/app.js` + `www/workspace.js`)**：
   - 在最后一条用户消息的操作栏渲染 `回撤编辑` 按钮（图标 `arrow-turn-backward`，仅 `!running` 时可用）。
   - 点击触发 `pr_turn_rollback`（携带 `entry_id`）：
     1. 后端返回提取到的 `{text, files, images}` 并重推渲染干净的 `hydrate` 聊天流（含清空右侧 token 旧快照或按新文件重算）。
     2. **文本恢复**：通过 `pr_insert` / 专用 `pr_composer_restore` 自定义消息把原始文本（已通过类似 Codev `splitUserAttachmentText` 的逻辑剥离 `UPLOAD_NOTE` 文件说明前缀）填入输入框并将光标置于末尾并自动 `focus()` + 自适应增高。
     3. **文件与图片恢复**：若被回撤消息附带图片（来自 JSONL 的 base64 `dataUri`）或非图片文件，后端将其还原为临时预览文件写入 `ATTACHMENTS / "rollback"` 并注入当前 `active_uploads`，刷新 `pr_attachment_preview`，用户可直接删改附件或立即重发！

---

### 5.2 Slash (`/`) 命令的原生支持

#### 全部 6 个断点与精确修复方案

| 断点环节 | 当前代码位置与缺陷 | 修复方案（对齐 Codev + `pi.exe` 实测） |
| :--- | :--- | :--- |
| **1. 运行器启动参数拦截** | `kernel.py:84-93` 带有 `--no-skills --no-prompt-templates` | 从 `ISOLATED_FLAGS` 移除 `--no-skills` 与 `--no-prompt-templates`；保留 `--no-extensions --no-mcp --no-themes --no-approve`。同时按需追加 `<cwd>/.pi/skills` / `<cwd>/.agents/skills` 的 `--skill` 参数 |
| **2. 冷会话 / 草稿线程返回空** | `workspace.py:637-645` 只读已连接的 `wb.pool.get(active_sid)`，新建草稿或未发消息的线程 `service is None` | 借鉴 Codev `AgentComposer`（触发自动连接 + 本地目录兜底）：新增 `agent.discover_commands(cwd, sid)` —— 若已有连接优先调 `get_commands` 并缓存；若未连接或 `draft:`，先合并 **内置命令清单 + `workbench/skills.py` 本地扫描技能 + `~/.pi/agent/prompts` 本地模板** 秒级返回，同时后台可静默按需预热或等首轮连接再刷新 |
| **3. 过滤与分组能力缺失** | 仅前缀 `.startswith`，丢弃了 `description`/`source`，无 `/compact`、`/fork` | 对齐 Codev：支持 `name + description` 模糊包含匹配；按分组展示：**内置与扩展命令 (`命令`)** + **工作台本地命令 (`/compact`, `/fork`, `/new`)** + **用户/项目技能 (`/skill:...` 与 `$skill`)**；单次展示上限由 12 增至 24 并支持滚动 |
| **4. 补全菜单位置与键盘交互** | `ui.py:1548-1552` 渲染在输入卡下方；`workspace.js:695-800` 只有 `Tab` 选第一项，无上下键、回车选中与 Esc 关闭 | 移入 `.chat-compose-card` 内部上方定位（`bottom: calc(100% + 6px); left: 0; right: 0;` 对齐 `.agent-invocation-menu`）；JS 维护 `selectedIdx`，完整支持 `ArrowUp`/`ArrowDown` 高亮、`Enter`/`Tab` 确认插入、`Escape` 关闭、`onMouseDown preventDefault` 防失焦 |
| **5. 本地命令拦截执行** | 发 `/compact` 或 `/fork` 会直接当作普通文本交给模型推理 | 对齐 `AgentComposer.tsx:482-570`：在 `handlers.py` 发送前识别：<ul><li>`/compact [instructions]` → 直接调用 `service.conn.request("compact", customInstructions=...)` 并在时间线提示压缩结果；</li><li>`/fork` → 调用已有 `pr_thread_fork` 分叉当前会话；</li><li>`/new` → 触发新建线程；</li><li>`/skill:<name>` → 若匹配到技能，按 `SkillMention` 规则规范化或直接让 `pi.exe` 展开执行。</li></ul> |
| **6. 无 LLM 命令响应呈现 (`command_output`)** | `agent.py:480-485` 收到 `prompt_result` (`agentInvoked: false`) 时直接 `break`，`command_output` 帧被丢弃 | 在 `agent.py:stream_turn_items` 监听 `kind == "command_output"`，把 `event.get("text")` 归流为一条独立只读系统回执消息（或格式化后的助理/系统响应块）渲染到聊天流；发送 `/reload` 结束后自动刷新命令缓存与右侧技能列表 |

---

### 5.3 技能的可视化渲染 + 右侧 Skill 可视化管理

#### A. 技能的可视化渲染（输入态 + 消息流态，对标 Codev `skillMention.ts`）

Codev 中虽已写好 `skillMention.ts`、`SkillMentionInput.tsx`、`SkillMentionText.tsx` 但尚未完全接通，我们在 `pirust-shiny` 一次性打通全链路：

1. **输入态 `$skill` 语法糖与高亮覆盖层 (`www/workspace.js` + `www/chat.css`)**：
   - 用户输入 `/` 选中某条 `skill:<name>`，或输入 `$` 触发技能补全后，输入框内插入简洁令牌 **`$skill-name `**（而非冗长的 `[ $name ](C:\Users\...\SKILL.md)` Markdown 原文），同时在前端 Composer 状态记录绑定表 `boundSkills: Map<name, path>`（粘贴带链接的 `[$name](path)` 时自动折叠成 `$name` 并记录映射，对齐 `collapseSkillMentions`）。
   - 为 `.chat-compose-input` 增加透明镜像高亮层 `.nb-compose-highlight-mirror`（参考 `SkillMentionInput.tsx` 的 `ResizeObserver` + `scrollTop` 同步写法）：已知/已绑定的 `$skill-name` 显示带有 Morandi 天空蓝浅底（`--td-primary-soft` / `--td-sky-soft`）的胶囊底色；移除时若在 Token 内按 Backspace 可整块删除（或支持自由编辑）。
   - **提交展开**：在提交到 `handlers.py` 前，将正文中的 `$skill-name`（或前端传附带绑定路径）展开为 `[$skill-name](abs/path/to/SKILL.md)` 格式（或在 `prompt` 发送时附带标准化路径引用），保证 `pi-rust` 准确读取 `SKILL.md`。
2. **消息流态技能胶囊渲染 (`workbench/transcript.py` + `www/chat.css` + `www/app.js`)**：
   - `transcript.py:_render_chat` 在用户消息（以及助手引用技能时）解析 `[$name](path)` 与已知技能 `$name` 模式：
     - 剥离原始本地长路径，渲染为整洁的可点击技能胶囊按钮：
       `<button type="button" class="nb-skill-pill" data-skill-path="..." title="...">` + 技能图标 + `$name` + `</button>`。
   - **点击胶囊交互**：点击气泡里的 `$skill-name` 胶囊，直接复用工作区右侧 `#pr_file_reader_pane`（或只读详情弹层）打开对应 `SKILL.md` 内容预览，用户无需翻找本地磁盘。

#### B. 右侧 Skill 可视化管理与「临时重命名注销」（新建 `workbench/skills.py`）

> 现存遗留资产利用：`www/chat.css:890-1122` 与 `www/chat_renderer.js:544-619` 已经存在 `.chat-workspace.skills-open { grid-template-columns: minmax(0, 1fr) 320px; }`、`.skills-panel.active`、`.skill-row` 脚手架，但 `ui.py` 未构建对应 DOM 与按钮。我们将**清理解耦并重构升级**这套遗留脚手架（移除 `chat_renderer.js` 中基于 `MutationObserver` 和 checkbox+copy 的旧逻辑）。

1. **新增后端服务模块 `workbench/skills.py`**（处于 `config/data` 层，仅依赖标准库与 `kernel.py`）：
   - **扫描目录覆盖面**：
     - 全局 Pi 技能：`Path.home() / ".pi" / "agent" / "skills"`（支持环境变量 `PI_CODING_AGENT_DIR` 覆盖）
     - 跨客户端共享技能：`Path.home() / ".agents" / "skills"`
     - 当前项目技能（存在激活工作区 `cwd` 时）：`<cwd>/.pi/skills` 与 `<cwd>/.agents/skills`
   - **识别已启用与已注销技能**：
     - 目录型技能 `<dir>/SKILL.md` → **已启用 (`enabled=True`)**
     - 目录型已注销技能 `<dir>/SKILL.md.disabled`（兼容扫描 `.<dir>/SKILL.md`）→ **已注销 (`enabled=False`)**
     - 单文件型技能 `<name>.md` / `<name>.md.disabled` → 同样识别为启用/已注销
     - 安全解析 YAML Frontmatter（提取 `name`、`description`，参考 Codev `admin_commands.rs:130-152` 纯文本切片解析，无任何代码执行风险）。
   - **「注销 / 启用技能（临时重命名）」核心逻辑**：
     - **注销 (`unregister_skill`)**：对目录型技能执行原子 `Path.rename(SKILL.md -> SKILL.md.disabled)`（单文件型执行 `<name>.md -> <name>.md.disabled`）；若目标 `.disabled` 已存在则返回明确冲突提示，绝不静默覆盖。
     - **恢复 (`enable_skill`)**：反向执行 `SKILL.md.disabled -> SKILL.md`（若原目录为 `.foo` 隐藏重命名也一并兼容恢复 `foo`）。
     - **运行时热同步**：重命名完成后，对当前活跃 `PirustService` 自动发送一次安静的 `reload`（若无运行中任务）或标记需重建连接；对于闲置/新建会话，自动刷新 Slash 命令补全与 `$skill` 索引缓存。
2. **右侧 `.skills-panel` UI 设计 (`workbench/ui.py` + `workbench/workspace.py` + `www/chat.css`)**：
   - **顶部入口**：在 `.chat-card-actions`（`ui.py` 头部右侧与模型/文件树按钮并列）增加「技能 (`skills`)」切换按钮（带已启用数量角标），点击切换 `.chat-workspace.skills-open`（若同时打开了文件阅读器，保持和谐布局或互斥聚焦）。
   - **抽屉布局（320px 宽，对齐 Codev `SettingCard` / `SettingRow` 现代卡片感）**：
     - **头部**：标题「技能管理」、搜索过滤框、来源筛选（全部 / 全局 / 项目）、刷新按钮、以及符合 #3.4 规范的关闭按钮。
     - **列表卡片**：按 `项目技能`、`全局技能 (~/.pi)`、`共享技能 (~/.agents)` 分组显示，每张技能卡片包含：
       - 第一行：技能名称 `$name`、状态徽标（`已启用` / `已注销`）、来源短标；右侧快捷开关 Switch（点击即执行临时重命名注销/恢复）。
       - 第二行：两行截断的 `description` 摘要（悬停完整 tooltip）。
       - 第三行操作微按钮：`插入输入框`（向 composer 追加 `$name `）、`查看文档`（调用文件阅读器打开 `SKILL.md`）、`打开目录`（复制路径或触发系统定位）。
   - **冲突与异常保护**：若同名技能同时在多个目录存在（覆盖优先级提示）、或文件权限只读导致重命名失败，通过底部状态条与现代 Notify 清晰反馈错误原因。

---

### 5.4 全面去除原生 Shiny Modal 关闭按钮与弹层现代化重构

#### 全量盘点（确保零遗漏）
全仓库检索结果显示当前残留如下原生与不一致组件：
1. **`workbench/workspace.py:579-589` (`open_branches`)**：**全应用唯一仍在调用的 `ui.modal_show(ui.modal(..., title="会话分支", size="l", easy_close=True))`**！该组件脱离 `.pr-root` 挂载在 `body` 下，强制带有 Bootstrap 原生模态框头尾及默认字符级 `.btn-close`（`×`）。
2. **`workbench/settings.py:192`**：残留无用的 `ui.modal_remove(session=session)`。
3. **`www/app.css:1010-1056`**：早年遗留的 `.pr-modal-dialog`（非 `build_picker_panel` 的旧别名）需清理/归口。
4. **不一致的关闭按钮实现**：
   - `ui.py:1227-1234` `.settings-sheet-close`
   - `ui.py:629-635` `.pr-modal-close`（文件夹选择器）
   - `ui.py:1450-1456` `.pr-lightbox-close`（图片灯箱）
   - `app.css:1340-1359` `.shiny-notification-close`（Shiny JS 自动插入文本 `×`，字体偏细且样式生硬）

#### 对标 Codev (`dialog.tsx` + `agent.css`) 的统一改造
1. **彻底下线 `ui.modal`**：
   - 删除 `workspace.py:open_branches` 中的 `ui.modal_show(ui.modal(...))` 与 `settings.py:192` 的 `ui.modal_remove`。
   - 在 `ui.py` 新增通用声明式 `.pr-modal.branch-panel`（`build_branch_panel`），挂入 `.pr-root` 内部，复用 `.pr-modal-backdrop`（增加 `backdrop-filter: blur(4px)` 与 Morandi 半透明遮罩 `--td-modal-backdrop`）。
2. **统一所有弹层尺寸、圆角与动效**：
   - 对标 `DialogContent`（`rounded-4xl` / `.agent-settings-dialog` `border-radius: 16px`）：统一 `.settings-sheet`、`.picker-card`、`.branch-sheet`、`.confirm-sheet` 为 `border-radius: 16px; border: 1px solid var(--td-border); box-shadow: var(--td-shadow-lg);`，入场微缩放淡入动画（`140ms ease-out`）。
   - 全局注册 `Escape` 键与点击遮罩外部关闭任意当前打开的 `.pr-modal`（并确保分支面板 / 删除确认弹层全部走自定义 `.pr-modal`）。
3. **现代关闭按钮 `.pr-dialog-close` 体系**：
   - 所有弹窗右上角统一采用固定 `28px × 28px` 或 `30px × 30px` 圆润图标按钮（`border-radius: 8px`，默认浅次级底或透明，hover 切换 `--td-surface-hover`，focus-visible 显示 `--td-primary-glow` 光环），内部统一使用 `workbench/icons.py` 的线条矢量 `close` 图标（禁止使用纯文字 `✕`/`×` 字符）。
   - **Notify 通知条关闭按钮现代化 (`www/app.css:1340-1359`)**：
     由于 `.shiny-notification-close` 由 Shiny JS 注入 `&times;`，可通过纯 CSS 把文字隐藏（`font-size: 0; color: transparent;`），并用 `::before` 配合内联 SVG `mask-image` + `background-color: var(--td-muted)`（hover 变 `--td-text`）呈现 crisp 矢量关闭图标，完美契合零硬编码颜色与现代视觉风格。

---

### 5.5 输入信息流宽度修复与 Copy / Rollback / Fork 操作栏

#### 根因与对标 Codev (`agent.css:19-22` & `AgentTranscript.tsx:541-626`)
1. **宽度与右对齐缺陷**：
   - 现状 `www/chat.css:1681-1683`：`.nb-msg-body` 写了 `min-width: 180px; max-width: min(84vw, 980px);`，导致用户发一个「好」或「/context」时气泡依然被撑成 180px 的“固定宽砖块”；同时 `chat.css:1152` `.nb-thread` 与 `1830` `.chat-compose-shell` 写了 `width: 80%`，在宽屏与窄分栏下比例僵硬。
   - **修复方案（对标 Codev）**：
     - `.nb-thread` 与 `.chat-compose-shell` 改为：`width: 100%; max-width: min(840px, 100%); margin: 0 auto;`（与 Codev `width: 100%; max-width: 768px` 一致且兼顾较宽代码块显示；开启右侧文件阅读器分栏或 Skills 抽屉时自动撑满可用列宽，不再两侧留死白 20%）。
     - `.nb-msg-user`：`align-self: flex-end; align-items: flex-end; width: 100%; max-width: 100%;`。
     - `.nb-msg-user .nb-msg-body`：**删除 `min-width: 180px`**，设为 `width: fit-content; max-width: min(86%, 720px);`（极短输入紧凑贴合内容，长输入自然向左侧扩展到最大宽度并靠右对齐，图片缩略图组 `.nb-user-images` 与附件芯片 `.nb-user-attachments` 同样 `justify-content: flex-end`）。
     - `.nb-msg-assistant .nb-msg-body`：取消 `min-width: 180px` 的刚性限制（或保留适度排版空间），设 `width: fit-content; max-width: 100%;`。
2. **现代悬停/聚焦操作栏 `.nb-msg-actions`**：
   - 移除原本悬浮在气泡侧面 `left: -30px` / `right: -30px` 的孤立 `.nb-msg-copy`（窄屏/贴边易被裁切）。
   - 改为放在每条消息气泡正下方（用户消息 `justify-content: flex-end`，助手消息 `justify-content: flex-start`）的 `.nb-msg-actions` 行：平时 `opacity: 0`，当 `.nb-msg:hover` 或 `.nb-msg:focus-within`（或移动触控端常驻浅显）时平滑 `opacity: 1`。
   - **按钮组合设计**：
     - **用户消息 (`role === "user"`)**：
       1. 时钟时间（`HH:MM`，复用现有时间戳，从顶部 `.nb-msg-meta` 迁移或统一放在操作栏前端更显干净）
       2. **复制 (`copy`)**：复制用户原始文本（不含内部上传路径前缀注释），点击后按钮变为绿色 `check` 图标反馈 `1.6s`
       3. **回撤编辑 (`rollback`)**：仅当 `data-is-last-user="1"` 且会话空闲时展示（对应 #3.1）
       4. **从此处分叉 (`fork`)**：携带 `data-entry-id`，分叉到当前这条用户输入位置（注意：允许用户在任意一条历史消息上触发「从此处分叉」！）
     - **助手消息 (`role === "assistant"`)**：
       1. 时钟时间 + Token/耗时微标（若有）
       2. **复制 (`copy`)**：复制 Markdown 回答文本并带 `1.6s` 对勾反馈
       3. **从此处分叉 (`fork`)**：携带 `data-entry-id`，分叉截至此条助手回复的新线程
3. **按 `entry_id` 精确分叉逻辑 (`workbench/data.py` + `workbench/handlers.py`)**：
   - 当前 `data.fork_thread_data` (`data.py:727-784`) 已通过 `write_pi_branch_until` 实现截断分叉支持，但此前仅对全线程末尾调用。
   - **增强要点**：前端 `.nb-msg-fork` 点击发送 `pr_msg_fork` (`{"entry_id": "..."}`) -> `handlers.py` 确认当前非草稿且 `entry_id` 有效 -> 调用 `data.fork_thread_data(source, entry_id=entry_id, through=True)`（用户消息 `through=True` 保留该用户输入作为分叉新线程起点或按参数切换；助手消息 `through=True` 保留至该回复结束）-> 自动创建并切换到新线程，刷新侧栏！

---

## 6. 跨模块文件改动清单

| 文件 | 层级 | 核心改造职责 |
| :--- | :--- | :--- |
| `www/tokens.css` | 样式基准 | 补充 `--td-modal-backdrop`、`--td-sky-soft`、`--td-sky-ink`（技能胶囊高亮用）、`--td-shadow-lg` 等 Token |
| `workbench/icons.py` | 图标库 | 新增 `turn_back`（回撤编辑）、`git_fork`（消息分叉）、`check_ok`（复制确认）、`sparkles` / `skill`（技能胶囊与抽屉）、`toggle` 等线性 SVG |
| `workbench/kernel.py` | 进程核心 | 移除 `ISOLATED_FLAGS` 中 `--no-skills` 与 `--no-prompt-templates`，保留核心安全隔离；预留额外 `--skill` 目录参数透传 |
| `workbench/skills.py` *(新增)* | 领域数据层 | 扫描全局/共享/项目技能目录；解析 `SKILL.md` Frontmatter；提供 `list_skills`、`toggle_skill`（`SKILL.md ↔ SKILL.md.disabled` 原子临时重命名）、本地命令/模板预发现 |
| `workbench/data.py` | 会话存储 | 新增 `rollback_last_user_turn`（提取草稿负载 + 安全截断/重置 JSONL）；增强 `fork_thread_data` 按 `entry_id` 精确截断；按需同步新产生消息的 `entry_id` |
| `workbench/agent.py` | 通道层 | `stream_turn_items` 处理 `command_output` 帧；新增 `discover_commands`、`compact_thread`、`reload_runtime`、`rollback_turn` 协同断开热进程池 |
| `workbench/transcript.py` | 渲染层 | `_render_chat` 解析技能胶囊 `.nb-skill-pill`；气泡写入 `data-entry-id`/`data-is-last-user`；替换孤立复制按钮为下方 `.nb-msg-actions`（复制/回撤/分叉）；`ChatRuntime` 对齐实时 `entry_id` |
| `workbench/ui.py` | 界面构建 | 移除 `.thread-row-actions`；新增 `#pr-thread-context-menu`；新增 `#pr-branch-modal` 与确认弹层替代 `ui.modal`；统一 `.pr-dialog-close`；构建右侧 `.skills-panel` 与顶部切换按钮；重构 `#pr-workbench-completions` 上浮位置 |
| `workbench/state.py` | 状态管理 | 维护 `skills_open`、最近技能列表与 `commands` 缓存；回撤时同步裁剪 `ChatRuntime` 并还原附件到 `active_uploads`；执行 `/reload` 后刷新命令与技能列表 |
| `workbench/handlers.py` | 事件处理 | 新增 `pr_thread_delete`、`pr_turn_rollback`、`pr_msg_fork`、`pr_skill_toggle`、`pr_skill_insert`、`pr_skill_open`、`pr_skills_toggle`；发送链路接入 `/compact`、`/fork`、`/new` 本地拦截与 `$skill` 展开 |
| `workbench/workspace.py` | 工作区服务 | `open_branches` 改用自定义 `.pr-modal.branch-panel` 状态驱动渲染（彻底消灭 `ui.modal_show`）；`pr_workbench_command_query` 改调用 `discover_commands` 模糊/分组返回 |
| `workbench/settings.py` | 设置层 | 清理 `ui.modal_remove` 死代码 |
| `www/app.css` / `www/chat.css` / `www/settings.css` / `www/workspace.css` | 样式表 | 移除固定 `180px` 与挤压宽度；`80%` 改自适应 `max-width: 840px`；`.nb-msg-actions` 与 `.nb-skill-pill`；统一 16px 圆角弹层、`.pr-dialog-close` 与 CSS SVG 化 Notify 关闭按钮；`.skills-panel` 卡片重设计 |
| `www/app.js` / `www/workspace.js` / `www/chat_renderer.js` | 前端脚本 | 侧栏 220ms 单击防抖 + 双击/`F2`/右键重命名 + `#pr-thread-context-menu`；`pr_composer_restore` 恢复文本与焦点；补全框上下键/Enter/Esc；Composer `$skill` 镜像高亮层；消息复制 `1.6s` 对勾与技能胶囊点击读文档；清理 `chat_renderer.js` 旧版技能观察器 |

---

## 7. 测试与验收计划

### 7.1 自动化单测扩展（建议新增 `tests/test_issues_2_3.py`）
1. **Token 合规门禁**：延续 `tests/test_timeline_and_images.py` 的正则检测，确保所有修改后的 CSS 文件零裸 `#hex` 颜色。
2. **源码安全门禁**：静态断言全仓库 `workbench/` 与 `app.py` 中 **不存在任何 `ui.modal(` 或 `ui.modal_show(` 调用**。
3. **`workbench/skills.py` 临时重命名单元测试**：
   - 使用 `tempfile.TemporaryDirectory` 验证启用 (`SKILL.md`) → 注销 (`SKILL.md.disabled`) → 再次列表识别为 `enabled=False` → 恢复 (`SKILL.md`)；以及单文件技能 `<name>.md` ↔ `<name>.md.disabled` 与并发/重名冲突异常捕获。
4. **`pi.exe` 真实集成烟雾测试**（可选本地标记跳过 CI 无二进制环境）：
   - 确认去掉 `--no-skills`/`--no-prompt-templates` 后 `get_commands` 返回技能清单，且对 `SKILL.md.disabled` 确实不返回对应 `skill:*`。
   - 验证 `/context` 能收到 `command_output` 并转化为可读输出帧。
5. **回撤与按条目 Fork 存储层单元测试 (`workbench/data.py`)**：
   - 构造多轮带文字+图片的树状 JSONL，测试 `rollback_last_user_turn` 精准提取文本与图片并用，且裁剪后的 JSONL 重读不再包含已回撤回合；测试 `fork_thread_data(..., entry_id=mid_id, through=True)` 仅保留至指定节点。
6. **技能渲染解析单元测试 (`workbench/transcript.py`)**：
   - 测试 `[$my-skill](C:/.../SKILL.md)` 渲染出 `.nb-skill-pill` 且 UI 文本不暴露本机绝对路径、`data-skill-path` 转义正确、代码块内部 `$var` 不被误识别为技能胶囊。

### 7.2 人工 / Playwright E2E 验收检查点
- [ ] **#2.1**：侧栏线程标题完整展示无右侧按钮遮挡；右键常规线程显示「重命名 / 分叉 / 导出 MD / 导出 JSON / 归档」；右键归档线程显示「恢复 / 导出 / 删除」。
- [ ] **#2.2**：单击线程 220ms 后正常切换；快速双击标题或按 `F2` 直接进入行内编辑框，不发生跳转误触，`Enter` 保存、`Esc` 放弃。
- [ ] **#3.1**：会话空闲时仅最后一条用户气泡下方出现「回撤编辑」；点击后最后一组问答消失、原输入文字与图片/文件芯片完整回到输入区并可二次修改重发；刷新页面后被回撤记录不再复活。
- [ ] **#3.2**：在草稿及已有会话输入 `/` 立即弹出贴合输入框顶部的分组命令框（含描述与分组），支持 `↑/↓/Enter/Tab/Esc`；执行 `/context` 可见统计回执，执行 `/compact` 触发压缩，执行 `/fork` 新建分叉线程。
- [ ] **#3.3**：输入 `$` 或选技能后输入框高亮展示 `$skill`；消息发送后在用户气泡显示清爽可点击的技能胶囊，点击可在右侧阅读 `SKILL.md`；右上角点击打开右侧 Skill 抽屉，可开关临时注销某个技能，关闭后在 `/` 补全里实时消失（磁盘文件已变为 `SKILL.md.disabled`），再开启立即恢复。
- [ ] **#3.4**：点击头部「分支」、设置、选目录、大图灯箱、删除确认与通知条，全站无任何 Bootstrap 原生 `ui.modal` 与生硬 `×` 字符关闭按钮，全支持现代图标关闭按钮与 `Esc` 关闭。
- [ ] **#3.5**：发送极短消息（如“hi”）不再呈现固定 180px 宽方块，紧凑贴右展示；发送长段落可自然撑宽至上限并自动换行；悬停消息下方出现对齐操作条（时间戳、复制带绿色对勾、分叉按钮），点击任意消息分叉均能生成正确历史起点的新线程。
