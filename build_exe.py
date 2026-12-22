"""Portable Windows EXE build script for ChaoxingPilot."""

from __future__ import annotations

import argparse
import ctypes
import hashlib
import importlib.util
import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent
VENV_PYTHON = PROJECT_ROOT / "venv" / "Scripts" / "python.exe"
SPEC_FILE = PROJECT_ROOT / "ChaoxingPilot.spec"
DIST_ROOT = PROJECT_ROOT / "dist"
DIST_DIR = DIST_ROOT / "ChaoxingPilot"
INTERNAL_DIR_NAME = ".internal"
ASSETS_FONTS_SRC = PROJECT_ROOT / "assets" / "fonts"
SUBSET_FONTS_DIR = PROJECT_ROOT / "build" / "subset_fonts"
ADAPTER_SRC = PROJECT_ROOT / "tikuAdapter"

FILE_ATTRIBUTE_HIDDEN = 0x02
FILE_ATTRIBUTE_DIRECTORY = 0x10
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF

# Source MiSans fonts to subset at build time (originals in assets/fonts/ are never modified)
MISANS_FONT_FILES = (
    "MiSans-Regular.ttf",
    "MiSans-Medium.ttf",
)

# Clean distribution allow-list for bundled tikuAdapter (never ship runtime db/logs)
ADAPTER_ALLOWED_FILES = (
    "tikuAdapter.exe",
    "LICENSE",
    "README.md",
    "config.yaml",
)

ADAPTER_FORBIDDEN_PATTERNS = (
    "tiku.db",
    "*.db",
    "*.db-*",
    "*.log",
    "logs",
)

DIST_FORBIDDEN_FILENAMES = frozenset({
    "tiku.db",
    "config.json",
    "cookies.json",
    "answer_cache.json",
})

TRIMMED_BLOAT_RELPATHS = (
    f"{INTERNAL_DIR_NAME}/ddddocr/common.onnx",
    f"{INTERNAL_DIR_NAME}/ddddocr/common_det.onnx",
    f"{INTERNAL_DIR_NAME}/PySide6/opengl32sw.dll",
    f"{INTERNAL_DIR_NAME}/PySide6/Qt6Quick.dll",
    f"{INTERNAL_DIR_NAME}/PySide6/Qt6Pdf.dll",
)


def _ensure_venv_python(use_current_python: bool = False) -> None:
    is_ci = os.environ.get("CI", "").strip().lower() in ("1", "true", "yes")
    if use_current_python or is_ci:
        print(f"[INFO] Using current Python: {sys.executable}")
        return

    if VENV_PYTHON.is_file():
        current = Path(sys.executable).resolve()
        target = VENV_PYTHON.resolve()
        if current != target:
            print(f"[INFO] Re-executing with venv Python: {target}")
            result = subprocess.run([str(target), str(Path(__file__).resolve()), *sys.argv[1:]], cwd=str(PROJECT_ROOT))
            sys.exit(result.returncode)
        return

    if importlib.util.find_spec("PyInstaller") is not None:
        print(f"[INFO] Using current Python (PyInstaller detected): {sys.executable}")
        return

    print(f"[ERROR] Project venv Python not found: {VENV_PYTHON}", file=sys.stderr)
    sys.exit(1)


def _dir_size_bytes(path: Path) -> int:
    total = 0
    for item in path.rglob("*"):
        if item.is_file():
            try:
                total += item.stat().st_size
            except OSError:
                pass
    return total


