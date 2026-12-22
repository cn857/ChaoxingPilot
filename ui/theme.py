"""Theme constants, option mappings, and shared UI utilities."""

from __future__ import annotations

import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import app_paths
from config_manager import DEFAULT_VIDEO_SPEED, SUPPORTED_VIDEO_SPEEDS, clamp_video_speed

# ---------------------------------------------------------------------------
# Brand & semantic constants (Chaoxing Red)
# ---------------------------------------------------------------------------

PRIMARY_COLOR = "#D93025"

FONT_FAMILIES: list[str] = ["MiSans", "Microsoft YaHei", "Segoe UI"]

DEFAULT_PROVIDERS: list[str] = [
    "TikuGo",
    "TikuAdapter",
    "TikuYanxi",
    "TikuLike",
    "AI",
    "SiliconFlow",
]

PROVIDER_LABELS: dict[str, str] = {
    "TikuGo": "TikuGo（免费公共题库）",
    "TikuAdapter": "TikuAdapter（本地/聚合题库）",
    "TikuYanxi": "言溪题库 (TikuYanxi)",
    "TikuLike": "LIKE 题库 (TikuLike)",
    "AI": "LLM 模型链 (AI)",
    "SiliconFlow": "SiliconFlow（硅基流动）",
}

MODE_OPTIONS: list[tuple[str, str]] = [
    ("全部流程 (视频+图文+测验+待做考试)", "all"),
    ("仅课程内容 (视频+图文+测验)", "course"),
    ("仅视频/图文 (watch)", "watch"),
    ("仅章节测验 (test)", "test"),
    ("仅课程作业 (homework)", "homework"),
    ("仅考试/重考 (exam)", "exam"),
    ("已结束课程补考 (over_exam)", "over_exam"),
]
MODE_LABEL_TO_KEY: dict[str, str] = {label: key for label, key in MODE_OPTIONS}
MODE_KEY_TO_LABEL: dict[str, str] = {key: label for label, key in MODE_OPTIONS}

VIDEO_SPEED_OPTIONS: list[tuple[str, float]] = [
    ("1.0x（稳妥）", 1.0),
    ("1.25x", 1.25),
    ("1.5x（推荐）", 1.5),
    ("1.75x", 1.75),
    ("2.0x（极速）", 2.0),
]
VIDEO_SPEED_LABEL_TO_VAL: dict[str, float] = {label: val for label, val in VIDEO_SPEED_OPTIONS}
VIDEO_SPEED_VAL_TO_LABEL: dict[float, str] = {val: label for label, val in VIDEO_SPEED_OPTIONS}

APPEARANCE_OPTIONS: list[tuple[str, str]] = [
    ("跟随系统", "System"),
    ("浅色模式", "Light"),
    ("深色模式", "Dark"),
]
APPEARANCE_LABEL_TO_VAL: dict[str, str] = {label: val for label, val in APPEARANCE_OPTIONS}
APPEARANCE_VAL_TO_LABEL: dict[str, str] = {val: label for label, val in APPEARANCE_OPTIONS}

SAVE_MODES: list[str] = ["http", "sqlite", "both"]

LOG_COLORS: dict[str, dict[str, str]] = {
    "light": {
        "ts": "#6B7280",
        "info": "#1F2937",
        "ok": "#15803D",
        "warn": "#B45309",
        "error": "#DC2626",
        "cache": "#7C3AED",
    },
    "dark": {
        "ts": "#9CA3AF",
        "info": "#E5E7EB",
        "ok": "#86EFAC",
        "warn": "#FCD34D",
        "error": "#FCA5A5",
        "cache": "#C4B5FD",
    },
}

MAX_LOG_LINES = 3000

