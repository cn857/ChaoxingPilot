"""Portable application paths and thread-safe daily logging."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable, TextIO

LogListener = Callable[[str, str], None]

_listener_lock = threading.Lock()
_listeners: list[LogListener] = []
_logger_lock = threading.Lock()

_LOG_FORMAT = "%(asctime)s [%(levelname)s] %(message)s"
_LOG_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def ensure_internal_dir_hidden(internal_dir: Path | None = None) -> bool:
    """Ensure the portable ``.internal`` runtime directory has Windows ``+H`` attribute.

    Windows built-in ZIP extractors drop hidden attributes from extracted folders.
    Only ``FILE_ATTRIBUTE_HIDDEN`` (0x02) is set; ``FILE_ATTRIBUTE_SYSTEM`` is never used.
    """
    if sys.platform != "win32":
        return False
    if internal_dir is None:
        if not getattr(sys, "frozen", False):
            return False
        target = get_app_dir() / ".internal"
    else:
        target = Path(internal_dir)
    if not target.is_dir():
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
        kernel32.GetFileAttributesW.restype = ctypes.c_uint32
        kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
        kernel32.SetFileAttributesW.restype = ctypes.c_bool
        file_attribute_hidden = 0x02
        invalid_file_attributes = 0xFFFFFFFF
        attrs = int(kernel32.GetFileAttributesW(str(target)))
        if attrs == invalid_file_attributes:
            return False
        if attrs & file_attribute_hidden:
            return True
        return bool(kernel32.SetFileAttributesW(str(target), attrs | file_attribute_hidden))
    except Exception:
        return False


def get_app_dir() -> Path:
    """Return the portable application root directory.

    Never depends on ``os.getcwd()`` and never writes to AppData, Temp,
    or the user home directory.
    """
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def _ensure_parent(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def get_config_path() -> Path:
    return _ensure_parent(get_app_dir() / "config.json")


def get_cookies_path() -> Path:
    return _ensure_parent(get_app_dir() / "cookies.json")


def get_logs_dir() -> Path:
    return _ensure_dir(get_app_dir() / "logs")


def get_data_dir() -> Path:
    return _ensure_dir(get_app_dir() / "data")


def get_cache_path() -> Path:
    return _ensure_parent(get_data_dir() / "answer_cache.json")


def get_pending_sync_path() -> Path:
    return _ensure_parent(get_data_dir() / "pending_sync.jsonl")


def get_bundle_dir() -> Path:
    """Return the read-only bundle directory (``sys._MEIPASS`` when frozen)."""
    meipass = getattr(sys, "_MEIPASS", None)
    if getattr(sys, "frozen", False) and meipass:
        return Path(meipass).resolve()
    return get_app_dir()


def get_base_font_path() -> Path:
    """Resolve ``SourceHanSansCN-Normal.otf`` without eagerly creating ``fonts/``."""
    bundled = get_bundle_dir() / "fonts" / "SourceHanSansCN-Normal.otf"
    if bundled.is_file():
        return bundled
    legacy = get_app_dir() / "fonts" / "SourceHanSansCN-Normal.otf"
    if legacy.is_file():
        return legacy
    if getattr(sys, "frozen", False):
        return get_app_dir() / "data" / "fonts" / "SourceHanSansCN-Normal.otf"
    return legacy


def get_fonts_dir() -> Path:
    return _ensure_dir(get_app_dir() / "fonts")


def get_browser_profile_dir() -> Path:
    """Return the portable Edge fallback profile directory (does not force-create)."""
    return get_data_dir() / "browser_profile"


def get_edge_log_path() -> Path:
    """Return the log file path for Edge fallback stdout/stderr."""
    return _ensure_parent(get_logs_dir() / "edge_fallback.log")


def get_adapter_dir() -> Path:
    """Return the bundled ``tikuAdapter`` directory path (does not force-create).

    Prefers ``<app_dir>/data/tikuAdapter`` for clean portable packaging while
    keeping backward compatibility with legacy/source ``<app_dir>/tikuAdapter``.
    """
    app_dir = get_app_dir()
    data_adapter = app_dir / "data" / "tikuAdapter"
    legacy_adapter = app_dir / "tikuAdapter"
    if (data_adapter / "tikuAdapter.exe").is_file() or data_adapter.is_dir():
        return data_adapter
    if (legacy_adapter / "tikuAdapter.exe").is_file() or legacy_adapter.is_dir():
        return legacy_adapter
    return data_adapter


def get_adapter_exe_path() -> Path:
    """Return the bundled ``tikuAdapter/tikuAdapter.exe`` path."""
    return get_adapter_dir() / "tikuAdapter.exe"


def get_adapter_db_path() -> Path:
    """Resolve the SQLite database path used by the bundled ``tikuAdapter``."""
    adapter_dir = get_adapter_dir()
    cfg_yaml = adapter_dir / "config.yaml"
    if cfg_yaml.exists():
        try:
            in_db = False
            for raw_line in cfg_yaml.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = raw_line.split("#", 1)[0].rstrip()
                if not line.strip():
                    continue
                stripped = line.lstrip()
                indent = len(line) - len(stripped)
                if indent == 0:
                    in_db = stripped.startswith("database:")
                    continue
                if in_db and stripped.startswith("path:"):
                    val = stripped.split(":", 1)[1].strip().strip('"').strip("'")
                    if val:
                        p = Path(val)
                        return p if p.is_absolute() else (adapter_dir / p).resolve()
        except OSError:
            pass
    data_db = adapter_dir / "data" / "tiku.db"
    if data_db.exists():
        return data_db
    return adapter_dir / "tiku.db"


def get_adapter_log_path() -> Path:
    """Return the log file path for managed ``tikuAdapter.exe`` output."""
    return _ensure_parent(get_logs_dir() / "tikuAdapter.log")


class _DailyFileHandler(logging.Handler):
    """UTF-8 daily rotating file handler storing logs under ``APP_DIR/logs``."""

    def __init__(self, logs_dir: Path | None = None) -> None:
        super().__init__()
        self._explicit_logs_dir = logs_dir
        self._file_lock = threading.Lock()
        self._current_date = ""
        self._stream: TextIO | None = None

    def _target_path(self, date_str: str) -> Path:
        base = self._explicit_logs_dir if self._explicit_logs_dir is not None else get_logs_dir()
        base.mkdir(parents=True, exist_ok=True)
        return base / f"app_{date_str}.log"

    def _ensure_stream(self) -> TextIO:
        date_str = datetime.now().strftime("%Y%m%d")
        if self._stream is not None and self._current_date == date_str:
            return self._stream
        if self._stream is not None:
            try:
                self._stream.close()
            except OSError:
                pass
        path = self._target_path(date_str)
        self._stream = path.open("a", encoding="utf-8", errors="replace")
        self._current_date = date_str
        return self._stream

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            with self._file_lock:
                stream = self._ensure_stream()
                stream.write(msg + "\n")
                stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        with self._file_lock:
            if self._stream is not None:
                try:
                    self._stream.close()
                except OSError:
                    pass
                self._stream = None
        super().close()


class _CallbackLogHandler(logging.Handler):
    """Dispatches formatted log messages to registered UI/observer callbacks."""

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = record.getMessage()
        level = record.levelname.lower()
        with _listener_lock:
            snapshot = list(_listeners)
        for cb in snapshot:
            try:
                cb(level, msg)
            except Exception:
                # Never allow a faulty listener to break logging or caller flow.
                pass


def setup_logger(name: str = "chaoxing_auto") -> logging.Logger:
    """Configure and return a portable daily-file + listener logger.

    Calling this repeatedly will not attach duplicate handlers.
    """
    with _logger_lock:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False

        formatter = logging.Formatter(_LOG_FORMAT, datefmt=_LOG_DATE_FORMAT)

        has_daily = any(isinstance(h, _DailyFileHandler) for h in logger.handlers)
        if not has_daily:
            file_handler = _DailyFileHandler()
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)

        has_cb = any(isinstance(h, _CallbackLogHandler) for h in logger.handlers)
        if not has_cb:
            cb_handler = _CallbackLogHandler()
            cb_handler.setFormatter(formatter)
            logger.addHandler(cb_handler)

        return logger


def register_log_listener(cb: LogListener) -> None:
    """Register a thread-safe ``(level, formatted_message)`` callback."""
    with _listener_lock:
        if cb not in _listeners:
            _listeners.append(cb)


def unregister_log_listener(cb: LogListener) -> None:
    """Remove a previously registered log listener if present."""
    with _listener_lock:
        try:
            _listeners.remove(cb)
        except ValueError:
            pass


def log_message(msg: str, level: str = "info") -> None:
    """Convenience helper to write a message through the default app logger."""
    logger = setup_logger()
    lv = (level or "info").strip().lower()
    if lv == "debug":
        logger.debug(msg)
    elif lv in ("warn", "warning"):
        logger.warning(msg)
    elif lv == "error":
        logger.error(msg)
    elif lv in ("critical", "fatal"):
        logger.critical(msg)
    else:
        logger.info(msg)