def _format_size(num_bytes: int) -> str:
    value = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024.0 or unit == "GB":
            return f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{num_bytes} B"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _collect_subset_unicodes() -> set[int]:
    chars: set[int] = set()

    # Printable ASCII & Latin-1 Supplement
    for cp in range(0x0020, 0x007F):
        chars.add(cp)
    for cp in range(0x00A0, 0x0100):
        chars.add(cp)

    # Full GB23212 (all 6,763 Level-1/2 Simplified Chinese characters + symbols)
    for b1 in range(0xA1, 0xF8):
        for b2 in range(0xA1, 0xFF):
            try:
                ch = bytes((b1, b2)).decode("gb2312")
            except UnicodeDecodeError:
                continue
            if len(ch) == 1:
                chars.add(ord(ch))

    # Useful punctuation, arrows, math operators, geometric shapes, CJK & fullwidth forms
    for start, end in (
        (0x2000, 0x2070),
        (0x2190, 0x2200),
        (0x2200, 0x2300),
        (0x25A0, 0x2600),
        (0x3000, 0x3040),
        (0xFF00, 0xFFF0),
    ):
        for cp in range(start, end):
            chars.add(cp)

    # Every character appearing in application Python sources (UI labels, status glyphs, etc.)
    source_files = [
        PROJECT_ROOT / name
        for name in (
            "gui.py",
            "chaoxing.py",
            "tiku_engine.py",
            "adapter_manager.py",
            "edge_fallback.py",
            "config_manager.py",
            "app_paths.py",
            "slider_gap.py",
        )
    ]
    ui_dir = PROJECT_ROOT / "ui"
    if ui_dir.is_dir():
        source_files.extend(sorted(ui_dir.rglob("*.py")))
    for src in source_files:
        if src.is_file():
            try:
                text = src.read_text(encoding="utf-8")
            except OSError:
                continue
            for ch in text:
                cp = ord(ch)
                if cp >= 0x0020:
                    chars.add(cp)

    return chars


def _prepare_subset_fonts() -> None:
    from fontTools import subset as ft_subset
    from fontTools.ttLib import TTFont

    SUBSET_FONTS_DIR.mkdir(parents=True, exist_ok=True)
    unicodes = _collect_subset_unicodes()
    print(f"[INFO] Subsetting MiSans fonts ({len(unicodes)} codepoints) -> {SUBSET_FONTS_DIR}")

    for filename in MISANS_FONT_FILES:
        src = ASSETS_FONTS_SRC / filename
        if not src.is_file():
            print(f"[ERROR] Source MiSans font missing: {src}", file=sys.stderr)
            sys.exit(1)
        dst = SUBSET_FONTS_DIR / filename

        options = ft_subset.Options()
        options.hinting = True  # preserve hinting for crisp MiSans rendering
        options.name_IDs = ["*"]
        options.name_legacy = True
        options.name_languages = ["*"]
        options.layout_features = ["*"]

        font = TTFont(str(src))
        subsetter = ft_subset.Subsetter(options=options)
        subsetter.populate(unicodes=unicodes)
        subsetter.subset(font)
        font.save(str(dst))
        font.close()

        print(
            f"  - {filename}: {_format_size(src.stat().st_size)} -> {_format_size(dst.stat().st_size)}"
        )


def _clear_subset_fonts() -> None:
    if SUBSET_FONTS_DIR.exists():
        shutil.rmtree(SUBSET_FONTS_DIR)


def _run_pyinstaller() -> None:
    if not SPEC_FILE.is_file():
        print(f"[ERROR] Spec file not found: {SPEC_FILE}", file=sys.stderr)
        sys.exit(1)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--clean",
        "--noconfirm",
        str(SPEC_FILE),
    ]
    print(f"[INFO] Running: {' '.join(cmd)}")
    subprocess.run(cmd, cwd=str(PROJECT_ROOT), check=True)


def _remove_stale_top_level_dirs() -> None:
    for stale_name in ("fonts", "tikuAdapter", "_internal"):
        stale = DIST_DIR / stale_name
        if stale.exists():
            if stale.is_dir():
                shutil.rmtree(stale)
            else:
                stale.unlink()


def _remove_dist_data_dir() -> None:
    data_dir = DIST_DIR / "data"
    if data_dir.exists():
        shutil.rmtree(data_dir)
        print(f"[INFO] Removed data/ for Lite build -> {data_dir}")


def _copy_clean_adapter() -> None:
    if not ADAPTER_SRC.is_dir():
        print(f"[WARN] tikuAdapter directory not found: {ADAPTER_SRC}")
        return

    dst = DIST_DIR / "data" / "tikuAdapter"
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)

    copied: list[str] = []
    for name in ADAPTER_ALLOWED_FILES:
        src_file = ADAPTER_SRC / name
        if src_file.is_file():
            shutil.copy2(src_file, dst / name)
            copied.append(name)

    # Double-check no forbidden runtime DB or log files slipped in
    for pattern in ADAPTER_FORBIDDEN_PATTERNS:
        for leftover in dst.glob(pattern):
            if leftover.is_dir():
                shutil.rmtree(leftover)
            else:
                leftover.unlink()

    print(f"[INFO] Copied clean data/tikuAdapter/ ({', '.join(copied) or 'none'}) -> {dst}")


