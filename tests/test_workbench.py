from __future__ import annotations

import unittest
from pathlib import Path

from workbench import config, kernel, settings, ui
from workbench.config import discover_runners, resolve_binary
from workbench.state import Defaults, Workbench


class PirustWorkbenchTests(unittest.TestCase):
    """验证独立运行版 Pi Rust 工作台的核心契约与模型设置卡片流。"""

    def test_workspace_path_rejects_missing_dir_cleanly(self) -> None:
        with self.assertRaises(ValueError) as ctx:
            kernel.workspace_path(r"C:\nonexistent_pirust_dir")
        self.assertIn("工作目录不存在", str(ctx.exception))

        root = Path(__file__).resolve().parents[1]
        self.assertEqual(kernel.workspace_path(str(root)), root)

    def test_normalize_provider_preserves_provider_compat_and_headers(self) -> None:
        raw = {
            "api": "openai-completions",
            "baseUrl": "https://ark.cn-beijing.volces.com/api/v3",
            "compat": {"thinkingFormat": "deepseek"},
            "headers": {"X-Custom": "1"},
            "models": [{"id": "doubao-seed", "name": "Doubao Seed"}],
        }
        normalized = config.normalize_provider(raw, "sk-test")
        self.assertEqual(normalized["compat"], {"thinkingFormat": "deepseek"})
        self.assertEqual(normalized["headers"], {"X-Custom": "1"})
        self.assertEqual(normalized["apiKey"], "sk-test")

    def test_provider_cards_render_tabs_and_three_col_grid(self) -> None:
        sample = {
            "yyapi": {
                "api": "openai-completions",
                "baseUrl": "https://www.yyapi.cloud/v1",
                "compat": {"thinkingFormat": "deepseek"},
                "models": [
                    {"id": "gpt-4.1"},
                    {"id": "claude-sonnet-4", "name": "Claude 4", "reasoning": True},
                ],
            }
        }
        rendered = ui.build_settings(
            open=True,
            providers=sample,
            runners=discover_runners(),
            runner_selected="",
            runner_hint="",
            platform_text="Windows",
            binary_name=resolve_binary().name,
            provider_expanded="yyapi",
            section="models",
        )
        html = str(rendered)
        for marker in (
            "provider-tabs",
            "provider-tab",
            "provider-cards-scroll",
            "provider-cards-grid",
            "provider-grid-card is-public",
            "provider-grid-card is-model",
            "data-pr-public-json",
            "data-pr-model-json",
            'data-pr-model-op="copy"',
            'data-pr-model-op="save"',
            'data-pr-model-op="delete"',
            "thinkingFormat",
            "Claude 4",
        ):
            self.assertIn(marker, html)
        self.assertNotIn("测试", html)

    def test_workbench_state_uses_expanded_provider_and_syncs_standalone(self) -> None:
        self.assertFalse(hasattr(settings, "reset_provider_view"))
        self.assertFalse(hasattr(settings, "_parse_provider_model"))

        class _Dummy:
            pass

        root = str(Path(__file__).resolve().parents[1])
        wb = Workbench(
            _Dummy(),  # type: ignore[arg-type]
            _Dummy(),  # type: ignore[arg-type]
            _Dummy(),  # type: ignore[arg-type]
            Defaults(cwd=root, model="", thinking="medium"),
            ["off", "medium", "high"],
        )
        self.assertFalse(hasattr(wb, "provider_view"))
        self.assertEqual(wb.expanded_provider, "")


if __name__ == "__main__":
    unittest.main()
