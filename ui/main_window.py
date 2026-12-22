"""Main FluentWindow shell with navigation, status badges, and system tray."""

from __future__ import annotations

import time

from PySide6.QtCore import QTimer, Qt
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication, QHBoxLayout, QSystemTrayIcon, QVBoxLayout, QWidget
from qfluentwidgets import (
    Action,
    BodyLabel,
    CaptionLabel,
    FluentIcon as FIF,
    FluentWindow,
    InfoBadge,
    MessageBoxBase,
    NavigationItemPosition,
    NavigationWidget,
    PushButton,
    SubtitleLabel,
    SystemTrayMenu,
    qconfig,
)

from ui.controller import AppController
from ui.theme import (
    apply_app_theme,
    clamp_position_to_screens,
    format_duration,
    get_app_icon,
    install_crisp_fluent_menus,
    parse_geometry,
    safe_int,
)


class _CloseConfirmDialog(MessageBoxBase):
    """Three-action dialog shown when closing while tasks are running."""

    ACTION_CANCEL = 0
    ACTION_TRAY = 1
    ACTION_EXIT = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice = self.ACTION_CANCEL

        self.titleLabel = SubtitleLabel("当前有任务正在执行", self)
        self.contentLabel = BodyLabel(
            "请选择将程序最小化到系统托盘继续在后台运行，还是停止任务并退出。",
            self,
        )
        self.contentLabel.setWordWrap(True)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.contentLabel)

        # Repurpose the built-in button bar into 3 crisp actions
        self.yesButton.setText("最小化到托盘")
        self.cancelButton.setText("取消")

        self.stopExitButton = PushButton("停止任务并退出", self.buttonGroup)
        self.buttonLayout.insertWidget(1, self.stopExitButton, 1)

        self.yesButton.clicked.disconnect()
        self.cancelButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_tray)
        self.stopExitButton.clicked.connect(self._on_exit)
        self.cancelButton.clicked.connect(self._on_cancel)

        self.widget.setMinimumWidth(420)

    def _on_tray(self) -> None:
        self.choice = self.ACTION_TRAY
        self.accept()

    def _on_exit(self) -> None:
        self.choice = self.ACTION_EXIT
        self.accept()

    def _on_cancel(self) -> None:
        self.choice = self.ACTION_CANCEL
        self.reject()


