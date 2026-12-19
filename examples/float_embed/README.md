# 悬浮窗嵌入组件（`examples/float_embed`）

不改动主 `app.py` 的前提下，展示如何用 **~200 行轻量组件** 把 `pirust-shiny` 作为**常驻悬浮 AI 窗**嵌入任意 Shiny 多页应用。

## 直接运行演示壳

在仓库根目录执行：

```bash
python -m shiny run --host 127.0.0.1 --port 8001 examples/float_embed/demo_app.py
```

打开浏览器后默认停留在「空白宿主页」，点击右下角悬浮圆钮即可弹出完整的 Pi Rust 工作台；点「进入工作区」切换到完整 Tab。

## 3 步接入你自己的 Shiny 应用

1. **拷贝 3 个文件**到宿主项目的静态/公共目录：
   - `float_widget.py`
   - `float_widget.js`
   - `float_widget.css`
2. **在宿主页面放置工作台挂载点与悬浮壳**：
   ```python
   from float_widget import floating_ai_shell

   # 宿主里保持一个稳定的 .pr-root 容器
   ui.div(pr_root_ui, id="pr_embed_mount")
   # 在 page 底部挂悬浮按钮与浮窗容器
   floating_ai_shell(source_selector="#pr_embed_mount > .pr-root")
   ```
3. **（可选）监听前端自定义事件 / Shiny 事件**：
   - JS 事件：`pr-float:before-open`、`pr-float:close`、`pr-float:expand`
   - Shiny 输入：`input.pr_float_open`、`input.pr_float_expand`
   - 切到 AI 完整页签时，在 `<html>` 上设置 `data-pr-active-tab="ai"` 即可自动隐藏悬浮圆钮。

## 4 个核心不变量（避免踩坑）

1. **同 DOM 搬家，绝不建第二套聊天状态**：`float_widget.js` 用注释锚点（`document.createComment`）把 `.pr-root` 移入 `#pr_float_mount`，关闭时原位换回，草稿、流式输出和 Shiny 绑定零丢失。
2. **隐藏的宿主 AI 页签用 `visibility: hidden` 而非 `display: none`**：确保隐藏时尺寸不为 `0`，避免侧栏或分栏计算异常（见 `demo_app.py` 的 `.demo-page[hidden]`）。
3. **切换/开关浮窗后必须派发 `window.dispatchEvent(new Event("resize"))`**：让聊天区滚动容器和布局重新测量高度。
4. **分栏/标签页里可能初始不可见的 Shiny 输出记得设 `suspend_when_hidden=False`**，并确保 `.pr-shell` 保持 `grid-template-rows: minmax(0, 1fr)` 与 `data-dock="left"`，防止 `#pr_side_grip` 落到第二行导致半窗。
