"""Render structured GitHub Release notes from CHANGELOG.md and build artifacts."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

_HEADING_RE = re.compile(r"^\s*##\s+\[([^\]]+)\](?:\s*-\s*.*)?\s*$")
_NEXT_SECTION_RE = re.compile(r"^\s*##\s+")

_ARTIFACTS: tuple[tuple[str, str], ...] = (
    ("ChaoxingPilot.tar.gz", "full"),
    ("ChaoxingPilot-Lite.tar.gz", "lite"),
    ("TikuAdapter-Addon.tar.gz", "addon"),
    ("SHA256SUMS.txt", "checksum"),
)


def _normalize_tag_candidates(tag: str) -> list[str]:
    clean = (tag or "").strip()
    if not clean:
        return []
    candidates = [clean]
    if clean.lower().startswith("v") and len(clean) > 1:
        candidates.append(clean[1:])
    else:
        candidates.append(f"v{clean}")
    seen: list[str] = []
    for item in candidates:
        low = item.lower()
        if low not in seen:
            seen.append(low)
    return seen


def _find_section_body(lines: list[str], target_names: set[str]) -> tuple[str, str] | None:
    start_idx: int | None = None
    matched_title = ""
    for idx, line in enumerate(lines):
        match = _HEADING_RE.match(line)
        if not match:
            continue
        name = match.group(1).strip()
        if name.lower() in target_names:
            start_idx = idx + 1
            matched_title = name
            break
    if start_idx is None:
        return None
    collected: list[str] = []
    for line in lines[start_idx:]:
        if _NEXT_SECTION_RE.match(line):
            break
        collected.append(line)
    body = "\n".join(collected).strip()
    return matched_title, body


def extract_changelog_section(changelog_text: str, tag: str) -> tuple[str, str]:
    """Extract the CHANGELOG section matching ``tag``, falling back to ``Unreleased``.

    Returns ``(section_name, body_markdown)`` or ``("", "")`` if no matching section exists.
    """
    lines = (changelog_text or "").splitlines()
    candidates = set(_normalize_tag_candidates(tag))
    if candidates:
        found = _find_section_body(lines, candidates)
        if found is not None and found[1]:
            return found
    fallback = _find_section_body(lines, {"unreleased"})
    if fallback is not None and fallback[1]:
        return fallback
    return "", ""


def format_file_size(path: Path | None) -> str:
    """Format a file size as ``~XX.X MB`` (or ``~X KB`` for small files); ``-`` if missing."""
    if path is None:
        return "-"
    try:
        if not path.is_file():
            return "-"
        size = path.stat().st_size
    except OSError:
        return "-"
    if size >= 1024 * 1024:
        return f"~{size / (1024 * 1024):.1f} MB"
    kb = max(1, round(size / 1024))
    return f"~{kb} KB"


def _format_adapter_description(adapter_meta: dict[str, Any] | None) -> str:
    if not isinstance(adapter_meta, dict) or not adapter_meta:
        return "完整版（预置干净版 `data/tikuAdapter/tikuAdapter.exe`，开箱即用）"
    tag = str(adapter_meta.get("tag") or "").strip()
    verified = bool(adapter_meta.get("checksum_verified"))
    tag_part = f" `{tag}`" if tag else ""
    verify_part = "，已通过 `checksums.txt` SHA256 校验" if verified else ""
    return f"完整版（预置干净版 `tikuAdapter`{tag_part}{verify_part}）"


def _doc_link(label: str, rel_path: str, repo: str, tag: str) -> str:
    clean_repo = (repo or "").strip().strip("/")
    clean_tag = (tag or "").strip()
    if clean_repo and clean_tag:
        return f"[{label}](https://github.com/{clean_repo}/blob/{clean_tag}/{rel_path})"
    return f"[{label}]({rel_path})"


def render_release_notes(
    tag: str,
    changelog_text: str = "",
    dist_dir: Path | None = None,
    sha256_text: str = "",
    adapter_meta: dict[str, Any] | None = None,
    repo: str = "",
) -> str:
    """Render Markdown release notes for a ChaoxingPilot GitHub Release."""
    section_name, section_body = extract_changelog_section(changelog_text, tag)
    if not section_body:
        section_body = "请参阅仓库提交记录与下方自动生成的变更对比。"

    dist_path = Path(dist_dir) if dist_dir is not None else None
    rows: list[str] = []
    for filename, kind in _ARTIFACTS:
        size_str = "-" if kind == "checksum" else format_file_size(dist_path / filename if dist_path else None)
        if kind == "full":
            desc = _format_adapter_description(adapter_meta)
        elif kind == "lite":
            desc = "精简版（不含 `tikuAdapter.exe`，适合纯免费题库 / LLM / 远程题库，支持 GUI 内导入或在线下载）"
        elif kind == "addon":
            desc = "独立 `TikuAdapter` 扩展包（解压到程序同目录，或在设置页导入）"
        else:
            desc = "各发行包 SHA256 校验值"
        rows.append(f"| `{filename}` | {size_str} | {desc} |")

    table_md = "\n".join(
        [
            "| 文件 | 大小 | 说明 |",
            "| :--- | ---: | :--- |",
            *rows,
        ]
    )

    sha_clean = (sha256_text or "").strip()
    if not sha_clean:
        sha_clean = "（未提供 SHA256SUMS.txt，请以下方附件为准）"

    changelog_heading = "## 更新内容"
    if section_name and section_name.lower() == "unreleased":
        changelog_heading = "## 更新内容（Unreleased）"

    readme_link = _doc_link("README", "README.md", repo, tag)
    arch_link = _doc_link("技术架构", "doc/architecture.md", repo, tag)
    faq_link = _doc_link("常见问题", "doc/faq.md", repo, tag)

    parts = [
        "> 超星学习通纯协议刷课与智能答题桌面工具 — PySide6 Fluent GUI · 免费公共题库 / 多源题库 / LLM · 可选内置 `TikuAdapter` · 本机 Edge 静默兜底 · 100% 同目录便携。",
        "> 运行环境：`Windows 10 / 11 (x64)`，免装 Python；视频兜底复用系统自带 Microsoft Edge。",
        "",
        changelog_heading,
        "",
        section_body,
        "",
        "## 发行包选择",
        "",
        "- **开箱即用（推荐新手）**：下载 `ChaoxingPilot.tar.gz`",
        "- **轻量 / 仅用免费题库或 LLM**：下载 `ChaoxingPilot-Lite.tar.gz`（后续可在设置页一键在线下载或导入扩展包）",
        "",
        table_md,
        "",
        "## 快速上手与升级",
        "",
        "- **解压**：Windows 10/11 资源管理器直接解压，或命令行执行 `tar -xzf ChaoxingPilot.tar.gz`。",
        "- **首次启动**：双击 `ChaoxingPilot.exe`（自动为 `.internal/` 补齐 Windows `+h` 隐藏属性）→ 登录选课 → 默认已将免费公共题库 `TikuGo` 设为首位（按需配置 LLM / `TikuAdapter`）→ 选择模式与倍速开始执行。",
        "- **覆盖升级**：直接用新版覆盖 `ChaoxingPilot.exe` 与 `.internal/`，同目录 `config.json`、`cookies.json`、`data/`、`logs/` 自动保留。",
        "",
        "<details>",
        "<summary>SHA256 校验值（点击展开）</summary>",
        "",
        "```text",
        sha_clean,
        "```",
        "",
        "PowerShell 本地校验示例：",
        "",
        "```powershell",
        "Get-FileHash ChaoxingPilot.tar.gz -Algorithm SHA256",
        "```",
        "",
        "</details>",
        "",
        f"> 详细说明见 {readme_link} · {arch_link} · {faq_link}。本项目仅供技术学习与交流使用。",
        "",
    ]
    return "\n".join(parts)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Render GitHub Release notes Markdown.")
    parser.add_argument("--tag", required=True, help="Release tag name (e.g., v1.0.0).")
    parser.add_argument("--changelog", default="CHANGELOG.md", help="Path to CHANGELOG.md.")
    parser.add_argument("--dist-dir", default="dist", help="Directory containing release archives.")
    parser.add_argument("--sha256-file", default="", help="Path to SHA256SUMS.txt.")
    parser.add_argument("--adapter-meta", default="", help="Optional JSON metadata from fetch_tiku_adapter.py.")
    parser.add_argument("--repo", default="", help="GitHub repository (owner/repo) for doc links.")
    parser.add_argument("--output", required=True, help="Output Markdown path.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)

    changelog_text = ""
    changelog_path = Path(args.changelog)
    if changelog_path.is_file():
        changelog_text = changelog_path.read_text(encoding="utf-8-sig")

    dist_dir = Path(args.dist_dir) if args.dist_dir else None

    sha_text = ""
    sha_path = Path(args.sha256_file) if args.sha256_file else (dist_dir / "SHA256SUMS.txt" if dist_dir else None)
    if sha_path is not None and sha_path.is_file():
        sha_text = sha_path.read_text(encoding="utf-8-sig")

    adapter_meta: dict[str, Any] | None = None
    if args.adapter_meta:
        meta_path = Path(args.adapter_meta)
        if meta_path.is_file():
            try:
                loaded = json.loads(meta_path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    adapter_meta = loaded
            except (json.JSONDecodeError, ValueError, OSError) as exc:
                print(f"[WARN] Failed to parse adapter metadata {meta_path}: {exc}", file=sys.stderr)

    notes = render_release_notes(
        tag=args.tag,
        changelog_text=changelog_text,
        dist_dir=dist_dir,
        sha256_text=sha_text,
        adapter_meta=adapter_meta,
        repo=args.repo,
    )

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(notes, encoding="utf-8")
    print(f"[INFO] Rendered release notes to {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
