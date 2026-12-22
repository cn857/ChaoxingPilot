"""Courses & account login Fluent view."""

from __future__ import annotations

from typing import Any

from PySide6.QtCore import QEasingCurve, Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    PasswordLineEdit,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SegmentedWidget,
    StrongBodyLabel,
    SwitchButton,
    TableWidget,
    isDarkTheme,
)

from config_manager import AppConfig, DEFAULT_VIDEO_SPEED
from ui.dialogs.course_overview_dialog import CourseOverviewDialog
from ui.theme import (
    MODE_KEY_TO_LABEL,
    MODE_LABEL_TO_KEY,
    MODE_OPTIONS,
    VIDEO_SPEED_LABEL_TO_VAL,
    VIDEO_SPEED_OPTIONS,
    VIDEO_SPEED_VAL_TO_LABEL,
    apply_crisp_combo_menu,
    disable_wheel_unless_focused,
    enable_password_context_menu,
    video_speed_to_label,
)


def _pill_style(state: str) -> str:
    dark = isDarkTheme()
    if state == "ok":
        bg, fg = ("#14532D", "#86EFAC") if dark else ("#DCFCE7", "#15803D")
    elif state == "loading":
        bg, fg = ("#1E3A8A", "#93C5FD") if dark else ("#DBEAFE", "#1D4ED8")
    elif state == "error":
        bg, fg = ("#7F1D1D", "#FCA5A5") if dark else ("#FEE2E2", "#B91C1C")
    else:
        bg, fg = ("#2A2E37", "#D1D5DB") if dark else ("#F3F4F6", "#4B5563")
    return (
        f"background-color: {bg}; color: {fg}; "
        "border-radius: 10px; padding: 3px 10px; font-size: 12px;"
    )


def _course_meta_text(course: dict[str, Any], tab: str) -> str:
    parts: list[str] = []
    teacher = str(course.get("teacher") or "").strip()
    clazzname = str(course.get("clazzname") or course.get("class_name") or "").strip()
    clazzid = str(course.get("clazzid") or "").strip()
    if teacher:
        parts.append(teacher)
    if clazzname:
        parts.append(clazzname)
    elif clazzid:
        parts.append(f"班级 {clazzid}")
    if parts:
        return " / ".join(parts)
    return "已结束" if tab == "over" else "进行中"


def _course_index(course: dict[str, Any], default: int) -> int:
    raw = course.get("index")
    if raw is None or raw == "":
        return int(default)
    try:
        return int(raw)
    except (TypeError, ValueError):
        return int(default)


def _courses_with_index(courses: list[dict[str, Any]]) -> list[tuple[int, dict[str, Any]]]:
    return [(_course_index(c, pos), c) for pos, c in enumerate(courses, start=1)]


