from __future__ import annotations

import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workbench.data import Thread, export_json, read_thread_messages
from workbench.process_timeline import (
    build_turn_timeline,
    display_command,
    format_duration_zh,
    split_inline_thinking,
)
from workbench.transcript import (
    ChatRuntime,
    entries_to_html,
    normalize_messages,
    written_files,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class WorkbenchTimelineAndImageTests(unittest.TestCase):
    def test_split_inline_thinking_settled_and_streaming(self) -> None:
        visible, thinking = split_inline_thinking(
            "<think>先检查模块结构</think>\n\n最终结论：**已完成**。"
        )
        self.assertEqual(thinking, "先检查模块结构")
        self.assertEqual(visible, "最终结论：**已完成**。")

        vis_stream, think_stream = split_inline_thinking(
            "<think>正在逐步推导", streaming=True
        )
        self.assertEqual(vis_stream, "")
        self.assertEqual(think_stream, "正在逐步推导")

    def test_command_wrapper_stripping_and_duration_formatting(self) -> None:
        self.assertEqual(
            display_command('powershell -NoProfile -Command "git status --short"'),
            "git status --short",
        )
        self.assertEqual(display_command("cmd /c dir /b"), "dir /b")
        self.assertEqual(format_duration_zh(69.0), "1分9秒")
        self.assertEqual(format_duration_zh(12.2), "12秒")

    def test_explore_coalescing_recovery_and_grep_no_match(self) -> None:
        raw_steps = [
            {"kind": "thinking", "content": "先检查量化记事布局文件"},
            {
                "kind": "tool",
                "name": "bash",
                "content": "bash",
                "detail": {
                    "id": "c1",
                    "args": {"command": 'powershell -Command "git status --short"'},
                    "result": "fatal: bad flag",
                    "status": "error",
                },
            },
            {
                "kind": "tool",
                "name": "read_file",
                "content": "read_file",
                "detail": {
                    "id": "r1",
                    "args": {"path": "modules/quant_notes/ui.py", "StartLine": 1, "EndLine": 341},
                    "result": "ok",
                    "status": "done",
                },
            },
            {
                "kind": "tool",
                "name": "read_file",
                "content": "read_file",
                "detail": {
                    "id": "r2",
                    "args": {"path": "www/css/quant_notes.css", "offset": 1, "limit": 276},
                    "result": "ok",
                    "status": "done",
                },
            },
            {
                "kind": "tool",
                "name": "search",
                "content": "search",
                "detail": {
                    "id": "s1",
                    "args": {"pattern": "ws-sidebar", "path": "modules/quant_notes"},
                    "result": "exit code 1",
                    "status": "error",
                },
            },
            {
                "kind": "tool",
                "name": "bash",
                "content": "bash",
                "detail": {
                    "id": "c2",
                    "args": {"command": "git grep -n sidebar modules/quant_notes"},
                    "result": "matched",
                    "status": "done",
                },
            },
            {
                "kind": "tool",
                "name": "read_file",
                "content": "read_file",
                "detail": {
                    "id": "r3",
                    "args": {"path": "www/js/quant_notes.js", "StartLine": 520, "EndLine": 595},
                    "result": "ok",
                    "status": "done",
                },
            },
            {
                "kind": "tool",
                "name": "edit_file",
                "content": "edit_file",
                "detail": {
                    "id": "e1",
                    "args": {
                        "path": "modules/quant_notes/ui.py",
                        "oldText": "line1\nline2",
                        "newText": "line1\nupdated2\nextra3",
                    },
                    "result": "edited",
                    "status": "done",
                },
            },
        ]

        tl = build_turn_timeline(raw_steps, live=False, started_at=100.0, ended_at=169.0)
        self.assertEqual(tl["status"], "done")
        self.assertEqual(tl["state_text"], "已完成")
        self.assertEqual(tl["step_count"], 8)
        self.assertEqual(tl["tool_count"], 7)
        self.assertIn("1分9秒", tl["meta_text"])

        kinds = [s["kind"] for s in tl["steps"]]
        # r1+r2+s1 合并成 1 个 explore，r3 单独保留为 tool
        self.assertEqual(kinds, ["thinking", "tool", "explore", "tool", "tool", "tool"])
        explore = tl["steps"][2]
        self.assertEqual(explore["label"], "已探索")
        self.assertEqual(len(explore["children"]), 3)
        self.assertIn("ui.py #L1-341", explore["summary"])
        # s1 命中无匹配，不记作执行失败
        self.assertEqual(explore["children"][2]["status"], "no_match")
        self.assertEqual(explore["children"][2]["status_label"], "无匹配")
        # c2 同类命令随后成功 -> 标记已恢复，头部转回“已完成”
        self.assertTrue(tl["steps"][3]["recovered"])
        # edit diff 计数
        self.assertEqual(tl["steps"][5]["meta"], "(+2 -1)")

    def test_unresolved_error_sets_header_warning_status(self) -> None:
        tl = build_turn_timeline(
            [
                {
                    "kind": "tool",
                    "name": "bash",
                    "content": "bash",
                    "detail": {"id": "b1", "args": {"command": "pytest"}, "result": "failed", "status": "error"},
                }
            ],
            live=False,
        )
        self.assertEqual(tl["status"], "error")
        self.assertEqual(tl["state_text"], "已执行（含失败）")

    def test_read_thread_messages_preserves_process_without_breaking_export_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            session_file = Path(tmp) / "session.jsonl"
            records = [
                {"type": "session", "id": "s1", "cwd": str(REPO_ROOT)},
                {
                    "type": "message",
                    "id": "u1",
                    "timestamp": "2026-12-06T05:00:00.000Z",
                    "message": {"role": "user", "content": [{"type": "text", "text": "检查指标"}]},
                },
                {
                    "type": "message",
                    "id": "a1",
                    "parentId": "u1",
                    "timestamp": "2026-12-06T05:00:02.000Z",
                    "message": {
                        "role": "assistant",
                        "content": [
                            {"type": "thinking", "thinking": "先看 query.py"},
                            {"type": "text", "text": "我去读下文件"},
                            {
                                "type": "toolCall",
                                "id": "tc1",
                                "name": "read_file",
                                "arguments": {"path": "modules/a_stock_macro/query.py", "StartLine": 1, "EndLine": 40},
                            },
                            {
                                "type": "toolCall",
                                "id": "tc2",
                                "name": "edit_file",
                                "arguments": {
                                    "path": "modules/a_stock_macro/query.py",
                                    "oldText": "a = 1",
                                    "newText": "a = 2",
                                },
                            },
                        ],
                    },
                },
                {
                    "type": "message",
                    "id": "tr1",
                    "parentId": "a1",
                    "timestamp": "2026-12-06T05:00:03.000Z",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": "tc1",
                        "toolName": "read_file",
                        "isError": False,
                        "content": [{"type": "text", "text": "file body"}],
                    },
                },
                {
                    "type": "message",
                    "id": "tr2",
                    "parentId": "tr1",
                    "timestamp": "2026-12-06T05:00:04.000Z",
                    "message": {
                        "role": "toolResult",
                        "toolCallId": "tc2",
                        "toolName": "edit_file",
                        "isError": False,
                        "content": [{"type": "text", "text": "edited ok"}],
                    },
                },
                {
                    "type": "message",
                    "id": "a2",
                    "parentId": "tr2",
                    "timestamp": "2026-12-06T05:00:08.000Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "| 项目 | 状态 |\n| --- | --- |\n| 宏观 | 完成 |"}],
                    },
                },
            ]
            session_file.write_text(
                "\n".join(json.dumps(r, ensure_ascii=False) for r in records) + "\n",
                encoding="utf-8",
            )
            thread = Thread(
                id="s1",
                title="检查指标",
                cwd=str(REPO_ROOT),
                model="test/m1",
                thinking="medium",
                file=str(session_file),
                archived=0,
                updated=0.0,
            )
            with mock.patch(
                "workbench.data.file_for", return_value=session_file
            ):
                raw_items = read_thread_messages(thread)
                exported = json.loads(export_json(thread))
            entries = normalize_messages(raw_items)
            html_out = entries_to_html(entries)

            # 单层 nb-turn-disclosure，不再双层套 nb-turn-card + nb-process-card
            self.assertIn('class="nb-turn-process is-done"', html_out)
            self.assertIn('class="nb-turn-disclosure"', html_out)
            self.assertNotIn("nb-turn-card", html_out)
            self.assertNotIn("nb-process-card", html_out)
            # 时间线内容完整：思考 + 叙事 + 读取 + 修改 diff + 耗时
            self.assertIn("已思考", html_out)
            self.assertIn("我去读下文件", html_out)
            self.assertIn("(+1 -1)", html_out)
            self.assertIn("用时 8秒", html_out)
            # 保留 data-workspace-file 跳转与本轮写入 chip
            self.assertEqual(written_files(entries), ["modules/a_stock_macro/query.py"])
            self.assertIn('class="nb-written-chip" data-workspace-file="modules/a_stock_macro/query.py"', html_out)
            self.assertIn('class="nb-step-file-link" data-workspace-file="modules/a_stock_macro/query.py"', html_out)
            # 历史最终消息使用 data-md-pending="1" 以供前端 Markdown 完整水合
            self.assertIn('class="nb-msg-body nb-md-body" data-md-pending="1"', html_out)

            # export_json 保持干净，只导出 user / assistant 消息
            roles = [m.get("role") for m in exported["messages"]]
            self.assertEqual(roles, ["user", "assistant", "assistant"])

    def test_live_runtime_ticker_html_preview_and_css_compliance(self) -> None:
        rt = ChatRuntime()
        sid = "live-test"
        tid = "t1"
        rt.append_user_message(sid, "生成一个HTML卡片", tid)
        rt.append_thinking_delta(sid, tid, "构思")
        rt.append_thinking_delta(sid, tid, "结构")
        rt.finalize_thinking(sid, tid, "构思结构")
        rt.append_assistant_token(sid, "过渡语句", tid)
        rt.promote_streamed_narrative(sid, tid, "过渡语句")
        rt.append_process_event(
            sid,
            tid,
            "tool",
            "read_file 开始执行",
            "read_file",
            {"id": "1", "args": {"path": "app.py"}, "status": "pending"},
        )
        live_html = rt.turn_process_html(sid, tid)
        self.assertIn('class="nb-ticker-shell"', live_html)
        self.assertIn('data-ticker-expand="1"', live_html)
        self.assertIn("正在读取", live_html)

        rt.attach_tool_result(sid, tid, "read_file", "ok", call_id="1")
        rt.finalize_assistant(sid, "```html\n<div>Hello Quant</div>\n```", tid)
        rt.settle_process(sid, tid)
        settled_html = rt.session_html(sid)
        self.assertNotIn("nb-ticker-shell", settled_html)
        self.assertIn("nb-html-preview-frame", settled_html)
        self.assertIn('sandbox="allow-scripts"', settled_html)
        rt.close_all()

        # 检查新 timeline/ticker CSS 段落与工作台 CSS 不包含硬编码 #hex
        css_text = (REPO_ROOT / "www" / "chat.css").read_text(encoding="utf-8")
        marker = "/* ── Codev 风格单层 Turn 过程时间线与 Live Ticker"
        end_marker = "/* ── 旧版工具卡片样式已统一迁移至"
        start = css_text.index(marker)
        end = css_text.index(end_marker)
        new_section = css_text[start:end]
        self.assertIsNone(re.search(r"#[0-9a-fA-F]{3,8}\b", new_section))
        for fname in ("chat.css", "app.css", "settings.css", "workspace.css"):
            self.assertIsNone(
                re.search(r"#[0-9a-fA-F]{3,8}\b", (REPO_ROOT / "www" / fname).read_text(encoding="utf-8")),
                f"Unexpected #hex in {fname}",
            )

    def test_composer_attachment_preview_and_effort_select(self) -> None:
        from workbench.ui import build_app_ui, build_attachment_preview

        empty_html = str(build_attachment_preview([]))
        self.assertEqual(empty_html, "")

        preview_html = str(build_attachment_preview([{"name": "shot.png"}]))
        self.assertIn("shot.png", preview_html)
        self.assertIn('data-pr-att-remove="0"', preview_html)

        app_html = str(
            build_app_ui(
                catalog=[{"provider": "yy", "id": "m1", "name": "gpt-6.2-sol"}],
                model_choices={"yy/m1": "gpt-6.2-sol"},
                default_model="yy/m1",
                default_effort="medium",
            )
        )
        self.assertIn("#pr_chat_attachments[type=file]", app_html)
        self.assertIn('id="pr_effort"', app_html)
        self.assertIn("thinking-config", app_html)
        self.assertIn('class="chat-compose-card"', app_html)
        self.assertIn('id="pr-lightbox"', app_html)

    def test_image_preview_user_stream_history_and_attachment_route(self) -> None:
        import base64
        from starlette.testclient import TestClient

        import app as host_app
        from workbench.api import attachment_url
        from workbench.data import message_items
        from workbench.kernel import ATTACHMENTS
        from workbench.ui import build_attachment_preview

        png_bytes = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2Z0AAAAASUVORK5CYII="
        )
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
            tf.write(png_bytes)
            tmp_png = Path(tf.name)
        try:
            comp_html = str(
                build_attachment_preview(
                    [
                        {"name": "clip.png", "type": "image/png", "datapath": str(tmp_png)},
                        {"name": "notes.csv", "type": "text/csv", "datapath": str(tmp_png)},
                    ]
                )
            )
            self.assertIn("nb-composer-images", comp_html)
            self.assertIn("data-lightbox-src=\"data:image/png;base64,", comp_html)
            self.assertIn("nb-composer-img-remove", comp_html)
            self.assertIn("attachment-preview-row", comp_html)
            self.assertIn("notes.csv", comp_html)
        finally:
            tmp_png.unlink(missing_ok=True)

        # 历史 JSONL：纯图不生成占位文字气泡，带 UPLOAD_NOTE 拆成文件芯片
        b64 = base64.b64encode(png_bytes).decode("ascii")
        img_only = message_items(
            {
                "role": "user",
                "content": [
                    {"type": "image", "mimeType": "image/png", "data": b64},
                ],
            }
        )
        self.assertEqual(len(img_only), 1)
        self.assertEqual(img_only[0]["text"], "")
        self.assertTrue(img_only[0]["attachments"][0]["url"].startswith("data:image/png;base64,"))

        rendered_img_only = entries_to_html(normalize_messages(img_only))
        self.assertIn("nb-user-images", rendered_img_only)
        self.assertIn("nb-user-img-btn", rendered_img_only)
        self.assertNotIn("nb-msg-body", rendered_img_only)

        # 实时同源只读路由校验
        ATTACHMENTS.mkdir(parents=True, exist_ok=True)
        test_dir = ATTACHMENTS / "_unit_test_img"
        test_dir.mkdir(parents=True, exist_ok=True)
        disk_img = test_dir / "demo.png"
        disk_txt = test_dir / "note.txt"
        disk_img.write_bytes(png_bytes)
        disk_txt.write_text("secret", encoding="utf-8")
        try:
            url = attachment_url(str(disk_img))
            self.assertTrue(url.startswith("/pirust-api/attachment?path="))
            client = TestClient(host_app.app.starlette_app)
            ok_resp = client.get(url)
            self.assertEqual(ok_resp.status_code, 200)
            self.assertEqual(ok_resp.content, png_bytes)
            self.assertEqual(client.get("/pirust-api/attachment?path=_unit_test_img/note.txt").status_code, 403)
            self.assertEqual(client.get("/pirust-api/attachment?path=../../app.py").status_code, 403)
        finally:
            disk_img.unlink(missing_ok=True)
            disk_txt.unlink(missing_ok=True)
            test_dir.rmdir()


if __name__ == "__main__":
    unittest.main()
