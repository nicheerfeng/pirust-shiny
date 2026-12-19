from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from workbench import config, kernel, ui  # noqa: E402


class ExtensionsTests(unittest.TestCase):
    def test_extensions_catalog_save_runtime_and_settings_ui(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_root = Path(tmp)
            defaults_path = tmp_root / "settings.json"
            user_ext_dir = tmp_root / "extensions"
            user_ext_dir.mkdir(parents=True, exist_ok=True)
            custom_file = user_ext_dir / "demo-tool.ts"
            custom_file.write_text("export default function() {}\n", encoding="utf-8")

            with (
                mock.patch.object(config, "DEFAULTS", defaults_path),
                mock.patch.object(config, "USER_EXTENSIONS_DIR", user_ext_dir),
                mock.patch.object(kernel, "DEFAULTS", defaults_path),
                mock.patch.object(kernel, "USER_EXTENSIONS_DIR", user_ext_dir),
            ):
                catalog = config.extensions_catalog()
                ids = {item["id"] for item in catalog}
                self.assertIn("web-search", ids)
                self.assertIn("custom:demo-tool", ids)

                web = next(item for item in catalog if item["id"] == "web-search")
                self.assertTrue(web["enabled"])
                self.assertTrue(web["exists"])

                # 拒绝覆盖受保护环境变量
                with self.assertRaises(ValueError):
                    config.save_extension_config(
                        "web-search", enabled=True, env={"PATH": "/tmp/bad"}
                    )

                saved = config.save_extension_config(
                    "web-search",
                    enabled=True,
                    env={"ANYSEARCH_API_KEY": "test-key-123"},
                )
                self.assertEqual(saved["env"]["ANYSEARCH_API_KEY"], "test-key-123")

                paths, merged_env, fp1 = config.active_extensions_runtime()
                self.assertEqual(len(paths), 1)
                self.assertEqual(merged_env.get("ANYSEARCH_API_KEY"), "test-key-123")

                # 启用自定义扩展后指纹变化且路径加入运行时列表
                config.save_extension_config(
                    "custom:demo-tool", enabled=True, env={"DEMO_FLAG": "1"}
                )
                paths2, merged_env2, fp2 = config.active_extensions_runtime()
                self.assertEqual(len(paths2), 2)
                self.assertEqual(merged_env2.get("DEMO_FLAG"), "1")
                self.assertNotEqual(fp1, fp2)

                # 设置页「扩展」渲染应包含内置与自定义卡片
                rendered = str(
                    ui.build_settings(
                        open=True,
                        runners=[],
                        runner_selected="",
                        runner_hint="",
                        platform_text="test",
                        binary_name="pi.exe",
                        section="extensions",
                        extensions=config.extensions_catalog(),
                        extensions_dir=str(user_ext_dir),
                    )
                )
                self.assertIn("Web Search", rendered)
                self.assertIn("demo-tool.ts", rendered)
                self.assertIn("data-pr-ext-env-json", rendered)


if __name__ == "__main__":
    unittest.main()
