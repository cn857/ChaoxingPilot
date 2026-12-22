"""Settings Fluent view with 3 Pivot pages (adapter, providers/LLM, Edge/general)."""

from __future__ import annotations

import copy
import time
import uuid
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEasingCurve, QStringListModel, Qt, Signal
from PySide6.QtWidgets import (
    QCompleter,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CardWidget,
    CheckBox,
    ComboBox,
    EditableComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    LineEdit,
    MessageBoxBase,
    PasswordLineEdit,
    Pivot,
    PrimaryPushButton,
    ProgressBar,
    PushButton,
    SimpleCardWidget,
    SmoothScrollArea,
    StrongBodyLabel,
    SubtitleLabel,
    SwitchButton,
    TransparentToolButton,
    isDarkTheme,
)

import app_paths
from config_manager import AppConfig, LlmModelConfig, TikuConfig
from edge_fallback import find_edge_executable
from ui.theme import (
    APPEARANCE_LABEL_TO_VAL,
    APPEARANCE_OPTIONS,
    APPEARANCE_VAL_TO_LABEL,
    DEFAULT_PROVIDERS,
    PROVIDER_LABELS,
    SAVE_MODES,
    apply_crisp_combo_menu,
    clear_focus_in_subtree,
    disable_wheel_unless_focused,
    enable_password_context_menu,
    install_stable_smooth_scroll,
    open_directory,
    safe_float,
    safe_set_enabled,
)


def _banner_style(kind: str) -> str:
    dark = isDarkTheme()
    palette = {
        "ok": ("#14532D", "#86EFAC") if dark else ("#DCFCE7", "#15803D"),
        "info": ("#1E3A8A", "#93C5FD") if dark else ("#DBEAFE", "#1D4ED8"),
        "warn": ("#78350F", "#FCD34D") if dark else ("#FEF3C7", "#B45309"),
        "error": ("#7F1D1D", "#FCA5A5") if dark else ("#FEE2E2", "#B91C1C"),
        "idle": ("#2A2E37", "#D1D5DB") if dark else ("#F3F4F6", "#4B5563"),
    }
    bg, fg = palette.get(kind, palette["idle"])
    return (
        f"background-color: {bg}; color: {fg}; "
        "border-radius: 8px; padding: 6px 10px; font-size: 12px;"
    )


def _pill_style(kind: str) -> str:
    dark = isDarkTheme()
    palette = {
        "ok": ("#14532D", "#86EFAC") if dark else ("#DCFCE7", "#15803D"),
        "info": ("#1E3A8A", "#93C5FD") if dark else ("#DBEAFE", "#1D4ED8"),
        "warn": ("#78350F", "#FCD34D") if dark else ("#FEF3C7", "#B45309"),
        "error": ("#7F1D1D", "#FCA5A5") if dark else ("#FEE2E2", "#B91C1C"),
        "idle": ("#2A2E37", "#D1D5DB") if dark else ("#F3F4F6", "#4B5563"),
    }
    bg, fg = palette.get(kind, palette["idle"])
    return (
        f"background-color: {bg}; color: {fg}; "
        "border-radius: 10px; padding: 3px 10px; font-size: 12px;"
    )


def _inline_status_style(kind: str) -> str:
    dark = isDarkTheme()
    colors = {
        "ok": "#86EFAC" if dark else "#15803D",
        "info": "#93C5FD" if dark else "#1D4ED8",
        "warn": "#FCD34D" if dark else "#B45309",
        "error": "#FCA5A5" if dark else "#DC2626",
        "idle": "#9CA3AF" if dark else "#6B7280",
    }
    fg = colors.get(kind, colors["idle"])
    return f"color: {fg}; font-size: 12px;"


def _attach_model_completer(combo: EditableComboBox) -> QStringListModel:
    model = QStringListModel(combo)
    completer = QCompleter(model, combo)
    completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    completer.setFilterMode(Qt.MatchFlag.MatchContains)
    completer.setMaxVisibleItems(12)
    combo.setCompleter(completer)
    return model


_DEFAULT_SAVE_HINT = "修改设置后请点击右侧「保存全部设置」以写入 config.json"
_UNSAVED_PROVIDERS_HINT = "● 「题库源与 LLM 链」有未保存修改，请点击右侧「保存全部设置」使其生效"


class _UnsavedProvidersDialog(MessageBoxBase):
    """Three-action dialog shown when leaving providers/LLM page with unsaved edits."""

    ACTION_STAY = 0
    ACTION_SAVE = 1
    ACTION_LEAVE = 2

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.choice = self.ACTION_STAY

        self.titleLabel = SubtitleLabel("题库源与 LLM 配置尚未保存", self)
        self.contentLabel = BodyLabel(
            "你在「题库源与 LLM 链」页面所做的修改尚未保存，离开后不会自动生效。是否立即保存？",
            self,
        )
        self.contentLabel.setWordWrap(True)

        self.viewLayout.addWidget(self.titleLabel)
        self.viewLayout.addWidget(self.contentLabel)

        self.yesButton.setText("保存并离开")
        self.cancelButton.setText("留在当前页")

        self.leaveWithoutSaveButton = PushButton("暂不保存，继续离开", self.buttonGroup)
        self.buttonLayout.insertWidget(1, self.leaveWithoutSaveButton, 1)

        self.yesButton.clicked.disconnect()
        self.cancelButton.clicked.disconnect()
        self.yesButton.clicked.connect(self._on_save)
        self.leaveWithoutSaveButton.clicked.connect(self._on_leave)
        self.cancelButton.clicked.connect(self._on_stay)

        self.widget.setMinimumWidth(440)

    def _on_save(self) -> None:
        self.choice = self.ACTION_SAVE
        self.accept()

    def _on_leave(self) -> None:
        self.choice = self.ACTION_LEAVE
        self.accept()

    def _on_stay(self) -> None:
        self.choice = self.ACTION_STAY
        self.reject()


@dataclass
class _LlmRowWidgets:
    row_id: str
    card: SimpleCardWidget
    enabled_cb: CheckBox
    name_edit: LineEdit
    model_edit: EditableComboBox
    model_completer_model: QStringListModel
    url_edit: LineEdit
    key_edit: PasswordLineEdit
    interval_edit: LineEdit
    fetch_btn: PushButton
    test_btn: PushButton
    status_lbl: CaptionLabel
    status_kind: str = "idle"


