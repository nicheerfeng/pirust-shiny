from __future__ import annotations

import asyncio
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from workbench import data as data_mod
from workbench.config import resolve_binary
from workbench.data import (
    UPLOAD_NOTE,
    Thread,
    fork,
    read_thread_messages,
    rollback_last_user_turn,
    sync_entry_ids,
)
from workbench.kernel import ISOLATED_FLAGS, PiConnection
from workbench.skills import (
    SkillEntry,
    expand_skill_mentions,
    extract_skill_bindings,
    is_managed_skill_path,
    list_skills,
    merge_command_catalog,
    parse_frontmatter,
    read_skill_content,
    toggle_skill,
)
from workbench.transcript import ThreadMeta, entries_to_html, normalize_messages
from workbench.ui import (
    build_app_ui,
    build_branch_panel,
    build_skill_doc_panel,
    build_skills_panel,
    thread_row,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


class Issues2And3Tests(unittest.IsolatedAsyncioTestCase):
    def test_css_invariants_and_no_native_modals(self) -> None:
        raw_hex = re.compile(r"#[0-9a-fA-F]{3,8}\b")
        for css_name in ("chat.css", "app.css", "settings.css", "workspace.css"):
            text = (REPO_ROOT / "www" / css_name).read_text(encoding="utf-8")
            self.assertEqual(raw_hex.findall(text), [], f"{css_name} 不应出现硬编码色值")

        chat_css = (REPO_ROOT / "www" / "chat.css").read_text(encoding="utf-8")
        self.assertIn("/* ── Codev 风格单层 Turn 过程时间线与 Live Ticker", chat_css)
        self.assertIn("/* ── 旧版工具卡片样式已统一迁移至", chat_css)

        for py_file in (REPO_ROOT / "workbench").glob("*.py"):
            src = py_file.read_text(encoding="utf-8")
            self.assertIsNone(re.search(r"\bui\.modal(?:_show|_remove)?\s*\(", src), f"{py_file.name} 残留原生 ui.modal")
        app_src = (REPO_ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIsNone(re.search(r"\bui\.modal(?:_show|_remove)?\s*\(", app_src))

    def test_sidebar_thread_row_and_custom_dialogs(self) -> None:
        from workbench.transcript import ChatRuntime

        runtime = ChatRuntime()
        row_html = str(
            thread_row(
                ThreadMeta("pi-rust:abc", "测试线程", cwd=str(REPO_ROOT), provider="pi-rust"),
                active_sid="pi-rust:abc",
                runtime=runtime,
                archived=False,
            )
        )
        self.assertNotIn("thread-row-actions", row_html)
        self.assertIn('data-sid="pi-rust:abc"', row_html)
        self.assertIn('data-thread-select="pi-rust:abc"', row_html)
        self.assertIn('tabindex="0"', row_html)

        app_html = str(
            build_app_ui(
                catalog=[],
                model_choices={"a/b": "b"},
                default_model="a/b",
                default_effort="medium",
            )
        )
        self.assertIn('id="pr-thread-context-menu"', app_html)
        self.assertIn('id="pr-confirm-modal"', app_html)
        self.assertIn('id="pr-workbench-completions"', app_html)
        # completions 必须位于 compose card 内部才能精确锚定上方弹出
        card_idx = app_html.index('class="chat-compose-card"')
        comp_idx = app_html.index('id="pr-workbench-completions"')
        draft_idx = app_html.index('id="pr_chat_draft"')
        self.assertLess(card_idx, comp_idx)
        self.assertLess(comp_idx, draft_idx)

        branch_html = str(
            build_branch_panel(
                {
                    "sid": "pi-rust:s1",
                    "nodes": [
                        {"id": "e1", "parent": None, "role": "user", "text": "hello", "leaf": False},
                        {"id": "e2", "parent": "e1", "role": "assistant", "text": "hi", "leaf": True},
                    ],
                }
            )
        )
        self.assertIn("pr-modal branch-panel active", branch_html)
        self.assertIn("pr-dialog-close", branch_html)

    def test_skills_discovery_rename_disable_and_mentions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills_root = root / ".pi" / "skills"
            s1_dir = skills_root / "alpha-skill"
            s1_dir.mkdir(parents=True)
            s1_file = s1_dir / "SKILL.md"
            s1_file.write_text(
                "---\nname: alpha-skill\ndescription: |\n  Alpha automation\n  workflow\n---\n\n# Alpha\n",
                encoding="utf-8",
            )
            flat_file = skills_root / "quick.md"
            flat_file.write_text("---\nname: quick\ndescription: Quick helper\n---\nBody\n", encoding="utf-8")

            extra = [("project-pi", "项目 .pi", skills_root)]
            items = list_skills(str(root), extra_roots=extra)
            self.assertEqual([i.name for i in items], ["alpha-skill", "quick"])
            self.assertTrue(all(i.enabled for i in items))
            self.assertIn("Alpha automation workflow", items[0].description)

            # 临时重命名注销 -> .disabled
            disabled_entry = toggle_skill(str(s1_file), False, str(root), extra_roots=extra)
            self.assertFalse(disabled_entry.enabled)
            self.assertTrue((s1_dir / "SKILL.md.disabled").is_file())
            self.assertFalse(s1_file.exists())

            # 恢复 -> 还原原文件名
            restored = toggle_skill(disabled_entry.path, True, str(root), extra_roots=extra)
            self.assertTrue(restored.enabled)
            self.assertTrue(s1_file.is_file())

            # 扁平文件 .md 注销/恢复
            flat_dis = toggle_skill(str(flat_file), False, str(root), extra_roots=extra)
            self.assertFalse(flat_dis.enabled)
            self.assertTrue((skills_root / "quick.md.disabled").is_file())
            toggle_skill(flat_dis.path, True, str(root), extra_roots=extra)
            self.assertTrue(flat_file.is_file())

            # 越界保护
            outside = root / "outside.md"
            outside.write_text("nope", encoding="utf-8")
            self.assertFalse(is_managed_skill_path(str(outside), str(root), extra_roots=extra))
            with self.assertRaises(ValueError):
                toggle_skill(str(outside), False, str(root), extra_roots=extra)

            # $skill 展开 / 代码块隔离 / 回撤折叠
            raw_prompt = (
                "请用 $alpha-skill 分析：\n```bash\necho $alpha-skill $PATH\n```\n顺便看 $unknown_var"
            )
            expanded = expand_skill_mentions(raw_prompt, {"alpha-skill": str(s1_file)}, str(root))
            self.assertIn(f"[$alpha-skill]({s1_file})", expanded)
            self.assertIn("echo $alpha-skill $PATH", expanded)
            self.assertIn("$unknown_var", expanded)

            collapsed, recovered_bindings = extract_skill_bindings(expanded)
            self.assertEqual(collapsed, raw_prompt)
            self.assertEqual(recovered_bindings, {"alpha-skill": str(s1_file)})

            entry, content = read_skill_content(str(s1_file), str(root))
            self.assertIsNotNone(entry)
            self.assertIn("# Alpha", content)

            panel_html = str(
                build_skills_panel(
                    open=True,
                    skills=[
                        SkillEntry(
                            name="alpha-skill",
                            description="Alpha workflow",
                            path=str(s1_file),
                            root=str(s1_dir),
                            source="project-pi",
                            source_label="项目 .pi",
                            enabled=True,
                            kind="dir",
                        )
                    ],
                )
            )
            self.assertIn("skills-panel active", panel_html)
            self.assertIn("$alpha-skill", panel_html)

            doc_html = str(
                build_skill_doc_panel(
                    {
                        "name": "alpha-skill",
                        "path": str(s1_file),
                        "source_label": "项目 .pi",
                        "enabled": True,
                        "content": "# Alpha\n\nBody text",
                    }
                )
            )
            self.assertIn("skill-doc-panel active", doc_html)
            self.assertIn("<h1>Alpha</h1>", doc_html)

    def test_merge_command_catalog_prefers_runtime_and_filters_disabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            skills_root = root / ".pi" / "skills"
            d1 = skills_root / "kept"
            d2 = skills_root / "gone"
            d1.mkdir(parents=True)
            d2.mkdir(parents=True)
            (d1 / "SKILL.md").write_text("---\nname: kept\ndescription: K\n---\n", encoding="utf-8")
            (d2 / "SKILL.md").write_text("---\nname: gone\ndescription: G\n---\n", encoding="utf-8")

            with mock.patch("workbench.skills.skill_scan_roots", return_value=[("project-pi", "项目 .pi", skills_root)]):
                merged = merge_command_catalog(
                    [{"name": "skill:kept", "source": "skill", "description": "Runtime K"}],
                    str(root),
                )
                names = [m["name"] for m in merged]
                self.assertIn("compact", names)
                self.assertIn("skill:kept", names)
                self.assertNotIn("skill:gone", names)

    def test_rollback_last_user_turn_sync_ids_and_transcript_actions(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            sessions_dir = base / "sessions"
            att_dir = base / "attachments"
            tid = "00000000-0000-4000-8000-000000000001"
            t_dir = sessions_dir / tid
            t_dir.mkdir(parents=True)
            att_sub = att_dir / tid
            att_sub.mkdir(parents=True)
            sample_att = att_sub / "spec.txt"
            sample_att.write_text("hello", encoding="utf-8")

            jsonl_file = t_dir / "session.jsonl"
            skill_md = base / ".pi" / "skills" / "ui-helper" / "SKILL.md"
            user2_text = f"使用 [$ui-helper]({skill_md}) 修复{UPLOAD_NOTE}- spec.txt → {sample_att}"
            lines = [
                {"type": "session", "id": tid, "cwd": str(base), "timestamp": "2026-01-01T00:00:00Z"},
                {
                    "type": "message",
                    "id": "u1",
                    "parentId": None,
                    "timestamp": "2026-01-01T00:00:01Z",
                    "message": {"role": "user", "content": [{"type": "text", "text": "第一轮"}]},
                },
                {
                    "type": "message",
                    "id": "a1",
                    "parentId": "u1",
                    "timestamp": "2026-01-01T00:00:02Z",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "第一轮答复"}]},
                },
                {
                    "type": "message",
                    "id": "u2",
                    "parentId": "a1",
                    "timestamp": "2026-01-01T00:00:03Z",
                    "message": {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": user2_text},
                            {"type": "image", "mimeType": "image/png", "data": "iVBORw0KGgo="},
                        ],
                    },
                },
                {
                    "type": "message",
                    "id": "a2",
                    "parentId": "u2",
                    "timestamp": "2026-01-01T00:00:04Z",
                    "message": {"role": "assistant", "content": [{"type": "text", "text": "第二轮答复"}]},
                },
            ]
            jsonl_file.write_text(
                "\n".join(json.dumps(item, ensure_ascii=False) for item in lines) + "\n",
                encoding="utf-8",
            )

            with (
                mock.patch.object(data_mod, "SESSIONS", sessions_dir),
                mock.patch.object(data_mod, "ATTACHMENTS", att_dir),
                mock.patch.object(data_mod, "DATA", base),
            ):
                data_mod.initialize()
                thread = Thread(tid, "测试", str(base), "p/m", "medium", "session.jsonl", 0, 1.0)
                with data_mod.database() as conn:
                    data_mod.insert_thread(conn, thread)

                # 先验证消息流渲染（最后一条 user 才有 rollback + 技能胶囊 + fork）
                msgs = read_thread_messages(thread)
                entries = normalize_messages(msgs)
                html_out = entries_to_html(entries)
                self.assertIn('data-is-last-user="1"', html_out)
                self.assertEqual(html_out.count("data-chat-rollback="), 1)
                self.assertIn('data-chat-fork="a1"', html_out)
                self.assertIn('data-chat-fork="a2"', html_out)
                self.assertIn("nb-skill-pill", html_out)
                self.assertIn(f'data-skill-path="{skill_md}"', html_out)
                self.assertIn("$ui-helper", html_out)
                self.assertNotIn(f"[{skill_md}]", html_out)

                # sync_entry_ids 补齐内存空 ID
                cache = [
                    {"kind": "chat", "role": "user", "text": "first", "entry_id": ""},
                    {"kind": "chat", "role": "assistant", "phase": "final_answer", "text": "ans1", "entry_id": ""},
                ]
                self.assertTrue(sync_entry_ids(thread, cache))
                self.assertEqual(cache[0]["entry_id"], "u1")
                self.assertEqual(cache[1]["entry_id"], "a1")

                # 非最后一条 user 拒绝回撤
                with self.assertRaises(ValueError):
                    rollback_last_user_turn(thread, "u1")

                # 正常回撤最后一条 user turn
                rolled = rollback_last_user_turn(thread, "u2")
                self.assertEqual(rolled["text"], f"使用 [$ui-helper]({skill_md}) 修复")
                self.assertEqual(len(rolled["files"]), 1)
                self.assertEqual(rolled["files"][0]["name"], "spec.txt")
                self.assertEqual(len(rolled["images"]), 1)
                self.assertEqual(rolled["images"][0]["mime"], "image/png")

                remaining_msgs = read_thread_messages(thread)
                self.assertEqual([m["entry_id"] for m in remaining_msgs], ["u1", "a1"])

                # 按中间条目分叉
                branched, draft = fork(thread, "a1", through=True)
                self.assertTrue((sessions_dir / branched.id / branched.file).is_file())
                self.assertIsNone(draft)

    def test_fm_parser_variants(self) -> None:
        name, desc = parse_frontmatter("# Heading Only\nFirst body paragraph.\nMore text.", "fallback")
        self.assertEqual(name, "fallback")
        self.assertEqual(desc, "First body paragraph.")

    async def test_live_pi_binary_skills_and_command_output(self) -> None:
        try:
            binary = resolve_binary()
        except FileNotFoundError:
            self.skipTest("pi-rust binary not present in workspace")
            return

        self.assertNotIn("--no-skills", ISOLATED_FLAGS)
        self.assertNotIn("--no-prompt-templates", ISOLATED_FLAGS)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cwd = root / "proj"
            sess = root / "sess"
            cwd.mkdir()
            sess.mkdir()
            skills_dir = cwd / ".pi" / "skills"
            s_on = skills_dir / "probe-on"
            s_off = skills_dir / "probe-off"
            s_on.mkdir(parents=True)
            s_off.mkdir(parents=True)
            (s_on / "SKILL.md").write_text(
                "---\nname: probe-on\ndescription: Enabled probe skill\n---\nInstructions\n",
                encoding="utf-8",
            )
            (s_off / "SKILL.md.disabled").write_text(
                "---\nname: probe-off\ndescription: Disabled probe skill\n---\nInstructions\n",
                encoding="utf-8",
            )

            events: asyncio.Queue[dict] = asyncio.Queue()
            conn = PiConnection.start(
                cwd=cwd,
                directory=sess,
                identity="test-session-1",
                session_file=None,
                binary=binary,
                receive=events.put_nowait,
                disconnected=lambda reason: events.put_nowait({"type": "__disc__", "error": reason}),
                skill_dirs=(skills_dir,),
            )
            try:
                cmds_res = await conn.request("get_commands", timeout=8)
                cmd_names = [c.get("name") for c in cmds_res.get("commands", []) if isinstance(c, dict)]
                self.assertIn("skill:probe-on", cmd_names)
                self.assertNotIn("skill:probe-off", cmd_names)

                prompt_res = await conn.request("prompt", message="/context", images=[], timeout=8)
                self.assertEqual(prompt_res.get("disposition"), "handled")
                self.assertFalse(prompt_res.get("agentInvoked", True))
                outputs = []
                while not events.empty():
                    ev = events.get_nowait()
                    if ev.get("type") == "command_output":
                        outputs.append(ev.get("text", ""))
                self.assertTrue(any(outputs), "执行 /context 应产生 command_output 帧")
            finally:
                await conn.close()


if __name__ == "__main__":
    unittest.main()
