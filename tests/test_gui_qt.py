# -*- coding: utf-8 -*-
"""Offscreen PySide6 + PySide6-Fluent-Widgets GUI tests."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

# Must be set before Qt application initialization
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("CHAOXING_NO_CRASH_DIALOG", "1")

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import app_paths  # noqa: E402
from config_manager import AppConfig, LlmModelConfig  # noqa: E402

try:
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QCloseEvent, QFont, QIcon
    from PySide6.QtWidgets import (
        QApplication,
        QCheckBox,
        QLineEdit,
        QPlainTextEdit,
        QStackedWidget,
        QSystemTrayIcon,
        QTableWidget,
        QWidget,
    )
    from qfluentwidgets import (
        ComboBox,
        EditableComboBox,
        LineEditMenu,
        MessageBox,
        MessageBoxBase,
        Pivot,
        ProgressBar,
        PushButton,
        SearchLineEdit,
        SegmentedWidget,
        SmoothScrollArea,
        SwitchButton,
        TableWidget,
    )
    from qfluentwidgets.components.widgets.combo_box import ComboBoxMenu

    _QT_AVAILABLE = True
    _QT_IMPORT_ERROR: Exception | None = None
except Exception as exc:  # pragma: no cover
    _QT_AVAILABLE = False
    _QT_IMPORT_ERROR = exc


def _get_app() -> "QApplication":
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    return app


def _process_events(app: "QApplication", rounds: int = 4) -> None:
    for _ in range(rounds):
        app.processEvents()


class _CaptureExceptHook:
    """Record uncaught exceptions raised inside Qt slots/event handlers."""

    def __init__(self) -> None:
        self.exceptions: list[tuple] = []
        self._orig = None

    def __enter__(self) -> "_CaptureExceptHook":
        self._orig = sys.excepthook
        self.exceptions.clear()

        def _hook(exc_type, exc_value, exc_tb):
            self.exceptions.append((exc_type, exc_value, exc_tb))

        sys.excepthook = _hook
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        sys.excepthook = self._orig


def _patch_app_paths(tmp_dir: Path):
    """Redirect all portable paths into ``tmp_dir`` so tests never touch real files."""
    cfg_path = tmp_dir / "config.json"
    cookies_path = tmp_dir / "cookies.json"
    logs_dir = tmp_dir / "logs"
    data_dir = tmp_dir / "data"
    cache_path = data_dir / "answer_cache.json"
    pending_path = data_dir / "pending_sync.jsonl"
    browser_profile = data_dir / "browser_profile"
    edge_log = logs_dir / "edge_fallback.log"
    adapter_dir = tmp_dir / "tikuAdapter"
    adapter_exe = adapter_dir / "tikuAdapter.exe"
    adapter_db = adapter_dir / "tiku.db"
    adapter_log = logs_dir / "tikuAdapter.log"

    logs_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)
    adapter_dir.mkdir(parents=True, exist_ok=True)

    return mock.patch.multiple(
        app_paths,
        get_app_dir=lambda: tmp_dir,
        get_config_path=lambda: cfg_path,
        get_cookies_path=lambda: cookies_path,
        get_logs_dir=lambda: logs_dir,
        get_data_dir=lambda: data_dir,
        get_cache_path=lambda: cache_path,
        get_pending_sync_path=lambda: pending_path,
        get_browser_profile_dir=lambda: browser_profile,
        get_edge_log_path=lambda: edge_log,
        get_adapter_dir=lambda: adapter_dir,
        get_adapter_exe_path=lambda: adapter_exe,
        get_adapter_db_path=lambda: adapter_db,
        get_adapter_log_path=lambda: adapter_log,
    )


def _sample_courses() -> tuple[list[dict], list[dict]]:
    ongoing = [
        {"index": 1, "name": "高等数学（上）", "teacher": "张老师", "class_name": "计科2401", "courseid": "101"},
        {"index": 2, "name": "大学英语听说", "teacher": "李老师", "class_name": "计科2401", "courseid": "102"},
        {"index": 3, "name": "计算机组成原理", "teacher": "王老师", "class_name": "软工2402", "courseid": "103"},
    ]
    over = [
        {"index": 1, "name": "近代史纲要（已结课）", "teacher": "赵老师", "class_name": "通识A班", "courseid": "201"},
    ]
    return ongoing, over


def _find_table_checkbox(table: "QTableWidget", row: int) -> "QCheckBox | None":
    cell_widget = table.cellWidget(row, 0)
    if cell_widget is None:
        return None
    if isinstance(cell_widget, QCheckBox):
        return cell_widget
    return cell_widget.findChild(QCheckBox)


@unittest.skipUnless(_QT_AVAILABLE, f"Qt/Fluent widgets unavailable: {_QT_IMPORT_ERROR}")
class TestThemeHelpers(unittest.TestCase):
    def test_theme_helpers(self) -> None:
        _get_app()
        from ui import theme

        self.assertEqual(theme.video_speed_to_label(1.5), "1.5x（推荐）")
        self.assertEqual(theme.video_speed_to_label(1.0), "1.0x（稳妥）")
        self.assertEqual(theme.video_speed_to_label(2.0), "2.0x（极速）")
        self.assertEqual(theme.video_speed_to_label(9.9), "2.0x（极速）")
        self.assertEqual(theme.video_speed_to_label(0.1), "1.0x（稳妥）")

        self.assertEqual(theme.format_duration(0), "00:00")
        self.assertEqual(theme.format_duration(65), "01:05")
        self.assertEqual(theme.format_duration(3661), "01:01:01")
        self.assertEqual(theme.format_duration(-10), "00:00")

        self.assertEqual(theme.normalize_level("WARNING"), "warn")
        self.assertEqual(theme.normalize_level("warn"), "warn")
        self.assertEqual(theme.normalize_level("error"), "error")
        self.assertEqual(theme.normalize_level("ok"), "ok")
        self.assertEqual(theme.normalize_level("success"), "ok")
        self.assertEqual(theme.normalize_level("cache"), "cache")
        self.assertEqual(theme.normalize_level("info"), "info")

        self.assertAlmostEqual(theme.safe_float("1.75", 1.0), 1.75)
        self.assertAlmostEqual(theme.safe_float("bad", 2.5), 2.5)
        self.assertAlmostEqual(theme.safe_float("", 3.0), 3.0)

        self.assertEqual(theme.parse_geometry("1200x800+10+20"), (1200, 800, 10, 20))
        self.assertEqual(theme.parse_geometry("1120x740"), (1120, 740, None, None))
        w, h, _, _ = theme.parse_geometry("invalid")
        self.assertGreater(w, 0)
        self.assertGreater(h, 0)

        ico_path = theme.get_resource_path("assets/app.ico")
        self.assertTrue(str(ico_path).endswith("assets" + os.sep + "app.ico") or str(ico_path).endswith("assets/app.ico"))
        icon = theme.get_app_icon()
        self.assertIsInstance(icon, QIcon)
        if ico_path.is_file():
            self.assertFalse(icon.isNull())

    def test_register_app_fonts_loads_misans(self) -> None:
        app = _get_app()
        from ui import theme

        families = theme.register_app_fonts(app)
        self.assertIsInstance(families, list)
        self.assertIn("MiSans", families)
        self.assertEqual(families[0], "MiSans")
        self.assertTrue(
            theme.get_resource_path("assets/fonts/MiSans-Regular.ttf").is_file(),
            "MiSans-Regular.ttf missing",
        )
        self.assertTrue(
            theme.get_resource_path("assets/fonts/MiSans-Medium.ttf").is_file(),
            "MiSans-Medium.ttf missing",
        )

    def test_install_app_translators_and_line_edit_menu(self) -> None:
        app = _get_app()
        from ui import theme

        theme.register_app_fonts(app)
        translators = theme.install_app_translators(app)
        self.assertIsInstance(translators, list)
        self.assertTrue(len(translators) >= 1)
        self.assertTrue(hasattr(app, "_chx_translators"))

        edit = QLineEdit()
        menu = LineEditMenu(edit)
        try:
            menu.createActions()
            self.assertEqual(
                [a.text() for a in menu.action_list],
                ["剪切", "复制", "粘贴", "撤回", "全选"],
            )
            self.assertIsNone(menu.view.graphicsEffect())
            self.assertEqual(menu.itemHeight, 34)
            self.assertEqual(
                menu.view.font().hintingPreference(),
                QFont.HintingPreference.PreferFullHinting,
            )
        finally:
            menu.close()
            menu.deleteLater()
            edit.deleteLater()
            _process_events(app)


@unittest.skipUnless(_QT_AVAILABLE, f"Qt/Fluent widgets unavailable: {_QT_IMPORT_ERROR}")
class TestGuiEntryHelpers(unittest.TestCase):
    def test_ensure_stdio_streams_and_write_startup_error(self) -> None:
        import gui

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            with _patch_app_paths(td_path):
                with mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None):
                    gui.ensure_stdio_streams()
                    self.assertIsNotNone(sys.stdout)
                    self.assertIsNotNone(sys.stderr)
                    sys.stdout.write("ok\n")
                    sys.stderr.write("ok\n")
                    out_s, err_s = sys.stdout, sys.stderr
                    out_s.close()
                    if err_s is not out_s:
                        err_s.close()

                try:
                    raise RuntimeError("boom-startup-test")
                except RuntimeError as exc:
                    err_path = gui.write_startup_error(exc)

                self.assertTrue(err_path.is_file())
                self.assertEqual(err_path.parent, td_path / "logs")
                text = err_path.read_text(encoding="utf-8")
                self.assertIn("RuntimeError: boom-startup-test", text)


@unittest.skipUnless(_QT_AVAILABLE, f"Qt/Fluent widgets unavailable: {_QT_IMPORT_ERROR}")
class TestControllerAndViews(unittest.TestCase):
    def setUp(self) -> None:
        self.app = _get_app()
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self._tmp.name)
        self._patcher = _patch_app_paths(self.tmp_dir)
        self._patcher.start()

        from ui.controller import AppController

        self.controller = AppController()

    def tearDown(self) -> None:
        try:
            self.controller.shutdown()
        finally:
            self._patcher.stop()
            self._tmp.cleanup()

    def test_controller_initial_state_config_pause_logout(self) -> None:
        self.assertFalse(self.controller.logged_in)
        self.assertEqual(self.controller.nickname, "")
        self.assertFalse(self.controller.task_running)
        self.assertFalse(self.controller.is_paused)
        self.assertFalse(self.controller._pause_event.is_set())

        # Verify pause_event semantics: set() == paused, clear() == running
        self.controller._task_running = True
        self.assertTrue(self.controller.toggle_pause())
        self.assertTrue(self.controller.is_paused)
        self.assertTrue(self.controller._pause_event.is_set())
        self.assertFalse(self.controller.toggle_pause())
        self.assertFalse(self.controller.is_paused)
        self.assertFalse(self.controller._pause_event.is_set())
        self.controller._task_running = False

        cfg = AppConfig()
        cfg.account.username = "13800001111"
        cfg.task.video_speed = 1.75
        cfg.tiku.providers = ["AI", "TikuAdapter"]
        cfg.tiku.adapter_auto_start = False
        self.controller.save_config(cfg, rebuild_engine=False)
        self.assertTrue((self.tmp_dir / "config.json").is_file())

        from config_manager import ConfigManager

        loaded = ConfigManager.load(self.tmp_dir / "config.json")
        self.assertEqual(loaded.account.username, "13800001111")
        self.assertAlmostEqual(loaded.task.video_speed, 1.75)
        self.assertEqual(loaded.tiku.providers, ["AI", "TikuAdapter"])

        # Logout clears runtime session state
        self.controller._logged_in = True
        self.controller._nickname = "测试同学"
        self.controller.ongoing_courses = [{"index": 1, "name": "Test"}]
        ok, msg = self.controller.logout()
        self.assertTrue(ok, msg)
        self.assertFalse(self.controller.logged_in)
        self.assertEqual(self.controller.nickname, "")
        self.assertEqual(self.controller.ongoing_courses, [])
        self.assertEqual(self.controller.over_courses, [])

    def test_main_window_navigation_tray_and_close(self) -> None:
        from ui.main_window import MainWindow

        win = MainWindow(auto_init_adapter=False)
        try:
            self.assertIsNotNone(win.findChild(QWidget, "coursesView"))
            self.assertIsNotNone(win.findChild(QWidget, "monitorView"))
            self.assertIsNotNone(win.findChild(QWidget, "settingsView"))

            tray = getattr(win, "_tray", None) or win.findChild(QSystemTrayIcon)
            self.assertIsNotNone(tray, "Expected QSystemTrayIcon to be initialized")

            # Crisp Fluent SystemTrayMenu checks
            from PySide6.QtGui import QFont
            from qfluentwidgets import SystemTrayMenu

            self.assertIsInstance(win._tray_menu, SystemTrayMenu)
            self.assertIsNone(win._tray_menu.view.graphicsEffect())
            self.assertEqual(win._tray_menu.itemHeight, 34)
            self.assertEqual(
                win._tray_menu.view.font().hintingPreference(),
                QFont.HintingPreference.PreferFullHinting,
            )

            # Task lifecycle updates tray action state & text
            win._on_task_started(2)
            self.assertTrue(win._act_pause.isEnabled())
            self.assertEqual(win._act_pause.text(), "暂停任务")
            win._on_task_paused_changed(True)
            self.assertEqual(win._act_pause.text(), "继续任务")
            win._on_task_paused_changed(False)
            self.assertEqual(win._act_pause.text(), "暂停任务")
            win._on_task_finished(False)
            self.assertFalse(win._act_pause.isEnabled())
            self.assertEqual(win._act_pause.text(), "暂停任务")

            # Idle close -> accepted cleanly without modal dialog
            idle_event = QCloseEvent()
            win.closeEvent(idle_event)
            self.assertTrue(idle_event.isAccepted())
        finally:
            win.deleteLater()
            _process_events(self.app)

    def test_main_window_close_while_running_prompts_dialog(self) -> None:
        from ui.main_window import MainWindow

        win = MainWindow(auto_init_adapter=False)
        try:
            win.controller._task_running = True
            with mock.patch.object(MessageBoxBase, "exec", return_value=False) as mbb_exec:
                running_event = QCloseEvent()
                win.closeEvent(running_event)
                self.assertTrue(mbb_exec.called, "Closing while task_running should show a confirmation dialog")
                self.assertFalse(running_event.isAccepted())
            win.controller._task_running = False
            win.monitor_view.stop_timers()
        finally:
            if hasattr(win, "_tray") and win._tray is not None:
                win._tray.hide()
            win.controller.shutdown()
            win.deleteLater()
            _process_events(self.app)

    def test_courses_view_filter_preserves_checks_and_defaults(self) -> None:
        from ui.views.courses_view import CoursesView

        view = CoursesView(self.controller)
        try:
            self.assertEqual(view.objectName(), "coursesView")

            # Optional target ID row must be removed
            self.assertFalse(hasattr(view, "_chapter_id_edit"))
            self.assertFalse(hasattr(view, "_homework_id_edit"))
            self.assertFalse(hasattr(view, "_exam_id_edit"))

            # Smooth scroll enabled on course table
            ftable = view.findChild(TableWidget)
            self.assertIsNotNone(ftable, "Expected Fluent TableWidget in CoursesView")
            self.assertTrue(ftable.scrollDelagate.useAni)

            # Crisp fluent ComboBoxMenu patched in place (no QGraphicsEffect blur)
            from ui import theme

            theme.register_app_fonts(self.app)
            self.assertEqual(
                view._password_edit.contextMenuPolicy(),
                Qt.ContextMenuPolicy.DefaultContextMenu,
            )

            with _CaptureExceptHook() as cap:
                view._mode_combo._toggleComboMenu()
                _process_events(self.app)
                drop_menu = view._mode_combo.dropMenu
                try:
                    self.assertIsNotNone(drop_menu)
                    self.assertIs(type(drop_menu), ComboBoxMenu)
                    self.assertTrue(drop_menu.isVisible())
                    self.assertIsNone(drop_menu.view.graphicsEffect())
                    self.assertEqual(drop_menu.itemHeight, 36)
                    self.assertEqual(
                        drop_menu.view.font().hintingPreference(),
                        QFont.HintingPreference.PreferFullHinting,
                    )
                finally:
                    if drop_menu is not None:
                        drop_menu.close()
                    view._mode_combo._closeComboMenu()
                    _process_events(self.app)
            self.assertEqual(cap.exceptions, [], f"Slot exception in _mode_combo._toggleComboMenu(): {cap.exceptions}")

            # Speed dropdown default must be 1.5x（推荐）
            speed_combo = getattr(view, "speed_combo", None)
            if speed_combo is None:
                combos = view.findChildren(ComboBox)
                speed_combo = next((c for c in combos if "1.5x（推荐）" in [c.itemText(i) for i in range(c.count())]), None)
            self.assertIsNotNone(speed_combo, "Expected video speed ComboBox")
            self.assertEqual(speed_combo.currentText(), "1.5x（推荐）")

            # Populate courses via controller signal
            ongoing, over = _sample_courses()
            self.controller.ongoing_courses = ongoing
            self.controller.over_courses = over
            self.controller.courses_refreshed.emit(ongoing, over)
            _process_events(self.app)

            table = view.findChild(QTableWidget)
            self.assertIsNotNone(table)
            self.assertEqual(table.rowCount(), 3)

            # Check row 0 (高等数学)
            cb0 = _find_table_checkbox(table, 0)
            self.assertIsNotNone(cb0)
            cb0.setChecked(True)
            _process_events(self.app)

            # Filter to "英语" -> only 1 row shown (flush debounced search timer)
            search = view.findChild(SearchLineEdit)
            self.assertIsNotNone(search)
            search.setText("英语")
            view._flush_search_filter()
            _process_events(self.app)
            self.assertEqual(table.rowCount(), 1)
            cb_eng = _find_table_checkbox(table, 0)
            self.assertIsNotNone(cb_eng)
            self.assertFalse(cb_eng.isChecked())

            # Clear filter -> 高等数学 remains checked
            search.setText("")
            view._flush_search_filter()
            _process_events(self.app)
            self.assertEqual(table.rowCount(), 3)
            cb0_after = _find_table_checkbox(table, 0)
            self.assertIsNotNone(cb0_after)
            self.assertTrue(cb0_after.isChecked())

            # Switching mode to over_exam and clicking start auto-switches course tab to 已结束课程
            self.controller._logged_in = True
            mode_combo = view._mode_combo
            for idx in range(mode_combo.count()):
                if "补考" in mode_combo.itemText(idx):
                    mode_combo.setCurrentIndex(idx)
                    break
            with mock.patch.object(view, "_toast"):
                view._on_start_clicked()
            _process_events(self.app)
            self.assertEqual(table.rowCount(), 1)
            self.assertIn("近代史", table.item(0, 2).text())
        finally:
            view.deleteLater()
            _process_events(self.app)

    def test_monitor_view_events_flush_dedup_and_stop_timers(self) -> None:
        from ui.views.monitor_view import MonitorView

        view = MonitorView(self.controller)
        try:
            self.assertEqual(view.objectName(), "monitorView")

            self.controller.chaoxing_event.emit({"kind": "status", "text": "正在执行章节任务"})
            self.controller.chaoxing_event.emit({"kind": "chapter", "id": "1.2", "name": "函数的极限"})
            self.controller.chaoxing_event.emit({"kind": "progress", "done": 3, "total": 10})
            self.controller.chaoxing_event.emit({
                "kind": "video_progress",
                "title": "微积分导论",
                "played": 65,
                "total": 180,
                "speed": 1.5,
                "mode": "protocol",
            })
            self.controller.chaoxing_event.emit({
                "kind": "tiku_cache",
                "question": "中国的首都是哪里？",
                "source": "AI:deepseek",
                "synced": True,
                "queued": False,
            })
            _process_events(self.app)

            all_text = " ".join(
                lbl.text() for lbl in view.findChildren(QWidget) if hasattr(lbl, "text") and callable(lbl.text)
            )
            self.assertIn("函数的极限", all_text)
            self.assertIn("3 / 10", all_text)
            self.assertIn("1.5x", all_text)
            self.assertIn("01:05 / 03:00", all_text)

            # Edge fallback suffix
            self.controller.chaoxing_event.emit({
                "kind": "video_progress",
                "title": "微积分导论",
                "played": 70,
                "total": 180,
                "speed": 1.0,
                "mode": "edge",
            })
            _process_events(self.app)
            all_text_edge = " ".join(
                lbl.text() for lbl in view.findChildren(QWidget) if hasattr(lbl, "text") and callable(lbl.text)
            )
            self.assertIn("Edge", all_text_edge)
            self.assertIn("1.0x", all_text_edge)

            # Log flush & dedup
            self.controller.log_received.emit("info", "重复日志行", True)
            self.controller.log_received.emit("info", "重复日志行", True)
            self.controller.log_received.emit("ok", "唯一成功日志", False)
            view._flush_log_queue()
            _process_events(self.app)
            log_edit = view.findChild(QPlainTextEdit)
            self.assertIsNotNone(log_edit)
            log_text = log_edit.toPlainText()
            self.assertEqual(log_text.count("重复日志行"), 1)
            self.assertIn("唯一成功日志", log_text)
            self.assertIn("中国的首都是哪里", log_text)

            view.stop_timers()
        finally:
            view.deleteLater()
            _process_events(self.app)

    def test_settings_view_roundtrip_llm_providers_and_no_removed_features(self) -> None:
        from ui.views.settings_view import SettingsView

        view = SettingsView(self.controller)
        try:
            self.assertEqual(view.objectName(), "settingsView")

            pivot = view.findChild(Pivot)
            stack = view.findChild(QStackedWidget)
            self.assertIsNotNone(pivot)
            self.assertIsNotNone(stack)
            self.assertEqual(stack.count(), 3)

            # Roundtrip load_from_config / collect_into_config
            cfg = AppConfig()
            cfg.ui.appearance_mode = "Dark"
            cfg.task.browser_fallback = False
            cfg.task.browser_show_window = True
            cfg.tiku.adapter_save_mode = "both"
            cfg.tiku.adapter_username = "custom_admin"
            cfg.tiku.providers = ["TikuGo", "TikuAdapter", "AI"]
            cfg.tiku.llm_models = [
                LlmModelConfig(name="Model-A", model="m-a", url="https://a.test/v1", key="ka", enabled=True, min_interval=0.5),
                LlmModelConfig(name="Model-B", model="m-b", url="https://b.test/v1", key="kb", enabled=False, min_interval=2.0),
            ]
            view.load_from_config(cfg)
            _process_events(self.app)

            out = AppConfig()
            view.collect_into_config(out)
            self.assertEqual(out.ui.appearance_mode, "Dark")
            self.assertFalse(out.task.browser_fallback)
            self.assertTrue(out.task.browser_show_window)
            self.assertEqual(out.tiku.adapter_save_mode, "both")
            self.assertEqual(out.tiku.adapter_username, "custom_admin")
            self.assertEqual(out.tiku.providers, ["TikuGo", "TikuAdapter", "AI"])
            self.assertEqual(len(out.tiku.llm_models), 2)
            self.assertEqual(out.tiku.llm_models[0].name, "Model-A")
            self.assertEqual(out.tiku.llm_models[1].model, "m-b")
            self.assertFalse(out.tiku.llm_models[1].enabled)

            # LLM add/remove row via helper or button (and keeps updates enabled)
            if hasattr(view, "_add_llm_row"):
                view._add_llm_row()
                host = view._providers_scroll.widget()
                self.assertTrue(host.updatesEnabled())
                out_add = AppConfig()
                view.collect_into_config(out_add)
                self.assertEqual(len(out_add.tiku.llm_models), 3)
                if hasattr(view, "_remove_llm_row"):
                    view._remove_llm_row(view._llm_rows[-1])
                    self.assertTrue(host.updatesEnabled())
                    out_rm = AppConfig()
                    view.collect_into_config(out_rm)
                    self.assertEqual(len(out_rm.tiku.llm_models), 2)

            # Provider reorder via helper
            if hasattr(view, "_move_provider"):
                view._move_provider(1, -1)
                out_move = AppConfig()
                view.collect_into_config(out_move)
                self.assertEqual(out_move.tiku.providers[0], "TikuAdapter")

            # SiliconFlow shortcut card hidden, while config values roundtrip safely
            self.assertTrue(view._sf_card.isHidden())
            sf_cfg = AppConfig()
            sf_cfg.tiku.siliconflow_key = "sk-sf-keep"
            sf_cfg.tiku.siliconflow_model = "Qwen/Qwen2.5-7B-Instruct"
            sf_cfg.tiku.siliconflow_endpoint = "https://api.siliconflow.cn/v1/chat/completions"
            view.load_from_config(sf_cfg)
            sf_out = AppConfig()
            view.collect_into_config(sf_out)
            self.assertEqual(sf_out.tiku.siliconflow_key, "sk-sf-keep")
            self.assertEqual(sf_out.tiku.siliconflow_model, "Qwen/Qwen2.5-7B-Instruct")
            self.assertEqual(
                sf_out.tiku.siliconflow_endpoint,
                "https://api.siliconflow.cn/v1/chat/completions",
            )

            # All PasswordLineEdit widgets must allow default context menu
            from ui import theme

            theme.register_app_fonts(self.app)
            for pw_name in ("_adapter_save_token_edit", "_adapter_password_edit", "_sf_key_edit"):
                pw_edit = getattr(view, pw_name)
                self.assertEqual(
                    pw_edit.contextMenuPolicy(),
                    Qt.ContextMenuPolicy.DefaultContextMenu,
                    f"{pw_name} missing DefaultContextMenu",
                )

            # Uses SmoothScrollArea across tabs
            smooth_scrolls = view.findChildren(SmoothScrollArea)
            self.assertGreaterEqual(len(smooth_scrolls), 3)

            # LLM row & SiliconFlow have EditableComboBox + fetch/test buttons + inline status updates
            self.assertGreaterEqual(len(view._llm_rows), 1)
            row0 = view._llm_rows[0]
            self.assertEqual(
                row0.key_edit.contextMenuPolicy(),
                Qt.ContextMenuPolicy.DefaultContextMenu,
                "row0.key_edit missing DefaultContextMenu",
            )
            self.assertIsInstance(row0.model_edit, EditableComboBox)
            self.assertIsInstance(view._sf_model_edit, EditableComboBox)

            all_btn_texts = [
                b.text() for b in view.findChildren(PushButton)
            ]
            self.assertGreaterEqual(all_btn_texts.count("获取模型"), 2)
            self.assertGreaterEqual(all_btn_texts.count("测试"), 2)

            # Emit llm_models_fetched for row0 and siliconflow
            self.controller.llm_models_fetched.emit(
                row0.row_id,
                {
                    "ok": True,
                    "models": ["gpt-4o-mini", "deepseek-chat"],
                    "endpoint": "https://a.test/v1/models",
                    "message": "获取到 2 个模型",
                },
            )
            self.controller.llm_test_finished.emit(
                "siliconflow",
                {
                    "ok": True,
                    "status": "hit",
                    "elapsed_ms": 321,
                    "answer": "A (北京)",
                    "raw": '{"Answer":["北京"]}',
                    "message": "可用 (321ms) · 答案: A (北京)",
                },
            )
            _process_events(self.app)
            self.assertIn("gpt-4o-mini", [row0.model_edit.itemText(i) for i in range(row0.model_edit.count())])
            self.assertIn("deepseek-chat", [row0.model_edit.itemText(i) for i in range(row0.model_edit.count())])

            # Real interaction test: click EditableComboBox dropButton to open dropMenu
            with _CaptureExceptHook() as cap:
                row0.model_edit.dropButton.click()
                _process_events(self.app)
                llm_menu = row0.model_edit.dropMenu
                try:
                    self.assertIsNotNone(llm_menu)
                    self.assertIs(type(llm_menu), ComboBoxMenu)
                    self.assertTrue(llm_menu.isVisible())
                    self.assertIsNone(llm_menu.view.graphicsEffect())
                    self.assertEqual(llm_menu.itemHeight, 36)
                    self.assertEqual(
                        llm_menu.view.font().hintingPreference(),
                        QFont.HintingPreference.PreferFullHinting,
                    )
                finally:
                    if llm_menu is not None:
                        llm_menu.close()
                    row0.model_edit._closeComboMenu()
                    _process_events(self.app)
            self.assertEqual(cap.exceptions, [], f"Slot exception in dropButton.click(): {cap.exceptions}")
            all_text = " ".join(
                w.text() for w in view.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
            )
            self.assertIn("2 个模型", all_text)
            self.assertIn("321ms", all_text)

            # Verify open_dashboard button forwards live form credentials and handles async completion
            view._adapter_url_edit.setText("http://127.0.0.1:8060/adapter-service/search")
            view._adapter_username_edit.setText("live_user")
            view._adapter_password_edit.setText("live_pass")
            with mock.patch.object(self.controller, "open_adapter_dashboard") as mock_open:
                view._on_open_dashboard_clicked()
                mock_open.assert_called_once_with(
                    "http://127.0.0.1:8060/adapter-service/search",
                    username="live_user",
                    password="live_pass",
                )
            self.assertFalse(view._btn_open_dashboard.isEnabled())
            self.controller.dashboard_opened.emit(
                {
                    "ok": True,
                    "auto_login": True,
                    "url": "http://127.0.0.1:8060",
                    "message": "已自动登录并打开 TikuAdapter Web 后台：http://127.0.0.1:8060",
                }
            )
            _process_events(self.app)
            self.assertTrue(view._btn_open_dashboard.isEnabled())
            self.assertIn("已自动登录并打开", view._adapter_banner.text())

            # Verify zero stale references to removed features across all UI sources
            ui_dir = APP_ROOT / "ui"
            for py_file in ui_dir.rglob("*.py"):
                content = py_file.read_text(encoding="utf-8")
                self.assertNotIn("错题报告", content, str(py_file))
                self.assertNotIn("考试答题日志", content, str(py_file))
                self.assertNotIn("save_log", content, str(py_file))
        finally:
            view.deleteLater()
            _process_events(self.app)

    def test_course_overview_dialog_states(self) -> None:
        from ui.dialogs.course_overview_dialog import CourseOverviewDialog

        with mock.patch.object(self.controller, "fetch_course_overview", return_value=7):
            dlg = CourseOverviewDialog(self.controller, 1, "高等数学（上）")
        try:
            self.assertGreaterEqual(len(dlg.findChildren(SmoothScrollArea)), 1)
            # Error state
            dlg.show_error("网络超时")
            _process_events(self.app)
            err_text = " ".join(
                w.text() for w in dlg.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
            )
            self.assertIn("网络超时", err_text)

            # Populated state (aligned with chaoxing.fetch_course_overview contract)
            dlg.populate({
                "course_name": "高等数学（上）",
                "pts_done": 1,
                "pts_all": 3,
                "chapters": [
                    {"id": "101", "name": "1.1 映射与函数", "status": "done", "pending_count": 0},
                    {"id": "102", "name": "1.2 数列的极限", "status": "pending", "pending_count": 2},
                    {"id": "103", "name": "1.3 函数的极限", "status": "locked", "pending_count": 1},
                ],
                "works": [{"title": "第一章作业", "status": "未提交"}],
                "exams": [{"title": "期中考试", "status": "待参加"}],
            })
            _process_events(self.app)
            pop_text = " ".join(
                w.text() for w in dlg.findChildren(QWidget) if hasattr(w, "text") and callable(w.text)
            )
            tables_text = []
            for tbl in dlg.findChildren(QTableWidget):
                for r in range(tbl.rowCount()):
                    for c in range(tbl.columnCount()):
                        item = tbl.item(r, c)
                        if item:
                            tables_text.append(item.text())
            combined = pop_text + " " + " ".join(tables_text)
            self.assertIn("已完成", combined)
            self.assertIn("未完成", combined)
            self.assertIn("待解锁", combined)
            self.assertIn("第一章作业", combined)
            self.assertIn("期中考试", combined)
        finally:
            dlg.deleteLater()
            _process_events(self.app)

    def test_settings_scroll_no_jump_on_button_disable_and_smooth_sync(self) -> None:
        from PySide6.QtWidgets import QToolButton
        from ui.main_window import MainWindow

        win = MainWindow(auto_init_adapter=False)
        try:
            win.resize(1125, 747)
            win.show()
            win.activateWindow()
            win.switchTo(win.settings_view)
            view = win.settings_view
            win_ctrl = view._controller

            cfg = AppConfig()
            cfg.tiku.providers = ["TikuGo", "TikuAdapter", "AI", "TikuYanxi", "TikuLike", "SiliconFlow"]
            cfg.tiku.llm_models = [
                LlmModelConfig(
                    name="Model-1",
                    model="m-1",
                    url="https://example.test/v1",
                    key="sk-test",
                    enabled=True,
                    min_interval=1.0,
                ),
            ]
            view.load_from_config(cfg)
            # Switch to providers tab and rebuild provider list so TikuGo sits after LLM rows in focus chain
            view._pivot.setCurrentItem("providers")
            view._stack.setCurrentWidget(view._providers_scroll)
            _process_events(self.app)
            view._render_provider_list()
            _process_events(self.app)

            scroll = view._providers_scroll
            vb = scroll.verticalScrollBar()
            sb = scroll.delegate.vScrollBar
            self.assertGreater(vb.maximum(), 240)

            # 1. Scroll to middle and click Test button while focused
            sb.scrollTo(240, useAni=False)
            _process_events(self.app)
            self.assertEqual(vb.value(), 240)
            self.assertEqual(sb._SmoothScrollBar__value, 240)

            row = view._llm_rows[0]
            row.test_btn.setFocus(Qt.FocusReason.MouseFocusReason)
            _process_events(self.app)
            self.assertTrue(row.test_btn.hasFocus())

            with mock.patch.object(win_ctrl, "test_single_llm"):
                view._on_llm_test_clicked(row)
            _process_events(self.app)

            self.assertFalse(row.test_btn.isEnabled())
            self.assertEqual(vb.value(), 240)
            self.assertEqual(sb._SmoothScrollBar__value, 240)
            fw = self.app.focusWidget()
            self.assertFalse(
                fw is not None and "TikuGo" in getattr(fw, "text", lambda: "")(),
                "Focus unexpectedly jumped to TikuGo checkbox after disabling test button",
            )

            # 2. Repeat for Fetch button while focused
            row.fetch_btn.setFocus(Qt.FocusReason.MouseFocusReason)
            _process_events(self.app)
            with mock.patch.object(win_ctrl, "fetch_llm_models"):
                view._on_llm_fetch_clicked(row)
            _process_events(self.app)

            self.assertFalse(row.fetch_btn.isEnabled())
            self.assertEqual(vb.value(), 240)
            self.assertEqual(sb._SmoothScrollBar__value, 240)

            # 3. Remove focused LLM row without jumping scroll position
            view._add_llm_row(None)
            _process_events(self.app)
            row2 = view._llm_rows[-1]
            del_btns = row2.card.findChildren(QToolButton)
            self.assertTrue(del_btns)
            sb.scrollTo(240, useAni=False)
            _process_events(self.app)
            del_btns[-1].setFocus(Qt.FocusReason.MouseFocusReason)
            _process_events(self.app)
            view._remove_llm_row(row2)
            _process_events(self.app)
            self.assertEqual(vb.value(), 240)
            self.assertEqual(sb._SmoothScrollBar__value, 240)

            # 4. External native scrollbar change stays synced with SmoothScrollBar
            vb.setValue(80)
            _process_events(self.app)
            self.assertEqual(sb._SmoothScrollBar__value, 80)
            sb.scrollValue(60, useAni=False)
            _process_events(self.app)
            self.assertEqual(vb.value(), 140)
        finally:
            if hasattr(win, "monitor_view"):
                win.monitor_view.stop_timers()
            if hasattr(win, "controller"):
                win.controller.shutdown()
            if hasattr(win, "_tray") and win._tray is not None:
                win._tray.hide()
            win.deleteLater()
            _process_events(self.app)

    def test_batch1_gui_regressions(self) -> None:
        import math
        import re
        from ui import theme
        from ui.views.settings_view import SettingsView

        # safe_float rejects NaN / inf / -inf
        self.assertEqual(theme.safe_float("nan", 0.25), 0.25)
        self.assertEqual(theme.safe_float("inf", 1.5), 1.5)
        self.assertEqual(theme.safe_float("-inf", 2.0), 2.0)
        self.assertAlmostEqual(theme.safe_float("0.75", 0.0), 0.75)

        view = SettingsView(self.controller)
        try:
            # _collect_temp_tiku_config uses a deepcopy and does not mutate controller.config or UI
            orig_url = self.controller.config.tiku.adapter_url
            view._adapter_url_edit.setText("http://127.0.0.1:9999/unsaved")
            view._cover_rate_edit.setText("nan")
            view._delay_edit.setText("inf")
            view._go_interval_edit.setText("-inf")
            with mock.patch.object(self.controller, "test_connection") as m_tc:
                view._on_test_conn_clicked()
                m_tc.assert_called_once()
                temp_cfg = m_tc.call_args[0][0]
            self.assertEqual(temp_cfg.adapter_url, "http://127.0.0.1:9999/unsaved")
            self.assertEqual(self.controller.config.tiku.adapter_url, orig_url)
            self.assertEqual(view._cover_rate_edit.text(), "nan")
            self.assertTrue(math.isfinite(temp_cfg.cover_rate))
            self.assertEqual(temp_cfg.cover_rate, 0.0)
            self.assertEqual(temp_cfg.delay, 0.5)
            self.assertEqual(temp_cfg.go_min_interval, 1.0)

            # Empty adapter_password stays empty across load/collect roundtrip
            pw_cfg = AppConfig()
            pw_cfg.tiku.adapter_password = ""
            view.load_from_config(pw_cfg)
            self.assertEqual(view._adapter_password_edit.text(), "")
            pw_out = AppConfig()
            view.collect_into_config(pw_out)
            self.assertEqual(pw_out.tiku.adapter_password, "")

            # sync_pending_queue does not replace controller.tiku_engine
            fake_cx = mock.MagicMock()
            old_engine = self.controller.tiku_engine
            fake_cx.tiku_engine = old_engine
            self.controller._cx = fake_cx
            done_events: list[bool] = []
            self.controller.sync_pending_finished.connect(lambda ok, _r, _e: done_events.append(ok))
            with mock.patch("ui.controller.TikuEngine") as m_eng:
                temp_eng = mock.MagicMock()
                temp_eng.sync_pending_queue.return_value = {"total": 1, "synced": 1, "failed": 0}
                m_eng.return_value = temp_eng
                self.controller.sync_pending_queue(AppConfig().tiku)
                deadline = 200
                while not done_events and deadline > 0:
                    _process_events(self.app, 2)
                    import time
                    time.sleep(0.01)
                    deadline -= 1
            self.assertEqual(done_events, [True])
            self.assertIs(self.controller.tiku_engine, old_engine)
            self.assertIs(fake_cx.tiku_engine, old_engine)
            self.controller._cx = None

            # settings_saved renders single timestamp and single error prefix
            self.controller.save_config(self.controller.config, rebuild_engine=False)
            _process_events(self.app)
            ok_text = view._save_status_lbl.text()
            self.assertEqual(len(re.findall(r"（\d{2}:\d{2}:\d{2}）", ok_text)), 1, ok_text)

            with mock.patch("ui.controller.ConfigManager.save", side_effect=OSError("disk full")):
                self.controller.save_config(self.controller.config, rebuild_engine=False)
            _process_events(self.app)
            err_text = view._save_status_lbl.text()
            self.assertEqual(err_text.count("保存失败："), 1, err_text)
            self.assertIn("disk full", err_text)
        finally:
            view.deleteLater()
            _process_events(self.app)

    def test_batch2_controller_lifecycle_and_gui_regressions(self) -> None:
        import threading
        import time
        import uuid
        import gui
        from ui.main_window import MainWindow, _CloseConfirmDialog
        from ui.views.monitor_view import MonitorView

        # 1. Double login spawns only 1 thread & logout cancels stale login
        gate = threading.Event()
        started: list[str] = []

        class _FakeCX:
            def __init__(self, *a, **kw):
                started.append(threading.current_thread().name)
                self.tiku_engine = None

            def login_or_restore(self, use_cookies=True):
                gate.wait(1.0)
                return "StaleUser"

            def fetch_courses_structured(self):
                return [{"index": 1, "name": "StaleCourse"}]

            def fetch_over_courses_structured(self):
                return []

        with mock.patch("ui.controller.ChaoXing", _FakeCX):
            self.controller.login("u1", "p1", False, False)
            self.controller.login("u2", "p2", False, False)
            time.sleep(0.04)
            self.assertEqual(len(started), 1)
            ok_lo, _ = self.controller.logout()
            self.assertTrue(ok_lo)
            gate.set()
            time.sleep(0.12)
            _process_events(self.app)
        self.assertFalse(self.controller.logged_in)
        self.assertEqual(self.controller.nickname, "")
        self.assertEqual(self.controller.ongoing_courses, [])

        # 2. refresh_courses completing after logout does not repopulate courses
        rf_gate = threading.Event()

        class _FakeCXRefresh:
            def fetch_courses_structured(self):
                rf_gate.wait(1.0)
                return [{"index": 9, "name": "Ghost"}]

            def fetch_over_courses_structured(self):
                return [{"index": 8, "name": "GhostOver"}]

        self.controller._cx = _FakeCXRefresh()
        self.controller._logged_in = True
        self.controller.refresh_courses()
        time.sleep(0.03)
        self.controller.logout()
        rf_gate.set()
        time.sleep(0.12)
        _process_events(self.app)
        self.assertFalse(self.controller.logged_in)
        self.assertEqual(self.controller.ongoing_courses, [])
        self.assertEqual(self.controller.over_courses, [])

        # 3. pause after stop is rejected & MonitorView disables pause button
        mv = MonitorView(self.controller)
        try:
            self.controller._task_running = True
            self.controller._stop_event.clear()
            self.controller._pause_event.clear()
            mv._on_task_started(1)
            mv._on_stop_clicked()
            _process_events(self.app)
            self.assertFalse(mv._pause_btn.isEnabled())
            self.assertEqual(mv._run_state_badge.text(), "正在停止")
            self.assertFalse(self.controller.toggle_pause())
            self.assertFalse(self.controller._pause_event.is_set())
            self.assertEqual(mv._run_state_badge.text(), "正在停止")
            self.controller._task_running = False
            self.controller._stop_event.clear()
        finally:
            mv.stop_timers()
            mv.deleteLater()
            _process_events(self.app)

        # 4. shutdown waits for in-flight adapter start thread before calling stop
        from ui.controller import AppController

        c2 = AppController()
        events: list[str] = []
        start_gate = threading.Event()

        def _slow_start(_url):
            start_gate.wait(0.25)
            events.append("start_finished")
            return True, "started"

        def _spy_stop():
            events.append("stop_called")
            return True, "stopped"

        c2.config.tiku.adapter_auto_stop = True
        with mock.patch.object(c2.adapter_mgr, "start", side_effect=_slow_start), \
             mock.patch.object(c2.adapter_mgr, "stop", side_effect=_spy_stop), \
             mock.patch.object(c2.adapter_mgr, "status", return_value={"installed": True, "running": True, "managed": True}):
            c2.start_adapter("http://127.0.0.1:8060/adapter-service/search")
            time.sleep(0.03)
            threading.Timer(0.08, start_gate.set).start()
            c2.shutdown()
        self.assertEqual(events[0], "start_finished")
        self.assertIn("stop_called", events[1:])

        # 5. MainWindow close ACTION_EXIT waits for task worker & skip_save_on_exit skips config.json
        cfg_file = self.tmp_dir / "config.json"
        if cfg_file.exists():
            cfg_file.unlink()
        win = MainWindow(auto_init_adapter=False, skip_save_on_exit=True)
        try:
            worker_done = threading.Event()
            shutdown_after_worker: list[bool] = []

            def _fake_run(*a, **kw):
                while not win.controller._stop_event.is_set():
                    time.sleep(0.01)
                time.sleep(0.08)
                worker_done.set()

            fake_cx = mock.MagicMock()
            fake_cx.run_course_task.side_effect = _fake_run
            win.controller._cx = fake_cx
            win.controller._logged_in = True
            win.controller.start_tasks([{"index": 1, "name": "C1"}], "all")
            time.sleep(0.02)
            self.assertTrue(win._act_pause.isEnabled())

            orig_shutdown = win.controller.shutdown

            def _spy_shutdown():
                shutdown_after_worker.append(worker_done.is_set())
                orig_shutdown()

            orig_init = _CloseConfirmDialog.__init__

            def _exit_init(dlg_self, parent=None):
                orig_init(dlg_self, parent)
                dlg_self.choice = _CloseConfirmDialog.ACTION_EXIT

            with mock.patch.object(win.controller, "shutdown", side_effect=_spy_shutdown), \
                 mock.patch.object(MessageBoxBase, "exec", return_value=True), \
                 mock.patch.object(_CloseConfirmDialog, "__init__", _exit_init), \
                 mock.patch.object(QApplication, "quit"):
                win.closeEvent(QCloseEvent())
            self.assertTrue(worker_done.is_set())
            self.assertEqual(shutdown_after_worker, [True])
            self.assertFalse(win._act_pause.isEnabled())
            self.assertFalse((self.tmp_dir / "config.json").exists())
        finally:
            if hasattr(win, "_tray") and win._tray is not None:
                win._tray.hide()
            win.deleteLater()
            _process_events(self.app)

        # 6. Win32 single-instance mutex and runtime error appending
        if sys.platform.startswith("win"):
            mname = f"ChaoxingPilot_Test_{uuid.uuid4().hex[:10]}"
            h1 = gui._acquire_single_instance_mutex(mname)
            try:
                self.assertTrue(h1 and h1 != 0)
                h2 = gui._acquire_single_instance_mutex(mname)
                self.assertEqual(h2, 0)
            finally:
                gui._release_single_instance_mutex(h1)

        try:
            raise ValueError("runtime-hook-test")
        except ValueError as exc:
            err_log = gui.append_runtime_error("unit-test", type(exc), exc, exc.__traceback__)
        self.assertTrue(err_log.is_file())
        self.assertIn("runtime-hook-test", err_log.read_text(encoding="utf-8"))

    def test_batch3_theme_gc_ids_and_robustness(self) -> None:
        import gc
        import weakref
        from PySide6.QtGui import QFontDatabase
        from qfluentwidgets import BodyLabel
        from ui import theme
        from ui.dialogs.course_overview_dialog import CourseOverviewDialog
        from ui.main_window import MainWindow
        from ui.views.courses_view import CoursesView
        from ui.views.monitor_view import MonitorView
        from ui.views.settings_view import SettingsView

        # 1. register_app_fonts is idempotent after first load
        theme.register_app_fonts(self.app)
        with mock.patch.object(QFontDatabase, "addApplicationFont", return_value=-1) as m_add:
            theme.register_app_fonts(self.app)
            theme.register_app_fonts(self.app)
            self.assertEqual(m_add.call_count, 0)

        # 2. clamp_position_to_screens keeps off-screen windows visible
        cx, cy = theme.clamp_position_to_screens(1000, 700, 9999, 9999)
        self.assertIsNotNone(cx)
        self.assertLess(cx, 9999)
        self.assertLess(cy, 9999)

        # 3. MainWindow theme switch updates all 3 views once (no semantic color wipeout) & GC clean
        win = MainWindow(auto_init_adapter=False, skip_save_on_exit=True)
        win._on_appearance_changed("Light")
        _process_events(self.app)
        win.courses_view._set_login_pill("ok", "已登录")
        win.settings_view._set_adapter_action_banner("ok", "ok banner")
        win.settings_view._add_llm_row(None)
        win.settings_view.collect_into_config(win.controller.config)
        win.settings_view._on_settings_saved(True, "已保存")
        win.settings_view._set_row_status(win.settings_view._llm_rows[0], "ok", "ok row")

        with mock.patch.object(win.monitor_view, "on_theme_changed", wraps=win.monitor_view.on_theme_changed) as m_mon, \
             mock.patch.object(win.courses_view, "on_theme_changed", wraps=win.courses_view.on_theme_changed) as m_crs, \
             mock.patch.object(win.settings_view, "on_theme_changed", wraps=win.settings_view.on_theme_changed) as m_set:
            win._on_appearance_changed("Dark")
            _process_events(self.app)
            self.assertEqual(m_mon.call_count, 1)
            self.assertEqual(m_crs.call_count, 1)
            self.assertEqual(m_set.call_count, 1)

        self.assertIn("#14532D", win.courses_view._login_badge.styleSheet())
        self.assertIn("#14532D", win.settings_view._adapter_banner.styleSheet())
        self.assertIn("#86EFAC", win.settings_view._save_status_lbl.styleSheet())
        self.assertIn("#86EFAC", win.settings_view._llm_rows[0].status_lbl.styleSheet())

        # Weakref GC check after close + deleteLater
        from PySide6.QtCore import QEvent

        wref = weakref.ref(win)
        win._force_quit = True
        with mock.patch.object(QApplication, "quit"):
            win.closeEvent(QCloseEvent())
        self.assertIsNotNone(getattr(win, "windowEffect", None))
        self.assertTrue(callable(getattr(win.windowEffect, "removeBorderAccentColor", None)))
        win.deleteLater()
        del win
        self.app.sendPostedEvents(None, int(QEvent.Type.DeferredDelete))
        _process_events(self.app, 10)
        gc.collect()
        self.assertIsNone(wref(), f"MainWindow leaked; referrers={gc.get_referrers(wref()) if wref() else []}")

        # 4. fetch_course_overview uses unique monotonic request_id
        self.controller._cx = None
        r1 = self.controller.fetch_course_overview(1)
        r2 = self.controller.fetch_course_overview(1)
        self.assertNotEqual(r1, r2)
        self.assertEqual(r2, r1 + 1)

        # 5. Malformed chaoxing_event and CourseOverviewDialog.populate do not raise
        mv = MonitorView(self.controller)
        try:
            with _CaptureExceptHook() as cap:
                self.controller.chaoxing_event.emit({"kind": "progress", "done": "abc", "total": "10"})
                self.controller.chaoxing_event.emit({"kind": "video_progress", "title": "v", "played": "bad", "total": "10"})
                _process_events(self.app)
            self.assertEqual(cap.exceptions, [])

            # Log queue bounded + cross-channel dedup + repeated same-channel warnings kept
            mv.stop_timers()
            mv._clear_logs()
            for i in range(theme.MAX_LOG_LINES + 500):
                self.controller.log_received.emit("info", f"flood-{i}", False)
            _process_events(self.app)
            self.assertLessEqual(len(mv._log_queue), theme.MAX_LOG_LINES)

            mv._clear_logs()
            self.controller._on_app_log("info", "2026-12-22 10:59:00 [INFO] 登录成功")
            self.controller._emit_log("info", "登录成功", deduplicate=True)
            mv._flush_log_queue()
            self.assertEqual(mv._log_edit.toPlainText().count("登录成功"), 1)

            mv._clear_logs()
            self.controller._emit_log("warn", "重试中...", deduplicate=True)
            self.controller._emit_log("warn", "重试中...", deduplicate=True)
            mv._flush_log_queue()
            self.assertEqual(mv._log_edit.toPlainText().count("重试中..."), 2)

            # _filter_combo has wheel guard
            self.assertTrue(mv._filter_combo.property("_wheel_filter_installed"))
        finally:
            mv.stop_timers()
            mv.deleteLater()
            _process_events(self.app)

        with mock.patch.object(self.controller, "fetch_course_overview", return_value=77):
            dlg = CourseOverviewDialog(self.controller, 1, "Robust")
        try:
            dlg.populate({"pts_done": "abc", "pts_all": "xyz", "chapters": "oops"})
            dlg.populate(None)  # type: ignore[arg-type]
            dlg.populate(["bad"])  # type: ignore[arg-type]
            self.assertEqual(len(dlg._chapters_container.findChildren(BodyLabel)), 0)
        finally:
            dlg.close()
            dlg.deleteLater()
            _process_events(self.app)

        # 6. CoursesView missing index consistency, over tab preserves mode combo, False start no switch
        cv = CoursesView(self.controller)
        try:
            self.controller._logged_in = True
            self.controller.ongoing_courses = [{"name": "NoIdxCourse"}]
            cv._render_course_table()
            _process_events(self.app)
            cb0 = _find_table_checkbox(cv._table, 0)
            self.assertIsNotNone(cb0)
            cb0.setChecked(True)
            _process_events(self.app)
            self.assertIn("已选 1 门", cv._course_count_lbl.text())

            switched: list[bool] = []
            cv.request_switch_to_monitor.connect(lambda: switched.append(True))
            with mock.patch.object(self.controller, "start_tasks", return_value=False) as m_st:
                cv._on_start_clicked()
                self.assertTrue(m_st.called)
            self.assertEqual(switched, [])

            self.controller.over_courses = [{"index": 1, "name": "OverC"}]
            cv._course_tab = "over"
            cv._checked_states = {("over", 1): True}
            cv._mode_combo.setCurrentText(theme.MODE_KEY_TO_LABEL["all"])
            with mock.patch.object(self.controller, "start_tasks", return_value=True) as m_st2:
                cv._on_start_clicked()
                self.assertEqual(m_st2.call_args[0][1], "over_exam")
            self.assertEqual(cv._mode_combo.currentText(), theme.MODE_KEY_TO_LABEL["all"])
            self.assertEqual(self.controller.config.task.mode, "all")
        finally:
            cv.deleteLater()
            _process_events(self.app)

        # 7. SettingsView initial adapter buttons disabled before status callback
        sv = SettingsView(self.controller)
        try:
            self.assertFalse(sv._btn_adapter_start.isEnabled())
            self.assertFalse(sv._btn_adapter_stop.isEnabled())
        finally:
            sv.deleteLater()
            _process_events(self.app)

    def test_lite_neutral_labels_and_adapter_install_wiring(self) -> None:
        from ui.main_window import MainWindow

        win = MainWindow(auto_init_adapter=False)
        try:
            # Neutral label in MainWindow footer when adapter is not installed
            win._on_adapter_status_changed({"installed": False, "running": False, "managed": False})
            self.assertIn("可选未装", win._status_footer.adapter_label.text())

            sv = win.settings_view
            sv._apply_adapter_status({"installed": False, "running": False, "managed": False, "detail": "可选"})
            self.assertIn("可选未装", sv._adapter_service_badge.text())
            self.assertTrue(sv._btn_import_adapter.isEnabled())
            self.assertTrue(sv._btn_download_adapter.isEnabled())

            # Simulate download button start -> cancel -> finish flow without hitting network
            with mock.patch.object(win.controller, "download_adapter_online", return_value=True) as m_dl, \
                 mock.patch.object(win.controller, "cancel_adapter_download") as m_cancel:
                sv._adapter_mirror_edit.setText("https://mirror.example.com/")
                sv._on_download_adapter_clicked()
                self.assertTrue(m_dl.called)
                self.assertEqual(sv._btn_download_adapter.text(), "取消下载")
                self.assertFalse(sv._adapter_download_bar.isHidden())
                sv._on_adapter_install_progress(512 * 1024, 1024 * 1024, "正在下载…")
                self.assertEqual(sv._adapter_download_bar.value(), 50)
                sv._on_download_adapter_clicked()
                self.assertTrue(m_cancel.called)
                sv._on_adapter_install_finished(
                    False,
                    "已取消下载",
                    {"installed": False, "running": False, "managed": False, "detail": "可选"},
                )
                self.assertEqual(sv._btn_download_adapter.text(), "在线下载安装")
                self.assertTrue(sv._adapter_download_bar.isHidden())
                self.assertTrue(sv._btn_import_adapter.isEnabled())
        finally:
            win.close()
            win.deleteLater()
            _process_events(self.app)


    def test_default_tikugo_first_and_example_config(self) -> None:
        import json
        from pathlib import Path
        from config_manager import SUPPORTED_PROVIDERS, TikuConfig
        from ui.theme import DEFAULT_PROVIDERS, PROVIDER_LABELS

        self.assertEqual(SUPPORTED_PROVIDERS[0], "TikuGo")
        self.assertEqual(DEFAULT_PROVIDERS[0], "TikuGo")
        self.assertEqual(TikuConfig().providers, ["TikuGo", "TikuAdapter", "AI"])
        self.assertIn("免费", PROVIDER_LABELS["TikuGo"])

        example_path = Path(__file__).resolve().parent.parent / "config.example.json"
        example_data = json.loads(example_path.read_text(encoding="utf-8-sig"))
        self.assertEqual(example_data["tiku"]["providers"], ["TikuGo", "TikuAdapter", "AI"])

    def test_unsaved_providers_guard_and_navigation(self) -> None:
        from ui.main_window import MainWindow
        from ui.views.settings_view import _UnsavedProvidersDialog

        win = MainWindow(auto_init_adapter=False, skip_save_on_exit=True)
        try:
            sv = win.settings_view
            ctrl = win.controller

            cfg = AppConfig()
            cfg.tiku.llm_models = [
                LlmModelConfig(
                    name="Model-1",
                    model="m-1",
                    url="https://example.test/v1",
                    key="sk-orig",
                    enabled=True,
                    min_interval=1.0,
                )
            ]
            ctrl.config = cfg
            sv.load_from_config(cfg)
            win.switchTo(sv)
            sv._pivot.setCurrentItem("providers")
            sv._stack.setCurrentWidget(sv._page_providers)
            _process_events(self.app)

            # 1. Clean immediately after load_from_config
            self.assertFalse(sv.has_unsaved_providers_changes())
            self.assertEqual(sv._save_btn.text(), "保存全部设置")

            # 2. Editing LLM API key marks dirty and highlights bottom save bar
            row0 = sv._llm_rows[0]
            row0.key_edit.setText("sk-modified")
            _process_events(self.app)
            self.assertTrue(sv.has_unsaved_providers_changes())
            self.assertEqual(sv._save_btn.text(), "保存全部设置 *")
            self.assertEqual(sv._save_status_kind, "warn")
            self.assertIn("未保存", sv._save_status_lbl.text())

            # 3. Revert back to original clears dirty state automatically
            row0.key_edit.setText("sk-orig")
            _process_events(self.app)
            self.assertFalse(sv.has_unsaved_providers_changes())
            self.assertEqual(sv._save_btn.text(), "保存全部设置")

            # 4. Add/remove LLM row marks dirty / reverts clean
            sv._add_llm_row(None)
            _process_events(self.app)
            self.assertTrue(sv.has_unsaved_providers_changes())
            sv._remove_llm_row(sv._llm_rows[-1])
            _process_events(self.app)
            self.assertFalse(sv.has_unsaved_providers_changes())

            # 5. Toggle / reorder provider marks dirty
            sv._move_provider(0, 1)
            _process_events(self.app)
            self.assertTrue(sv.has_unsaved_providers_changes())
            sv._move_provider(1, -1)
            _process_events(self.app)
            self.assertFalse(sv.has_unsaved_providers_changes())

            sv._on_provider_toggled("TikuGo", 0)
            _process_events(self.app)
            self.assertTrue(sv.has_unsaved_providers_changes())
            sv._on_provider_toggled("TikuGo", 2)
            _process_events(self.app)
            self.assertFalse(sv.has_unsaved_providers_changes())

            # 6. Dirty state + single LLM test success appends reminder; silent save keeps warning
            row0.key_edit.setText("sk-new-unsaved")
            _process_events(self.app)
            sv._on_llm_test_finished(
                row0.row_id,
                {"ok": True, "elapsed_ms": 120, "answer": "A", "message": "ok"},
            )
            _process_events(self.app)
            self.assertIn("保存全部设置", row0.status_lbl.text())

            with mock.patch("ui.controller.ConfigManager.save"):
                ctrl.save_config(ctrl.config, rebuild_engine=False, emit_signal=False)
            _process_events(self.app)
            self.assertEqual(sv._save_status_kind, "warn")
            self.assertEqual(sv._save_btn.text(), "保存全部设置 *")

            # 7. Pivot leave: STAY blocks & restores pivot selection
            with mock.patch.object(
                sv, "_prompt_unsaved_providers_dialog", return_value=_UnsavedProvidersDialog.ACTION_STAY
            ):
                sv._on_pivot_clicked("adapter")
                _process_events(self.app)
            self.assertIs(sv._stack.currentWidget(), sv._page_providers)
            self.assertEqual(sv._pivot.currentRouteKey(), "providers")

            # 8. MainWindow.switchTo: STAY blocks & keeps settings active
            with mock.patch.object(
                sv, "_prompt_unsaved_providers_dialog", return_value=_UnsavedProvidersDialog.ACTION_STAY
            ):
                win.switchTo(win.courses_view)
                _process_events(self.app)
            self.assertIs(win.stackedWidget.currentWidget(), sv)

            # 9. LEAVE allows navigation while keeping unsaved draft intact
            with mock.patch.object(
                sv, "_prompt_unsaved_providers_dialog", return_value=_UnsavedProvidersDialog.ACTION_LEAVE
            ):
                win.switchTo(win.courses_view)
                _process_events(self.app)
            self.assertIs(win.stackedWidget.currentWidget(), win.courses_view)
            self.assertEqual(sv._llm_rows[0].key_edit.text(), "sk-new-unsaved")
            self.assertTrue(sv.has_unsaved_providers_changes())

            # 10. Switch back; SAVE failure blocks navigation
            win.switchTo(sv)
            _process_events(self.app)
            with mock.patch.object(
                sv, "_prompt_unsaved_providers_dialog", return_value=_UnsavedProvidersDialog.ACTION_SAVE
            ), mock.patch("ui.controller.ConfigManager.save", side_effect=OSError("boom")):
                sv._on_pivot_clicked("general")
                _process_events(self.app)
            self.assertIs(sv._stack.currentWidget(), sv._page_providers)
            self.assertTrue(sv.has_unsaved_providers_changes())

            # 11. SAVE success persists config, clears dirty state, and allows navigation
            with mock.patch.object(
                sv, "_prompt_unsaved_providers_dialog", return_value=_UnsavedProvidersDialog.ACTION_SAVE
            ), mock.patch("ui.controller.ConfigManager.save"):
                win.switchTo(win.monitor_view)
                _process_events(self.app)
            self.assertIs(win.stackedWidget.currentWidget(), win.monitor_view)
            self.assertFalse(sv.has_unsaved_providers_changes())
            self.assertEqual(ctrl.config.tiku.llm_models[0].key, "sk-new-unsaved")
            self.assertEqual(sv._save_btn.text(), "保存全部设置")
        finally:
            win.close()
            win.deleteLater()
            _process_events(self.app)


    def test_task_finish_system_notification_and_settings_switch(self) -> None:
        import json
        from pathlib import Path
        from ui.main_window import MainWindow

        # 1. Config default, legacy missing field fallback, and config.example.json
        self.assertTrue(AppConfig().ui.notify_on_finish)
        self.assertTrue(AppConfig.from_dict({"ui": {}}).ui.notify_on_finish)
        self.assertFalse(AppConfig.from_dict({"ui": {"notify_on_finish": False}}).ui.notify_on_finish)
        example_path = Path(__file__).resolve().parent.parent / "config.example.json"
        example_data = json.loads(example_path.read_text(encoding="utf-8-sig"))
        self.assertTrue(example_data["ui"]["notify_on_finish"])

        win = MainWindow(auto_init_adapter=False, skip_save_on_exit=True)
        try:
            sv = win.settings_view
            ctrl = win.controller

            # 2. SettingsView switch load/collect & live toggle sync
            cfg = AppConfig()
            cfg.ui.notify_on_finish = False
            ctrl.config = cfg
            sv.load_from_config(cfg)
            self.assertFalse(sv._notify_on_finish_sw.isChecked())

            sv._notify_on_finish_sw.setChecked(True)
            _process_events(self.app)
            self.assertTrue(ctrl.config.ui.notify_on_finish)

            out = AppConfig()
            sv.collect_into_config(out)
            self.assertTrue(out.ui.notify_on_finish)

            # 3. Normal completion sends Information notification with count & duration
            with mock.patch.object(QSystemTrayIcon, "isSystemTrayAvailable", return_value=True), \
                 mock.patch.object(win._tray, "supportsMessages", return_value=True), \
                 mock.patch.object(win._tray, "isVisible", return_value=True), \
                 mock.patch.object(win._tray, "showMessage") as m_msg:
                ctrl._last_task_summary = {
                    "total_courses": 3,
                    "completed_courses": 3,
                    "elapsed_sec": 754.0,
                    "error_message": "",
                    "stopped": False,
                }
                win._on_task_finished(False)
                m_msg.assert_called_once()
                title, body, icon, timeout_ms = m_msg.call_args[0]
                self.assertIn("已完成", title)
                self.assertIn("3/3", body)
                self.assertIn("12:34", body)
                self.assertEqual(icon, QSystemTrayIcon.MessageIcon.Information)
                self.assertGreaterEqual(timeout_ms, 3000)

                # 4. Error interruption sends Warning notification with reason
                m_msg.reset_mock()
                ctrl._last_task_summary = {
                    "total_courses": 3,
                    "completed_courses": 1,
                    "elapsed_sec": 90.0,
                    "error_message": "网络超时",
                    "stopped": False,
                }
                win._on_task_finished(False)
                m_msg.assert_called_once()
                e_title, e_body, e_icon, _ = m_msg.call_args[0]
                self.assertIn("异常", e_title)
                self.assertIn("1/3", e_body)
                self.assertIn("网络超时", e_body)
                self.assertEqual(e_icon, QSystemTrayIcon.MessageIcon.Warning)

                # 5. Stopped / disabled / force_quit suppress notification
                m_msg.reset_mock()
                win._on_task_finished(True)
                m_msg.assert_not_called()

                ctrl.config.ui.notify_on_finish = False
                ctrl._last_task_summary = {
                    "total_courses": 1,
                    "completed_courses": 1,
                    "elapsed_sec": 5.0,
                    "error_message": "",
                    "stopped": False,
                }
                win._on_task_finished(False)
                m_msg.assert_not_called()

                ctrl.config.ui.notify_on_finish = True
                win._force_quit = True
                win._on_task_finished(False)
                m_msg.assert_not_called()
                win._force_quit = False

            # 6. Clicking notification activates window and switches to MonitorView
            win.switchTo(win.courses_view)
            with mock.patch.object(win, "show_and_activate") as m_act:
                win._on_tray_message_clicked()
            m_act.assert_called_once()
            self.assertIs(win.stackedWidget.currentWidget(), win.monitor_view)

            # 7. When settings has unsaved LLM edits, notification click activates without leaving
            win.switchTo(sv)
            sv._pivot.setCurrentItem("providers")
            sv._stack.setCurrentWidget(sv._page_providers)
            sv._add_llm_row(None)
            _process_events(self.app)
            self.assertTrue(sv.has_unsaved_providers_changes())
            with mock.patch.object(win, "show_and_activate") as m_act:
                win._on_tray_message_clicked()
            m_act.assert_called_once()
            self.assertIs(win.stackedWidget.currentWidget(), sv)
        finally:
            win.close()
            win.deleteLater()
            _process_events(self.app)


if __name__ == "__main__":
    unittest.main()