class _StatusFooterWidget(NavigationWidget):
    """Compact status widget pinned to the bottom of the navigation rail."""

    EXPAND_WIDTH = 212

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(isSelectable=False, parent=parent)
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(10, 6, 10, 6)
        self._layout.setSpacing(5)

        row_login = QHBoxLayout()
        row_login.setContentsMargins(0, 0, 0, 0)
        row_login.setSpacing(6)
        self.login_dot = InfoBadge.custom("●", "#6B7280", "#9CA3AF", self)
        self.login_dot.setFixedSize(10, 10)
        self.login_dot.setText("")
        self.login_label = CaptionLabel("未登录", self)
        row_login.addWidget(self.login_dot, 0, Qt.AlignmentFlag.AlignCenter)
        row_login.addWidget(self.login_label, 1)

        row_adapter = QHBoxLayout()
        row_adapter.setContentsMargins(0, 0, 0, 0)
        row_adapter.setSpacing(6)
        self.adapter_dot = InfoBadge.custom("●", "#6B7280", "#9CA3AF", self)
        self.adapter_dot.setFixedSize(10, 10)
        self.adapter_dot.setText("")
        self.adapter_label = CaptionLabel("题库: 检测中", self)
        row_adapter.addWidget(self.adapter_dot, 0, Qt.AlignmentFlag.AlignCenter)
        row_adapter.addWidget(self.adapter_label, 1)

        self._layout.addLayout(row_login)
        self._layout.addLayout(row_adapter)
        self.setFixedSize(40, 44)
        self._apply_compact_state(True)

    def _apply_compact_state(self, isCompacted: bool) -> None:
        self.login_label.setVisible(not isCompacted)
        self.adapter_label.setVisible(not isCompacted)
        if isCompacted:
            self._layout.setContentsMargins(0, 6, 0, 6)
            self.setFixedSize(40, 44)
        else:
            self._layout.setContentsMargins(12, 6, 10, 6)
            self.setFixedSize(self.EXPAND_WIDTH, 48)

    def setCompacted(self, isCompacted: bool) -> None:
        if isCompacted == self.isCompacted:
            return
        self.isCompacted = isCompacted
        self._apply_compact_state(isCompacted)
        self.update()

    def set_login_state(self, state: str, text: str) -> None:
        color_map = {
            "ok": ("#15803D", "#86EFAC"),
            "loading": ("#1D4ED8", "#93C5FD"),
            "error": ("#DC2626", "#FCA5A5"),
            "idle": ("#6B7280", "#9CA3AF"),
        }
        light_c, dark_c = color_map.get(state, color_map["idle"])
        self.login_dot.setCustomBackgroundColor(light_c, dark_c)
        self.login_label.setText(text)
        self.setToolTip(f"{self.login_label.text()}\n{self.adapter_label.text()}")

    def set_adapter_state(self, state: str, text: str) -> None:
        color_map = {
            "ok": ("#15803D", "#86EFAC"),
            "info": ("#1D4ED8", "#93C5FD"),
            "warn": ("#B45309", "#FCD34D"),
            "idle": ("#6B7280", "#9CA3AF"),
        }
        light_c, dark_c = color_map.get(state, color_map["idle"])
        self.adapter_dot.setCustomBackgroundColor(light_c, dark_c)
        self.adapter_label.setText(text)
        self.setToolTip(f"{self.login_label.text()}\n{self.adapter_label.text()}")


