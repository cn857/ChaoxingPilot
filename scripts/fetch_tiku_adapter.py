"""Fetch and SHA256-verify the official Windows x64 tikuAdapter release asset."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import urllib.request
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from adapter_manager import LocalAdapterManager  # noqa: E402

DEFAULT_REPO = "itihey/tikuAdapter"
USER_AGENT = "ChaoxingPilot/1.0"
_ALLOWED_EXTRAS = ("LICENSE", "README.md")


def parse_checksums_text(text: str) -> dict[str, str]:
    """Parse standard sha256sum ``checksums.txt`` content into ``{filename: sha256_hex}``."""
    mapping: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split(maxsplit=1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].strip().lower(), parts[1].strip()
        if name.startswith("*"):
            name = name[1:].strip()
        if name.startswith("./"):
            name = name[2:].strip()
        if len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest) and name:
            mapping[name] = digest
            mapping[Path(name).name] = digest
    return mapping


def _build_headers(token: str = "", accept: str = "") -> dict[str, str]:
    headers: dict[str, str] = {"User-Agent": USER_AGENT}
    if accept:
        headers["Accept"] = accept
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _download_bytes(url: str, token: str = "", timeout: float = 30.0) -> bytes:
    req = urllib.request.Request(url, headers=_build_headers(token=token))
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def _download_file_sha256(url: str, dst: Path, token: str = "", timeout: float = 60.0) -> str:
    req = urllib.request.Request(url, headers=_build_headers(token=token))
    digest = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=timeout) as resp, dst.open("wb") as wf:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            wf.write(chunk)
            digest.update(chunk)
    return digest.hexdigest()


def fetch_release_metadata(
    repo: str = DEFAULT_REPO,
    tag: str = "latest",
    token: str = "",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Fetch GitHub Release JSON metadata for ``latest`` or a specific ``tag``."""
    clean_tag = (tag or "latest").strip()
    if clean_tag.lower() == "latest":
        api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    else:
        api_url = f"https://api.github.com/repos/{repo}/releases/tags/{clean_tag}"
    req = urllib.request.Request(
        api_url,
        headers=_build_headers(token=token, accept="application/vnd.github+json"),
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    if not isinstance(data, dict):
        raise ValueError("GitHub Release metadata response is not a JSON object")
    return data


def _extract_checksum_for_asset(
    assets: list[dict[str, Any]],
    asset_name: str,
    token: str = "",
    timeout: float = 20.0,
) -> str:
    for asset in assets:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "").strip()
        url = str(asset.get("browser_download_url") or "").strip()
        if name.lower() == "checksums.txt" and url:
            raw = _download_bytes(url, token=token, timeout=timeout).decode("utf-8", errors="replace")
            checksums = parse_checksums_text(raw)
            return checksums.get(asset_name) or checksums.get(Path(asset_name).name) or ""
    return ""


def fetch_and_install_adapter(
    dest_dir: Path,
    repo: str = DEFAULT_REPO,
    tag: str = "latest",
    token: str = "",
    skip_checksum: bool = False,
    release_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Download, SHA256-verify, and safely install clean ``tikuAdapter`` files into ``dest_dir``."""
    meta = release_data if release_data is not None else fetch_release_metadata(repo=repo, tag=tag, token=token)
    resolved_tag = str(meta.get("tag_name") or tag or "unknown")
    assets = meta.get("assets")
    if not isinstance(assets, list):
        raise RuntimeError("Release metadata is missing assets list")

    asset_name, download_url = LocalAdapterManager._pick_windows_release_asset(assets)
    if not asset_name or not download_url:
        raise RuntimeError(f"No Windows x64 asset found in {repo}@{resolved_tag}")

    expected_sha = ""
    if not skip_checksum:
        expected_sha = _extract_checksum_for_asset(assets, asset_name, token=token)

    dest = Path(dest_dir).resolve()
    dest.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="fetch_tiku_") as td:
        archive_path = Path(td) / asset_name
        # Never leak GitHub API token to non-GitHub redirect hosts automatically; download asset anonymously
        # unless needed (release asset URLs are public for public repositories).
        actual_sha = _download_file_sha256(download_url, archive_path, token="")
        if expected_sha and actual_sha.lower() != expected_sha.lower():
            raise RuntimeError(
                f"SHA256 mismatch for {asset_name}: expected {expected_sha}, got {actual_sha}"
            )

        # Install clean binaries using the hardened importer in LocalAdapterManager
        import app_paths

        orig_get_adapter_dir = app_paths.get_adapter_dir
        orig_get_adapter_exe = app_paths.get_adapter_exe_path
        app_paths.get_adapter_dir = lambda: dest  # type: ignore[assignment]
        app_paths.get_adapter_exe_path = lambda: dest / "tikuAdapter.exe"  # type: ignore[assignment]
        try:
            mgr = LocalAdapterManager()
            ok, msg = mgr.import_local_adapter(archive_path)
        finally:
            app_paths.get_adapter_dir = orig_get_adapter_dir  # type: ignore[assignment]
            app_paths.get_adapter_exe_path = orig_get_adapter_exe  # type: ignore[assignment]

        if not ok:
            raise RuntimeError(f"Failed to install {asset_name}: {msg}")

    # Ensure no DB/logs or extra config.yaml are left behind in a clean CI staging directory
    for entry in list(dest.iterdir()):
        low = entry.name.lower()
        if low.endswith(".db") or ".db-" in low or low.endswith(".log") or low == "logs":
            if entry.is_dir():
                import shutil

                shutil.rmtree(entry)
            else:
                entry.unlink()

    installed_files = sorted(
        p.name
        for p in dest.iterdir()
        if p.is_file() and p.name in ("tikuAdapter.exe", *_ALLOWED_EXTRAS)
    )
    return {
        "repo": repo,
        "tag": resolved_tag,
        "asset": asset_name,
        "sha256": actual_sha,
        "checksum_verified": bool(expected_sha),
        "dest": str(dest),
        "files": installed_files,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Fetch official Windows x64 tikuAdapter release.")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub repository (owner/repo).")
    parser.add_argument("--tag", default="latest", help="Release tag or 'latest'.")
    parser.add_argument("--dest", default="tikuAdapter", help="Destination directory.")
    parser.add_argument("--token", default="", help="Optional GitHub token (defaults to GITHUB_TOKEN env).")
    parser.add_argument("--skip-checksum", action="store_true", help="Skip checksums.txt verification.")
    parser.add_argument(
        "--metadata-out",
        default="",
        help="Optional path to write fetched adapter metadata as UTF-8 JSON.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    token = (args.token or os.environ.get("GITHUB_TOKEN") or "").strip()
    dest = Path(args.dest)
    if not dest.is_absolute():
        dest = PROJECT_ROOT / dest

    try:
        info = fetch_and_install_adapter(
            dest_dir=dest,
            repo=args.repo,
            tag=args.tag,
            token=token,
            skip_checksum=bool(args.skip_checksum),
        )
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if args.metadata_out:
        meta_path = Path(args.metadata_out)
        if not meta_path.is_absolute():
            meta_path = PROJECT_ROOT / meta_path
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        meta_path.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")

    status = "verified" if info["checksum_verified"] else "not provided / skipped"
    print(f"[INFO] Installed {info['repo']}@{info['tag']} ({info['asset']})")
    print(f"  - Dest     : {info['dest']}")
    print(f"  - Files    : {', '.join(info['files'])}")
    print(f"  - SHA256   : {info['sha256']} (checksums.txt: {status})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