class SettingsView(QWidget):
    """题库服务、题库源/LLM 链、视频兜底与通用设置视图。"""

    appearance_changed = Signal(str)
    save_all_requested = Signal()

    def __init__(self, controller: Any, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("settingsView")
        self._controller = controller
        self._loading_config = False

        self._provider_order: list[str] = list(DEFAULT_PROVIDERS)
        self._provider_checked: dict[str, bool] = {p: True for p in DEFAULT_PROVIDERS}
        self._llm_rows: list[_LlmRowWidgets] = []
        self._adapter_badge_kind = "idle"
        self._adapter_banner_kind = "idle"
        self._sf_status_kind = "idle"
        self._save_status_kind = "idle"
        self._current_pivot_key = "adapter"
        self._last_save_ok: bool | None = None
        self._saved_providers_snapshot: dict[str, Any] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 14)
        root.setSpacing(10)

        # Pivot navigation
        self._pivot = Pivot(self)
        self._stack = QStackedWidget(self)

        self._page_adapter = self._build_adapter_page()
        self._page_providers = self._build_providers_page()
        self._page_general = self._build_general_page()

        self._pages = {
            "adapter": self._page_adapter,
            "providers": self._page_providers,
            "general": self._page_general,
        }
        for page in self._pages.values():
            self._stack.addWidget(page)

        self._pivot.addItem(
            routeKey="adapter",
            text="本地题库服务",
            onClick=lambda: self._on_pivot_clicked("adapter"),
            icon=FluentIcon.LIBRARY,
        )
        self._pivot.addItem(
            routeKey="providers",
            text="题库源与 LLM 链",
            onClick=lambda: self._on_pivot_clicked("providers"),
            icon=FluentIcon.LINK,
        )
        self._pivot.addItem(
            routeKey="general",
            text="视频兜底与通用",
            onClick=lambda: self._on_pivot_clicked("general"),
            icon=FluentIcon.SETTING,
        )
        self._pivot.setCurrentItem("adapter")
        self._stack.setCurrentWidget(self._page_adapter)

        root.addWidget(self._pivot, 0, Qt.AlignmentFlag.AlignLeft)
        root.addWidget(self._stack, 1)
        root.addWidget(self._build_save_bar())

        self._connect_controller_signals()
        self._connect_providers_dirty_signals()
        self._render_provider_list()
        self._saved_providers_snapshot = self._capture_providers_snapshot()

    # ------------------------------------------------------------------
    # Scroll page helper
    # ------------------------------------------------------------------

    @staticmethod
    def _make_scroll_page() -> tuple[SmoothScrollArea, QVBoxLayout]:
        scroll = SmoothScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setScrollAnimation(Qt.Orientation.Vertical, 260, QEasingCurve.Type.OutCubic)
        install_stable_smooth_scroll(scroll)
        scroll.enableTransparentBackground()
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        inner = QWidget()
        inner.setStyleSheet("background: transparent;")
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 4, 8, 12)
        layout.setSpacing(12)
        scroll.setWidget(inner)
        return scroll, layout

    @staticmethod
    def _make_switch(parent: QWidget, checked: bool = False) -> SwitchButton:
        sw = SwitchButton(parent)
        sw.setOnText("")
        sw.setOffText("")
        sw.setChecked(checked)
        return sw

    # ------------------------------------------------------------------
    # Page 1: 本地题库服务
    # ------------------------------------------------------------------

    def _build_adapter_page(self) -> SmoothScrollArea:
        scroll, page = self._make_scroll_page()

        # Service hosting card
        host_card = CardWidget(scroll)
        hl = QVBoxLayout(host_card)
        hl.setContentsMargins(16, 14, 16, 14)
        hl.setSpacing(10)

        top = QHBoxLayout()
        top.addWidget(StrongBodyLabel("内置本地 TikuAdapter 服务托管", host_card))
        top.addStretch(1)
        self._adapter_service_badge = CaptionLabel("● 检测中", host_card)
        self._adapter_service_badge.setStyleSheet(_pill_style("idle"))
        top.addWidget(self._adapter_service_badge)
        hl.addLayout(top)

        self._adapter_service_detail_lbl = CaptionLabel("", host_card)
        self._adapter_service_detail_lbl.setWordWrap(True)
        hl.addWidget(self._adapter_service_detail_lbl)

        self._adapter_stats_lbl = CaptionLabel("本地缓存：0 条   |   待回写队列：0 条", host_card)
        hl.addWidget(self._adapter_stats_lbl)

        # Row 1: service lifecycle buttons
        btn_row1 = QHBoxLayout()
        btn_row1.setSpacing(8)
        self._btn_adapter_start = PrimaryPushButton(FluentIcon.PLAY, "启动内置服务", host_card)
        self._btn_adapter_start.setEnabled(False)
        self._btn_adapter_start.clicked.connect(self._on_adapter_start_clicked)
        btn_row1.addWidget(self._btn_adapter_start)

        self._btn_adapter_stop = PushButton(FluentIcon.CLOSE, "停止服务", host_card)
        self._btn_adapter_stop.setEnabled(False)
        self._btn_adapter_stop.clicked.connect(self._on_adapter_stop_clicked)
        btn_row1.addWidget(self._btn_adapter_stop)

        self._btn_open_dashboard = PushButton(FluentIcon.GLOBE, "打开 Web 后台", host_card)
        self._btn_open_dashboard.clicked.connect(self._on_open_dashboard_clicked)
        btn_row1.addWidget(self._btn_open_dashboard)

        btn_bind_db = PushButton(FluentIcon.FOLDER, "绑定内置数据库", host_card)
        btn_bind_db.clicked.connect(self._on_bind_local_db_clicked)
        btn_row1.addWidget(btn_bind_db)
        btn_row1.addStretch(1)
        hl.addLayout(btn_row1)

        # Row 2: test & sync buttons
        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(8)
        self._btn_test_conn = PushButton(FluentIcon.UNIT, "测试题库连通性", host_card)
        self._btn_test_conn.clicked.connect(self._on_test_conn_clicked)
        btn_row2.addWidget(self._btn_test_conn)

        self._btn_test_write = PushButton(FluentIcon.EDIT, "测试写入接口", host_card)
        self._btn_test_write.clicked.connect(self._on_test_write_clicked)
        btn_row2.addWidget(self._btn_test_write)

        self._btn_sync_queue = PushButton(FluentIcon.SYNC, "同步待回写队列", host_card)
        self._btn_sync_queue.clicked.connect(self._on_sync_pending_clicked)
        btn_row2.addWidget(self._btn_sync_queue)
        btn_row2.addStretch(1)
        hl.addLayout(btn_row2)

        self._adapter_banner = CaptionLabel("", host_card)
        self._adapter_banner.setWordWrap(True)
        self._adapter_banner.setVisible(False)
        hl.addWidget(self._adapter_banner)

        # Row 3: optional install (local import & online download)
        install_row = QHBoxLayout()
        install_row.setSpacing(8)
        self._btn_import_adapter = PushButton(FluentIcon.FOLDER_ADD, "导入本地程序", host_card)
        self._btn_import_adapter.clicked.connect(self._on_import_adapter_clicked)
        install_row.addWidget(self._btn_import_adapter)

        self._btn_download_adapter = PushButton(FluentIcon.DOWNLOAD, "在线下载安装", host_card)
        self._btn_download_adapter.clicked.connect(self._on_download_adapter_clicked)
        install_row.addWidget(self._btn_download_adapter)

        self._adapter_mirror_edit = LineEdit(host_card)
        self._adapter_mirror_edit.setPlaceholderText("可选：自定义下载地址或镜像前缀（留空自动从 GitHub 下载）")
        install_row.addWidget(self._adapter_mirror_edit, 1)
        hl.addLayout(install_row)

        self._adapter_download_bar = ProgressBar(host_card)
        self._adapter_download_bar.setRange(0, 100)
        self._adapter_download_bar.setValue(0)
        self._adapter_download_bar.setVisible(False)
        hl.addWidget(self._adapter_download_bar)
        self._adapter_downloading = False

        page.addWidget(host_card)

        # TikuAdapter configuration card
        cfg_card = CardWidget(scroll)
        cl = QVBoxLayout(cfg_card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)
        cl.addWidget(StrongBodyLabel("TikuAdapter 配置与自动回写", cfg_card))

        grid = QGridLayout()
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)
        grid.setColumnStretch(1, 1)

        self._adapter_url_edit = LineEdit(cfg_card)
        self._adapter_url_edit.setPlaceholderText("例如 http://127.0.0.1:8060/adapter-service/search")
        grid.addWidget(BodyLabel("查询地址 (adapter_url)", cfg_card), 0, 0)
        grid.addWidget(self._adapter_url_edit, 0, 1)

        self._adapter_save_mode_combo = ComboBox(cfg_card)
        self._adapter_save_mode_combo.addItems(SAVE_MODES)
        self._adapter_save_mode_combo.setFixedWidth(160)
        apply_crisp_combo_menu(self._adapter_save_mode_combo)
        disable_wheel_unless_focused(self._adapter_save_mode_combo)
        grid.addWidget(BodyLabel("回写模式", cfg_card), 1, 0)
        grid.addWidget(self._adapter_save_mode_combo, 1, 1, Qt.AlignmentFlag.AlignLeft)

        self._adapter_save_url_edit = LineEdit(cfg_card)
        self._adapter_save_url_edit.setPlaceholderText("留空时自动根据查询地址推导为 /adapter-service/questions")
        grid.addWidget(BodyLabel("自定义写入 URL", cfg_card), 2, 0)
        grid.addWidget(self._adapter_save_url_edit, 2, 1)

        self._adapter_save_token_edit = PasswordLineEdit(cfg_card)
        self._adapter_save_token_edit.setPlaceholderText("可选鉴权 Token")
        enable_password_context_menu(self._adapter_save_token_edit)
        grid.addWidget(BodyLabel("可选鉴权 Token", cfg_card), 3, 0)
        grid.addWidget(self._adapter_save_token_edit, 3, 1)

        cred_row = QHBoxLayout()
        cred_row.setSpacing(8)
        self._adapter_username_edit = LineEdit(cfg_card)
        self._adapter_username_edit.setPlaceholderText("默认 admin")
        self._adapter_password_edit = PasswordLineEdit(cfg_card)
        self._adapter_password_edit.setPlaceholderText("默认 123456")
        enable_password_context_menu(self._adapter_password_edit)
        cred_row.addWidget(self._adapter_username_edit, 1)
        cred_row.addWidget(self._adapter_password_edit, 1)
        grid.addWidget(BodyLabel("管理后台账号 / 密码", cfg_card), 4, 0)
        grid.addLayout(cred_row, 4, 1)

        db_row = QHBoxLayout()
        db_row.setSpacing(8)
        self._adapter_sqlite_path_edit = LineEdit(cfg_card)
        self._adapter_sqlite_path_edit.setPlaceholderText("选择本地 TikuAdapter 的 tiku.db（sqlite / both 模式使用）")
        browse_btn = PushButton("浏览…", cfg_card)
        browse_btn.setFixedWidth(80)
        browse_btn.clicked.connect(self._browse_sqlite_db)
        db_row.addWidget(self._adapter_sqlite_path_edit, 1)
        db_row.addWidget(browse_btn)
        grid.addWidget(BodyLabel("本地 tiku.db 路径", cfg_card), 5, 0)
        grid.addLayout(db_row, 5, 1)

        cl.addLayout(grid)

        hint = CaptionLabel(
            "提示：内置 TikuAdapter 默认使用 admin / 123456 自动换取 JWT；回写模式建议保持 http。",
            cfg_card,
        )
        hint.setWordWrap(True)
        cl.addWidget(hint)

        # Switches
        sw_grid = QGridLayout()
        sw_grid.setHorizontalSpacing(18)
        sw_grid.setVerticalSpacing(8)
        self._adapter_cache_enabled_sw = self._add_switch_row(
            sw_grid, 0, 0, "答过题目自动缓存到 TikuAdapter", cfg_card, True
        )
        self._adapter_cache_unverified_sw = self._add_switch_row(
            sw_grid, 0, 1, "未即时判分题目也自动回写（排除保底盲猜）", cfg_card, True
        )
        self._adapter_auto_start_sw = self._add_switch_row(
            sw_grid, 1, 0, "启动软件时自动运行内置 TikuAdapter", cfg_card, True
        )
        self._adapter_auto_stop_sw = self._add_switch_row(
            sw_grid, 1, 1, "退出软件时自动停止", cfg_card, True
        )
        cl.addLayout(sw_grid)

        page.addWidget(cfg_card)
        page.addStretch(1)
        return scroll

    def _add_switch_row(
        self,
        grid: QGridLayout,
        row: int,
        col: int,
        label: str,
        parent: QWidget,
        default: bool,
    ) -> SwitchButton:
        wrap = QHBoxLayout()
        wrap.setSpacing(8)
        sw = self._make_switch(parent, default)
        wrap.addWidget(sw)
        lbl = CaptionLabel(label, parent)
        lbl.setWordWrap(True)
        wrap.addWidget(lbl, 1)
        grid.addLayout(wrap, row, col)
        return sw

    # ------------------------------------------------------------------
    # Page 2: 题库源与 LLM 链
    # ------------------------------------------------------------------

    def _build_providers_page(self) -> SmoothScrollArea:
        scroll, page = self._make_scroll_page()
        self._providers_scroll = scroll

        # General tiku card
        gen_card = CardWidget(scroll)
        gl = QVBoxLayout(gen_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.setSpacing(10)
        gl.addWidget(StrongBodyLabel("通用题库设置", gen_card))

        en_row = QHBoxLayout()
        en_row.setSpacing(10)
        self._tiku_enabled_sw = self._make_switch(gen_card, True)
        en_row.addWidget(self._tiku_enabled_sw)
        en_row.addWidget(BodyLabel("启用题库 / 自动答题", gen_card))
        en_row.addStretch(1)
        gl.addLayout(en_row)

        gl.addWidget(CaptionLabel("题库查询优先级（勾选启用，使用 ↑ / ↓ 调整顺序）", gen_card))

        self._provider_list_container = QWidget(gen_card)
        self._provider_list_layout = QVBoxLayout(self._provider_list_container)
        self._provider_list_layout.setContentsMargins(0, 0, 0, 0)
        self._provider_list_layout.setSpacing(4)
        gl.addWidget(self._provider_list_container)

        g_grid = QGridLayout()
        g_grid.setHorizontalSpacing(10)
        g_grid.setColumnStretch(1, 1)
        g_grid.setColumnStretch(3, 1)
        g_grid.setColumnStretch(5, 1)

        self._cover_rate_edit = LineEdit(gen_card)
        self._cover_rate_edit.setText("0.9")
        self._delay_edit = LineEdit(gen_card)
        self._delay_edit.setText("0.5")
        self._proxy_edit = LineEdit(gen_card)
        self._proxy_edit.setPlaceholderText("如 http://127.0.0.1:7890")

        g_grid.addWidget(CaptionLabel("覆盖率阈值 (0~1)", gen_card), 0, 0)
        g_grid.addWidget(self._cover_rate_edit, 0, 1)
        g_grid.addWidget(CaptionLabel("搜题间隔 (秒)", gen_card), 0, 2)
        g_grid.addWidget(self._delay_edit, 0, 3)
        g_grid.addWidget(CaptionLabel("HTTP 代理", gen_card), 0, 4)
        g_grid.addWidget(self._proxy_edit, 0, 5)
        gl.addLayout(g_grid)
        page.addWidget(gen_card)

        # LLM chain card
        llm_card = CardWidget(scroll)
        ll = QVBoxLayout(llm_card)
        ll.setContentsMargins(16, 14, 16, 14)
        ll.setSpacing(10)

        llm_top = QHBoxLayout()
        llm_top.addWidget(StrongBodyLabel("LLM 模型链配置", llm_card))
        llm_top.addSpacing(8)
        llm_top.addWidget(CaptionLabel("按顺序依次尝试已启用的 OpenAI 兼容模型接口", llm_card))
        llm_top.addStretch(1)
        add_btn = PrimaryPushButton(FluentIcon.ADD, "添加模型", llm_card)
        add_btn.clicked.connect(lambda: self._add_llm_row(None))
        llm_top.addWidget(add_btn)
        ll.addLayout(llm_top)

        self._llm_list_container = QWidget(llm_card)
        self._llm_list_layout = QVBoxLayout(self._llm_list_container)
        self._llm_list_layout.setContentsMargins(0, 0, 0, 0)
        self._llm_list_layout.setSpacing(6)
        ll.addWidget(self._llm_list_container)

        # SiliconFlow shortcut
        sf_card = SimpleCardWidget(llm_card)
        sf_layout = QVBoxLayout(sf_card)
        sf_layout.setContentsMargins(12, 10, 12, 10)
        sf_layout.setSpacing(6)
        sf_layout.addWidget(BodyLabel("SiliconFlow 快捷配置", sf_card))

        sf_grid = QGridLayout()
        sf_grid.setHorizontalSpacing(10)
        sf_grid.setColumnStretch(1, 1)
        sf_grid.setColumnStretch(3, 1)
        sf_grid.setColumnStretch(5, 1)
        self._sf_key_edit = PasswordLineEdit(sf_card)
        self._sf_key_edit.setPlaceholderText("sk-...")
        enable_password_context_menu(self._sf_key_edit)
        self._sf_model_edit = EditableComboBox(sf_card)
        self._sf_model_edit.setPlaceholderText("输入或点击「获取模型」")
        self._sf_model_edit.setMaxVisibleItems(12)
        apply_crisp_combo_menu(self._sf_model_edit)
        disable_wheel_unless_focused(self._sf_model_edit)
        self._sf_model_completer_model = _attach_model_completer(self._sf_model_edit)
        self._sf_endpoint_edit = LineEdit(sf_card)
        self._sf_endpoint_edit.setPlaceholderText("https://api.siliconflow.cn/v1/chat/completions")
        sf_grid.addWidget(CaptionLabel("API Key", sf_card), 0, 0)
        sf_grid.addWidget(self._sf_key_edit, 0, 1)
        sf_grid.addWidget(CaptionLabel("Model", sf_card), 0, 2)
        sf_grid.addWidget(self._sf_model_edit, 0, 3)
        sf_grid.addWidget(CaptionLabel("Endpoint", sf_card), 0, 4)
        sf_grid.addWidget(self._sf_endpoint_edit, 0, 5)
        sf_layout.addLayout(sf_grid)

        sf_actions = QHBoxLayout()
        sf_actions.setSpacing(8)
        self._sf_fetch_btn = PushButton(FluentIcon.SYNC, "获取模型", sf_card)
        self._sf_fetch_btn.clicked.connect(self._on_sf_fetch_clicked)
        sf_actions.addWidget(self._sf_fetch_btn)

        self._sf_test_btn = PushButton(FluentIcon.SEND, "测试", sf_card)
        self._sf_test_btn.clicked.connect(self._on_sf_test_clicked)
        sf_actions.addWidget(self._sf_test_btn)

        self._sf_status_lbl = CaptionLabel("", sf_card)
        self._sf_status_lbl.setWordWrap(True)
        self._sf_status_lbl.setVisible(False)
        sf_actions.addWidget(self._sf_status_lbl, 1)
        sf_layout.addLayout(sf_actions)
        self._sf_card = sf_card
        self._sf_card.setVisible(False)
        ll.addWidget(sf_card)

        page.addWidget(llm_card)

        # Other providers & true/false keywords
        other_card = CardWidget(scroll)
        ol = QVBoxLayout(other_card)
        ol.setContentsMargins(16, 14, 16, 14)
        ol.setSpacing(10)
        ol.addWidget(StrongBodyLabel("其他题库与判断题关键词", other_card))

        ot_grid = QGridLayout()
        ot_grid.setHorizontalSpacing(12)
        ot_grid.setVerticalSpacing(8)
        ot_grid.setColumnStretch(1, 1)

        self._tokens_edit = LineEdit(other_card)
        self._tokens_edit.setPlaceholderText("多个 Token 可用英文逗号分隔")
        self._like_model_edit = LineEdit(other_card)
        self._like_model_edit.setPlaceholderText("LIKE 题库模型名称")
        self._go_auth_edit = LineEdit(other_card)
        self._go_auth_edit.setPlaceholderText("TikuGo 鉴权 Authorization")
        self._go_interval_edit = LineEdit(other_card)
        self._go_interval_edit.setPlaceholderText("TikuGo 最小请求间隔")
        self._true_list_edit = LineEdit(other_card)
        self._true_list_edit.setPlaceholderText("例如：正确,对,√,是,true,t,1,yes,y")
        self._false_list_edit = LineEdit(other_card)
        self._false_list_edit.setPlaceholderText("例如：错误,错,×,否,false,f,0,no,n")

        rows = [
            ("tokens (言溪 / LIKE)", self._tokens_edit),
            ("like_model", self._like_model_edit),
            ("go_authorization", self._go_auth_edit),
            ("go_min_interval (秒)", self._go_interval_edit),
            ("true_list (正确关键词)", self._true_list_edit),
            ("false_list (错误关键词)", self._false_list_edit),
        ]
        for r_idx, (label, edit) in enumerate(rows):
            ot_grid.addWidget(CaptionLabel(label, other_card), r_idx, 0)
            ot_grid.addWidget(edit, r_idx, 1)
        ol.addLayout(ot_grid)

        like_sw_row = QHBoxLayout()
        like_sw_row.setSpacing(20)
        w1 = QHBoxLayout()
        w1.setSpacing(8)
        self._like_search_sw = self._make_switch(other_card, False)
        w1.addWidget(self._like_search_sw)
        w1.addWidget(CaptionLabel("like_search（启用 LIKE 联网搜索）", other_card))
        like_sw_row.addLayout(w1)

        w2 = QHBoxLayout()
        w2.setSpacing(8)
        self._like_vision_sw = self._make_switch(other_card, True)
        w2.addWidget(self._like_vision_sw)
        w2.addWidget(CaptionLabel("like_vision（启用 LIKE 视觉识别）", other_card))
        like_sw_row.addLayout(w2)
        like_sw_row.addStretch(1)
        ol.addLayout(like_sw_row)

        page.addWidget(other_card)
        page.addStretch(1)
        return scroll

    # ------------------------------------------------------------------
    # Page 3: 视频兜底与通用
    # ------------------------------------------------------------------

    def _build_general_page(self) -> SmoothScrollArea:
        scroll, page = self._make_scroll_page()

        # Edge fallback card
        edge_card = CardWidget(scroll)
        el = QVBoxLayout(edge_card)
        el.setContentsMargins(16, 14, 16, 14)
        el.setSpacing(10)
        el.addWidget(StrongBodyLabel("视频兜底播放（本机 Edge 后台静默接管）", edge_card))

        edge_exe = find_edge_executable()
        if edge_exe is not None:
            edge_text = f"已检测到本机 Edge：{edge_exe}"
            edge_color = "#86EFAC" if isDarkTheme() else "#15803D"
        else:
            edge_text = "未检测到本机 Microsoft Edge（msedge.exe），纯协议失败时将快速止损"
            edge_color = "#FCD34D" if isDarkTheme() else "#B45309"

        self._edge_path_lbl = CaptionLabel(edge_text, edge_card)
        self._edge_path_lbl.setWordWrap(True)
        self._edge_path_lbl.setStyleSheet(f"color: {edge_color};")
        el.addWidget(self._edge_path_lbl)

        fb_row = QHBoxLayout()
        fb_row.setSpacing(10)
        self._browser_fallback_sw = self._make_switch(edge_card, True)
        fb_row.addWidget(self._browser_fallback_sw)
        fb_row.addWidget(BodyLabel("启用本机 Edge 后台静默兜底（纯协议不记账时自动接管）", edge_card))
        fb_row.addStretch(1)
        el.addLayout(fb_row)

        sw_row = QHBoxLayout()
        sw_row.setSpacing(10)
        self._browser_show_window_sw = self._make_switch(edge_card, False)
        sw_row.addWidget(self._browser_show_window_sw)
        sw_row.addWidget(CaptionLabel("兜底播放时显示浏览器窗口（排错 / 过验证用，默认无弹窗）", edge_card))
        sw_row.addStretch(1)
        el.addLayout(sw_row)

        test_row = QHBoxLayout()
        test_row.setSpacing(12)
        self._btn_test_edge = PushButton(FluentIcon.PLAY, "测试 Edge 静默启动", edge_card)
        self._btn_test_edge.clicked.connect(self._on_test_edge_clicked)
        test_row.addWidget(self._btn_test_edge)
        test_row.addWidget(
            CaptionLabel(
                "浏览器数据目录：data/browser_profile/（默认 --headless=new，静音零弹窗）",
                edge_card,
            ),
            1,
        )
        el.addLayout(test_row)
        page.addWidget(edge_card)

        # Appearance & portable storage card
        gen_card = CardWidget(scroll)
        gl = QVBoxLayout(gen_card)
        gl.setContentsMargins(16, 14, 16, 14)
        gl.setSpacing(10)
        gl.addWidget(StrongBodyLabel("外观与便携存储", gen_card))

        ap_row = QHBoxLayout()
        ap_row.setSpacing(12)
        ap_row.addWidget(BodyLabel("外观主题", gen_card))
        self._appearance_combo = ComboBox(gen_card)
        self._appearance_combo.addItems([label for label, _ in APPEARANCE_OPTIONS])
        self._appearance_combo.setFixedWidth(180)
        apply_crisp_combo_menu(self._appearance_combo)
        disable_wheel_unless_focused(self._appearance_combo)
        self._appearance_combo.currentTextChanged.connect(self._on_appearance_combo_changed)
        ap_row.addWidget(self._appearance_combo)
        ap_row.addStretch(1)
        gl.addLayout(ap_row)

        notify_row = QHBoxLayout()
        notify_row.setSpacing(10)
        self._notify_on_finish_sw = self._make_switch(gen_card, True)
        self._notify_on_finish_sw.checkedChanged.connect(self._on_notify_switch_changed)
        notify_row.addWidget(self._notify_on_finish_sw)
        notify_row.addWidget(BodyLabel("任务完成时弹出系统通知", gen_card))
        notify_row.addWidget(
            CaptionLabel("前后台及托盘均提醒，防止窗口被遮挡漏看", gen_card),
            1,
        )
        gl.addLayout(notify_row)

        dir_row = QHBoxLayout()
        dir_row.setSpacing(12)
        dir_row.addWidget(BodyLabel("便携目录", gen_card))
        self._app_dir_lbl = CaptionLabel(str(app_paths.get_app_dir()), gen_card)
        self._app_dir_lbl.setWordWrap(True)
        dir_row.addWidget(self._app_dir_lbl, 1)
        open_btn = PushButton(FluentIcon.FOLDER, "打开程序目录", gen_card)
        open_btn.clicked.connect(lambda: open_directory(app_paths.get_app_dir()))
        dir_row.addWidget(open_btn)
        gl.addLayout(dir_row)

        gl.addWidget(
            CaptionLabel(
                "说明：config.json、cookies.json、logs/ 与 data/ 均保存在程序同目录下，便于整体移动。",
                gen_card,
            )
        )
        page.addWidget(gen_card)
        page.addStretch(1)
        return scroll

    # ------------------------------------------------------------------
    # Sticky bottom save bar
    # ------------------------------------------------------------------

    def _build_save_bar(self) -> CardWidget:
        bar = CardWidget(self)
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(12)

        self._save_status_lbl = CaptionLabel(_DEFAULT_SAVE_HINT, bar)
        self._save_status_lbl.setWordWrap(True)
        layout.addWidget(self._save_status_lbl, 1)

        self._save_btn = PrimaryPushButton(FluentIcon.SAVE, "保存全部设置", bar)
        self._save_btn.setFixedWidth(148)
        self._save_btn.setFixedHeight(36)
        self._save_btn.clicked.connect(self.save_all_requested.emit)
        layout.addWidget(self._save_btn)
        return bar

    # ------------------------------------------------------------------
    # Dynamic provider priority list
    # ------------------------------------------------------------------

    def _render_provider_list(self) -> None:
        host = self._providers_scroll.widget() or self._provider_list_container
        host.setUpdatesEnabled(False)
        try:
            clear_focus_in_subtree(self._provider_list_container)
            while self._provider_list_layout.count():
                item = self._provider_list_layout.takeAt(0)
                w = item.widget()
                if w is not None:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()

            for idx, name in enumerate(self._provider_order):
                row = SimpleCardWidget()
                row.setVisible(False)
                rl = QHBoxLayout(row)
                rl.setContentsMargins(12, 6, 8, 6)
                rl.setSpacing(8)

                rl.addWidget(CaptionLabel(f"{idx + 1}.", row))
                cb = CheckBox(PROVIDER_LABELS.get(name, name), row)
                cb.setChecked(bool(self._provider_checked.get(name, False)))
                cb.stateChanged.connect(
                    lambda state, p=name: self._on_provider_toggled(p, state)
                )
                rl.addWidget(cb, 1)

                up_btn = TransparentToolButton(FluentIcon.UP, row)
                up_btn.setEnabled(idx > 0)
                up_btn.setToolTip("上移")
                up_btn.clicked.connect(lambda _=False, i=idx: self._move_provider(i, -1))
                rl.addWidget(up_btn)

                down_btn = TransparentToolButton(FluentIcon.DOWN, row)
                down_btn.setEnabled(idx < len(self._provider_order) - 1)
                down_btn.setToolTip("下移")
                down_btn.clicked.connect(lambda _=False, i=idx: self._move_provider(i, 1))
                rl.addWidget(down_btn)

                self._provider_list_layout.addWidget(row)
                row.setVisible(True)

            self._provider_list_layout.activate()
            if host.layout() is not None:
                host.layout().activate()
        finally:
            host.setUpdatesEnabled(True)

    def _on_provider_toggled(self, name: str, state: int) -> None:
        self._provider_checked[name] = state == Qt.CheckState.Checked.value or state == 2
        self._on_providers_field_changed()

    def _move_provider(self, index: int, delta: int) -> None:
        new_idx = index + delta
        if not (0 <= new_idx < len(self._provider_order)):
            return
        self._provider_order[index], self._provider_order[new_idx] = (
            self._provider_order[new_idx],
            self._provider_order[index],
        )
        self._render_provider_list()
        self._on_providers_field_changed()

    # ------------------------------------------------------------------
    # Dynamic LLM model chain rows
    # ------------------------------------------------------------------

    def _add_llm_row(self, model_cfg: LlmModelConfig | None = None) -> None:
        row_id = uuid.uuid4().hex[:8]
        host = self._providers_scroll.widget() or self._llm_list_container
        host.setUpdatesEnabled(False)
        try:
            card = SimpleCardWidget()
            card.setVisible(False)
            outer = QVBoxLayout(card)
            outer.setContentsMargins(12, 8, 12, 8)
            outer.setSpacing(6)

            enabled_val = bool(model_cfg.enabled) if model_cfg else True
            name_val = model_cfg.name if model_cfg else f"模型 {len(self._llm_rows) + 1}"
            model_val = model_cfg.model if model_cfg else ""
            url_val = model_cfg.url if model_cfg else "https://api.deepseek.com/v1"
            key_val = model_cfg.key if model_cfg else ""
            interval_val = str(model_cfg.min_interval) if model_cfg else "1.5"

            r1 = QHBoxLayout()
            r1.setSpacing(8)
            enabled_cb = CheckBox("启用", card)
            enabled_cb.setChecked(enabled_val)
            r1.addWidget(enabled_cb)

            r1.addWidget(CaptionLabel("名称", card))
            name_edit = LineEdit(card)
            name_edit.setText(name_val)
            name_edit.setPlaceholderText("如 DeepSeek")
            r1.addWidget(name_edit, 1)

            r1.addWidget(CaptionLabel("模型", card))
            model_edit = EditableComboBox(card)
            model_edit.setPlaceholderText("输入或点击「获取模型」")
            model_edit.setMaxVisibleItems(12)
            apply_crisp_combo_menu(model_edit)
            disable_wheel_unless_focused(model_edit)
            model_completer_model = _attach_model_completer(model_edit)
            model_edit.setText(model_val)
            r1.addWidget(model_edit, 2)

            r1.addWidget(CaptionLabel("间隔(s)", card))
            interval_edit = LineEdit(card)
            interval_edit.setText(interval_val)
            interval_edit.setFixedWidth(64)
            r1.addWidget(interval_edit)

            del_btn = TransparentToolButton(FluentIcon.DELETE, card)
            del_btn.setToolTip("删除该模型")
            r1.addWidget(del_btn)
            outer.addLayout(r1)

            r2 = QHBoxLayout()
            r2.setSpacing(8)
            r2.addWidget(CaptionLabel("URL", card))
            url_edit = LineEdit(card)
            url_edit.setText(url_val)
            url_edit.setPlaceholderText("https://api.openai.com/v1/chat/completions")
            r2.addWidget(url_edit, 2)

            r2.addWidget(CaptionLabel("API Key", card))
            key_edit = PasswordLineEdit(card)
            key_edit.setText(key_val)
            key_edit.setPlaceholderText("sk-...")
            enable_password_context_menu(key_edit)
            r2.addWidget(key_edit, 1)

            fetch_btn = PushButton(FluentIcon.SYNC, "获取模型", card)
            r2.addWidget(fetch_btn)

            test_btn = PushButton(FluentIcon.SEND, "测试", card)
            r2.addWidget(test_btn)
            outer.addLayout(r2)

            status_lbl = CaptionLabel("", card)
            status_lbl.setWordWrap(True)
            status_lbl.setVisible(False)
            outer.addWidget(status_lbl)

            row_ref = _LlmRowWidgets(
                row_id=row_id,
                card=card,
                enabled_cb=enabled_cb,
                name_edit=name_edit,
                model_edit=model_edit,
                model_completer_model=model_completer_model,
                url_edit=url_edit,
                key_edit=key_edit,
                interval_edit=interval_edit,
                fetch_btn=fetch_btn,
                test_btn=test_btn,
                status_lbl=status_lbl,
            )
            fetch_btn.clicked.connect(lambda _=False, r=row_ref: self._on_llm_fetch_clicked(r))
            test_btn.clicked.connect(lambda _=False, r=row_ref: self._on_llm_test_clicked(r))
            del_btn.clicked.connect(lambda _=False, r=row_ref: self._remove_llm_row(r))
            enabled_cb.stateChanged.connect(lambda _state=0: self._on_providers_field_changed())
            name_edit.textChanged.connect(self._on_providers_field_changed)
            model_edit.textChanged.connect(self._on_providers_field_changed)
            url_edit.textChanged.connect(self._on_providers_field_changed)
            key_edit.textChanged.connect(self._on_providers_field_changed)
            interval_edit.textChanged.connect(self._on_providers_field_changed)
            self._llm_rows.append(row_ref)
            self._llm_list_layout.addWidget(card)
            card.setVisible(True)
            self._llm_list_layout.activate()
            if host.layout() is not None:
                host.layout().activate()
        finally:
            host.setUpdatesEnabled(True)
        self._on_providers_field_changed()

    def _remove_llm_row(self, row: _LlmRowWidgets) -> None:
        host = self._providers_scroll.widget() or self._llm_list_container
        host.setUpdatesEnabled(False)
        try:
            if row in self._llm_rows:
                self._llm_rows.remove(row)
            clear_focus_in_subtree(row.card)
            self._llm_list_layout.removeWidget(row.card)
            row.card.hide()
            row.card.setParent(None)
            row.card.deleteLater()
            self._llm_list_layout.activate()
            if host.layout() is not None:
                host.layout().activate()
        finally:
            host.setUpdatesEnabled(True)
        self._on_providers_field_changed()

    # ------------------------------------------------------------------
    # Config load / collect
    # ------------------------------------------------------------------

    def load_from_config(self, cfg: AppConfig) -> None:
        self._loading_config = True
        try:
            tiku = cfg.tiku
            opts = cfg.task
            ui = cfg.ui

            # General tiku
            self._tiku_enabled_sw.setChecked(bool(tiku.enabled))
            raw_providers = list(tiku.providers or [])
            enabled_set = {str(p) for p in raw_providers if str(p) in DEFAULT_PROVIDERS}
            ordered = [str(p) for p in raw_providers if str(p) in DEFAULT_PROVIDERS]
            for p in DEFAULT_PROVIDERS:
                if p not in ordered:
                    ordered.append(p)
            self._provider_order = ordered
            self._provider_checked = {p: (p in enabled_set) for p in ordered}
            self._render_provider_list()

            self._cover_rate_edit.setText(str(tiku.cover_rate))
            self._delay_edit.setText(str(tiku.delay))
            self._proxy_edit.setText(tiku.http_proxy or "")

            # TikuAdapter
            self._adapter_url_edit.setText(tiku.adapter_url or "")
            self._adapter_cache_enabled_sw.setChecked(bool(tiku.adapter_cache_enabled))
            save_mode = tiku.adapter_save_mode or "http"
            self._adapter_save_mode_combo.setCurrentText(save_mode if save_mode in SAVE_MODES else "http")
            self._adapter_save_url_edit.setText(tiku.adapter_save_url or "")
            self._adapter_save_token_edit.setText(tiku.adapter_save_token or "")
            self._adapter_username_edit.setText(tiku.adapter_username or "admin")
            self._adapter_password_edit.setText(
                tiku.adapter_password if tiku.adapter_password is not None else ""
            )
            self._adapter_sqlite_path_edit.setText(tiku.adapter_sqlite_path or "")
            self._adapter_cache_unverified_sw.setChecked(bool(tiku.adapter_cache_unverified))
            self._adapter_auto_start_sw.setChecked(bool(tiku.adapter_auto_start))
            self._adapter_auto_stop_sw.setChecked(bool(tiku.adapter_auto_stop))

            # LLM model chain
            for row in list(self._llm_rows):
                self._remove_llm_row(row)
            for m in list(tiku.llm_models or []):
                self._add_llm_row(m)

            # SiliconFlow
            self._sf_key_edit.setText(tiku.siliconflow_key or "")
            self._sf_model_edit.setText(tiku.siliconflow_model or "")
            self._sf_endpoint_edit.setText(tiku.siliconflow_endpoint or "")
            self._set_sf_status("idle", "")

            # Other providers
            self._tokens_edit.setText(tiku.tokens or "")
            self._like_model_edit.setText(tiku.like_model or "")
            self._like_search_sw.setChecked(bool(tiku.like_search))
            self._like_vision_sw.setChecked(bool(tiku.like_vision))
            self._go_auth_edit.setText(tiku.go_authorization or "")
            self._go_interval_edit.setText(str(tiku.go_min_interval))
            self._true_list_edit.setText(tiku.true_list or "")
            self._false_list_edit.setText(tiku.false_list or "")

            # Edge fallback
            self._browser_fallback_sw.setChecked(bool(opts.browser_fallback))
            self._browser_show_window_sw.setChecked(bool(opts.browser_show_window))

            # Appearance & notifications
            appearance = ui.appearance_mode or "System"
            self._appearance_combo.setCurrentText(
                APPEARANCE_VAL_TO_LABEL.get(appearance, "跟随系统")
            )
            self._notify_on_finish_sw.setChecked(bool(ui.notify_on_finish))
            self._saved_providers_snapshot = self._capture_providers_snapshot()
            self._refresh_unsaved_indicator(reset_if_clean=True)
        finally:
            self._loading_config = False

    def collect_into_config(self, cfg: AppConfig, normalize_ui: bool = True) -> None:
        tiku: TikuConfig = cfg.tiku
        opts = cfg.task
        ui = cfg.ui

        tiku.enabled = bool(self._tiku_enabled_sw.isChecked())
        tiku.providers = [p for p in self._provider_order if self._provider_checked.get(p, False)]

        cover = max(0.0, min(1.0, safe_float(self._cover_rate_edit.text(), 0.0)))
        if normalize_ui:
            self._cover_rate_edit.setText(str(cover))
        tiku.cover_rate = cover
        tiku.delay = max(0.0, safe_float(self._delay_edit.text(), 0.5))
        tiku.http_proxy = self._proxy_edit.text().strip()

        # TikuAdapter
        tiku.adapter_url = self._adapter_url_edit.text().strip()
        tiku.adapter_cache_enabled = bool(self._adapter_cache_enabled_sw.isChecked())
        tiku.adapter_save_mode = self._adapter_save_mode_combo.currentText().strip() or "http"
        tiku.adapter_save_url = self._adapter_save_url_edit.text().strip()
        tiku.adapter_save_token = self._adapter_save_token_edit.text().strip()
        tiku.adapter_username = self._adapter_username_edit.text().strip() or "admin"
        tiku.adapter_password = self._adapter_password_edit.text()
        tiku.adapter_sqlite_path = self._adapter_sqlite_path_edit.text().strip()
        tiku.adapter_cache_unverified = bool(self._adapter_cache_unverified_sw.isChecked())
        tiku.adapter_auto_start = bool(self._adapter_auto_start_sw.isChecked())
        tiku.adapter_auto_stop = bool(self._adapter_auto_stop_sw.isChecked())

        # LLM chain
        tiku.llm_models = [
            LlmModelConfig(
                name=row.name_edit.text().strip() or "OpenAI 兼容模型",
                model=row.model_edit.text().strip(),
                url=row.url_edit.text().strip(),
                key=row.key_edit.text().strip(),
                enabled=bool(row.enabled_cb.isChecked()),
                min_interval=max(0.0, safe_float(row.interval_edit.text(), 1.5)),
            )
            for row in self._llm_rows
        ]

        # SiliconFlow
        tiku.siliconflow_key = self._sf_key_edit.text().strip()
        tiku.siliconflow_model = self._sf_model_edit.text().strip()
        tiku.siliconflow_endpoint = self._sf_endpoint_edit.text().strip()

        # Other providers
        tiku.tokens = self._tokens_edit.text().strip()
        tiku.like_model = self._like_model_edit.text().strip()
        tiku.like_search = bool(self._like_search_sw.isChecked())
        tiku.like_vision = bool(self._like_vision_sw.isChecked())
        tiku.go_authorization = self._go_auth_edit.text().strip()
        tiku.go_min_interval = max(0.0, safe_float(self._go_interval_edit.text(), 1.0))
        tiku.true_list = self._true_list_edit.text().strip()
        tiku.false_list = self._false_list_edit.text().strip()

        # Edge fallback
        opts.browser_fallback = bool(self._browser_fallback_sw.isChecked())
        opts.browser_show_window = bool(self._browser_show_window_sw.isChecked())

        # Appearance & notifications
        ui.appearance_mode = APPEARANCE_LABEL_TO_VAL.get(
            self._appearance_combo.currentText(), "System"
        )
        ui.notify_on_finish = bool(self._notify_on_finish_sw.isChecked())

    def _collect_temp_tiku_config(self) -> TikuConfig:
        tmp_cfg = copy.deepcopy(self._controller.config)
        self.collect_into_config(tmp_cfg, normalize_ui=False)
        return tmp_cfg.tiku

    # ------------------------------------------------------------------
    # Providers / LLM unsaved-change guard
    # ------------------------------------------------------------------

    @staticmethod
    def _snapshot_from_tiku_config(tiku: TikuConfig) -> dict[str, Any]:
        cover = max(0.0, min(1.0, safe_float(str(tiku.cover_rate), 0.0)))
        delay = max(0.0, safe_float(str(tiku.delay), 0.5))
        go_interval = max(0.0, safe_float(str(tiku.go_min_interval), 1.0))
        llm_items = [
            (
                (m.name or "").strip() or "OpenAI 兼容模型",
                (m.model or "").strip(),
                (m.url or "").strip(),
                (m.key or "").strip(),
                bool(m.enabled),
                max(0.0, safe_float(str(m.min_interval), 1.5)),
            )
            for m in (tiku.llm_models or [])
        ]
        return {
            "enabled": bool(tiku.enabled),
            "providers": [str(p).strip() for p in (tiku.providers or []) if str(p).strip()],
            "cover_rate": cover,
            "delay": delay,
            "http_proxy": (tiku.http_proxy or "").strip(),
            "llm_models": llm_items,
            "siliconflow_key": (tiku.siliconflow_key or "").strip(),
            "siliconflow_model": (tiku.siliconflow_model or "").strip(),
            "siliconflow_endpoint": (tiku.siliconflow_endpoint or "").strip(),
            "tokens": (tiku.tokens or "").strip(),
            "like_model": (tiku.like_model or "").strip(),
            "like_search": bool(tiku.like_search),
            "like_vision": bool(tiku.like_vision),
            "go_authorization": (tiku.go_authorization or "").strip(),
            "go_min_interval": go_interval,
            "true_list": (tiku.true_list or "").strip(),
            "false_list": (tiku.false_list or "").strip(),
        }

    def _capture_providers_snapshot(self) -> dict[str, Any]:
        cover = max(0.0, min(1.0, safe_float(self._cover_rate_edit.text(), 0.0)))
        delay = max(0.0, safe_float(self._delay_edit.text(), 0.5))
        go_interval = max(0.0, safe_float(self._go_interval_edit.text(), 1.0))
        llm_items = [
            (
                row.name_edit.text().strip() or "OpenAI 兼容模型",
                row.model_edit.text().strip(),
                row.url_edit.text().strip(),
                row.key_edit.text().strip(),
                bool(row.enabled_cb.isChecked()),
                max(0.0, safe_float(row.interval_edit.text(), 1.5)),
            )
            for row in self._llm_rows
        ]
        return {
            "enabled": bool(self._tiku_enabled_sw.isChecked()),
            "providers": [p for p in self._provider_order if self._provider_checked.get(p, False)],
            "cover_rate": cover,
            "delay": delay,
            "http_proxy": self._proxy_edit.text().strip(),
            "llm_models": llm_items,
            "siliconflow_key": self._sf_key_edit.text().strip(),
            "siliconflow_model": self._sf_model_edit.text().strip(),
            "siliconflow_endpoint": self._sf_endpoint_edit.text().strip(),
            "tokens": self._tokens_edit.text().strip(),
            "like_model": self._like_model_edit.text().strip(),
            "like_search": bool(self._like_search_sw.isChecked()),
            "like_vision": bool(self._like_vision_sw.isChecked()),
            "go_authorization": self._go_auth_edit.text().strip(),
            "go_min_interval": go_interval,
            "true_list": self._true_list_edit.text().strip(),
            "false_list": self._false_list_edit.text().strip(),
        }

    def _connect_providers_dirty_signals(self) -> None:
        self._tiku_enabled_sw.checkedChanged.connect(self._on_providers_field_changed)
        self._like_search_sw.checkedChanged.connect(self._on_providers_field_changed)
        self._like_vision_sw.checkedChanged.connect(self._on_providers_field_changed)
        for edit in (
            self._cover_rate_edit,
            self._delay_edit,
            self._proxy_edit,
            self._sf_key_edit,
            self._sf_model_edit,
            self._sf_endpoint_edit,
            self._tokens_edit,
            self._like_model_edit,
            self._go_auth_edit,
            self._go_interval_edit,
            self._true_list_edit,
            self._false_list_edit,
        ):
            edit.textChanged.connect(self._on_providers_field_changed)

    def _on_providers_field_changed(self, *_args: Any) -> None:
        if self._loading_config:
            return
        self._refresh_unsaved_indicator(reset_if_clean=False)

    def has_unsaved_providers_changes(self) -> bool:
        return self._capture_providers_snapshot() != self._saved_providers_snapshot

    def is_providers_page_active(self) -> bool:
        return self._stack.currentWidget() is self._page_providers

    def _refresh_unsaved_indicator(self, reset_if_clean: bool = False) -> None:
        if self.has_unsaved_providers_changes():
            self._save_status_kind = "warn"
            color = "#FCD34D" if isDarkTheme() else "#B45309"
            self._save_status_lbl.setText(_UNSAVED_PROVIDERS_HINT)
            self._save_status_lbl.setStyleSheet(f"color: {color};")
            self._save_btn.setText("保存全部设置 *")
        else:
            self._save_btn.setText("保存全部设置")
            if reset_if_clean or self._save_status_kind == "warn":
                self._save_status_kind = "idle"
                self._save_status_lbl.setText(_DEFAULT_SAVE_HINT)
                self._save_status_lbl.setStyleSheet("")

    def _prompt_unsaved_providers_dialog(self) -> int:
        parent = self.window() if self.isVisible() else self
        dlg = _UnsavedProvidersDialog(parent)
        accepted = dlg.exec()
        if not accepted:
            return _UnsavedProvidersDialog.ACTION_STAY
        return int(dlg.choice)

    def confirm_leave_providers_if_dirty(self, require_active: bool = False) -> bool:
        if require_active and not self.is_providers_page_active():
            return True
        if not self.has_unsaved_providers_changes():
            return True
        choice = self._prompt_unsaved_providers_dialog()
        if choice == _UnsavedProvidersDialog.ACTION_STAY:
            return False
        if choice == _UnsavedProvidersDialog.ACTION_LEAVE:
            return True
        if choice == _UnsavedProvidersDialog.ACTION_SAVE:
            self._last_save_ok = None
            self.save_all_requested.emit()
            if self._last_save_ok is False or self.has_unsaved_providers_changes():
                return False
            return True
        return False

    def _on_pivot_clicked(self, route_key: str) -> None:
        if route_key not in self._pages:
            return
        if self.is_providers_page_active() and route_key != "providers":
            if not self.confirm_leave_providers_if_dirty(require_active=True):
                self._pivot.setCurrentItem("providers")
                return
        self._current_pivot_key = route_key
        self._stack.setCurrentWidget(self._pages[route_key])

    # ------------------------------------------------------------------
    # Actions & controller signals
    # ------------------------------------------------------------------

    def _connect_controller_signals(self) -> None:
        c = self._controller
        c.tiku_counts_changed.connect(self._on_tiku_counts_changed)
        c.adapter_status_changed.connect(self._apply_adapter_status)
        c.adapter_action_finished.connect(self._on_adapter_action_finished)
        c.adapter_install_progress.connect(self._on_adapter_install_progress)
        c.adapter_install_finished.connect(self._on_adapter_install_finished)
        c.dashboard_opened.connect(self._on_dashboard_opened)
        c.test_connection_finished.connect(self._on_test_connection_finished)
        c.test_write_finished.connect(self._on_test_write_finished)
        c.sync_pending_finished.connect(self._on_sync_pending_finished)
        c.edge_test_finished.connect(self._on_edge_test_finished)
        c.llm_models_fetched.connect(self._on_llm_models_fetched)
        c.llm_test_finished.connect(self._on_llm_test_finished)
        c.settings_saved.connect(self._on_settings_saved)

    def on_theme_changed(self) -> None:
        self._adapter_service_badge.setStyleSheet(_pill_style(self._adapter_badge_kind))
        if not self._adapter_banner.isHidden():
            self._adapter_banner.setStyleSheet(_banner_style(self._adapter_banner_kind))
        if not self._sf_status_lbl.isHidden():
            self._sf_status_lbl.setStyleSheet(_inline_status_style(self._sf_status_kind))
        for row in self._llm_rows:
            if not row.status_lbl.isHidden():
                row.status_lbl.setStyleSheet(_inline_status_style(row.status_kind))
        if self._save_status_kind in ("ok", "warn", "error"):
            dark = isDarkTheme()
            if self._save_status_kind == "ok":
                save_color = "#86EFAC" if dark else "#15803D"
            elif self._save_status_kind == "warn":
                save_color = "#FCD34D" if dark else "#B45309"
            else:
                save_color = "#FCA5A5" if dark else "#DC2626"
            self._save_status_lbl.setStyleSheet(f"color: {save_color};")
        else:
            self._save_status_lbl.setStyleSheet("")
        edge_exe = find_edge_executable()
        if edge_exe is not None:
            color = "#86EFAC" if isDarkTheme() else "#15803D"
        else:
            color = "#FCD34D" if isDarkTheme() else "#B45309"
        self._edge_path_lbl.setStyleSheet(f"color: {color};")

    def _set_adapter_action_banner(self, kind: str, text: str) -> None:
        self._adapter_banner_kind = kind
        self._adapter_banner.setText(text)
        self._adapter_banner.setStyleSheet(_banner_style(kind))
        self._adapter_banner.setVisible(bool(text))

    def _set_test_buttons_enabled(self, enabled: bool) -> None:
        safe_set_enabled(self._btn_test_conn, enabled)
        safe_set_enabled(self._btn_test_write, enabled)
        safe_set_enabled(self._btn_sync_queue, enabled)

    def _browse_sqlite_db(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "选择 TikuAdapter 的 tiku.db 文件",
            str(app_paths.get_app_dir()),
            "SQLite 数据库 (*.db *.sqlite *.sqlite3);;所有文件 (*.*)",
        )
        if selected:
            self._adapter_sqlite_path_edit.setText(selected)

    def _on_appearance_combo_changed(self, label: str) -> None:
        if self._loading_config:
            return
        mode = APPEARANCE_LABEL_TO_VAL.get(label, "System")
        self.appearance_changed.emit(mode)

    def _on_notify_switch_changed(self, checked: bool) -> None:
        if self._loading_config:
            return
        self._controller.config.ui.notify_on_finish = bool(checked)

    def _on_adapter_start_clicked(self) -> None:
        url = self._adapter_url_edit.text().strip()
        safe_set_enabled(self._btn_adapter_start, False)
        self._set_adapter_action_banner("info", "正在启动本地内置 TikuAdapter 服务…")
        self._controller.start_adapter(url)

    def _on_adapter_stop_clicked(self) -> None:
        url = self._adapter_url_edit.text().strip()
        safe_set_enabled(self._btn_adapter_stop, False)
        self._set_adapter_action_banner("info", "正在停止托管的 TikuAdapter 服务…")
        self._controller.stop_adapter(url)

    def _on_open_dashboard_clicked(self) -> None:
        url = self._adapter_url_edit.text().strip()
        username = self._adapter_username_edit.text().strip()
        password = self._adapter_password_edit.text()
        safe_set_enabled(self._btn_open_dashboard, False)
        self._set_adapter_action_banner("info", "正在自动登录并打开 TikuAdapter Web 后台…")
        self._controller.open_adapter_dashboard(url, username=username, password=password)

    def _on_dashboard_opened(self, res: dict[str, Any]) -> None:
        safe_set_enabled(self._btn_open_dashboard, True)
        if not isinstance(res, dict):
            return
        auto_login = bool(res.get("auto_login"))
        ok = bool(res.get("ok", True))
        msg = str(res.get("message") or "")
        kind = "ok" if auto_login else ("warn" if ok else "error")
        self._set_adapter_action_banner(kind, msg)

    def _on_bind_local_db_clicked(self) -> None:
        db_path = self._controller.get_adapter_db_path()
        self._adapter_sqlite_path_edit.setText(str(db_path))
        self._set_adapter_action_banner(
            "ok", f"已绑定内置数据库路径：{db_path}（建议回写模式保持 http，SQLite 仅作兜底）"
        )

    def _on_test_conn_clicked(self) -> None:
        self._set_test_buttons_enabled(False)
        self._set_adapter_action_banner("info", "正在测试已启用题库的连通性，请稍候…")
        self._controller.test_connection(self._collect_temp_tiku_config())

    def _on_test_write_clicked(self) -> None:
        self._set_test_buttons_enabled(False)
        self._set_adapter_action_banner("info", "正在测试 TikuAdapter 写入接口…")
        self._controller.test_adapter_write(self._collect_temp_tiku_config())

    def _on_sync_pending_clicked(self) -> None:
        self._set_test_buttons_enabled(False)
        self._set_adapter_action_banner("info", "正在同步待回写队列到 TikuAdapter…")
        self._controller.sync_pending_queue(self._collect_temp_tiku_config())

    def _on_test_edge_clicked(self) -> None:
        show_win = bool(self._browser_show_window_sw.isChecked())
        safe_set_enabled(self._btn_test_edge, False)
        self._btn_test_edge.setText("测试中…")
        self._controller.test_edge_fallback(show_win)

    def _set_row_status(self, row: _LlmRowWidgets, kind: str, text: str) -> None:
        row.status_kind = kind
        row.status_lbl.setText(text)
        row.status_lbl.setStyleSheet(_inline_status_style(kind))
        row.status_lbl.setVisible(bool(text))

    def _set_sf_status(self, kind: str, text: str) -> None:
        self._sf_status_kind = kind
        self._sf_status_lbl.setText(text)
        self._sf_status_lbl.setStyleSheet(_inline_status_style(kind))
        self._sf_status_lbl.setVisible(bool(text))

    def _find_llm_row(self, target_id: str) -> _LlmRowWidgets | None:
        for row in self._llm_rows:
            if row.row_id == target_id:
                return row
        return None

    def _on_llm_fetch_clicked(self, row: _LlmRowWidgets) -> None:
        url = row.url_edit.text().strip()
        key = row.key_edit.text().strip()
        proxy = self._proxy_edit.text().strip()
        safe_set_enabled(row.fetch_btn, False)
        row.fetch_btn.setText("获取中…")
        self._set_row_status(row, "info", "正在获取模型列表…")
        self._controller.fetch_llm_models(row.row_id, url, key, proxy)

    def _on_llm_test_clicked(self, row: _LlmRowWidgets) -> None:
        url = row.url_edit.text().strip()
        key = row.key_edit.text().strip()
        model = row.model_edit.text().strip()
        proxy = self._proxy_edit.text().strip()
        safe_set_enabled(row.test_btn, False)
        row.test_btn.setText("测试中…")
        self._set_row_status(row, "info", "正在测试模型连通性…")
        self._controller.test_single_llm(row.row_id, url, key, model, proxy, provider_style="ai")

    def _on_sf_fetch_clicked(self) -> None:
        url = self._sf_endpoint_edit.text().strip() or "https://api.siliconflow.cn/v1/chat/completions"
        key = self._sf_key_edit.text().strip()
        proxy = self._proxy_edit.text().strip()
        safe_set_enabled(self._sf_fetch_btn, False)
        self._sf_fetch_btn.setText("获取中…")
        self._set_sf_status("info", "正在获取模型列表…")
        self._controller.fetch_llm_models("siliconflow", url, key, proxy)

    def _on_sf_test_clicked(self) -> None:
        url = self._sf_endpoint_edit.text().strip() or "https://api.siliconflow.cn/v1/chat/completions"
        key = self._sf_key_edit.text().strip()
        model = self._sf_model_edit.text().strip()
        proxy = self._proxy_edit.text().strip()
        safe_set_enabled(self._sf_test_btn, False)
        self._sf_test_btn.setText("测试中…")
        self._set_sf_status("info", "正在测试模型连通性…")
        self._controller.test_single_llm(
            "siliconflow", url, key, model, proxy, provider_style="siliconflow"
        )

    def _on_llm_models_fetched(self, target_id: str, result: dict[str, Any]) -> None:
        if target_id == "siliconflow":
            model_edit = self._sf_model_edit
            completer_model = self._sf_model_completer_model
            fetch_btn = self._sf_fetch_btn
            set_status = self._set_sf_status
        else:
            row = self._find_llm_row(target_id)
            if row is None:
                return
            model_edit = row.model_edit
            completer_model = row.model_completer_model
            fetch_btn = row.fetch_btn
            set_status = lambda k, t, r=row: self._set_row_status(r, k, t)

        fetch_btn.setEnabled(True)
        fetch_btn.setText("获取模型")

        res = result if isinstance(result, dict) else {}
        models = [str(m).strip() for m in (res.get("models") or []) if str(m).strip()]
        if res.get("ok") and models:
            prev_text = model_edit.text().strip()
            model_edit.clear()
            model_edit.addItems(models)
            model_edit.setText(prev_text if prev_text else models[0])
            completer_model.setStringList(models)
            set_status("ok", f"● 获取到 {len(models)} 个模型，可下拉选择或输入筛选")
        else:
            msg = str(res.get("message") or "未获取到模型列表").strip()
            kind = "warn" if res.get("ok") else "error"
            set_status(kind, f"▲ {msg}，仍可手动输入模型名")

    def _on_llm_test_finished(self, target_id: str, result: dict[str, Any]) -> None:
        if target_id == "siliconflow":
            test_btn = self._sf_test_btn
            set_status = self._set_sf_status
        else:
            row = self._find_llm_row(target_id)
            if row is None:
                return
            test_btn = row.test_btn
            set_status = lambda k, t, r=row: self._set_row_status(r, k, t)

        test_btn.setEnabled(True)
        test_btn.setText("测试")

        res = result if isinstance(result, dict) else {}
        ok = bool(res.get("ok"))
        status = str(res.get("status") or "").strip()
        elapsed_ms = res.get("elapsed_ms")
        answer = str(res.get("answer") or "").strip()
        message = str(res.get("message") or "").strip()
        raw = str(res.get("raw") or "").strip()
        ms_txt = f" ({int(elapsed_ms)}ms)" if elapsed_ms is not None else ""

        if ok:
            ans_part = f" · 答案: {answer}" if answer else ""
            unsaved_tip = (
                "（别忘了点击下方「保存全部设置」）"
                if self.has_unsaved_providers_changes()
                else ""
            )
            set_status("ok", f"● 可用{ms_txt}{ans_part}{unsaved_tip}")
        else:
            detail = message or status or raw or "请求失败"
            is_warn = status.lower() in ("timeout", "rate_limit", "empty", "warn") or "空" in detail or "限流" in detail
            icon = "▲" if is_warn else "×"
            kind = "warn" if is_warn else "error"
            set_status(kind, f"{icon} {detail}{ms_txt}")

    # ------------------------------------------------------------------
    # Controller callbacks
    # ------------------------------------------------------------------

    def _on_tiku_counts_changed(self, local_count: int, pending_count: int) -> None:
        self._adapter_stats_lbl.setText(
            f"本地缓存：{int(local_count)} 条   |   待回写队列：{int(pending_count)} 条"
        )

    def _apply_adapter_status(self, st: dict[str, Any]) -> None:
        if not isinstance(st, dict):
            return
        installed = bool(st.get("installed"))
        running = bool(st.get("running"))
        managed = bool(st.get("managed"))
        detail = str(st.get("detail") or "")
        if not installed and not running:
            badge_text, kind = "● 可选未装", "idle"
        elif managed:
            badge_text, kind = "● 运行中（托管）", "ok"
        elif running:
            badge_text, kind = "● 运行中（外部）", "info"
        else:
            badge_text, kind = "● 已停止", "warn"

        self._adapter_badge_kind = kind
        self._adapter_service_badge.setText(badge_text)
        self._adapter_service_badge.setStyleSheet(_pill_style(kind))
        self._adapter_service_detail_lbl.setText(detail)
        safe_set_enabled(self._btn_adapter_start, installed and not running)
        safe_set_enabled(self._btn_adapter_stop, managed)

    def _on_adapter_action_finished(self, ok: bool, msg: str, st: dict[str, Any]) -> None:
        self._apply_adapter_status(st)
        self._set_adapter_action_banner("ok" if ok else "warn", str(msg))
        self._toast("success" if ok else "warning", "题库服务", str(msg))

    def _on_import_adapter_clicked(self) -> None:
        if self._adapter_downloading:
            return
        selected, _ = QFileDialog.getOpenFileName(
            self,
            "导入 TikuAdapter 程序或压缩包",
            str(app_paths.get_app_dir()),
            "TikuAdapter (*.exe *.zip *.tar.gz *.tgz);;所有文件 (*.*)",
        )
        if not selected:
            return
        safe_set_enabled(self._btn_import_adapter, False)
        safe_set_enabled(self._btn_download_adapter, False)
        self._set_adapter_action_banner("info", "正在校验并导入本地 TikuAdapter…")
        started = self._controller.import_local_adapter(
            selected,
            adapter_url=self._adapter_url_edit.text().strip(),
        )
        if not started:
            safe_set_enabled(self._btn_import_adapter, True)
            safe_set_enabled(self._btn_download_adapter, True)

    def _on_download_adapter_clicked(self) -> None:
        if self._adapter_downloading:
            self._controller.cancel_adapter_download()
            self._set_adapter_action_banner("warn", "正在取消下载…")
            return
        self._adapter_downloading = True
        safe_set_enabled(self._btn_import_adapter, False)
        self._btn_download_adapter.setText("取消下载")
        self._adapter_download_bar.setRange(0, 0)
        self._adapter_download_bar.setVisible(True)
        self._set_adapter_action_banner("info", "正在准备在线下载 TikuAdapter…")
        started = self._controller.download_adapter_online(
            custom_url=self._adapter_mirror_edit.text().strip(),
            proxy=self._proxy_edit.text().strip(),
            adapter_url=self._adapter_url_edit.text().strip(),
        )
        if not started:
            self._adapter_downloading = False
            safe_set_enabled(self._btn_import_adapter, True)
            self._btn_download_adapter.setText("在线下载安装")
            self._adapter_download_bar.setVisible(False)

    def _on_adapter_install_progress(self, downloaded: int, total: int, stage: str) -> None:
        if total > 0:
            pct = max(0, min(100, int(downloaded * 100 / total)))
            self._adapter_download_bar.setRange(0, 100)
            self._adapter_download_bar.setValue(pct)
            dl_mb = downloaded / (1024 * 1024)
            tot_mb = total / (1024 * 1024)
            self._set_adapter_action_banner("info", f"{stage} {dl_mb:.1f} / {tot_mb:.1f} MB ({pct}%)")
        else:
            self._adapter_download_bar.setRange(0, 0)
            if downloaded > 0:
                dl_mb = downloaded / (1024 * 1024)
                self._set_adapter_action_banner("info", f"{stage} {dl_mb:.1f} MB")
            else:
                self._set_adapter_action_banner("info", stage)

    def _on_adapter_install_finished(self, ok: bool, msg: str, st: dict[str, Any]) -> None:
        self._adapter_downloading = False
        safe_set_enabled(self._btn_import_adapter, True)
        safe_set_enabled(self._btn_download_adapter, True)
        self._btn_download_adapter.setText("在线下载安装")
        self._adapter_download_bar.setVisible(False)
        self._adapter_download_bar.setRange(0, 100)
        self._adapter_download_bar.setValue(100 if ok else 0)
        self._apply_adapter_status(st)
        self._set_adapter_action_banner("ok" if ok else "warn", str(msg))
        self._toast("success" if ok else "warning", "TikuAdapter 安装", str(msg))

    def _on_test_connection_finished(self, ok: bool, res: dict[str, Any], err_msg: str) -> None:
        self._set_test_buttons_enabled(True)
        if err_msg:
            self._set_adapter_action_banner("error", f"连通性测试异常：{err_msg}")
            self._toast("error", "测试失败", err_msg)
            return
        res_ok = bool(ok and res.get("ok", True))
        summary = str(res.get("message") or ("连通性测试完成" if res_ok else "存在不可用题库"))
        lines = [summary]
        for item in res.get("results") or []:
            flag = "●" if item.get("ok") else "×"
            prov = item.get("provider", "")
            st = item.get("status", "")
            ans = item.get("answer", "")
            det = item.get("detail", "")
            extra = f" | 答案: {ans}" if ans else ""
            det_s = f" | {det}" if det else ""
            lines.append(f"{flag} {prov}: {st}{extra}{det_s}")
        self._set_adapter_action_banner("ok" if res_ok else "warn", "\n".join(lines))
        self._toast("success" if res_ok else "warning", "题库连通性测试", summary)

    def _on_test_write_finished(self, ok: bool, res: dict[str, Any], err_msg: str) -> None:
        self._set_test_buttons_enabled(True)
        if err_msg:
            self._set_adapter_action_banner("error", f"写入测试异常：{err_msg}")
            self._toast("error", "写入测试失败", err_msg)
            return
        res_ok = bool(ok and res.get("ok", True))
        mode = str(res.get("mode", ""))
        detail = str(res.get("detail", ""))
        msg = f"TikuAdapter 写入测试（{mode}）：{'成功' if res_ok else '失败'} — {detail}"
        self._set_adapter_action_banner("ok" if res_ok else "error", msg)
        self._toast("success" if res_ok else "warning", "TikuAdapter 写入测试", msg)

    def _on_sync_pending_finished(self, ok: bool, res: dict[str, Any], err_msg: str) -> None:
        self._set_test_buttons_enabled(True)
        if err_msg:
            self._set_adapter_action_banner("error", f"同步异常：{err_msg}")
            self._toast("error", "同步失败", err_msg)
            return
        total = int(res.get("total", 0))
        synced = int(res.get("synced", 0))
        failed = int(res.get("failed", 0))
        msg = f"队列同步完成：总计 {total} 条，成功 {synced} 条，失败 {failed} 条"
        self._set_adapter_action_banner("ok" if (ok and failed == 0) else "warn", msg)
        self._toast("success" if (ok and failed == 0) else "warning", "同步待回写队列", msg)

    def _on_edge_test_finished(self, res: dict[str, Any]) -> None:
        self._btn_test_edge.setEnabled(True)
        self._btn_test_edge.setText("测试 Edge 静默启动")
        ok = bool(res.get("ok"))
        msg = str(res.get("message") or "")
        self._toast("success" if ok else "warning", "Edge 兜底测试", msg)

    def _on_settings_saved(self, ok: bool, msg: str) -> None:
        self._last_save_ok = bool(ok)
        dark = isDarkTheme()
        text = str(msg)
        if ok:
            current_snap = self._capture_providers_snapshot()
            saved_snap = self._snapshot_from_tiku_config(self._controller.config.tiku)
            if current_snap == saved_snap:
                self._saved_providers_snapshot = current_snap
                self._save_btn.setText("保存全部设置")
                self._save_status_kind = "ok"
                color = "#86EFAC" if dark else "#15803D"
                self._save_status_lbl.setText(text)
                self._save_status_lbl.setStyleSheet(f"color: {color};")
            elif self.has_unsaved_providers_changes():
                self._refresh_unsaved_indicator(reset_if_clean=False)
            else:
                self._save_btn.setText("保存全部设置")
                self._save_status_kind = "ok"
                color = "#86EFAC" if dark else "#15803D"
                self._save_status_lbl.setText(text)
                self._save_status_lbl.setStyleSheet(f"color: {color};")
        else:
            self._save_status_kind = "error"
            color = "#FCA5A5" if dark else "#DC2626"
            self._save_status_lbl.setText(text if text.startswith("保存失败：") else f"保存失败：{text}")
            self._save_status_lbl.setStyleSheet(f"color: {color};")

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