class MainWindow(FluentWindow):
    """Primary desktop window hosting Courses, Monitor, and Settings views."""

    def __init__(
        self,
        auto_init_adapter: bool = True,
        skip_save_on_exit: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)

        self.controller = AppController(self)
        self._force_quit = False
        self._cleaned_up = False
        self._auto_init_adapter = bool(auto_init_adapter)
        self._skip_save_on_exit = bool(skip_save_on_exit)
        self._theme_notified_during_apply = False

        apply_app_theme(self.controller.config.ui.appearance_mode or "System")
        install_crisp_fluent_menus()

        self.setWindowTitle("ChaoxingPilot — 超星学习通桌面助手")
        app_icon = get_app_icon()
        if not app_icon.isNull():
            self.setWindowIcon(app_icon)

        # Restore window geometry (clamped to active screens)
        w, h, x, y = parse_geometry(self.controller.config.ui.window_geometry)
        x, y = clamp_position_to_screens(w, h, x, y)
        self.setMinimumSize(960, 640)
        self.resize(w, h)
        if x is not None and y is not None:
            self.move(x, y)

        # Lazy-import views so ui-core and ui-views stay decoupled
        from ui.views.courses_view import CoursesView
        from ui.views.monitor_view import MonitorView
        from ui.views.settings_view import SettingsView

        self.courses_view = CoursesView(self.controller, self)
        self.monitor_view = MonitorView(self.controller, self)
        self.settings_view = SettingsView(self.controller, self)

        self._init_navigation()
        self._init_tray()
        self._connect_signals()

        # Load persisted config into views
        self.courses_view.load_from_config(self.controller.config)
        self.settings_view.load_from_config(self.controller.config)
        self.controller.refresh_tiku_counts()
        self._on_login_state_changed("idle", "未登录")
        self._update_tray_tooltip("就绪")

        if self._auto_init_adapter:
            QTimer.singleShot(250, self.controller.init_local_adapter)

    # ------------------------------------------------------------------
    # Navigation & tray setup
    # ------------------------------------------------------------------

    def _init_navigation(self) -> None:
        self.navigationInterface.setExpandWidth(220)
        self.addSubInterface(self.courses_view, FIF.EDUCATION, "课程与任务")
        self.addSubInterface(self.monitor_view, FIF.SPEED_HIGH, "运行监控")
        self.addSubInterface(
            self.settings_view,
            FIF.SETTING,
            "题库与设置",
            position=NavigationItemPosition.BOTTOM,
        )

        self._status_footer = _StatusFooterWidget(self)
        self.navigationInterface.addWidget(
            routeKey="statusFooter",
            widget=self._status_footer,
            onClick=self._switch_to_settings,
            position=NavigationItemPosition.BOTTOM,
        )

        self.switchTo(self.courses_view)

    def switchTo(self, interface: QWidget) -> None:
        settings_view = getattr(self, "settings_view", None)
        if (
            settings_view is not None
            and self.stackedWidget.currentWidget() is settings_view
            and interface is not settings_view
            and not settings_view.confirm_leave_providers_if_dirty(require_active=False)
        ):
            self.navigationInterface.setCurrentItem(settings_view.objectName())
            return
        super().switchTo(interface)

    def _switch_to_monitor(self) -> None:
        self.switchTo(self.monitor_view)

    def _switch_to_settings(self, *_args) -> None:
        self.switchTo(self.settings_view)

    def _init_tray(self) -> None:
        self._tray = QSystemTrayIcon(self)
        icon = get_app_icon()
        if not icon.isNull():
            self._tray.setIcon(icon)
        else:
            self._tray.setIcon(self.windowIcon())

        self._tray_menu = SystemTrayMenu(parent=self)
        self._act_show = Action(FIF.HOME, "显示主窗口", self)
        self._act_pause = Action(FIF.PAUSE, "暂停任务", self)
        self._act_pause.setEnabled(False)
        self._act_exit = Action(FIF.CLOSE, "退出", self)

        self._act_show.triggered.connect(self.show_and_activate)
        self._act_pause.triggered.connect(self._on_tray_pause_clicked)
        self._act_exit.triggered.connect(self._on_tray_exit_clicked)

        self._tray_menu.addAction(self._act_show)
        self._tray_menu.addAction(self._act_pause)
        self._tray_menu.addSeparator()
        self._tray_menu.addAction(self._act_exit)

        self._tray.setContextMenu(self._tray_menu)
        self._tray.activated.connect(self._on_tray_activated)
        self._tray.messageClicked.connect(self._on_tray_message_clicked)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def _connect_signals(self) -> None:
        self.courses_view.request_switch_to_monitor.connect(self._switch_to_monitor)
        self.settings_view.appearance_changed.connect(self._on_appearance_changed)
        self.settings_view.save_all_requested.connect(self._on_save_all_requested)

        self.controller.login_state_changed.connect(self._on_login_state_changed)
        self.controller.adapter_status_changed.connect(self._on_adapter_status_changed)
        self.controller.task_started.connect(self._on_task_started)
        self.controller.task_paused_changed.connect(self._on_task_paused_changed)
        self.controller.task_stopping.connect(self._on_task_stopping)
        self.controller.task_finished.connect(self._on_task_finished)
        self.controller.chaoxing_event.connect(self._on_chaoxing_event)

        try:
            qconfig.themeChangedFinished.connect(self._on_theme_changed)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Signal handlers
    # ------------------------------------------------------------------

    def _on_theme_changed(self, _theme=None) -> None:
        if self._cleaned_up:
            return
        self._theme_notified_during_apply = True
        self.courses_view.on_theme_changed()
        self.monitor_view.on_theme_changed()
        self.settings_view.on_theme_changed()

    def _on_appearance_changed(self, mode: str) -> None:
        self._theme_notified_during_apply = False
        apply_app_theme(mode)
        self.controller.config.ui.appearance_mode = mode
        if not self._theme_notified_during_apply:
            self._on_theme_changed()

    def _on_save_all_requested(self) -> None:
        self.courses_view.collect_into_config(self.controller.config)
        self.settings_view.collect_into_config(self.controller.config)
        self.controller.save_config(self.controller.config, rebuild_engine=True)

    def _on_login_state_changed(self, state: str, text: str) -> None:
        self._status_footer.set_login_state(state, text)
        self._update_tray_tooltip(text)

    def _on_adapter_status_changed(self, st: dict) -> None:
        if not isinstance(st, dict):
            return
        installed = bool(st.get("installed"))
        running = bool(st.get("running"))
        managed = bool(st.get("managed"))
        if not installed and not running:
            state, text = "idle", "题库: 可选未装"
        elif managed:
            state, text = "ok", "题库: 在线(托管)"
        elif running:
            state, text = "info", "题库: 在线(外部)"
        else:
            state, text = "warn", "题库: 已停止"
        self._status_footer.set_adapter_state(state, text)

    def _on_task_started(self, course_count: int) -> None:
        self._act_pause.setEnabled(True)
        self._act_pause.setIcon(FIF.PAUSE)
        self._act_pause.setText("暂停任务")
        self._update_tray_tooltip(f"运行中（共 {course_count} 门课程）")

    def _on_task_paused_changed(self, paused: bool) -> None:
        if self.controller.is_stopping:
            return
        self._act_pause.setIcon(FIF.PLAY if paused else FIF.PAUSE)
        self._act_pause.setText("继续任务" if paused else "暂停任务")
        self._update_tray_tooltip("已暂停" if paused else "运行中")

    def _on_task_stopping(self) -> None:
        self._act_pause.setEnabled(False)
        self._update_tray_tooltip("正在停止任务…")

    def _notify_task_finished(self, stopped: bool) -> None:
        if stopped or self._cleaned_up or self._force_quit:
            return
        if not bool(self.controller.config.ui.notify_on_finish):
            return
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        if not self._tray.supportsMessages():
            return

        summary = self.controller.last_task_summary
        total = safe_int(summary.get("total_courses"), 0)
        done = safe_int(summary.get("completed_courses"), 0)
        elapsed = format_duration(summary.get("elapsed_sec") or 0)
        err = str(summary.get("error_message") or "").strip()

        if err:
            if len(err) > 100:
                err = err[:97] + "…"
            title = "ChaoxingPilot — 任务执行异常"
            prefix = f"已完成 {done}/{total} 门课程，" if total > 0 else ""
            body = f"{prefix}异常中断：{err}"
            icon = QSystemTrayIcon.MessageIcon.Warning
        else:
            title = "ChaoxingPilot — 任务已完成"
            if total > 0:
                body = f"已完成 {done}/{total} 门课程，用时 {elapsed}。点击查看运行监控。"
            else:
                body = "全部任务已执行完毕，点击查看运行监控。"
            icon = QSystemTrayIcon.MessageIcon.Information

        try:
            if not self._tray.isVisible():
                self._tray.show()
            self._tray.showMessage(title, body, icon, 6000)
        except Exception:
            pass

    def _on_task_finished(self, stopped: bool) -> None:
        self._act_pause.setEnabled(False)
        self._act_pause.setIcon(FIF.PAUSE)
        self._act_pause.setText("暂停任务")
        summary = self.controller.last_task_summary
        err = str(summary.get("error_message") or "").strip()
        if stopped:
            self._update_tray_tooltip("任务已停止")
        elif err:
            self._update_tray_tooltip("任务异常中断")
        else:
            self._update_tray_tooltip("全部任务已完成")
        self._notify_task_finished(stopped)

    def _on_chaoxing_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        kind = str(event.get("kind") or "")
        if kind == "progress":
            done = safe_int(event.get("done"), 0)
            total = safe_int(event.get("total"), 0)
            pct = (done / total * 100.0) if total > 0 else 0.0
            state = "已暂停" if self.controller.is_paused else "运行中"
            self._update_tray_tooltip(f"{state} {done}/{total} ({pct:.0f}%)")
        elif kind == "status":
            txt = str(event.get("text") or "").strip()
            if txt:
                self._update_tray_tooltip(txt)

    def _update_tray_tooltip(self, detail: str) -> None:
        self._tray.setToolTip(f"ChaoxingPilot\n{detail}")

    def _on_tray_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.show_and_activate()

    def _on_tray_message_clicked(self) -> None:
        self.show_and_activate()
        if self.stackedWidget.currentWidget() is self.monitor_view:
            return
        if (
            self.stackedWidget.currentWidget() is self.settings_view
            and self.settings_view.has_unsaved_providers_changes()
        ):
            return
        self.switchTo(self.monitor_view)

    def _on_tray_pause_clicked(self) -> None:
        if self.controller.task_running and not self.controller.is_stopping:
            self.controller.toggle_pause()

    def _on_tray_exit_clicked(self) -> None:
        if self.controller.task_running:
            self.show_and_activate()
            self.close()
            return
        self._force_quit = True
        self.close()

    # ------------------------------------------------------------------
    # Window lifecycle
    # ------------------------------------------------------------------

    def show_and_activate(self) -> None:
        """Restore window from minimized/hidden/tray state and focus it."""
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.setWindowState(
            (self.windowState() & ~Qt.WindowState.WindowMinimized) | Qt.WindowState.WindowActive
        )
        self.raise_()
        self.activateWindow()

    def _perform_cleanup(self) -> None:
        if self._cleaned_up:
            return
        self._cleaned_up = True

        try:
            geom = self.normalGeometry() if self.isMaximized() or self.isMinimized() else self.geometry()
            self.controller.config.ui.window_geometry = (
                f"{geom.width()}x{geom.height()}+{geom.x()}+{geom.y()}"
            )
        except Exception:
            pass

        if not self._skip_save_on_exit:
            try:
                self.courses_view.collect_into_config(self.controller.config)
                self.settings_view.collect_into_config(self.controller.config)
                self.controller.save_config(self.controller.config, rebuild_engine=False)
            except Exception:
                pass

        try:
            qconfig.themeChangedFinished.disconnect(self._on_theme_changed)
        except Exception:
            pass

        try:
            if hasattr(self, "_onThemeChangedFinished"):
                qconfig.themeChangedFinished.disconnect(self._onThemeChangedFinished)
        except Exception:
            pass

        try:
            for dlg in list(getattr(self.courses_view, "_overview_dialogs", [])):
                try:
                    dlg.close()
                except Exception:
                    pass
        except Exception:
            pass

        try:
            nav = getattr(self, "navigationInterface", None)
            panel = getattr(nav, "panel", None) if nav is not None else None
            if panel is not None and hasattr(panel, "items"):
                for key in list(panel.items.keys()):
                    try:
                        nav.removeWidget(key)
                    except Exception:
                        pass
        except Exception:
            pass

        try:
            if getattr(self, "windowEffect", None) is not None:
                # Break the MainWindow <-> WindowsWindowEffect cycle while keeping
                # self.windowEffect alive for nativeEvent() during window.close().
                self.windowEffect.window = None
        except Exception:
            pass

        try:
            self.monitor_view.stop_timers()
        except Exception:
            pass

        try:
            self._tray.hide()
        except Exception:
            pass

        try:
            self.controller.shutdown()
        except Exception:
            pass

    def closeEvent(self, event: QCloseEvent) -> None:
        if not self._force_quit and self.controller.task_running:
            dlg = _CloseConfirmDialog(self)
            accepted = dlg.exec()
            if not accepted or dlg.choice == _CloseConfirmDialog.ACTION_CANCEL:
                event.ignore()
                return
            if dlg.choice == _CloseConfirmDialog.ACTION_TRAY:
                event.ignore()
                self.hide()
                if QSystemTrayIcon.isSystemTrayAvailable():
                    self._tray.showMessage(
                        "ChaoxingPilot",
                        "程序已最小化到系统托盘，任务继续在后台运行。",
                        QSystemTrayIcon.MessageIcon.Information,
                        2500,
                    )
                return
            # ACTION_EXIT
            self._force_quit = True
            self.controller.stop_tasks()
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                if self.controller.wait_task_stopped(timeout=0.05):
                    break
                QApplication.processEvents()

        self._perform_cleanup()
        event.accept()
        QApplication.quit()
