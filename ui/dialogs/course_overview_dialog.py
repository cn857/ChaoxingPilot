"""Course overview dialog showing chapters, homework, and exams."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEasingCurve, Qt
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    FluentIcon,
    InfoBadge,
    Pivot,
    ProgressBar,
    PushButton,
    SimpleCardWidget,
    SmoothScrollArea,
    SubtitleLabel,
    isDarkTheme,
)

from ui.theme import clear_focus_in_subtree, install_stable_smooth_scroll, safe_int


def _create_status_badge(text: str, is_done: bool, is_locked: bool = False) -> InfoBadge:
    if is_done:
        return InfoBadge.success(text)
    if is_locked:
        return InfoBadge.attension(text)
    return InfoBadge.warning(text)


class CourseOverviewDialog(QDialog):
    """显示课程章节、作业、考试概览的 Fluent 弹窗。"""

    def __init__(
        self,
        controller: Any,
        course_index: int,
        course_name: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._course_index = int(course_index)
        self._course_name = course_name or f"课程 {course_index}"
        self._request_id: int | None = None
        self._signals_connected = False

        self.setWindowTitle(f"课程详情 — {self._course_name}")
        self.resize(780, 580)
        self.setMinimumSize(620, 440)
        self._apply_surface_style()

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        # Header card
        header = CardWidget(self)
        header_layout = QVBoxLayout(header)
        header_layout.setContentsMargins(18, 14, 18, 14)
        header_layout.setSpacing(8)

        self._title_lbl = SubtitleLabel(self._course_name, header)
        self._title_lbl.setWordWrap(True)
        header_layout.addWidget(self._title_lbl)

        self._progress_lbl = CaptionLabel("正在加载课程详情…", header)
        header_layout.addWidget(self._progress_lbl)

        self._progress_bar = ProgressBar(header)
        self._progress_bar.setRange(0, 100)
        self._progress_bar.setValue(0)
        header_layout.addWidget(self._progress_bar)

        root.addWidget(header)

        # Pivot + stacked pages
        body_card = CardWidget(self)
        body_layout = QVBoxLayout(body_card)
        body_layout.setContentsMargins(14, 10, 14, 12)
        body_layout.setSpacing(10)

        self._pivot = Pivot(body_card)
        self._stack = QStackedWidget(body_card)

        self._chapters_container, chapters_scroll = self._create_list_page()
        self._works_container, works_scroll = self._create_list_page()
        self._exams_container, exams_scroll = self._create_list_page()

        self._pages = {
            "chapters": chapters_scroll,
            "works": works_scroll,
            "exams": exams_scroll,
        }
        self._stack.addWidget(chapters_scroll)
        self._stack.addWidget(works_scroll)
        self._stack.addWidget(exams_scroll)

        self._pivot.addItem(
            routeKey="chapters",
            text="章节",
            onClick=lambda: self._stack.setCurrentWidget(self._pages["chapters"]),
            icon=FluentIcon.LIBRARY,
        )
        self._pivot.addItem(
            routeKey="works",
            text="作业",
            onClick=lambda: self._stack.setCurrentWidget(self._pages["works"]),
            icon=FluentIcon.EDIT,
        )
        self._pivot.addItem(
            routeKey="exams",
            text="考试",
            onClick=lambda: self._stack.setCurrentWidget(self._pages["exams"]),
            icon=FluentIcon.DOCUMENT,
        )
        self._pivot.setCurrentItem("chapters")
        self._stack.setCurrentWidget(self._pages["chapters"])

        body_layout.addWidget(self._pivot, 0, Qt.AlignmentFlag.AlignLeft)
        body_layout.addWidget(self._stack, 1)
        root.addWidget(body_card, 1)

        # Footer
        footer = QHBoxLayout()
        footer.addStretch(1)
        self._close_btn = PushButton("关闭", self)
        self._close_btn.setFixedWidth(96)
        self._close_btn.clicked.connect(self.close)
        footer.addWidget(self._close_btn)
        root.addLayout(footer)

        # Show initial loading states
        self._show_message(self._chapters_container, "正在加载章节列表…")
        self._show_message(self._works_container, "正在加载作业列表…")
        self._show_message(self._exams_container, "正在加载考试列表…")

        # Connect controller signals & trigger fetch
        if self._controller is not None:
            self._controller.overview_loaded.connect(self._on_overview_loaded)
            self._controller.overview_failed.connect(self._on_overview_failed)
            self._signals_connected = True
            self.destroyed.connect(self._on_destroyed)
            try:
                self._request_id = self._controller.fetch_course_overview(self._course_index)
            except Exception as exc:
                self.show_error(str(exc))

    def on_theme_changed(self) -> None:
        self._apply_surface_style()

    def _on_destroyed(self, *_args) -> None:
        self._disconnect_signals()

    def _apply_surface_style(self) -> None:
        bg = "#1E1E22" if isDarkTheme() else "#F4F5F7"
        self.setStyleSheet(f"CourseOverviewDialog {{ background-color: {bg}; }}")

    def _create_list_page(self) -> tuple[QWidget, SmoothScrollArea]:
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setScrollAnimation(Qt.Orientation.Vertical, 260, QEasingCurve.Type.OutCubic)
        install_stable_smooth_scroll(scroll)
        scroll.enableTransparentBackground()
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        container = QWidget()
        container.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(2, 2, 6, 2)
        layout.setSpacing(6)
        layout.addStretch(1)

        scroll.setWidget(container)
        return container, scroll

    def _clear_container(self, container: QWidget) -> QVBoxLayout:
        clear_focus_in_subtree(container)
        layout = container.layout()
        assert isinstance(layout, QVBoxLayout)
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        return layout

    def _show_message(self, container: QWidget, text: str) -> None:
        layout = self._clear_container(container)
        lbl = CaptionLabel(text, container)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setWordWrap(True)
        layout.addSpacing(28)
        layout.addWidget(lbl)
        layout.addStretch(1)

    def _on_overview_loaded(self, request_id: int, data: dict[str, Any]) -> None:
        if self._request_id is not None and int(request_id) != int(self._request_id):
            return
        self.populate(data or {})

    def _on_overview_failed(self, request_id: int, err_msg: str) -> None:
        if self._request_id is not None and int(request_id) != int(self._request_id):
            return
        self.show_error(str(err_msg or "未知错误"))

    def show_error(self, message: str) -> None:
        msg = f"加载失败：{message}"
        self._progress_lbl.setText(msg)
        color = "#FCA5A5" if isDarkTheme() else "#DC2626"
        self._progress_lbl.setStyleSheet(f"color: {color};")
        self._show_message(self._chapters_container, msg)
        self._show_message(self._works_container, msg)
        self._show_message(self._exams_container, msg)

    def populate(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            data = {}
        name = str(data.get("course_name") or "").strip()
        if name:
            self._course_name = name
            self._title_lbl.setText(name)
            self.setWindowTitle(f"课程详情 — {name}")

        pts_done = safe_int(data.get("pts_done"), 0)
        pts_all = safe_int(data.get("pts_all"), 0)
        ratio = (pts_done / pts_all) if pts_all > 0 else 0.0
        pct = max(0.0, min(100.0, ratio * 100.0))
        self._progress_bar.setValue(int(round(pct)))
        self._progress_lbl.setStyleSheet("")
        self._progress_lbl.setText(f"任务点进度：{pts_done} / {pts_all} ({pct:.1f}%)")

        self._fill_items(self._chapters_container, data.get("chapters"), "chapter")
        self._fill_items(self._works_container, data.get("works"), "work")
        self._fill_items(self._exams_container, data.get("exams"), "exam")

    def _fill_items(self, container: QWidget, items: Any, kind: str) -> None:
        if not isinstance(items, (list, tuple)) or not items:
            self._show_message(container, "暂无记录")
            return

        layout = self._clear_container(container)
        for item in items:
            row = SimpleCardWidget(container)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(14, 10, 14, 10)
            row_layout.setSpacing(10)

            if isinstance(item, dict):
                item_id = item.get("id") or item.get("work_id") or item.get("exam_id") or ""
                title = str(item.get("name") or item.get("title") or item)
                status = str(item.get("status") or item.get("state") or "")
                pending_count = item.get("pending_count")
                is_locked = False
                if kind == "chapter":
                    if status == "done":
                        status = "已完成"
                        is_done = True
                    elif status == "locked":
                        status = "待解锁"
                        is_done = False
                        is_locked = True
                    elif status == "pending":
                        status = f"未完成(差{pending_count}项)" if pending_count else "未完成"
                        is_done = False
                    else:
                        is_done = "已完成" in status
                else:
                    is_done = bool(
                        item.get("completed")
                        or any(k in status for k in ("已完成", "已提交", "满分", "通过"))
                    )
                prefix = f"[{item_id}] " if item_id else ""
                text_lbl = BodyLabel(f"{prefix}{title}", row)
                text_lbl.setWordWrap(True)
                row_layout.addWidget(text_lbl, 1)

                if status:
                    badge = _create_status_badge(status, is_done=is_done, is_locked=is_locked)
                    badge.setParent(row)
                    row_layout.addWidget(badge, 0, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            else:
                text_lbl = BodyLabel(str(item), row)
                text_lbl.setWordWrap(True)
                row_layout.addWidget(text_lbl, 1)

            layout.addWidget(row)

        layout.addStretch(1)

    def _disconnect_signals(self) -> None:
        if self._signals_connected and self._controller is not None:
            try:
                self._controller.overview_loaded.disconnect(self._on_overview_loaded)
            except (RuntimeError, TypeError):
                pass
            try:
                self._controller.overview_failed.disconnect(self._on_overview_failed)
            except (RuntimeError, TypeError):
                pass
            self._signals_connected = False

    def closeEvent(self, event) -> None:  # type: ignore[override]
        self._disconnect_signals()
        super().closeEvent(event)
