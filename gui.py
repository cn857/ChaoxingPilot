"""ChaoxingPilot desktop GUI entrypoint (PySide6 + PySide6-Fluent-Widgets)."""

from __future__ import annotations

import os
import sys


def ensure_stdio_streams() -> None:
    """Guarantee ``sys.stdout`` and ``sys.stderr`` are writable streams.

    PyInstaller ``--windowed`` builds set stdio handles to ``None``, which
    causes libraries such as ``qfluentwidgets`` (tips banner print on import)
    to raise ``AttributeError: 'NoneType' object has no attribute 'write'``.
    """
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


# Must run before importing qfluentwidgets or PySide6 UI modules.
ensure_stdio_streams()

import argparse
import ctypes
import hashlib
import importlib
import json
import threading
import time
import traceback
from pathlib import Path
from typing import Any

import app_paths

_ERROR_LOG_LOCK = threading.Lock()
_HOOKS_INSTALLED = False


def append_runtime_error(
    source: str,
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: Any,
) -> Path:
    """Append an uncaught runtime traceback to ``logs/startup_error.log``."""
    logs_dir = app_paths.get_logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "startup_error.log"
    header = f"\n===== [{time.strftime('%Y-%m-%d %H:%M:%S')}] {source} =====\n"
    tb_text = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
    with _ERROR_LOG_LOCK:
        try:
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(header + tb_text)
        except OSError:
            pass
    return log_path


def install_exception_hooks() -> None:
    """Install ``sys.excepthook`` and ``threading.excepthook`` once (idempotent)."""
    global _HOOKS_INSTALLED
    if _HOOKS_INSTALLED:
        return
    orig_sys_hook = sys.excepthook
    orig_thread_hook = getattr(threading, "excepthook", None)

    def _sys_hook(exc_type, exc_value, exc_tb) -> None:
        try:
            append_runtime_error("sys.excepthook", exc_type, exc_value, exc_tb)
        except Exception:
            pass
        if orig_sys_hook is not None:
            orig_sys_hook(exc_type, exc_value, exc_tb)

    def _thread_hook(args: Any) -> None:
        try:
            tname = getattr(getattr(args, "thread", None), "name", "thread")
            append_runtime_error(
                f"threading.excepthook ({tname})",
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
            )
        except Exception:
            pass
        if orig_thread_hook is not None:
            orig_thread_hook(args)

    sys.excepthook = _sys_hook
    if hasattr(threading, "excepthook"):
        threading.excepthook = _thread_hook
    _HOOKS_INSTALLED = True


def _acquire_single_instance_mutex(name: str) -> int | None:
    """Acquire a Windows Named Mutex.

    Returns a non-zero handle if acquired, ``0`` if another instance already
    owns it, or ``None`` if the OS mutex API is unavailable/unsupported.
    """
    if not sys.platform.startswith("win"):
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        kernel32.CreateMutexW.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool
        handle = kernel32.CreateMutexW(None, False, f"Local\\{name}")
        if not handle:
            return None
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(ctypes.c_void_p(handle))
            return 0
        return int(handle)
    except Exception:
        return None


def _release_single_instance_mutex(handle: int | None) -> None:
    if handle and sys.platform.startswith("win"):
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_bool
            kernel32.CloseHandle(ctypes.c_void_p(handle))
        except Exception:
            pass


def write_startup_error(exc: BaseException) -> Path:
    """Persist a startup traceback to ``logs/startup_error.log`` and alert user."""
    logs_dir = app_paths.get_logs_dir()
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "startup_error.log"

    tb_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    try:
        log_path.write_text(tb_text, encoding="utf-8")
    except OSError:
        pass

    no_dialog = (
        os.environ.get("QT_QPA_PLATFORM", "").strip().lower() == "offscreen"
        or os.environ.get("CHAOXING_NO_CRASH_DIALOG", "").strip() == "1"
    )
    if not no_dialog and sys.platform.startswith("win"):
        try:
            msg = f"程序启动失败：{exc}\n\n错误日志已写入：\n{log_path}"
            ctypes.windll.user32.MessageBoxW(0, msg, "ChaoxingPilot 启动失败", 0x10)
        except Exception:
            pass

    return log_path