def _hide_internal_dir() -> None:
    internal_dir = DIST_DIR / INTERNAL_DIR_NAME
    if not internal_dir.is_dir():
        return
    if sys.platform != "win32":
        return
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
    kernel32.SetFileAttributesW.restype = ctypes.c_bool
    attrs = int(kernel32.GetFileAttributesW(str(internal_dir)))
    if attrs == INVALID_FILE_ATTRIBUTES:
        err = ctypes.get_last_error()
        print(f"[WARN] GetFileAttributesW failed for {internal_dir}: winerr={err}", file=sys.stderr)
        return
    new_attrs = attrs | FILE_ATTRIBUTE_HIDDEN
    if not kernel32.SetFileAttributesW(str(internal_dir), new_attrs):
        err = ctypes.get_last_error()
        print(f"[WARN] SetFileAttributesW(+H) failed for {internal_dir}: winerr={err}", file=sys.stderr)
        return
    print(f"[INFO] Set hidden attribute (+h) on {internal_dir}")


def _is_hidden_windows(path: Path) -> bool:
    if sys.platform != "win32":
        return True
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
    kernel32.GetFileAttributesW.restype = ctypes.c_uint32
    attrs = int(kernel32.GetFileAttributesW(str(path)))
    return attrs != INVALID_FILE_ATTRIBUTES and bool(attrs & FILE_ATTRIBUTE_HIDDEN)


def _verify_dist(require_adapter: bool = True) -> None:
    required = [
        DIST_DIR / "ChaoxingPilot.exe",
        DIST_DIR / INTERNAL_DIR_NAME / "fonts" / "SourceHanSansCN-Normal.otf",
        DIST_DIR / INTERNAL_DIR_NAME / "assets" / "fonts" / "MiSans-Regular.ttf",
        DIST_DIR / INTERNAL_DIR_NAME / "assets" / "fonts" / "MiSans-Medium.ttf",
        DIST_DIR / INTERNAL_DIR_NAME / "ddddocr" / "common_old.onnx",
        DIST_DIR / INTERNAL_DIR_NAME / "PySide6" / "translations" / "qtbase_zh_CN.qm",
    ]
    if require_adapter:
        required.append(DIST_DIR / "data" / "tikuAdapter" / "tikuAdapter.exe")

    missing = [str(p) for p in required if not p.is_file()]
    if missing:
        print("[ERROR] Missing required files in dist/ChaoxingPilot/:", file=sys.stderr)
        for item in missing:
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    for stale_name in ("fonts", "tikuAdapter", "_internal"):
        stale = DIST_DIR / stale_name
        if stale.exists():
            print(f"[ERROR] Unexpected top-level entry in dist/ChaoxingPilot/: {stale_name}", file=sys.stderr)
            sys.exit(1)

    if not require_adapter and (DIST_DIR / "data").exists():
        print("[ERROR] Lite build must not contain top-level data/ directory.", file=sys.stderr)
        sys.exit(1)

    internal_dir = DIST_DIR / INTERNAL_DIR_NAME
    if sys.platform == "win32" and not _is_hidden_windows(internal_dir):
        print(f"[ERROR] Expected hidden attribute (+h) on {internal_dir}", file=sys.stderr)
        sys.exit(1)

    bad_files: list[str] = []
    for item in DIST_DIR.rglob("*"):
        if not item.is_file():
            continue
        rel = item.relative_to(DIST_DIR)
        low_name = item.name.lower()
        if low_name in DIST_FORBIDDEN_FILENAMES or low_name.endswith(".db") or ".db-" in low_name or low_name.endswith(".log"):
            bad_files.append(str(rel))
        elif "logs" in (part.lower() for part in rel.parts):
            bad_files.append(str(rel))
    if bad_files:
        print("[ERROR] Forbidden runtime files found in dist/ChaoxingPilot/:", file=sys.stderr)
        for item in sorted(bad_files):
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    leftover_bloat: list[str] = []
    for rel_str in TRIMMED_BLOAT_RELPATHS:
        if (DIST_DIR / rel_str).exists():
            leftover_bloat.append(rel_str)
    for item in DIST_DIR.rglob("opencv_videoio_ffmpeg*.dll"):
        leftover_bloat.append(str(item.relative_to(DIST_DIR)))
    if leftover_bloat:
        print("[ERROR] Trimmed bloat files still present in dist/ChaoxingPilot/:", file=sys.stderr)
        for item in sorted(set(leftover_bloat)):
            print(f"  - {item}", file=sys.stderr)
        sys.exit(1)

    total_size = _dir_size_bytes(DIST_DIR)
    edition = "Full" if require_adapter else "Lite"
    print(f"\n[SUMMARY] Build verification passed ({edition}):")
    print(f"  - Output dir         : {DIST_DIR}")
    print(f"  - Executable         : {DIST_DIR / 'ChaoxingPilot.exe'} ({_format_size((DIST_DIR / 'ChaoxingPilot.exe').stat().st_size)})")
    if internal_dir.is_dir():
        hidden_tag = " [hidden]" if _is_hidden_windows(internal_dir) else ""
        print(f"  - {INTERNAL_DIR_NAME}/{hidden_tag:<9}: {_format_size(_dir_size_bytes(internal_dir))}")
    if require_adapter and (DIST_DIR / "data" / "tikuAdapter").is_dir():
        print(f"  - data/tikuAdapter/  : {_format_size(_dir_size_bytes(DIST_DIR / 'data' / 'tikuAdapter'))}")
    print(f"  - Total dist size    : {_format_size(total_size)}")


