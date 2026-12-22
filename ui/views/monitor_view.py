"""Runtime monitor & buffered log Fluent view."""

from __future__ import annotations

import re
import sys
import time
from collections import deque
from typing import Any

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QColor, QFont, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QHBoxLayout,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    ComboBox,
    FluentIcon,
    ProgressBar,
    PushButton,
    StrongBodyLabel,
    SwitchButton,
    isDarkTheme,
)

import app_paths
from config_manager import DEFAULT_VIDEO_SPEED, clamp_video_speed
from ui.theme import (
    LOG_COLORS,
    MAX_LOG_LINES,
    disable_wheel_unless_focused,
    format_duration,
    normalize_level,
    open_directory,
    safe_int,
)

_LOG_PREFIX_RE = re.compile(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}\s+\[[A-Za-z]+\]\s+")

_LEVEL_FILTER_OPTIONS: list[tuple[str, str]] = [
    ("全部", "all"),
    ("信息", "info"),
    ("成功", "ok"),
    ("警告", "warn"),
    ("错误", "error"),
    ("题库缓存", "cache"),
]
_FILTER_LABEL_TO_KEY = {label: key for label, key in _LEVEL_FILTER_OPTIONS}

_LEVEL_TAG_LABELS = {
    "info": "INFO",
    "ok": " OK ",
    "warn": "WARN",
    "error": "ERR ",
    "cache": "SYNC",
}


def _fmt_speed(speed: float) -> str:
    val = clamp_video_speed(speed, DEFAULT_VIDEO_SPEED)
    txt = f"{val:.2f}".rstrip("0")
    if txt.endswith("."):
        txt += "0"
    return f"{txt}x"


def _badge_style(kind: str) -> str:
    dark = isDarkTheme()
    palette = {
        "ok": ("#14532D", "#86EFAC") if dark else ("#DCFCE7", "#15803D"),
        "info": ("#1E3A8A", "#93C5FD") if dark else ("#DBEAFE", "#1D4ED8"),
        "warn": ("#78350F", "#FCD34D") if dark else ("#FEF3C7", "#B45309"),
        "error": ("#7F1D1D", "#FCA5A5") if dark else ("#FEE2E2", "#B91C1C"),
        "cache": ("#3B0764", "#DDD6FE") if dark else ("#EDE9FE", "#6D28D9"),
        "idle": ("#2A2E37", "#D1D5DB") if dark else ("#F3F4F6", "#4B5563"),
    }
    bg, fg = palette.get(kind, palette["idle"])
    return (
        f"background-color: {bg}; color: {fg}; "
        "border-radius: 10px; padding: 3px 10px; font-size: 12px;"
    )