_GEOMETRY_RE = re.compile(
    r"^\s*(\d+)\s*x\s*(\d+)\s*(?:([+-]\s*\d+)\s*([+-]\s*\d+))?\s*$",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def video_speed_to_label(val: float) -> str:
    """Map a numeric video speed to the nearest fixed-tier UI label."""
    clamped = clamp_video_speed(val, DEFAULT_VIDEO_SPEED)
    nearest = min(SUPPORTED_VIDEO_SPEEDS, key=lambda s: abs(s - clamped))
    return VIDEO_SPEED_VAL_TO_LABEL.get(nearest, VIDEO_SPEED_VAL_TO_LABEL[DEFAULT_VIDEO_SPEED])


def format_duration(seconds: int | float) -> str:
    """Format seconds as HH:MM:SS or MM:SS."""
    sec = max(0, int(seconds or 0))
    hours, rem = divmod(sec, 3600)
    minutes, s = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{s:02d}"
    return f"{minutes:02d}:{s:02d}"


def normalize_level(level: str) -> str:
    """Normalize arbitrary log levels into one of info/ok/warn/error/cache."""
    lv = (level or "info").strip().lower()
    if lv in ("ok", "success", "done"):
        return "ok"
    if lv in ("warn", "warning"):
        return "warn"
    if lv in ("err", "error", "critical", "fatal"):
        return "error"
    if lv in ("cache", "tiku_cache", "sync"):
        return "cache"
    return "info"


def safe_int(val: Any, default: int = 0) -> int:
    """Safely convert an arbitrary value to ``int``, falling back to ``default``."""
    if val is None or isinstance(val, bool):
        return int(default)
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if math.isfinite(val) else int(default)
    try:
        return int(str(val).strip())
    except (TypeError, ValueError):
        try:
            fval = float(str(val).strip())
            return int(fval) if math.isfinite(fval) else int(default)
        except (TypeError, ValueError):
            return int(default)


def safe_float(raw: str, default: float) -> float:
    """Safely parse a string as a finite float, falling back to ``default``."""
    try:
        val = float(raw.strip())
    except (ValueError, AttributeError):
        return default
    if not math.isfinite(val):
        return default
    return val


def open_directory(path: Path) -> None:
    """Open a directory in the OS file manager."""
    target = str(path)
    try:
        if sys.platform.startswith("win"):
            os.startfile(target)  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", target])
        else:
            subprocess.Popen(["xdg-open", target])
    except Exception as exc:
        app_paths.log_message(f"无法打开目录：{target} ({exc})", level="error")


def get_resource_path(rel_path: str) -> Path:
    """Resolve a bundled resource path in both dev and PyInstaller frozen modes."""
    if getattr(sys, "frozen", False):
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            candidate = Path(meipass) / rel_path
            if candidate.exists():
                return candidate
    return app_paths.get_app_dir() / rel_path


def get_app_icon():
    """Load ``assets/app.ico`` as a ``QIcon`` with safe fallback to an empty icon."""
    from PySide6.QtGui import QIcon

    icon_path = get_resource_path("assets/app.ico")
    if icon_path.is_file():
        icon = QIcon(str(icon_path))
        if not icon.isNull():
            return icon
    return QIcon()


_FONTS_REGISTERED = False
_REGISTERED_FONT_FAMILIES: list[str] = []


def register_app_fonts(app=None) -> list[str]:
    """Load bundled MiSans fonts (idempotent), configure QFluentWidgets, and apply global QFont/QSS."""
    global _FONTS_REGISTERED, _REGISTERED_FONT_FAMILIES
    from PySide6.QtGui import QFont, QFontDatabase
    from qfluentwidgets import setFontFamilies

    if not _FONTS_REGISTERED:
        loaded_families: list[str] = []
        for rel_path in (
            "assets/fonts/MiSans-Regular.ttf",
            "assets/fonts/MiSans-Medium.ttf",
        ):
            font_path = get_resource_path(rel_path)
            if not font_path.is_file():
                continue
            font_id = QFontDatabase.addApplicationFont(str(font_path))
            if font_id >= 0:
                loaded_families.extend(QFontDatabase.applicationFontFamilies(font_id))

        families: list[str] = []
        for fam in ("MiSans", *loaded_families, "Microsoft YaHei", "Segoe UI"):
            name = (fam or "").strip()
            if name and name not in families:
                families.append(name)

        _REGISTERED_FONT_FAMILIES = families
        _FONTS_REGISTERED = True
    else:
        families = list(_REGISTERED_FONT_FAMILIES)

    setFontFamilies(families)

    if app is not None:
        font = QFont()
        font.setFamilies(families)
        font.setPixelSize(14)
        font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        font.setStyleStrategy(
            QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality
        )
        app.setFont(font)

        quoted = ", ".join(f'"{f}"' for f in families)
        font_qss = (
            f"QWidget {{ font-family: {quoted}; }}\n"
            'QPlainTextEdit { font-family: "Cascadia Mono", "Consolas", "Courier New", monospace; }'
        )
        existing_qss = app.styleSheet() or ""
        if font_qss not in existing_qss:
            app.setStyleSheet(f"{existing_qss}\n{font_qss}".strip())

    install_crisp_fluent_menus()
    return families


def disable_wheel_unless_focused(widget) -> None:
    """Ignore wheel events on ``widget`` unless it holds keyboard focus."""
    from PySide6.QtCore import QEvent, QObject, Qt

    if widget is None:
        return

    widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    if widget.property("_wheel_filter_installed"):
        return

    class _WheelGuardFilter(QObject):
        def eventFilter(self, watched, event):
            if event is not None and event.type() == QEvent.Type.Wheel:
                if watched is not None and not watched.hasFocus():
                    event.ignore()
                    return True
            return False

    guard = _WheelGuardFilter(widget)
    widget.installEventFilter(guard)
    widget.setProperty("_wheel_filter_installed", True)


_CRISP_MENUS_INSTALLED = False


def install_crisp_fluent_menus() -> None:
    """Patch Fluent menu classes in place to disable blurry offscreen shadows (idempotent).

    We patch ``RoundMenu``, ``ComboBoxMenu``, and ``EditMenu`` directly rather
    than subclassing them because PySide6 6.12.1 / Shiboken6 shadows inherited
    Python ``exec`` with C++ ``QMenu.exec`` on grandchild subclasses, causing
    ``AttributeError: PySide6.QtWidgets.QMenu.exec(): unsupported keyword 'aniType'``.
    """
    global _CRISP_MENUS_INSTALLED
    if _CRISP_MENUS_INSTALLED:
        return

    from PySide6.QtCore import QRectF, Qt
    from PySide6.QtGui import QColor, QFont, QPainter
    from qfluentwidgets import fontFamilies, isDarkTheme
    from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu
    from qfluentwidgets.components.widgets.menu import EditMenu, RoundMenu, SystemTrayMenu

    orig_round_paint_event = RoundMenu.paintEvent
    orig_combo_init = ComboBoxMenu.__init__
    orig_edit_init = EditMenu.__init__
    orig_tray_init = SystemTrayMenu.__init__

    def _set_shadow_effect(
        self,
        blurRadius: int = 30,
        offset: tuple[int, int] = (0, 8),
        color=None,
    ) -> None:
        # Never attach QGraphicsDropShadowEffect to ``self.view`` (prevents offscreen blur).
        self.shadowEffect = None
        self.view.setGraphicsEffect(None)

        fams = list(fontFamilies() or FONT_FAMILIES)
        for fam in FONT_FAMILIES:
            if fam not in fams:
                fams.append(fam)
        view_font = QFont()
        view_font.setFamilies(fams)
        view_font.setPixelSize(14)
        view_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        view_font.setStyleStrategy(
            QFont.StyleStrategy.PreferAntialias | QFont.StyleStrategy.PreferQuality
        )
        self.view.setFont(view_font)

    def _paint_event(self, e) -> None:
        rect = self.view.geometry()
        if not rect.isEmpty():
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(Qt.PenStyle.NoPen)
            base_alpha = 26 if isDarkTheme() else 12
            for spread, y_off, alpha_scale in (
                (8, 5, 0.35),
                (6, 4, 0.45),
                (4, 3, 0.6),
                (2, 2, 0.8),
                (1, 1, 1.0),
            ):
                shadow_rect = QRectF(rect).adjusted(
                    -spread, -spread + y_off, spread, spread + y_off
                )
                alpha = max(1, int(base_alpha * alpha_scale))
                painter.setBrush(QColor(0, 0, 0, alpha))
                painter.drawRoundedRect(shadow_rect, 9 + spread * 0.4, 9 + spread * 0.4)
            painter.end()
        orig_round_paint_event(self, e)

    def _combo_menu_init(self, parent=None) -> None:
        orig_combo_init(self, parent=parent)
        self.setItemHeight(36)
        self.view.setGraphicsEffect(None)

    def _edit_menu_init(self, *args, **kwargs) -> None:
        orig_edit_init(self, *args, **kwargs)
        self.setItemHeight(34)
        self.view.setGraphicsEffect(None)

    def _tray_menu_init(self, *args, **kwargs) -> None:
        orig_tray_init(self, *args, **kwargs)
        self.setItemHeight(34)
        self.view.setGraphicsEffect(None)

    RoundMenu.setShadowEffect = _set_shadow_effect
    RoundMenu.paintEvent = _paint_event
    ComboBoxMenu.__init__ = _combo_menu_init
    EditMenu.__init__ = _edit_menu_init
    SystemTrayMenu.__init__ = _tray_menu_init
    _CRISP_MENUS_INSTALLED = True


def apply_crisp_combo_menu(combo) -> None:
    """Backward-compatible wrapper that ensures crisp Fluent menus are installed."""
    install_crisp_fluent_menus()


def install_app_translators(app) -> list[Any]:
    """Install Chinese Fluent and Qt base translators onto ``app`` (idempotent)."""
    if app is None:
        return []

    existing = getattr(app, "_chx_translators", None)
    if existing is not None:
        return list(existing)

    from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
    from qfluentwidgets import FluentTranslator

    locale = QLocale(QLocale.Language.Chinese, QLocale.Country.China)
    translators: list[Any] = []

    fluent_translator = FluentTranslator(locale, app)
    app.installTranslator(fluent_translator)
    translators.append(fluent_translator)

    translations_dir = Path(QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath))
    qtbase_qm = translations_dir / "qtbase_zh_CN.qm"
    if qtbase_qm.is_file():
        qt_translator = QTranslator(app)
        if qt_translator.load(str(qtbase_qm)):
            app.installTranslator(qt_translator)
            translators.append(qt_translator)

    app._chx_translators = translators
    return list(translators)