def _verify_tar_gz(archive_path: Path) -> int:
    """Stream-read every member inside a ``.tar.gz`` archive to verify integrity."""
    file_count = 0
    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            file_count += 1
            rf = tf.extractfile(member)
            if rf is None:
                continue
            with rf:
                while rf.read(65536):
                    pass
    return file_count


def _write_sha256sums(entries: list[tuple[str, str]]) -> Path:
    dst = DIST_ROOT / "SHA256SUMS.txt"
    tmp = dst.with_name(dst.name + ".tmp")
    content = "".join(f"{sha}  {name}\n" for name, sha in entries)
    tmp.write_text(content, encoding="utf-8", newline="\n")
    os.replace(tmp, dst)
    print(f"\n[CHECKSUM] SHA256SUMS.txt written ({len(entries)} file(s)) -> {dst}")
    return dst


def _build_zip(archive_name: str = "ChaoxingPilot.zip") -> tuple[str, str]:
    dst = DIST_ROOT / archive_name
    tmp = dst.with_name(dst.name + ".tmp")
    if tmp.exists():
        tmp.unlink()

    files = sorted(p for p in DIST_DIR.rglob("*") if p.is_file())
    raw_total = 0
    with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        # Explicit directory entry carrying pure Windows HIDDEN attribute (0x02) for .internal/
        internal_dir = DIST_DIR / INTERNAL_DIR_NAME
        if internal_dir.is_dir():
            hidden_info = zipfile.ZipInfo.from_file(internal_dir, f"{DIST_DIR.name}/{INTERNAL_DIR_NAME}/")
        else:
            hidden_info = zipfile.ZipInfo(f"{DIST_DIR.name}/{INTERNAL_DIR_NAME}/")
        hidden_info.create_system = 0  # FAT/Windows host OS so external_attr low 16 bits are pure DOS attrs
        hidden_info.external_attr = FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_HIDDEN  # 0x12 (DH), no Unix mode bits
        zf.writestr(hidden_info, b"")

        for p in files:
            rel = p.relative_to(DIST_ROOT).as_posix()
            raw_total += p.stat().st_size
            zf.write(p, rel)

    os.replace(tmp, dst)
    with zipfile.ZipFile(dst, "r") as zc:
        bad_crc = zc.testzip()
        names = zc.namelist()
    if bad_crc is not None:
        print(f"[ERROR] ZIP CRC check failed on: {bad_crc}", file=sys.stderr)
        sys.exit(1)

    zsz = dst.stat().st_size
    ratio = (zsz / raw_total * 100.0) if raw_total else 0.0
    sha = _sha256_file(dst)
    print(f"\n[ARCHIVE] ZIP created & verified ({archive_name}):")
    print(f"  - Path   : {dst}")
    print(f"  - Files  : {len(names)}")
    print(f"  - Size   : {_format_size(zsz)} ({ratio:.1f}% of {_format_size(raw_total)})")
    print(f"  - SHA256 : {sha}")
    return archive_name, sha