class MonitorView(QWidget):
    """运行状态监控、视频进度条与缓冲彩色日志视图。"""

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("monitorView")
        self._controller = controller

        self._log_queue: deque[tuple[str, str, str]] = deque(maxlen=MAX_LOG_LINES)
        self._log_history: deque[tuple[str, str, str]] = deque(maxlen=MAX_LOG_LINES)
        self._recent_messages: deque[tuple[str, bool]] = deque(maxlen=20)
        self._current_filter = "all"
        self._run_badge_kind = "idle"
        self._local_cache_count = 0
        self._pending_count = 0

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        root.addWidget(self._build_status_card())
        root.addWidget(self._build_progress_card())
        root.addWidget(self._build_log_card(), 1)

        self._flush_timer = QTimer(self)
        self._flush_timer.setInterval(50)
        self._flush_timer.timeout.connect(self._flush_log_queue)
        self._flush_timer.start()

        self._apply_log_theme()
        self._refresh_badge_styles()
        self._connect_controller_signals()

    # ------------------------------------------------------------------
    # UI Builders
    # ------------------------------------------------------------------

    def _build_status_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Top row: status text + state badge
        top = QHBoxLayout()
        self._status_lbl = StrongBodyLabel("空闲 — 等待开始任务", card)
        top.addWidget(self._status_lbl, 1)

        self._run_state_badge = CaptionLabel("空闲", card)
        top.addWidget(self._run_state_badge)
        layout.addLayout(top)

        self._course_chapter_lbl = CaptionLabel("当前课程 / 章节：-", card)
        self._course_chapter_lbl.setWordWrap(True)
        layout.addWidget(self._course_chapter_lbl)

        # Controls + cache badges row
        ctrl = QHBoxLayout()
        ctrl.setSpacing(8)

        self._cache_badge = CaptionLabel("本地缓存：0", card)
        ctrl.addWidget(self._cache_badge)

        self._pending_badge = CaptionLabel("待同步：0", card)
        ctrl.addWidget(self._pending_badge)

        ctrl.addStretch(1)

        self._pause_btn = PushButton(FluentIcon.PAUSE, "暂停", card)
        self._pause_btn.setFixedWidth(96)
        self._pause_btn.setEnabled(False)
        self._pause_btn.clicked.connect(self._on_pause_clicked)
        ctrl.addWidget(self._pause_btn)

        self._stop_btn = PushButton(FluentIcon.CLOSE, "停止任务", card)
        self._stop_btn.setFixedWidth(104)
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._on_stop_clicked)
        ctrl.addWidget(self._stop_btn)

        self._open_dir_btn = PushButton(FluentIcon.FOLDER, "打开程序目录", card)
        self._open_dir_btn.setFixedWidth(132)
        self._open_dir_btn.clicked.connect(lambda: open_directory(app_paths.get_app_dir()))
        ctrl.addWidget(self._open_dir_btn)

        layout.addLayout(ctrl)
        return card

    def _build_progress_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Overall task progress
        tp_row = QHBoxLayout()
        tp_row.addWidget(BodyLabel("总任务进度", card))
        tp_row.addStretch(1)
        self._task_progress_lbl = CaptionLabel("0 / 0 (0%)", card)
        tp_row.addWidget(self._task_progress_lbl)
        layout.addLayout(tp_row)

        self._task_progress_bar = ProgressBar(card)
        self._task_progress_bar.setRange(0, 100)
        self._task_progress_bar.setValue(0)
        layout.addWidget(self._task_progress_bar)

        # Video progress
        vp_row = QHBoxLayout()
        self._video_title_lbl = BodyLabel("当前视频：-", card)
        self._video_title_lbl.setWordWrap(False)
        vp_row.addWidget(self._video_title_lbl, 1)
        self._video_progress_lbl = CaptionLabel("00:00 / 00:00", card)
        vp_row.addWidget(self._video_progress_lbl)
        layout.addLayout(vp_row)

        self._video_progress_bar = ProgressBar(card)
        self._video_progress_bar.setRange(0, 100)
        self._video_progress_bar.setValue(0)
        self._video_progress_bar.setCustomBarColor("#2563EB", "#60A5FA")
        layout.addWidget(self._video_progress_bar)

        return card

    def _build_log_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Toolbar
        bar = QHBoxLayout()
        bar.setSpacing(10)
        bar.addWidget(StrongBodyLabel("运行日志", card))
        bar.addSpacing(8)
        bar.addWidget(CaptionLabel("级别筛选", card))

        self._filter_combo = ComboBox(card)
        self._filter_combo.addItems([lbl for lbl, _ in _LEVEL_FILTER_OPTIONS])
        self._filter_combo.setFixedWidth(112)
        disable_wheel_unless_focused(self._filter_combo)
        self._filter_combo.currentTextChanged.connect(self._on_filter_changed)
        bar.addWidget(self._filter_combo)

        bar.addStretch(1)

        bar.addWidget(CaptionLabel("自动滚屏", card))
        self._auto_scroll_switch = SwitchButton(card)
        self._auto_scroll_switch.setOnText("")
        self._auto_scroll_switch.setOffText("")
        self._auto_scroll_switch.setChecked(True)
        bar.addWidget(self._auto_scroll_switch)

        clear_btn = PushButton(FluentIcon.DELETE, "清空日志", card)
        clear_btn.setFixedWidth(104)
        clear_btn.clicked.connect(self._clear_logs)
        bar.addWidget(clear_btn)
        layout.addLayout(bar)

        # Log output
        self._log_edit = QPlainTextEdit(card)
        self._log_edit.setReadOnly(True)
        self._log_edit.setMaximumBlockCount(MAX_LOG_LINES)
        self._log_edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        font_families = (
            ["Cascadia Mono", "Consolas", "MiSans", "Microsoft YaHei"]
            if sys.platform.startswith("win")
            else ["Monospace", "MiSans", "Noto Sans CJK SC"]
        )
        log_font = QFont()
        log_font.setFamilies(font_families)
        log_font.setPointSize(10)
        log_font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
        self._log_edit.setFont(log_font)
        layout.addWidget(self._log_edit, 1)

        return card

    # ------------------------------------------------------------------
    # Controller signals
    # ------------------------------------------------------------------

    def _connect_controller_signals(self) -> None:
        c = self._controller
        c.log_received.connect(self._on_log_received)
        c.chaoxing_event.connect(self._on_chaoxing_event)
        c.course_banner_changed.connect(self._on_course_banner_changed)
        c.task_started.connect(self._on_task_started)
        c.task_paused_changed.connect(self._on_task_paused_changed)
        c.task_stopping.connect(self._on_task_stopping)
        c.task_finished.connect(self._on_task_finished)
        c.tiku_counts_changed.connect(self._on_tiku_counts_changed)

    def _refresh_badge_styles(self) -> None:
        self._run_state_badge.setStyleSheet(_badge_style(self._run_badge_kind))
        self._cache_badge.setStyleSheet(_badge_style("cache"))
        self._pending_badge.setStyleSheet(
            _badge_style("warn" if self._pending_count > 0 else "idle")
        )

    def _set_run_badge(self, kind: str, text: str) -> None:
        self._run_badge_kind = kind
        self._run_state_badge.setText(text)
        self._run_state_badge.setStyleSheet(_badge_style(kind))

    # ------------------------------------------------------------------
    # Theme handling
    # ------------------------------------------------------------------

    def _apply_log_theme(self) -> None:
        dark = isDarkTheme()
        bg = "#1A1B1F" if dark else "#F9FAFB"
        fg = "#E5E7EB" if dark else "#1F2937"
        border = "#2C3038" if dark else "#E5E7EB"
        self._log_edit.setStyleSheet(
            f"QPlainTextEdit {{ background-color: {bg}; color: {fg}; "
            f"border: 1px solid {border}; border-radius: 8px; padding: 6px; }}"
        )

    def on_theme_changed(self) -> None:
        self._apply_log_theme()
        self._refresh_badge_styles()
        self._rerender_all_logs()

    def stop_timers(self) -> None:
        if self._flush_timer.isActive():
            self._flush_timer.stop()

    # ------------------------------------------------------------------
    # Logging (buffered 50ms flush + dedup + level filter)
    # ------------------------------------------------------------------

    def _on_log_received(self, level: str, msg: str, deduplicate: bool) -> None:
        text = str(msg).rstrip("\r\n")
        if not text:
            return
        norm_level = normalize_level(level)
        has_prefix = bool(_LOG_PREFIX_RE.match(text))
        dedup_key = _LOG_PREFIX_RE.sub("", text).strip()
        if deduplicate and dedup_key:
            for prev_key, prev_has_prefix in self._recent_messages:
                if prev_key != dedup_key:
                    continue
                # Always deduplicate cross-channel echoes; preserve repeated same-channel warnings.
                if prev_has_prefix != has_prefix or norm_level != "warn":
                    return
        self._recent_messages.append((dedup_key, has_prefix))
        stamp = time.strftime("%H:%M:%S")
        entry = (stamp, norm_level, text)
        self._log_history.append(entry)
        self._log_queue.append(entry)

    def _matches_filter(self, level: str) -> bool:
        return self._current_filter == "all" or level == self._current_filter

    def _flush_log_queue(self) -> None:
        if not self._log_queue:
            return
        batch: list[tuple[str, str, str]] = []
        while self._log_queue and len(batch) < 200:
            batch.append(self._log_queue.popleft())

        palette = LOG_COLORS["dark" if isDarkTheme() else "light"]
        ts_fmt = QTextCharFormat()
        ts_fmt.setForeground(QColor(palette["ts"]))

        msg_formats: dict[str, QTextCharFormat] = {}
        for k, col in palette.items():
            if k == "ts":
                continue
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(col))
            msg_formats[k] = fmt

        cursor = self._log_edit.textCursor()
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.beginEditBlock()
        inserted = False
        for stamp, level, text in batch:
            if not self._matches_filter(level):
                continue
            if not self._log_edit.document().isEmpty() or inserted:
                cursor.insertBlock()
            cursor.insertText(f"[{stamp}] ", ts_fmt)
            tag_label = _LEVEL_TAG_LABELS.get(level, "INFO")
            fmt = msg_formats.get(level, msg_formats["info"])
            cursor.insertText(f"[{tag_label}] {text}", fmt)
            inserted = True
        cursor.endEditBlock()

        if inserted and self._auto_scroll_switch.isChecked():
            sb = self._log_edit.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _rerender_all_logs(self) -> None:
        self._log_edit.clear()
        palette = LOG_COLORS["dark" if isDarkTheme() else "light"]
        ts_fmt = QTextCharFormat()
        ts_fmt.setForeground(QColor(palette["ts"]))
        msg_formats: dict[str, QTextCharFormat] = {}
        for k, col in palette.items():
            if k == "ts":
                continue
            fmt = QTextCharFormat()
            fmt.setForeground(QColor(col))
            msg_formats[k] = fmt

        cursor = self._log_edit.textCursor()
        cursor.beginEditBlock()
        inserted = False
        for stamp, level, text in self._log_history:
            if not self._matches_filter(level):
                continue
            if inserted:
                cursor.insertBlock()
            cursor.insertText(f"[{stamp}] ", ts_fmt)
            tag_label = _LEVEL_TAG_LABELS.get(level, "INFO")
            cursor.insertText(f"[{tag_label}] {text}", msg_formats.get(level, msg_formats["info"]))
            inserted = True
        cursor.endEditBlock()

        if self._auto_scroll_switch.isChecked():
            sb = self._log_edit.verticalScrollBar()
            sb.setValue(sb.maximum())

    def _on_filter_changed(self, label: str) -> None:
        self._current_filter = _FILTER_LABEL_TO_KEY.get(label, "all")
        self._rerender_all_logs()

    def _clear_logs(self) -> None:
        self._log_queue.clear()
        self._log_history.clear()
        self._recent_messages.clear()
        self._log_edit.clear()

    # ------------------------------------------------------------------
    # Task controls & events
    # ------------------------------------------------------------------

    def _on_pause_clicked(self) -> None:
        self._controller.toggle_pause()

    def _on_stop_clicked(self) -> None:
        if not self._controller.task_running:
            return
        self._stop_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)
        self._set_run_badge("warn", "正在停止")
        self._controller.stop_tasks()

    def _on_task_stopping(self) -> None:
        self._stop_btn.setEnabled(False)
        self._pause_btn.setEnabled(False)
        self._set_run_badge("warn", "正在停止")

    def _on_course_banner_changed(self, text: str) -> None:
        self._course_chapter_lbl.setText(f"当前课程 / 章节：{text}")

    def _on_task_started(self, course_count: int) -> None:
        self._status_lbl.setText(f"准备执行 {course_count} 门课程…")
        self._task_progress_bar.setValue(0)
        self._task_progress_lbl.setText("0 / 0 (0%)")
        self._video_progress_bar.setValue(0)
        self._video_progress_lbl.setText("00:00 / 00:00")
        self._video_title_lbl.setText("当前视频：-")
        self._pause_btn.setEnabled(True)
        self._pause_btn.setText("暂停")
        self._pause_btn.setIcon(FluentIcon.PAUSE)
        self._stop_btn.setEnabled(True)
        self._set_run_badge("info", "运行中")

    def _on_task_paused_changed(self, is_paused: bool) -> None:
        if not self._controller.task_running or getattr(self._controller, "is_stopping", False):
            return
        if is_paused:
            self._pause_btn.setText("继续")
            self._pause_btn.setIcon(FluentIcon.PLAY)
            self._set_run_badge("warn", "已暂停")
        else:
            self._pause_btn.setText("暂停")
            self._pause_btn.setIcon(FluentIcon.PAUSE)
            self._set_run_badge("info", "运行中")

    def _on_task_finished(self, stopped: bool) -> None:
        self._pause_btn.setEnabled(False)
        self._pause_btn.setText("暂停")
        self._pause_btn.setIcon(FluentIcon.PAUSE)
        self._stop_btn.setEnabled(False)
        if stopped:
            self._status_lbl.setText("任务已停止")
            self._set_run_badge("warn", "已停止")
        else:
            self._status_lbl.setText("全部任务已完成")
            self._set_run_badge("ok", "已完成")

    def _on_tiku_counts_changed(self, local_count: int, pending_count: int) -> None:
        self._local_cache_count = int(local_count)
        self._pending_count = int(pending_count)
        self._cache_badge.setText(f"本地缓存：{self._local_cache_count}")
        self._pending_badge.setText(f"待同步：{self._pending_count}")
        self._refresh_badge_styles()

    def _on_chaoxing_event(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        ev_kind = str(event.get("kind") or "")
        if ev_kind == "log":
            self._on_log_received(
                str(event.get("level") or "info"),
                str(event.get("msg") or ""),
                deduplicate=True,
            )
        elif ev_kind == "progress":
            done = safe_int(event.get("done"), 0)
            total = safe_int(event.get("total"), 0)
            ratio = (done / total) if total > 0 else 0.0
            pct = max(0.0, min(100.0, ratio * 100.0))
            self._task_progress_bar.setValue(int(round(pct)))
            self._task_progress_lbl.setText(f"{done} / {total} ({pct:.0f}%)")
        elif ev_kind == "video_progress":
            title = str(event.get("title") or "-")
            played = safe_int(event.get("played"), 0)
            total = safe_int(event.get("total"), 0)
            speed_raw = event.get("speed")
            mode_raw = str(event.get("mode") or "")
            speed_suffix = ""
            if speed_raw is not None:
                try:
                    spd_txt = _fmt_speed(float(speed_raw))
                    speed_suffix = (
                        f"（Edge 后台 {spd_txt}）" if mode_raw == "edge" else f"（{spd_txt}）"
                    )
                except (TypeError, ValueError):
                    speed_suffix = ""
            ratio = (played / total) if total > 0 else 0.0
            self._video_title_lbl.setText(f"当前视频：{title}{speed_suffix}")
            self._video_progress_bar.setValue(int(round(max(0.0, min(100.0, ratio * 100.0)))))
            self._video_progress_lbl.setText(
                f"{format_duration(played)} / {format_duration(total)}"
            )
        elif ev_kind == "chapter":
            cid = str(event.get("id") or "")
            cname = str(event.get("name") or "")
            prefix = f"[{cid}] " if cid else ""
            self._course_chapter_lbl.setText(f"当前章节：{prefix}{cname}")
        elif ev_kind == "status":
            self._status_lbl.setText(str(event.get("text") or ""))
        elif ev_kind == "tiku_cache":
            q = str(event.get("question") or "")
            short_q = (q[:40] + "…") if len(q) > 40 else q
            src = str(event.get("source") or "")
            synced = bool(event.get("synced"))
            queued = bool(event.get("queued"))
            detail = str(event.get("detail") or "")
            state = "已同步" if synced else ("已入待同步队列" if queued else "已缓存")
            msg = f"题库缓存 [{src}] {state}: {short_q}" + (f" ({detail})" if detail else "")
            self._on_log_received("cache", msg, deduplicate=False)
