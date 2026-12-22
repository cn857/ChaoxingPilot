"""Unit tests for scripts/render_release_notes.py and fetch_tiku_adapter --metadata-out."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from scripts import fetch_tiku_adapter, render_release_notes

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestRenderReleaseNotes(unittest.TestCase):
    def test_extract_exact_tag_and_unreleased_fallback(self) -> None:
        changelog = (
            "# 更新日志\n\n"
            "## [Unreleased]\n\n"
            "- 未发布条目\n\n"
            "## [v1.2.0] - 2026-12-22\n\n"
            "### 新增\n"
            "- 精确版本条目\n\n"
            "## [1.1.0]\n\n"
            "- 无 v 前缀条目\n"
        )
        name, body = render_release_notes.extract_changelog_section(changelog, "v1.2.0")
        self.assertEqual(name, "v1.2.0")
        self.assertIn("精确版本条目", body)
        self.assertNotIn("未发布条目", body)

        name2, body2 = render_release_notes.extract_changelog_section(changelog, "1.2.0")
        self.assertEqual(name2, "v1.2.0")
        self.assertIn("精确版本条目", body2)

        name3, body3 = render_release_notes.extract_changelog_section(changelog, "v1.1.0")
        self.assertEqual(name3, "1.1.0")
        self.assertIn("无 v 前缀条目", body3)

        name_fb, body_fb = render_release_notes.extract_changelog_section(changelog, "v0.0.0-build.7")
        self.assertEqual(name_fb, "Unreleased")
        self.assertIn("未发布条目", body_fb)

    def test_render_with_sizes_metadata_and_missing_fallbacks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            dist = Path(td)
            (dist / "ChaoxingPilot.tar.gz").write_bytes(b"a" * (2 * 1024 * 1024))
            (dist / "ChaoxingPilot-Lite.tar.gz").write_bytes(b"b" * (512 * 1024))
            # TikuAdapter-Addon.tar.gz intentionally omitted to verify missing fallback

            notes = render_release_notes.render_release_notes(
                tag="v1.0.0",
                changelog_text="## [Unreleased]\n\n- 默认免费题库 TikuGo 置顶\n",
                dist_dir=dist,
                sha256_text="deadbeef  ChaoxingPilot.tar.gz",
                adapter_meta={"tag": "v3.9.0", "checksum_verified": True},
                repo="example/ChaoxingPilot",
            )
            self.assertIn("## 更新内容（Unreleased）", notes)
            self.assertIn("默认免费题库 TikuGo 置顶", notes)
            self.assertIn("~2.0 MB", notes)
            self.assertIn("~512 KB", notes)
            self.assertIn("| `TikuAdapter-Addon.tar.gz` | - |", notes)
            self.assertIn("`v3.9.0`", notes)
            self.assertIn("SHA256 校验", notes)
            self.assertIn("<details>", notes)
            self.assertIn("deadbeef  ChaoxingPilot.tar.gz", notes)
            self.assertIn("Get-FileHash", notes)
            self.assertIn("https://github.com/example/ChaoxingPilot/blob/v1.0.0/README.md", notes)

            # Empty / missing metadata fallback
            minimal = render_release_notes.render_release_notes(tag="v1.0.0")
            self.assertIn("请参阅仓库提交记录", minimal)
            self.assertIn("未提供 SHA256SUMS.txt", minimal)
            self.assertIn("[README](README.md)", minimal)

    def test_render_real_repo_changelog_via_cli(self) -> None:
        changelog_path = PROJECT_ROOT / "CHANGELOG.md"
        with tempfile.TemporaryDirectory() as td:
            out_path = Path(td) / "RELEASE_NOTES.md"
            rc = render_release_notes.main(
                [
                    "--tag",
                    "v1.0.0",
                    "--changelog",
                    str(changelog_path),
                    "--dist-dir",
                    td,
                    "--output",
                    str(out_path),
                ]
            )
            self.assertEqual(rc, 0)
            content = out_path.read_text(encoding="utf-8")
            self.assertIn("## 更新内容\n", content)
            self.assertNotIn("Unreleased", content)
            self.assertIn("TikuGo", content)
            self.assertIn("ChaoxingPilot.tar.gz", content)
            self.assertIn("ChaoxingPilot-Lite.tar.gz", content)

    def test_fetch_tiku_adapter_metadata_out_flag(self) -> None:
        fake_info = {
            "repo": "itihey/tikuAdapter",
            "tag": "v3.9.0",
            "asset": "tikuAdapter-windows-x64.tar.gz",
            "sha256": "abc123",
            "checksum_verified": True,
            "dest": "C:/tmp/tikuAdapter",
            "files": ["LICENSE", "README.md", "tikuAdapter.exe"],
        }
        with tempfile.TemporaryDirectory() as td:
            meta_out = Path(td) / "sub" / "meta.json"
            with mock.patch.object(
                fetch_tiku_adapter, "fetch_and_install_adapter", return_value=fake_info
            ):
                rc = fetch_tiku_adapter.main(
                    ["--dest", td, "--metadata-out", str(meta_out)]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(meta_out.is_file())
            loaded = json.loads(meta_out.read_text(encoding="utf-8"))
            self.assertEqual(loaded, fake_info)


if __name__ == "__main__":
    unittest.main()