def _build_tar_gz(archive_name: str = "ChaoxingPilot.tar.gz") -> tuple[str, str]:
    dst = DIST_ROOT / archive_name
    tmp = dst.with_name(dst.name + ".tmp")
    if tmp.exists():
        tmp.unlink()

    raw_total = 0
    with tarfile.open(tmp, "w:gz", compresslevel=9) as tf:
        tf.add(DIST_DIR, arcname=DIST_DIR.name, recursive=False)
        for p in sorted(DIST_DIR.rglob("*")):
            arcname = p.relative_to(DIST_ROOT).as_posix()
            if p.is_file():
                raw_total += p.stat().st_size
            tf.add(p, arcname=arcname, recursive=False)

    os.replace(tmp, dst)
    file_count = _verify_tar_gz(dst)
    asz = dst.stat().st_size
    ratio = (asz / raw_total * 100.0) if raw_total else 0.0
    sha = _sha256_file(dst)
    print(f"\n[ARCHIVE] tar.gz created & verified ({archive_name}):")
    print(f"  - Path   : {dst}")
    print(f"  - Files  : {file_count}")
    print(f"  - Size   : {_format_size(asz)} ({ratio:.1f}% of {_format_size(raw_total)})")
    print(f"  - SHA256 : {sha}")
    return archive_name, sha


def _build_adapter_pack(want_tar_gz: bool = True, want_zip: bool = False) -> list[tuple[str, str]]:
    if not (ADAPTER_SRC / "tikuAdapter.exe").is_file():
        print(f"[ERROR] tikuAdapter.exe missing in {ADAPTER_SRC}", file=sys.stderr)
        sys.exit(1)

    stage_root = PROJECT_ROOT / "build" / "adapter_pack_stage"
    if stage_root.exists():
        shutil.rmtree(stage_root)
    pkg_dir = stage_root / "data" / "tikuAdapter"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    raw_total = 0
    copied_files: list[Path] = []
    for name in ADAPTER_ALLOWED_FILES:
        src_file = ADAPTER_SRC / name
        if src_file.is_file():
            dst_file = pkg_dir / name
            shutil.copy2(src_file, dst_file)
            copied_files.append(dst_file)
            raw_total += dst_file.stat().st_size

    DIST_ROOT.mkdir(parents=True, exist_ok=True)
    produced: list[tuple[str, str]] = []
    try:
        if want_tar_gz:
            dst_tgz = DIST_ROOT / "TikuAdapter-Addon.tar.gz"
            tmp_tgz = dst_tgz.with_name(dst_tgz.name + ".tmp")
            if tmp_tgz.exists():
                tmp_tgz.unlink()
            with tarfile.open(tmp_tgz, "w:gz", compresslevel=9) as tf:
                data_dir = stage_root / "data"
                tf.add(data_dir, arcname="data", recursive=False)
                tf.add(pkg_dir, arcname="data/tikuAdapter", recursive=False)
                for p in sorted(copied_files):
                    tf.add(p, arcname=p.relative_to(stage_root).as_posix(), recursive=False)
            os.replace(tmp_tgz, dst_tgz)
            file_count = _verify_tar_gz(dst_tgz)
            asz = dst_tgz.stat().st_size
            sha = _sha256_file(dst_tgz)
            print("\n[ARCHIVE] Addon tar.gz created & verified (TikuAdapter-Addon.tar.gz):")
            print(f"  - Path   : {dst_tgz}")
            print(f"  - Files  : {file_count}")
            print(f"  - Size   : {_format_size(asz)} ({(asz / raw_total * 100.0):.1f}% of {_format_size(raw_total)})")
            print(f"  - SHA256 : {sha}")
            produced.append(("TikuAdapter-Addon.tar.gz", sha))

        if want_zip:
            dst_zip = DIST_ROOT / "TikuAdapter-Addon.zip"
            tmp_zip = dst_zip.with_name(dst_zip.name + ".tmp")
            if tmp_zip.exists():
                tmp_zip.unlink()
            with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for p in sorted(copied_files):
                    zf.write(p, p.relative_to(stage_root).as_posix())
            os.replace(tmp_zip, dst_zip)
            with zipfile.ZipFile(dst_zip, "r") as zc:
                bad_crc = zc.testzip()
                names = zc.namelist()
            if bad_crc is not None:
                print(f"[ERROR] Addon ZIP CRC check failed on: {bad_crc}", file=sys.stderr)
                sys.exit(1)
            zsz = dst_zip.stat().st_size
            sha = _sha256_file(dst_zip)
            print("\n[ARCHIVE] Addon ZIP created & verified (TikuAdapter-Addon.zip):")
            print(f"  - Path   : {dst_zip}")
            print(f"  - Files  : {len(names)}")
            print(f"  - Size   : {_format_size(zsz)} ({(zsz / raw_total * 100.0):.1f}% of {_format_size(raw_total)})")
            print(f"  - SHA256 : {sha}")
            produced.append(("TikuAdapter-Addon.zip", sha))
    finally:
        if stage_root.exists():
            shutil.rmtree(stage_root)
    return produced


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Build and package ChaoxingPilot portable distribution.")
    parser.add_argument("--no-subset", action="store_true", help="Skip build-time MiSans font subsetting.")
    parser.add_argument("--without-adapter", action="store_true", help="Build Lite edition without bundled data/tikuAdapter/.")
    parser.add_argument("--adapter-pack", action="store_true", help="Create standalone TikuAdapter-Addon archive(s).")
    parser.add_argument("--all-variants", action="store_true", help="Archive Lite, Addon, and Full variants in one run.")
    parser.add_argument("--tar-gz", "--targz", dest="tar_gz", action="store_true", help="Create verified .tar.gz archive(s).")
    parser.add_argument("--zip", action="store_true", help="Create verified .zip archive(s) (optional).")
    parser.add_argument("--package", action="store_true", help="Create release archive(s) (defaults to .tar.gz).")
    parser.add_argument("--archive-only", action="store_true", help="Skip build/copy; verify dist and create archives only.")
    parser.add_argument("--use-current-python", action="store_true", help="Use sys.executable directly instead of switching to venv/.")
    return parser.parse_args(argv)