def enable_password_context_menu(edit) -> None:
    """Enable the standard right-click context menu on a ``PasswordLineEdit``."""
    if edit is None:
        return
    from PySide6.QtCore import Qt

    edit.setContextMenuPolicy(Qt.ContextMenuPolicy.DefaultContextMenu)


def safe_set_enabled(widget, enabled: bool) -> None:
    """Toggle widget enabled state without triggering focus-chain scroll jumps."""
    if widget is None:
        return
    enabled_bool = bool(enabled)
    if not enabled_bool and widget.hasFocus():
        widget.clearFocus()
    widget.setEnabled(enabled_bool)


def clear_focus_in_subtree(container) -> None:
    """Release keyboard focus if it currently lives inside ``container``."""
    if container is None:
        return
    from PySide6.QtWidgets import QApplication

    fw = QApplication.focusWidget()
    if fw is not None and (fw is container or container.isAncestorOf(fw)):
        fw.clearFocus()


def install_stable_smooth_scroll(scroll) -> None:
    """Keep ``SmoothScrollBar`` target state synced with external scroll/range changes."""
    if scroll is None or scroll.property("_stable_smooth_scroll_installed"):
        return
    from PySide6.QtCore import QAbstractAnimation

    delegate = getattr(scroll, "delegate", None)
    if delegate is None:
        return

    for sb in (getattr(delegate, "vScrollBar", None), getattr(delegate, "hScrollBar", None)):
        partner = getattr(sb, "partnerBar", None) if sb is not None else None
        if sb is None or partner is None:
            continue

        def _on_partner_value(val: int, bar=sb) -> None:
            if bar.ani.state() != QAbstractAnimation.State.Running:
                bar.resetValue(int(val))

        def _on_partner_range(min_v: int, max_v: int, bar=sb) -> None:
            p = bar.partnerBar
            if bar.ani.state() != QAbstractAnimation.State.Running:
                bar.resetValue(int(p.value()))
            else:
                cur_target = int(getattr(bar, "_SmoothScrollBar__value", p.value()))
                clamped = max(int(min_v), min(cur_target, int(max_v)))
                bar.resetValue(clamped)

        partner.valueChanged.connect(_on_partner_value)
        partner.rangeChanged.connect(_on_partner_range)

    scroll.setProperty("_stable_smooth_scroll_installed", True)