def _check_import(module_name: str, extra: str | None = None) -> dict[str, Any]:
    """Import ``module_name`` and optionally run a smoke instantiation."""
    try:
        mod = importlib.import_module(module_name)
        if extra == "ddddocr":
            ocr = mod.DdddOcr(show_ad=False)
            _ = ocr
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}


def run_self_check(
    json_out_path: str,
    check_adapter: bool = False,
    check_edge: bool = False,
) -> int:
    """Run headless environment & dependency diagnostics and emit JSON report."""
    app_dir = app_paths.get_app_dir()
    base_font = app_paths.get_base_font_path()
    adapter_exe = app_paths.get_adapter_exe_path()

    misans_fonts_exists = False
    try:
        from ui.theme import get_resource_path

        reg_font = get_resource_path("assets/fonts/MiSans-Regular.ttf")
        med_font = get_resource_path("assets/fonts/MiSans-Medium.ttf")
        misans_fonts_exists = bool(reg_font.is_file() and med_font.is_file())
    except Exception:
        misans_fonts_exists = False

    edge_path = ""
    try:
        from edge_fallback import find_edge_executable

        detected = find_edge_executable()
        edge_path = str(detected) if detected else ""
    except Exception:
        edge_path = ""

    modules_to_check: list[tuple[str, str | None]] = [
        ("PySide6.QtWidgets", None),
        ("PySide6.QtNetwork", None),
        ("PySide6.QtSvg", None),
        ("qfluentwidgets", None),
        ("qframelesswindow", None),
        ("ddddocr", "ddddocr"),
        ("onnxruntime", None),
        ("Crypto.Cipher.AES", None),
        ("cv2", None),
        ("fontTools", None),
        ("bs4", None),
    ]

    imports_report: dict[str, dict[str, Any]] = {}
    all_imports_ok = True
    for mod_name, extra in modules_to_check:
        res = _check_import(mod_name, extra=extra)
        imports_report[mod_name] = res
        if not res.get("ok"):
            all_imports_ok = False

    report: dict[str, Any] = {
        "frozen": bool(getattr(sys, "frozen", False)),
        "app_dir": str(app_dir),
        "fonts_exists": bool(base_font.is_file()),
        "base_font_path": str(base_font),
        "misans_fonts_exists": misans_fonts_exists,
        "adapter_exe_path": str(adapter_exe),
        "adapter_exe_exists": bool(adapter_exe.is_file()),
        "edge_path": edge_path,
        "imports": imports_report,
    }

    overall_ok = all_imports_ok and misans_fonts_exists and bool(base_font.is_file())

    if check_adapter:
        adapter_res: dict[str, Any] = {"ok": False}
        try:
            from adapter_manager import LocalAdapterManager

            mgr = LocalAdapterManager()
            url = "http://127.0.0.1:8060/adapter-service/search"
            try:
                start_ok, start_msg = mgr.start(url, timeout_sec=12.0)
                st = mgr.status(url)
                stop_ok, stop_msg = mgr.stop()
                adapter_res = {
                    "ok": bool(start_ok),
                    "start_ok": bool(start_ok),
                    "start_message": str(start_msg),
                    "stop_ok": bool(stop_ok),
                    "stop_message": str(stop_msg),
                    "status": st,
                }
            finally:
                try:
                    mgr.stop()
                except Exception:
                    pass
        except Exception as exc:
            adapter_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        report["adapter_check"] = adapter_res
        overall_ok = overall_ok and bool(adapter_res.get("ok"))

    if check_edge:
        edge_res: dict[str, Any] = {"ok": False}
        try:
            from edge_fallback import EdgeFallbackPlayer

            res = EdgeFallbackPlayer.test_launch(show_window=False)
            if isinstance(res, dict):
                edge_res = dict(res)
                edge_res.setdefault("ok", False)
            else:
                edge_res = {"ok": bool(res), "message": str(res)}
        except Exception as exc:
            edge_res = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        report["edge_check"] = edge_res
        overall_ok = overall_ok and bool(edge_res.get("ok"))

    report["ok"] = bool(overall_ok)

    out_path = Path(json_out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if overall_ok else 1


def _single_instance_server_name() -> str:
    digest = hashlib.md5(str(app_paths.get_app_dir()).encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"ChaoxingPilot_{digest}"


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("--self-check", dest="self_check", default=None, help="Output JSON self-check report path")
    parser.add_argument("--check-adapter", action="store_true", help="Include local TikuAdapter start/stop probe")
    parser.add_argument("--check-edge", action="store_true", help="Include headless Edge launch probe")
    parser.add_argument("--smoke-exit-ms", type=int, default=None, help="Auto-close MainWindow after N ms")
    parser.add_argument("--no-single-instance", action="store_true", help="Disable single-instance IPC lock")
    args, _ = parser.parse_known_args(argv)
    return args


def main(argv: list[str] | None = None) -> int:
    ensure_stdio_streams()
    install_exception_hooks()
    app_paths.ensure_internal_dir_hidden()
    args = _parse_args(sys.argv[1:] if argv is None else argv)

    if args.self_check:
        return run_self_check(
            args.self_check,
            check_adapter=bool(args.check_adapter),
            check_edge=bool(args.check_edge),
        )

    from PySide6.QtCore import QTimer, Qt
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    # Single-instance guard (skipped in offscreen tests or when explicitly disabled)
    use_single_instance = (
        os.environ.get("QT_QPA_PLATFORM", "").strip().lower() != "offscreen"
        and not bool(args.no_single_instance)
    )
    server: QLocalServer | None = None
    mutex_handle: int | None = None
    if use_single_instance:
        server_name = _single_instance_server_name()
        mutex_handle = _acquire_single_instance_mutex(server_name)
        if mutex_handle == 0:
            # Another instance owns the Win32 mutex; nudge it to show without stealing lock.
            probe = QLocalSocket()
            probe.connectToServer(server_name)
            if probe.waitForConnected(1000):
                try:
                    probe.write(b"SHOW")
                    probe.flush()
                    probe.waitForBytesWritten(300)
                except Exception:
                    pass
                probe.disconnectFromServer()
            return 0
        if mutex_handle is None:
            # Non-Windows / mutex API fallback: use QLocalSocket probe.
            probe = QLocalSocket()
            probe.connectToServer(server_name)
            if probe.waitForConnected(300):
                try:
                    probe.write(b"SHOW")
                    probe.flush()
                    probe.waitForBytesWritten(300)
                except Exception:
                    pass
                probe.disconnectFromServer()
                return 0
        QLocalServer.removeServer(server_name)
        server = QLocalServer()
        if not server.listen(server_name):
            app_paths.log_message(
                f"单实例服务监听失败（{server_name}）：{server.errorString()}",
                level="warning",
            )
            server = None

    from ui.main_window import MainWindow
    from ui.theme import (
        get_app_icon,
        install_app_translators,
        install_crisp_fluent_menus,
        register_app_fonts,
    )

    register_app_fonts(app)
    install_app_translators(app)
    install_crisp_fluent_menus()

    app_icon = get_app_icon()
    if not app_icon.isNull():
        app.setWindowIcon(app_icon)

    is_smoke = args.smoke_exit_ms is not None and args.smoke_exit_ms > 0
    window = MainWindow(auto_init_adapter=True, skip_save_on_exit=is_smoke)

    if server is not None:
        def _on_new_connection() -> None:
            while server.hasPendingConnections():
                conn = server.nextPendingConnection()
                if conn is None:
                    continue
                try:
                    if conn.bytesAvailable() == 0:
                        conn.waitForReadyRead(100)
                    _ = bytes(conn.readAll())
                    window.show_and_activate()
                finally:
                    conn.close()
                    conn.deleteLater()

        server.newConnection.connect(_on_new_connection)

    window.show()

    if args.smoke_exit_ms is not None and args.smoke_exit_ms > 0:
        def _smoke_close() -> None:
            window._force_quit = True
            window.close()

        QTimer.singleShot(int(args.smoke_exit_ms), _smoke_close)

    try:
        exit_code = app.exec()
    finally:
        if server is not None:
            try:
                server.close()
            except Exception:
                pass
        _release_single_instance_mutex(mutex_handle)

    return int(exit_code)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except BaseException as exc:  # pragma: no cover - top-level crash guard
        write_startup_error(exc)
        raise SystemExit(1)