def main() -> None:
    use_current = "--use-current-python" in sys.argv[1:]
    _ensure_venv_python(use_current_python=use_current)
    args = _parse_args()
    want_tar_gz = bool(args.tar_gz or args.package or args.all_variants)
    want_zip = bool(args.zip)

    if args.adapter_pack and not args.all_variants and not (args.tar_gz or args.zip or args.package):
        want_tar_gz = True

    if not args.archive_only:
        if args.no_subset:
            _clear_subset_fonts()
        else:
            _prepare_subset_fonts()
        _run_pyinstaller()
        _remove_stale_top_level_dirs()
        if args.without_adapter:
            _remove_dist_data_dir()
        else:
            _copy_clean_adapter()

    _hide_internal_dir()
    checksums: list[tuple[str, str]] = []

    if args.all_variants:
        # 1) Lite (no data/tikuAdapter/)
        _remove_dist_data_dir()
        _verify_dist(require_adapter=False)
        if want_tar_gz:
            checksums.append(_build_tar_gz("ChaoxingPilot-Lite.tar.gz"))
        if want_zip:
            checksums.append(_build_zip("ChaoxingPilot-Lite.zip"))

        # 2) Standalone TikuAdapter Addon
        checksums.extend(_build_adapter_pack(want_tar_gz=want_tar_gz, want_zip=want_zip))

        # 3) Full (with clean data/tikuAdapter/)
        _copy_clean_adapter()
        _verify_dist(require_adapter=True)
        if want_tar_gz:
            checksums.append(_build_tar_gz("ChaoxingPilot.tar.gz"))
        if want_zip:
            checksums.append(_build_zip("ChaoxingPilot.zip"))

        if checksums:
            _write_sha256sums(checksums)
        return

    if args.adapter_pack:
        checksums.extend(_build_adapter_pack(want_tar_gz=want_tar_gz, want_zip=want_zip))

    require_adapter = not args.without_adapter
    if args.archive_only and args.without_adapter:
        _remove_dist_data_dir()
    _verify_dist(require_adapter=require_adapter)

    tgz_name = "ChaoxingPilot-Lite.tar.gz" if args.without_adapter else "ChaoxingPilot.tar.gz"
    zip_name = "ChaoxingPilot-Lite.zip" if args.without_adapter else "ChaoxingPilot.zip"
    if want_tar_gz:
        checksums.append(_build_tar_gz(tgz_name))
    if want_zip:
        checksums.append(_build_zip(zip_name))
    if checksums:
        _write_sha256sums(checksums)


if __name__ == "__main__":
    main()