def apply_app_theme(appearance_mode: str) -> None:
    """Apply Fluent theme mode (System/Light/Dark) and Chaoxing Red accent."""
    from qfluentwidgets import Theme, setTheme, setThemeColor

    mode = (appearance_mode or "System").strip().lower()
    if mode == "light":
        theme = Theme.LIGHT
    elif mode == "dark":
        theme = Theme.DARK
    else:
        theme = Theme.AUTO
    setThemeColor(PRIMARY_COLOR)
    setTheme(theme)


def parse_geometry(geometry_str: str) -> tuple[int, int, int | None, int | None]:
    """Parse a geometry string like ``'1180x760+100+80'`` or ``'1120x740'``.

    Returns ``(width, height, x, y)`` with safe defaults on invalid input.
    """
    default_w, default_h = 1180, 760
    raw = (geometry_str or "").strip()
    if not raw:
        return default_w, default_h, None, None
    match = _GEOMETRY_RE.match(raw)
    if not match:
        return default_w, default_h, None, None
    w = int(match.group(1))
    h = int(match.group(2))
    if w < 400 or h < 300:
        w, h = default_w, default_h
    x_raw = match.group(3)
    y_raw = match.group(4)
    if x_raw is not None and y_raw is not None:
        x = int(x_raw.replace(" ", ""))
        y = int(y_raw.replace(" ", ""))
        return w, h, x, y
    return w, h, None, None


def clamp_position_to_screens(
    w: int,
    h: int,
    x: int | None,
    y: int | None,
) -> tuple[int | None, int | None]:
    """Clamp restored window top-left ``(x, y)`` so it remains visible on an active screen."""
    if x is None or y is None:
        return None, None
    from PySide6.QtCore import QRect
    from PySide6.QtWidgets import QApplication

    screens = QApplication.screens()
    if not screens:
        return x, y
    win_rect = QRect(int(x), int(y), max(100, int(w)), max(100, int(h)))
    for screen in screens:
        avail = screen.availableGeometry()
        inter = avail.intersected(win_rect)
        if inter.width() >= 60 and inter.height() >= 40:
            return int(x), int(y)
    primary = QApplication.primaryScreen() or screens[0]
    avail = primary.availableGeometry()
    clamped_x = max(avail.left(), min(int(x), max(avail.left(), avail.right() - int(w) + 1)))
    clamped_y = max(avail.top(), min(int(y), max(avail.top(), avail.bottom() - int(h) + 1)))
    return clamped_x, clamped_y