class CoursesView(QWidget):
    """账号登录、课程列表筛选与执行参数视图。"""

    request_switch_to_monitor = Signal()

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("coursesView")
        self._controller = controller
        self._course_tab = "ongoing"
        self._checked_states: dict[tuple[str, int], bool] = {}
        self._visible_courses: list[dict[str, Any]] = []
        self._visible_indexed: list[tuple[int, dict[str, Any]]] = []
        self._populating_table = False
        self._overview_dialogs: list[CourseOverviewDialog] = []
        self._login_state = "idle"
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(150)
        self._search_timer.timeout.connect(self._render_course_table)

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        root.addWidget(self._build_account_card())
        root.addWidget(self._build_courses_card(), 1)
        root.addWidget(self._build_action_card())

        self._connect_controller_signals()
        self._set_login_pill("idle", "未登录")
        self._render_course_table()

    # ------------------------------------------------------------------
    # UI Builders
    # ------------------------------------------------------------------

    def _build_account_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(8)

        # Header row
        top = QHBoxLayout()
        top.addWidget(StrongBodyLabel("账号登录", card))
        top.addStretch(1)
        self._login_badge = CaptionLabel("未登录", card)
        self._login_badge.setStyleSheet(_pill_style("idle"))
        top.addWidget(self._login_badge)
        layout.addLayout(top)

        # Credentials row
        creds = QHBoxLayout()
        creds.setSpacing(10)

        creds.addWidget(BodyLabel("账号", card))
        self._username_edit = LineEdit(card)
        self._username_edit.setPlaceholderText("手机号 / 学号")
        self._username_edit.setClearButtonEnabled(True)
        creds.addWidget(self._username_edit, 1)

        creds.addWidget(BodyLabel("密码", card))
        self._password_edit = PasswordLineEdit(card)
        self._password_edit.setPlaceholderText("登录密码")
        enable_password_context_menu(self._password_edit)
        creds.addWidget(self._password_edit, 1)

        self._login_btn = PrimaryPushButton(FluentIcon.ACCEPT, "登录", card)
        self._login_btn.setFixedWidth(112)
        self._login_btn.clicked.connect(self._on_login_or_logout_clicked)
        creds.addWidget(self._login_btn)
        layout.addLayout(creds)

        # Options row
        opts = QHBoxLayout()
        opts.setSpacing(16)
        self._remember_pwd_cb = CheckBox("记住密码", card)
        self._remember_pwd_cb.setChecked(True)
        opts.addWidget(self._remember_pwd_cb)

        self._use_cookies_cb = CheckBox("自动复用 Cookies", card)
        self._use_cookies_cb.setChecked(True)
        opts.addWidget(self._use_cookies_cb)

        opts.addStretch(1)

        self._refresh_btn = PushButton(FluentIcon.SYNC, "刷新课程", card)
        self._refresh_btn.setFixedWidth(110)
        self._refresh_btn.clicked.connect(self._on_refresh_clicked)
        opts.addWidget(self._refresh_btn)
        layout.addLayout(opts)

        return card

    def _build_courses_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        # Toolbar row
        bar = QHBoxLayout()
        bar.setSpacing(10)

        bar.addWidget(StrongBodyLabel("课程列表", card))

        self._course_seg = SegmentedWidget(card)
        self._course_seg.addItem(
            routeKey="ongoing",
            text="进行中课程",
            onClick=lambda: self._on_tab_changed("ongoing"),
        )
        self._course_seg.addItem(
            routeKey="over",
            text="已结束课程",
            onClick=lambda: self._on_tab_changed("over"),
        )
        self._course_seg.setCurrentItem("ongoing")
        bar.addWidget(self._course_seg)

        self._search_edit = SearchLineEdit(card)
        self._search_edit.setPlaceholderText("搜索课程名称 / 序号 / 班级…")
        self._search_edit.setMinimumWidth(180)
        self._search_edit.textChanged.connect(self._on_search_text_changed)
        self._search_edit.searchSignal.connect(self._flush_search_filter)
        self._search_edit.clearSignal.connect(self._flush_search_filter)
        bar.addWidget(self._search_edit, 1)

        self._course_count_lbl = CaptionLabel("共 0 门 · 已选 0 门", card)
        bar.addWidget(self._course_count_lbl)

        self._select_all_btn = PushButton("全选", card)
        self._select_all_btn.setFixedWidth(68)
        self._select_all_btn.clicked.connect(lambda: self._set_visible_selection(True))
        bar.addWidget(self._select_all_btn)

        self._select_none_btn = PushButton("全不选", card)
        self._select_none_btn.setFixedWidth(74)
        self._select_none_btn.clicked.connect(lambda: self._set_visible_selection(False))
        bar.addWidget(self._select_none_btn)

        layout.addLayout(bar)

        # Table
        self._table = TableWidget(card)
        self._table.setColumnCount(5)
        self._table.setHorizontalHeaderLabels(["选择", "序号", "课程名称", "教师/班级", "详情"])
        self._table.verticalHeader().setVisible(False)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setAlternatingRowColors(True)
        self._table.setBorderVisible(True)
        self._table.setBorderRadius(8)
        self._table.scrollDelagate.useAni = True
        self._table.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._table.scrollDelagate.vScrollBar.setScrollAnimation(260, QEasingCurve.Type.OutCubic)
        self._table.cellDoubleClicked.connect(self._on_table_double_clicked)

        header = self._table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, 56)
        self._table.setColumnWidth(1, 56)
        self._table.setColumnWidth(4, 96)

        layout.addWidget(self._table, 1)

        self._empty_hint_lbl = CaptionLabel(
            "请先登录账号，或点击「刷新课程」加载课程列表", card
        )
        self._empty_hint_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self._empty_hint_lbl)

        return card

    def _build_action_card(self) -> CardWidget:
        card = CardWidget(self)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        # Row 1: mode + speed + start button
        row1 = QHBoxLayout()
        row1.setSpacing(10)

        row1.addWidget(BodyLabel("执行模式", card))
        self._mode_combo = ComboBox(card)
        self._mode_combo.addItems([label for label, _ in MODE_OPTIONS])
        self._mode_combo.setMinimumWidth(250)
        apply_crisp_combo_menu(self._mode_combo)
        disable_wheel_unless_focused(self._mode_combo)
        row1.addWidget(self._mode_combo)

        row1.addSpacing(8)
        row1.addWidget(BodyLabel("视频倍速", card))
        self._speed_combo = ComboBox(card)
        self._speed_combo.addItems([label for label, _ in VIDEO_SPEED_OPTIONS])
        self._speed_combo.setCurrentText(VIDEO_SPEED_VAL_TO_LABEL[DEFAULT_VIDEO_SPEED])
        self._speed_combo.setMinimumWidth(136)
        apply_crisp_combo_menu(self._speed_combo)
        disable_wheel_unless_focused(self._speed_combo)
        row1.addWidget(self._speed_combo)

        row1.addStretch(1)

        self._start_btn = PrimaryPushButton(FluentIcon.PLAY, "开始执行", card)
        self._start_btn.setFixedWidth(138)
        self._start_btn.setFixedHeight(36)
        self._start_btn.clicked.connect(self._on_start_clicked)
        row1.addWidget(self._start_btn)
        layout.addLayout(row1)

        # Row 2: switches + speed hint
        row2 = QHBoxLayout()
        row2.setSpacing(18)

        self._full_score_switch = self._make_labeled_switch(row2, "刷满分", card)
        self._no_submit_switch = self._make_labeled_switch(row2, "仅暂存不交卷", card)
        self._show_prompt_switch = self._make_labeled_switch(row2, "打印LLM提示词", card)

        row2.addStretch(1)
        speed_hint = CaptionLabel("服务端禁止倍速时自动降 1.0x", card)
        row2.addWidget(speed_hint)
        layout.addLayout(row2)

        return card

    @staticmethod
    def _make_labeled_switch(parent_layout: QHBoxLayout, label: str, parent: QWidget) -> SwitchButton:
        wrap = QHBoxLayout()
        wrap.setSpacing(6)
        wrap.addWidget(CaptionLabel(label, parent))
        sw = SwitchButton(parent)
        sw.setOnText("")
        sw.setOffText("")
        wrap.addWidget(sw)
        parent_layout.addLayout(wrap)
        return sw

    # ------------------------------------------------------------------
    # Controller signal wiring
    # ------------------------------------------------------------------

    def _connect_controller_signals(self) -> None:
        c = self._controller
        c.login_state_changed.connect(self._on_login_state_changed)
        c.login_succeeded.connect(self._on_login_succeeded)
        c.login_failed.connect(self._on_login_failed)
        c.courses_refreshed.connect(self._on_courses_refreshed)
        c.courses_refresh_failed.connect(self._on_courses_refresh_failed)
        c.task_started.connect(self._on_task_started)
        c.task_finished.connect(self._on_task_finished)

    def _set_login_pill(self, state: str, text: str) -> None:
        self._login_state = state
        self._login_badge.setText(text)
        self._login_badge.setStyleSheet(_pill_style(state))

    def on_theme_changed(self) -> None:
        self._set_login_pill(self._login_state, self._login_badge.text())
        if self._course_tab == "over":
            pill_css = _pill_style("idle")
            for row_idx in range(self._table.rowCount()):
                wrap = self._table.cellWidget(row_idx, 4)
                if wrap is None:
                    continue
                for lbl in wrap.findChildren(CaptionLabel):
                    lbl.setStyleSheet(pill_css)
        for dlg in list(self._overview_dialogs):
            if hasattr(dlg, "on_theme_changed"):
                try:
                    dlg.on_theme_changed()
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # Config load / collect
    # ------------------------------------------------------------------

    def load_from_config(self, cfg: AppConfig) -> None:
        acc = cfg.account
        opts = cfg.task

        self._username_edit.setText(acc.username or "")
        remember = bool(acc.remember_password)
        self._remember_pwd_cb.setChecked(remember)
        self._password_edit.setText((acc.password or "") if remember else "")
        self._use_cookies_cb.setChecked(bool(acc.auto_restore_cookies))

        mode_key = opts.mode or "all"
        self._mode_combo.setCurrentText(MODE_KEY_TO_LABEL.get(mode_key, MODE_OPTIONS[0][0]))
        self._speed_combo.setCurrentText(video_speed_to_label(opts.video_speed))
        self._full_score_switch.setChecked(bool(opts.full_score))
        self._no_submit_switch.setChecked(bool(opts.no_submit))
        self._show_prompt_switch.setChecked(bool(opts.show_prompt))

    def collect_into_config(self, cfg: AppConfig) -> None:
        acc = cfg.account
        opts = cfg.task

        remember = bool(self._remember_pwd_cb.isChecked())
        acc.username = self._username_edit.text().strip()
        acc.remember_password = remember
        acc.password = self._password_edit.text() if remember else ""
        acc.auto_restore_cookies = bool(self._use_cookies_cb.isChecked())

        opts.mode = MODE_LABEL_TO_KEY.get(self._mode_combo.currentText(), "all")
        opts.video_speed = VIDEO_SPEED_LABEL_TO_VAL.get(
            self._speed_combo.currentText(), DEFAULT_VIDEO_SPEED
        )
        opts.full_score = bool(self._full_score_switch.isChecked())
        opts.no_submit = bool(self._no_submit_switch.isChecked())
        opts.show_prompt = bool(self._show_prompt_switch.isChecked())

    # ------------------------------------------------------------------
    # Course table rendering & filtering
    # ------------------------------------------------------------------

    def _active_courses(self) -> list[dict[str, Any]]:
        if self._course_tab == "over":
            return list(self._controller.over_courses or [])
        return list(self._controller.ongoing_courses or [])

    def _on_tab_changed(self, tab: str) -> None:
        self._course_tab = "over" if tab == "over" else "ongoing"
        self._render_course_table()

    def _on_search_text_changed(self, _text: str = "") -> None:
        self._search_timer.start()

    def _flush_search_filter(self, *_args) -> None:
        if self._search_timer.isActive():
            self._search_timer.stop()
        self._render_course_table()

    def _render_course_table(self) -> None:
        all_indexed = _courses_with_index(self._active_courses())
        all_courses = [c for _, c in all_indexed]
        keyword = self._search_edit.text().strip().lower()
        if keyword:
            filtered_indexed = [
                (idx, c)
                for idx, c in all_indexed
                if keyword in str(c.get("name", "")).lower()
                or keyword in str(idx).lower()
                or keyword in _course_meta_text(c, self._course_tab).lower()
                or keyword in str(c.get("courseid", "")).lower()
            ]
        else:
            filtered_indexed = all_indexed

        self._visible_indexed = filtered_indexed
        self._visible_courses = [c for _, c in filtered_indexed]
        filtered = self._visible_courses
        self._populating_table = True
        try:
            self._table.setRowCount(len(filtered_indexed))
            for row_idx, (idx, course) in enumerate(filtered_indexed):
                name = str(course.get("name") or f"课程 {idx}")
                meta = _course_meta_text(course, self._course_tab)
                key = (self._course_tab, idx)
                checked = bool(self._checked_states.get(key, False))

                # Column 0: CheckBox
                cb_wrap = QWidget(self._table)
                cb_layout = QHBoxLayout(cb_wrap)
                cb_layout.setContentsMargins(0, 0, 0, 0)
                cb_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                cb = CheckBox("", cb_wrap)
                cb.setChecked(checked)
                cb.stateChanged.connect(
                    lambda state, k=key: self._on_course_check_changed(k, state)
                )
                cb_layout.addWidget(cb)
                self._table.setCellWidget(row_idx, 0, cb_wrap)

                # Column 1: index
                idx_item = QTableWidgetItem(str(idx))
                idx_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row_idx, 1, idx_item)

                # Column 2: name
                name_item = QTableWidgetItem(name)
                name_item.setToolTip(name)
                self._table.setItem(row_idx, 2, name_item)

                # Column 3: teacher / class
                meta_item = QTableWidgetItem(meta)
                meta_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row_idx, 3, meta_item)

                # Column 4: detail action
                act_wrap = QWidget(self._table)
                act_layout = QHBoxLayout(act_wrap)
                act_layout.setContentsMargins(4, 2, 4, 2)
                act_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)
                if self._course_tab == "ongoing":
                    detail_btn = PushButton("详情", act_wrap)
                    detail_btn.setFixedSize(72, 28)
                    detail_btn.clicked.connect(
                        lambda _=False, i=idx, n=name: self._open_course_overview(i, n)
                    )
                    act_layout.addWidget(detail_btn)
                else:
                    tag = CaptionLabel("已结束", act_wrap)
                    tag.setStyleSheet(_pill_style("idle"))
                    act_layout.addWidget(tag)
                self._table.setCellWidget(row_idx, 4, act_wrap)
                self._table.setRowHeight(row_idx, 42)
        finally:
            self._populating_table = False

        if not all_courses:
            self._empty_hint_lbl.setText(
                "请先登录账号，或点击「刷新课程」加载课程列表"
                if not self._controller.logged_in
                else "当前分类下暂无课程"
            )
            self._empty_hint_lbl.setVisible(True)
        elif not filtered:
            self._empty_hint_lbl.setText(f"未找到匹配「{self._search_edit.text().strip()}」的课程")
            self._empty_hint_lbl.setVisible(True)
        else:
            self._empty_hint_lbl.setVisible(False)

        self._update_count_label()

    def _on_course_check_changed(self, key: tuple[str, int], state: int) -> None:
        if self._populating_table:
            return
        self._checked_states[key] = state == Qt.CheckState.Checked.value or state == 2
        self._update_count_label()

    def _set_visible_selection(self, selected: bool) -> None:
        for idx, _course in self._visible_indexed:
            self._checked_states[(self._course_tab, idx)] = selected
        self._render_course_table()

    def _update_count_label(self) -> None:
        all_indexed = _courses_with_index(self._active_courses())
        selected_count = sum(
            1
            for idx, _c in all_indexed
            if self._checked_states.get((self._course_tab, idx), False)
        )
        if len(self._visible_indexed) != len(all_indexed):
            self._course_count_lbl.setText(
                f"显示 {len(self._visible_indexed)}/{len(all_indexed)} 门 · 已选 {selected_count} 门"
            )
        else:
            self._course_count_lbl.setText(f"共 {len(all_indexed)} 门 · 已选 {selected_count} 门")

    def _on_table_double_clicked(self, row: int, _col: int) -> None:
        if self._course_tab != "ongoing":
            return
        if 0 <= row < len(self._visible_indexed):
            idx, course = self._visible_indexed[row]
            name = str(course.get("name") or f"课程 {idx}")
            self._open_course_overview(idx, name)

    def _open_course_overview(self, index: int, name: str) -> None:
        if not self._controller.logged_in:
            self._toast("info", "提示", "请先登录账号。")
            return
        dlg = CourseOverviewDialog(self._controller, index, name, parent=self.window())
        self._overview_dialogs.append(dlg)
        dlg.finished.connect(lambda _r, d=dlg: self._remove_dialog_ref(d))
        dlg.show()

    def _remove_dialog_ref(self, dlg: CourseOverviewDialog) -> None:
        if dlg in self._overview_dialogs:
            self._overview_dialogs.remove(dlg)

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------

    def _on_login_or_logout_clicked(self) -> None:
        if self._controller.logged_in:
            ok, msg = self._controller.logout()
            if not ok:
                self._toast("warning", "无法退出", msg)
                return
            self._checked_states.clear()
            self._login_btn.setText("登录")
            self._login_btn.setIcon(FluentIcon.ACCEPT)
            self._login_btn.setEnabled(True)
            self._render_course_table()
            self._toast("info", "已退出登录", msg or "账号会话已清除。")
            return

        username = self._username_edit.text().strip()
        password = self._password_edit.text()
        remember = bool(self._remember_pwd_cb.isChecked())
        use_cookies = bool(self._use_cookies_cb.isChecked())
        if not username and not use_cookies:
            self._toast("warning", "提示", "请输入账号和密码。")
            return

        self.collect_into_config(self._controller.config)
        self._controller.save_config(
            self._controller.config, rebuild_engine=False, emit_signal=False
        )
        self._login_btn.setEnabled(False)
        self._login_btn.setText("登录中…")
        self._controller.login(username, password, remember, use_cookies)

    def _on_refresh_clicked(self) -> None:
        if not self._controller.logged_in:
            self._toast("info", "提示", "请先登录账号。")
            return
        self._refresh_btn.setEnabled(False)
        self._refresh_btn.setText("刷新中…")
        self._controller.refresh_courses()

    def _on_start_clicked(self) -> None:
        if self._controller.task_running:
            self.request_switch_to_monitor.emit()
            return
        if not self._controller.logged_in:
            self._toast("warning", "提示", "请先登录账号并选择课程。")
            return

        mode = MODE_LABEL_TO_KEY.get(self._mode_combo.currentText(), "all")
        tab_needed = "over" if mode == "over_exam" else self._course_tab
        if mode == "over_exam" and self._course_tab != "over":
            self._toast(
                "info",
                "已切换课程分类",
                "已结束课程补考模式需要在「已结束课程」列表中勾选课程。",
            )
            self._course_seg.setCurrentItem("over")
            self._course_tab = "over"
            self._render_course_table()
            return
        if mode != "over_exam" and self._course_tab == "over":
            mode = "over_exam"

        source_courses = (
            self._controller.over_courses
            if tab_needed == "over"
            else self._controller.ongoing_courses
        )
        selected_courses = [
            c
            for idx, c in _courses_with_index(source_courses)
            if self._checked_states.get((tab_needed, idx), False)
        ]
        if not selected_courses:
            self._toast("warning", "提示", "请至少勾选一门课程。")
            return

        self.collect_into_config(self._controller.config)
        self._controller.save_config(
            self._controller.config, rebuild_engine=False, emit_signal=False
        )

        options = {
            "full_score": bool(self._full_score_switch.isChecked()),
            "no_submit": bool(self._no_submit_switch.isChecked()),
            "show_prompt": bool(self._show_prompt_switch.isChecked()),
            "video_speed": VIDEO_SPEED_LABEL_TO_VAL.get(
                self._speed_combo.currentText(), DEFAULT_VIDEO_SPEED
            ),
            "browser_fallback": bool(self._controller.config.task.browser_fallback),
            "browser_show_window": bool(self._controller.config.task.browser_show_window),
            "chapter_id": None,
            "homework_id": None,
            "exam_id": None,
        }
        if self._controller.start_tasks(selected_courses, mode, options):
            self.request_switch_to_monitor.emit()

    # ------------------------------------------------------------------
    # Controller callbacks
    # ------------------------------------------------------------------

    def _on_login_state_changed(self, state: str, badge_text: str) -> None:
        self._set_login_pill(state, badge_text)

    def _on_login_succeeded(self, nickname: str, _ongoing: list, _over: list) -> None:
        self._login_btn.setEnabled(True)
        self._login_btn.setText("退出登录")
        self._login_btn.setIcon(FluentIcon.CLOSE)
        self._render_course_table()
        self._toast(
            "success",
            "登录成功",
            f"欢迎 {nickname}（进行中 {len(self._controller.ongoing_courses)} 门，已结束 {len(self._controller.over_courses)} 门）",
        )

    def _on_login_failed(self, err_msg: str) -> None:
        self._login_btn.setEnabled(True)
        self._login_btn.setText("登录")
        self._login_btn.setIcon(FluentIcon.ACCEPT)
        self._toast("error", "登录失败", err_msg)

    def _on_courses_refreshed(self, _ongoing: list, _over: list) -> None:
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("刷新课程")
        self._render_course_table()
        self._toast(
            "success",
            "课程列表已刷新",
            f"进行中 {len(self._controller.ongoing_courses)} 门，已结束 {len(self._controller.over_courses)} 门",
        )

    def _on_courses_refresh_failed(self, err_msg: str) -> None:
        self._refresh_btn.setEnabled(True)
        self._refresh_btn.setText("刷新课程")
        self._toast("error", "刷新失败", err_msg)

    def _on_task_started(self, _course_count: int) -> None:
        self._start_btn.setText("查看进度")

    def _on_task_finished(self, _stopped: bool) -> None:
        self._start_btn.setText("开始执行")

    def _toast(self, level: str, title: str, content: str) -> None:
        parent = self.window() if self.isVisible() else self
        fn = {
            "success": InfoBar.success,
            "warning": InfoBar.warning,
            "error": InfoBar.error,
        }.get(level, InfoBar.info)
        fn(
            title=title,
            content=content,
            orient=Qt.Orientation.Horizontal,
            isClosable=True,
            position=InfoBarPosition.TOP_RIGHT,
            duration=3500,
            parent=parent,
        )
