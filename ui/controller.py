"""Thread-safe application controller bridging Qt UI and backend services."""

from __future__ import annotations

import itertools
import threading
import time
from typing import Any

from PySide6.QtCore import QObject, Signal

import adapter_manager
import app_paths
from chaoxing import ChaoXing, ChaoXingError, TaskStoppedError
from config_manager import AppConfig, ConfigManager, DEFAULT_VIDEO_SPEED, TikuConfig, clamp_video_speed
from edge_fallback import EdgeFallbackPlayer
import tiku_engine as tiku_engine_mod
from tiku_engine import TikuEngine


class AppController(QObject):
    """Owns application state, background worker threads, and backend bridges."""

    # Logging & live events
    log_received = Signal(str, str, bool)  # level, message, deduplicate
    chaoxing_event = Signal(dict)
    course_banner_changed = Signal(str)

    # Account & courses
    login_state_changed = Signal(str, str)  # idle | loading | ok | error, text
    login_succeeded = Signal(str, list, list)  # nickname, ongoing, over
    login_failed = Signal(str)
    courses_refreshed = Signal(list, list)  # ongoing, over
    courses_refresh_failed = Signal(str)
    overview_loaded = Signal(int, dict)  # course_index, data
    overview_failed = Signal(int, str)  # course_index, error_message

    # Task lifecycle
    task_started = Signal(int)  # selected course count
    task_paused_changed = Signal(bool)  # is_paused
    task_stopping = Signal()
    task_finished = Signal(bool)  # stopped

    # Stats, adapter & tools
    tiku_counts_changed = Signal(int, int)  # cache_count, pending_count
    adapter_status_changed = Signal(dict)
    adapter_action_finished = Signal(bool, str, dict)  # ok, message, status
    adapter_install_progress = Signal(int, int, str)  # downloaded, total, stage
    adapter_install_finished = Signal(bool, str, dict)  # ok, message, status
    dashboard_opened = Signal(dict)  # ok, auto_login, url, message
    test_connection_finished = Signal(bool, dict, str)  # ok, result, error
    test_write_finished = Signal(bool, dict, str)  # ok, result, error
    sync_pending_finished = Signal(bool, dict, str)  # ok, result, error
    edge_test_finished = Signal(dict)
    llm_models_fetched = Signal(str, dict)  # target_id, result_dict
    llm_test_finished = Signal(str, dict)  # target_id, result_dict
    settings_saved = Signal(bool, str)  # ok, message

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)

        self._logger = app_paths.setup_logger("chaoxing_auto")
        self.config: AppConfig = ConfigManager.load()

        # Thread synchronization: pause_event set() == paused, clear() == running
        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._closing = False
        self._state_lock = threading.Lock()
        self._session_gen = 0
        self._login_in_flight = False
        self._adapter_op_lock = threading.Lock()
        self._adapter_threads: list[threading.Thread] = []
        self._adapter_install_in_flight = False
        self._adapter_download_cancel: threading.Event | None = None
        self._task_thread: threading.Thread | None = None
        self._overview_seq = itertools.count(1)

        # Runtime state
        self._logged_in = False
        self._nickname = ""
        self._task_running = False
        self._is_paused = False
        self._last_task_summary: dict[str, Any] = {}
        self._cx: ChaoXing | None = None
        self.ongoing_courses: list[dict[str, Any]] = []
        self.over_courses: list[dict[str, Any]] = []

        # Local TikuAdapter manager & TikuEngine
        self.adapter_mgr = adapter_manager.get_default_manager()
        self.adapter_mgr.set_auto_stop_on_exit(bool(self.config.tiku.adapter_auto_stop))
        self.tiku_engine: TikuEngine | None = self._build_tiku_engine(self.config.tiku)

        # Register app_paths log listener (deduplicated in MonitorView)
        self._log_listener = self._on_app_log
        try:
            app_paths.register_log_listener(self._log_listener)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def logged_in(self) -> bool:
        return self._logged_in

    @property
    def nickname(self) -> str:
        return self._nickname

    @property
    def task_running(self) -> bool:
        return self._task_running

    @property
    def is_paused(self) -> bool:
        return self._is_paused

    @property
    def is_stopping(self) -> bool:
        return self._stop_event.is_set()

    @property
    def last_task_summary(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._last_task_summary)

    # ------------------------------------------------------------------
    # Internal logging / event helpers
    # ------------------------------------------------------------------

    def _safe_emit(self, signal: Any, *args: Any) -> None:
        if self._closing:
            return
        try:
            signal.emit(*args)
        except RuntimeError:
            # Qt object already deleted during shutdown
            pass

    def _build_tiku_engine(self, cfg: TikuConfig) -> TikuEngine | None:
        try:
            return TikuEngine(cfg, log_cb=self._on_engine_log)
        except Exception as exc:
            self._emit_log("warn", f"初始化 TikuEngine 失败：{exc}")
            return None

    def _on_app_log(self, level: str, msg: str) -> None:
        self._safe_emit(self.log_received, level, str(msg), True)

    def _on_engine_log(self, level: str, msg: str) -> None:
        self._safe_emit(self.log_received, level, str(msg), True)

    def _emit_log(self, level: str, msg: str, deduplicate: bool = False) -> None:
        self._safe_emit(self.log_received, level, str(msg), deduplicate)

    def _emit_chaoxing_event(self, event: dict[str, Any]) -> None:
        self._safe_emit(self.chaoxing_event, event)

    # ------------------------------------------------------------------
    # Account & course management
    # ------------------------------------------------------------------

    def login(
        self,
        username: str,
        password: str,
        remember_password: bool = True,
        use_cookies: bool = True,
    ) -> None:
        """Start asynchronous login or cookie restoration."""
        user = (username or "").strip()
        pwd = password or ""
        if not user and not use_cookies:
            self._safe_emit(self.login_failed, "请输入账号和密码。")
            return

        with self._state_lock:
            if self._login_in_flight or self._closing:
                return
            self._login_in_flight = True
            self._session_gen += 1
            gen = self._session_gen

        self.config.account.username = user
        self.config.account.remember_password = bool(remember_password)
        self.config.account.password = pwd if remember_password else ""
        self.config.account.auto_restore_cookies = bool(use_cookies)
        try:
            ConfigManager.save(self.config)
        except Exception:
            pass

        self._safe_emit(self.login_state_changed, "loading", "登录中…")

        if self.tiku_engine is None:
            self.tiku_engine = self._build_tiku_engine(self.config.tiku)

        def worker() -> None:
            try:
                cx = ChaoXing(
                    user,
                    pwd,
                    config=self.config,
                    tiku_engine=self.tiku_engine,
                    event_cb=self._emit_chaoxing_event,
                    stop_event=self._stop_event,
                    pause_event=self._pause_event,
                )
                nickname = cx.login_or_restore(use_cookies=use_cookies)
                ongoing = list(cx.fetch_courses_structured() or [])
                try:
                    over = list(cx.fetch_over_courses_structured() or [])
                except Exception as over_exc:
                    over = []
                    self._emit_log("warn", f"获取已结束课程失败：{over_exc}")

                with self._state_lock:
                    if gen != self._session_gen or self._closing:
                        return
                    self._cx = cx
                    self._logged_in = True
                    self._nickname = str(nickname or "已登录")
                    nick = self._nickname
                    self.ongoing_courses = ongoing
                    self.over_courses = over

                self._safe_emit(self.login_state_changed, "ok", f"已登录: {nick}")
                self._safe_emit(self.login_succeeded, nick, ongoing, over)
                self._emit_log(
                    "ok",
                    f"登录成功：{nick}（进行中 {len(ongoing)} 门，已结束 {len(over)} 门）",
                )
            except Exception as exc:
                with self._state_lock:
                    stale = gen != self._session_gen or self._closing
                if stale:
                    return
                msg = str(exc)
                self._safe_emit(self.login_state_changed, "error", "登录失败")
                self._safe_emit(self.login_failed, msg)
                self._emit_log("error", f"登录失败：{msg}")
            finally:
                with self._state_lock:
                    if gen == self._session_gen:
                        self._login_in_flight = False

        threading.Thread(target=worker, daemon=True, name="cx-login").start()

    def logout(self) -> tuple[bool, str]:
        """Log out current session if no task is running."""
        with self._state_lock:
            if self._task_running:
                return False, "当前有任务正在执行，请先停止任务。"
            self._session_gen += 1
            self._login_in_flight = False
            self._logged_in = False
            self._nickname = ""
            self._cx = None
            self.ongoing_courses = []
            self.over_courses = []
        self._safe_emit(self.login_state_changed, "idle", "未登录")
        self._emit_log("info", "已退出登录。")
        return True, "已退出登录。"

    def refresh_courses(self) -> None:
        """Refresh ongoing and ended courses asynchronously."""
        with self._state_lock:
            cx = self._cx
            logged_in = self._logged_in
            gen = self._session_gen
        if not logged_in or cx is None:
            self._safe_emit(self.courses_refresh_failed, "请先登录账号。")
            return

        def worker() -> None:
            try:
                ongoing = list(cx.fetch_courses_structured() or [])
                try:
                    over = list(cx.fetch_over_courses_structured() or [])
                except Exception as over_exc:
                    over = []
                    self._emit_log("warn", f"刷新已结束课程失败：{over_exc}")
                with self._state_lock:
                    if (
                        gen != self._session_gen
                        or not self._logged_in
                        or self._cx is not cx
                        or self._closing
                    ):
                        return
                    self.ongoing_courses = ongoing
                    self.over_courses = over
                self._safe_emit(self.courses_refreshed, ongoing, over)
                self._emit_log(
                    "ok",
                    f"课程列表已刷新：进行中 {len(ongoing)} 门，已结束 {len(over)} 门。",
                )
            except Exception as exc:
                with self._state_lock:
                    if (
                        gen != self._session_gen
                        or not self._logged_in
                        or self._cx is not cx
                        or self._closing
                    ):
                        return
                msg = str(exc)
                self._safe_emit(self.courses_refresh_failed, msg)
                self._emit_log("error", f"刷新课程失败：{msg}")

        threading.Thread(target=worker, daemon=True, name="cx-refresh").start()

    def fetch_course_overview(self, index: int) -> int:
        """Fetch course chapter/homework/exam overview asynchronously."""
        idx = int(index)
        with self._state_lock:
            req_id = next(self._overview_seq)
            cx = self._cx
        if cx is None:
            self._safe_emit(self.overview_failed, req_id, "请先登录账号。")
            return req_id

        def worker() -> None:
            try:
                data = cx.fetch_course_overview(idx)
                self._safe_emit(self.overview_loaded, req_id, data if isinstance(data, dict) else {})
            except Exception as exc:
                self._safe_emit(self.overview_failed, req_id, str(exc))

        threading.Thread(target=worker, daemon=True, name=f"cx-overview-{req_id}").start()
        return req_id

    # ------------------------------------------------------------------
    # Task execution lifecycle
    # ------------------------------------------------------------------

    def start_tasks(
        self,
        selected_courses: list[dict[str, Any]],
        mode: str,
        options: dict[str, Any] | None = None,
    ) -> bool:
        """Start processing selected courses on a background worker thread."""
        with self._state_lock:
            if self._task_running or self._closing:
                return False
            cx = self._cx
            if not self._logged_in or cx is None:
                need_login = True
            else:
                need_login = False
            if not need_login and not selected_courses:
                no_courses = True
            else:
                no_courses = False
            if not need_login and not no_courses:
                self._stop_event.clear()
                self._pause_event.clear()
                self._is_paused = False
                self._task_running = True

        if need_login:
            self._emit_log("warn", "请先登录账号并选择课程。")
            return False
        if no_courses:
            self._emit_log("warn", "请至少勾选一门课程。")
            return False

        opts = dict(options or {})
        task_cfg = self.config.task
        full_score = bool(opts.get("full_score", task_cfg.full_score))
        no_submit = bool(opts.get("no_submit", task_cfg.no_submit))
        show_prompt = bool(opts.get("show_prompt", task_cfg.show_prompt))
        video_speed = clamp_video_speed(
            opts.get("video_speed", task_cfg.video_speed), DEFAULT_VIDEO_SPEED
        )
        browser_fallback = bool(opts.get("browser_fallback", task_cfg.browser_fallback))
        browser_show_window = bool(opts.get("browser_show_window", task_cfg.browser_show_window))
        chapter_id = str(opts.get("chapter_id") or "").strip() or None
        homework_id = str(opts.get("homework_id") or "").strip() or None
        exam_id = str(opts.get("exam_id") or "").strip() or None

        courses_snapshot = list(selected_courses)
        run_mode = (mode or "all").strip() or "all"
        started_at = time.monotonic()

        with self._state_lock:
            self._last_task_summary = {
                "total_courses": len(courses_snapshot),
                "completed_courses": 0,
                "elapsed_sec": 0.0,
                "error_message": "",
                "stopped": False,
            }

        self._safe_emit(self.task_started, len(courses_snapshot))

        def worker() -> None:
            total_courses = len(courses_snapshot)
            completed_courses = 0
            error_message = ""
            stopped = False
            try:
                for pos, course in enumerate(courses_snapshot, start=1):
                    if self._stop_event.is_set():
                        stopped = True
                        break
                    idx = int(course.get("index", 0))
                    name = str(course.get("name", f"课程 {idx}"))
                    self._safe_emit(
                        self.course_banner_changed,
                        f"[{pos}/{total_courses}] {name}（模式：{run_mode}）",
                    )
                    self._emit_log(
                        "info",
                        f"===== 开始处理课程 [{pos}/{total_courses}] [{idx}] {name} =====",
                    )
                    if run_mode == "over_exam":
                        ok = cx.run_over_course_exam(idx, no_submit=no_submit)
                        self._emit_log(
                            "ok" if ok else "warn",
                            f"已结束课程 [{idx}] {name} 补考结束，结果：{ok}",
                        )
                    else:
                        cx.run_course_task(
                            idx,
                            mode=run_mode,
                            chapter_id=chapter_id,
                            homework_id=homework_id,
                            exam_id=exam_id,
                            show_prompt=show_prompt,
                            no_submit=no_submit,
                            full_score=full_score,
                            video_speed=video_speed,
                            browser_fallback=browser_fallback,
                            browser_show_window=browser_show_window,
                        )
                    completed_courses += 1
                    self._emit_log("ok", f"===== 完成课程 [{idx}] {name} =====")
            except TaskStoppedError:
                stopped = True
                self._emit_log("warn", "任务已被用户手动停止。")
            except ChaoXingError as exc:
                error_message = str(exc).strip() or exc.__class__.__name__
                self._emit_log("error", f"执行失败：{exc}")
            except Exception as exc:
                error_message = str(exc).strip() or exc.__class__.__name__
                self._emit_log("error", f"执行出现未预期异常：{exc}")
            finally:
                elapsed_sec = max(0.0, time.monotonic() - started_at)
                with self._state_lock:
                    self._last_task_summary = {
                        "total_courses": total_courses,
                        "completed_courses": completed_courses,
                        "elapsed_sec": elapsed_sec,
                        "error_message": error_message,
                        "stopped": stopped,
                    }
                    self._task_running = False
                    self._is_paused = False
                    self._pause_event.clear()
                    self._task_thread = None
                self.refresh_tiku_counts()
                self._safe_emit(self.task_finished, stopped)

        t = threading.Thread(target=worker, daemon=True, name="cx-runner")
        with self._state_lock:
            self._task_thread = t
        t.start()
        return True

    def wait_task_stopped(self, timeout: float = 3.0) -> bool:
        """Wait up to ``timeout`` seconds for the active task thread to exit."""
        with self._state_lock:
            t = self._task_thread
        if t is None or not t.is_alive() or t is threading.current_thread():
            return True
        t.join(timeout=max(0.0, float(timeout)))
        return not t.is_alive()

    def toggle_pause(self) -> bool:
        """Toggle pause state. Returns the new ``is_paused`` value."""
        with self._state_lock:
            if not self._task_running or self._stop_event.is_set():
                return False
            if self._is_paused:
                self._is_paused = False
                self._pause_event.clear()
                new_paused = False
            else:
                self._is_paused = True
                self._pause_event.set()
                new_paused = True
        self._safe_emit(self.task_paused_changed, new_paused)
        self._emit_log(
            "warn" if new_paused else "info",
            "任务已暂停（当前请求完成后挂起）。" if new_paused else "任务已继续运行。",
        )
        return new_paused

    def stop_tasks(self) -> None:
        """Signal the active task worker to stop cleanly."""
        with self._state_lock:
            if not self._task_running:
                return
            self._stop_event.set()
            self._is_paused = False
            self._pause_event.clear()
        self._safe_emit(self.task_stopping)
        self._emit_log("warn", "已发送停止信号，等待当前步骤退出…")

    # ------------------------------------------------------------------
    # Local TikuAdapter lifecycle
    # ------------------------------------------------------------------

    def _track_adapter_thread(self, t: threading.Thread) -> None:
        with self._adapter_op_lock:
            self._adapter_threads = [x for x in self._adapter_threads if x.is_alive()]
            self._adapter_threads.append(t)

    def _start_adapter_guarded(self, adapter_url: str) -> tuple[bool, str]:
        if self._closing:
            return False, "程序正在退出，已取消启动 TikuAdapter。"
        ok, msg = self.adapter_mgr.start(adapter_url)
        if self._closing:
            try:
                self.adapter_mgr.stop()
            except Exception:
                pass
            return False, "程序正在退出，已停止刚启动的 TikuAdapter。"
        return bool(ok), str(msg)

    def init_local_adapter(self) -> None:
        """Probe (and optionally auto-start) local bundled TikuAdapter asynchronously."""
        if self._closing:
            return
        adapter_url = self.config.tiku.adapter_url or ""
        auto_start = (
            bool(self.config.tiku.enabled)
            and bool(self.config.tiku.adapter_auto_start)
            and "TikuAdapter" in (self.config.tiku.providers or [])
        )

        def worker() -> None:
            if auto_start and self.adapter_mgr.exe_exists() and self.adapter_mgr.is_local_url(adapter_url):
                if self._closing:
                    return
                st0 = self.adapter_mgr.status(adapter_url)
                if not st0.get("running"):
                    ok, msg = self._start_adapter_guarded(adapter_url)
                    self._emit_log("ok" if ok else "warn", msg)
            if self._closing:
                return
            st = self.adapter_mgr.status(adapter_url)
            self._safe_emit(self.adapter_status_changed, st)

        t = threading.Thread(target=worker, daemon=True, name="adapter-init")
        self._track_adapter_thread(t)
        t.start()

    def start_adapter(self, adapter_url: str = "") -> None:
        if self._closing:
            return
        url = (adapter_url or self.config.tiku.adapter_url or "").strip()

        def worker() -> None:
            ok, msg = self._start_adapter_guarded(url)
            if self._closing:
                return
            st = self.adapter_mgr.status(url)
            self._safe_emit(self.adapter_status_changed, st)
            self._safe_emit(self.adapter_action_finished, bool(ok), str(msg), st)
            self._emit_log("ok" if ok else "warn", str(msg))

        t = threading.Thread(target=worker, daemon=True, name="adapter-start")
        self._track_adapter_thread(t)
        t.start()

    def stop_adapter(self, adapter_url: str = "") -> None:
        url = (adapter_url or self.config.tiku.adapter_url or "").strip()

        def worker() -> None:
            ok, msg = self.adapter_mgr.stop()
            st = self.adapter_mgr.status(url)
            self._safe_emit(self.adapter_status_changed, st)
            self._safe_emit(self.adapter_action_finished, bool(ok), str(msg), st)
            self._emit_log("ok" if ok else "warn", str(msg))

        t = threading.Thread(target=worker, daemon=True, name="adapter-stop")
        self._track_adapter_thread(t)
        t.start()

    def open_adapter_dashboard(
        self,
        adapter_url: str = "",
        username: str | None = None,
        password: str | None = None,
    ) -> str:
        url = (adapter_url or self.config.tiku.adapter_url or "").strip()
        user = (self.config.tiku.adapter_username or "admin") if username is None else username
        pwd = (self.config.tiku.adapter_password or "") if password is None else password
        target_url = self.adapter_mgr.dashboard_url(url)

        def worker() -> None:
            try:
                res = self.adapter_mgr.open_dashboard_auto_login(url, user, pwd)
                res_dict = res if isinstance(res, dict) else {
                    "ok": True,
                    "auto_login": False,
                    "url": target_url,
                    "message": f"已打开 TikuAdapter Web 后台：{target_url}",
                }
            except Exception as exc:
                res_dict = {
                    "ok": False,
                    "auto_login": False,
                    "url": target_url,
                    "message": f"打开 Web 后台失败：{exc}",
                }
            self._safe_emit(self.dashboard_opened, res_dict)
            self._emit_log(
                "ok" if res_dict.get("auto_login") else ("info" if res_dict.get("ok") else "warn"),
                str(res_dict.get("message") or ""),
            )

        threading.Thread(target=worker, daemon=True, name="adapter-open-dashboard").start()
        return target_url

    def import_local_adapter(self, source_path: str, adapter_url: str = "") -> bool:
        """Import a local ``tikuAdapter.exe`` or ``.zip`` addon package asynchronously."""
        with self._adapter_op_lock:
            if self._closing or self._adapter_install_in_flight:
                return False
            self._adapter_install_in_flight = True
        url = (adapter_url or self.config.tiku.adapter_url or "").strip()

        def worker() -> None:
            ok, msg = False, ""
            try:
                ok, msg = self.adapter_mgr.import_local_adapter(source_path)
                if ok and self.tiku_engine is not None and hasattr(self.tiku_engine, "reset_local_adapter_offline_cache"):
                    self.tiku_engine.reset_local_adapter_offline_cache()
            except Exception as exc:
                ok, msg = False, f"导入失败：{exc}"
            finally:
                with self._adapter_op_lock:
                    self._adapter_install_in_flight = False
            st = self.adapter_mgr.status(url)
            self._safe_emit(self.adapter_status_changed, st)
            self._safe_emit(self.adapter_install_finished, bool(ok), str(msg), st)
            self._emit_log("ok" if ok else "warn", str(msg))

        t = threading.Thread(target=worker, daemon=True, name="adapter-import")
        self._track_adapter_thread(t)
        t.start()
        return True

    def download_adapter_online(
        self,
        custom_url: str = "",
        proxy: str = "",
        adapter_url: str = "",
    ) -> bool:
        """Download and install official Windows x64 ``tikuAdapter`` asynchronously."""
        cancel_ev = threading.Event()
        with self._adapter_op_lock:
            if self._closing or self._adapter_install_in_flight:
                return False
            self._adapter_install_in_flight = True
            self._adapter_download_cancel = cancel_ev
        url = (adapter_url or self.config.tiku.adapter_url or "").strip()
        last_emit = [0.0]

        def _on_progress(downloaded: int, total: int, stage: str) -> None:
            now = time.monotonic()
            if downloaded > 0 and downloaded < total and (now - last_emit[0]) < 0.08:
                return
            last_emit[0] = now
            self._safe_emit(self.adapter_install_progress, int(downloaded), int(total), str(stage))

        def worker() -> None:
            ok, msg = False, ""
            try:
                ok, msg = self.adapter_mgr.download_adapter_online(
                    custom_url=custom_url,
                    proxy=proxy,
                    cancel_event=cancel_ev,
                    progress_cb=_on_progress,
                )
                if ok and self.tiku_engine is not None and hasattr(self.tiku_engine, "reset_local_adapter_offline_cache"):
                    self.tiku_engine.reset_local_adapter_offline_cache()
            except Exception as exc:
                ok, msg = False, f"下载安装失败：{exc}"
            finally:
                with self._adapter_op_lock:
                    self._adapter_install_in_flight = False
                    if self._adapter_download_cancel is cancel_ev:
                        self._adapter_download_cancel = None
            st = self.adapter_mgr.status(url)
            self._safe_emit(self.adapter_status_changed, st)
            self._safe_emit(self.adapter_install_finished, bool(ok), str(msg), st)
            self._emit_log("ok" if ok else "warn", str(msg))

        t = threading.Thread(target=worker, daemon=True, name="adapter-download")
        self._track_adapter_thread(t)
        t.start()
        return True

    def cancel_adapter_download(self) -> None:
        """Signal an in-flight online TikuAdapter download to abort cleanly."""
        with self._adapter_op_lock:
            ev = self._adapter_download_cancel
        if ev is not None:
            ev.set()

    def get_adapter_db_path(self) -> str:
        return str(self.adapter_mgr.db_path())

    # ------------------------------------------------------------------
    # TikuEngine diagnostics, sync & Edge test
    # ------------------------------------------------------------------

    def _make_temp_engine(self, tiku_cfg: TikuConfig | None) -> TikuEngine:
        cfg = tiku_cfg if tiku_cfg is not None else self.config.tiku
        return TikuEngine(cfg, log_cb=self._on_engine_log)

    def test_connection(self, tiku_cfg: TikuConfig | None = None) -> None:
        try:
            engine = self._make_temp_engine(tiku_cfg)
        except Exception as exc:
            self._safe_emit(self.test_connection_finished, False, {}, f"初始化引擎失败：{exc}")
            return

        def worker() -> None:
            try:
                res = engine.test_connection()
                res_dict = res if isinstance(res, dict) else {}
                ok = bool(res_dict.get("ok"))
                self._safe_emit(self.test_connection_finished, ok, res_dict, "")
            except Exception as exc:
                self._safe_emit(self.test_connection_finished, False, {}, str(exc))

        threading.Thread(target=worker, daemon=True, name="tiku-test-conn").start()

    def test_adapter_write(self, tiku_cfg: TikuConfig | None = None) -> None:
        try:
            engine = self._make_temp_engine(tiku_cfg)
        except Exception as exc:
            self._safe_emit(self.test_write_finished, False, {}, f"初始化引擎失败：{exc}")
            return

        def worker() -> None:
            try:
                res = engine.test_adapter_write()
                res_dict = res if isinstance(res, dict) else {}
                ok = bool(res_dict.get("ok"))
                self.refresh_tiku_counts()
                self._safe_emit(self.test_write_finished, ok, res_dict, "")
            except Exception as exc:
                self._safe_emit(self.test_write_finished, False, {}, str(exc))

        threading.Thread(target=worker, daemon=True, name="tiku-test-write").start()

    def sync_pending_queue(self, tiku_cfg: TikuConfig | None = None) -> None:
        try:
            engine = self._make_temp_engine(tiku_cfg)
        except Exception as exc:
            self._safe_emit(self.sync_pending_finished, False, {}, f"初始化引擎失败：{exc}")
            return

        def worker() -> None:
            try:
                res = engine.sync_pending_queue()
                res_dict = res if isinstance(res, dict) else {}
                failed = int(res_dict.get("failed", 0))
                total = int(res_dict.get("total", 0))
                synced = int(res_dict.get("synced", 0))
                msg = f"队列同步完成：总计 {total} 条，成功 {synced} 条，失败 {failed} 条"
                self._emit_log("cache" if failed == 0 else "warn", msg)
                self.refresh_tiku_counts()
                self._safe_emit(self.sync_pending_finished, failed == 0, res_dict, "")
            except Exception as exc:
                self._safe_emit(self.sync_pending_finished, False, {}, str(exc))

        threading.Thread(target=worker, daemon=True, name="tiku-sync").start()

    def test_edge_fallback(self, show_window: bool = False) -> None:
        show_win = bool(show_window)

        def worker() -> None:
            try:
                res = EdgeFallbackPlayer.test_launch(show_window=show_win)
                res_dict = res if isinstance(res, dict) else {"ok": bool(res), "message": str(res)}
            except Exception as exc:
                res_dict = {"ok": False, "message": str(exc)}
            ok = bool(res_dict.get("ok"))
            msg = str(res_dict.get("message") or "")
            if msg:
                self._emit_log("ok" if ok else "warn", msg)
            self._safe_emit(self.edge_test_finished, res_dict)

        threading.Thread(target=worker, daemon=True, name="edge-test").start()

    def fetch_llm_models(
        self,
        target_id: str,
        url: str,
        api_key: str,
        http_proxy: str = "",
    ) -> None:
        def worker() -> None:
            try:
                res = tiku_engine_mod.fetch_llm_models(
                    url=url,
                    api_key=api_key,
                    http_proxy=http_proxy,
                )
                res_dict = res if isinstance(res, dict) else {"ok": False, "models": [], "endpoint": "", "message": "返回格式异常"}
            except Exception as exc:
                res_dict = {
                    "ok": False,
                    "models": [],
                    "endpoint": "",
                    "message": str(exc),
                }
            self._safe_emit(self.llm_models_fetched, str(target_id), res_dict)

        threading.Thread(target=worker, daemon=True, name="llm-fetch-models").start()

    def test_single_llm(
        self,
        target_id: str,
        url: str,
        api_key: str,
        model: str,
        http_proxy: str = "",
        provider_style: str = "ai",
    ) -> None:
        def worker() -> None:
            try:
                res = tiku_engine_mod.test_single_llm(
                    url=url,
                    api_key=api_key,
                    model=model,
                    http_proxy=http_proxy,
                    provider_style=provider_style,
                )
                res_dict = res if isinstance(res, dict) else {"ok": False, "status": "error", "elapsed_ms": 0, "answer": "", "raw": "", "message": "返回格式异常"}
            except Exception as exc:
                res_dict = {
                    "ok": False,
                    "status": "error",
                    "elapsed_ms": 0,
                    "answer": "",
                    "raw": "",
                    "message": str(exc),
                }
            self._safe_emit(self.llm_test_finished, str(target_id), res_dict)

        threading.Thread(target=worker, daemon=True, name="llm-test-single").start()

    # ------------------------------------------------------------------
    # Config persistence, stats & shutdown
    # ------------------------------------------------------------------

    def save_config(
        self,
        cfg: AppConfig | None = None,
        rebuild_engine: bool = True,
        emit_signal: bool = True,
    ) -> bool:
        target_cfg = cfg if cfg is not None else self.config
        self.config = target_cfg
        try:
            ConfigManager.save(self.config)
            self.adapter_mgr.set_auto_stop_on_exit(bool(self.config.tiku.adapter_auto_stop))
            if rebuild_engine:
                self.tiku_engine = self._build_tiku_engine(self.config.tiku)
                if self._cx is not None and hasattr(self._cx, "tiku_engine"):
                    self._cx.tiku_engine = self.tiku_engine
                if self._cx is not None:
                    self._cx.browser_fallback = bool(self.config.task.browser_fallback)
                    self._cx.browser_show_window = bool(self.config.task.browser_show_window)
                self.refresh_tiku_counts()
            msg = f"设置已保存到 {app_paths.get_config_path()}（{time.strftime('%H:%M:%S')}）"
            if emit_signal:
                self._safe_emit(self.settings_saved, True, msg)
            if rebuild_engine:
                self._emit_log("ok", "题库与 LLM 设置已保存。")
            return True
        except Exception as exc:
            msg = f"保存失败：{exc}"
            if emit_signal:
                self._safe_emit(self.settings_saved, False, msg)
            return False

    def get_tiku_stats(self) -> dict[str, int]:
        """Return cache/pending counts and engine hit counters."""
        engine = self.tiku_engine
        cache_n = 0
        pending_n = 0
        bank_hits = 0
        llm_hits = 0
        adapter_synced = 0
        if engine is not None:
            try:
                cache_n = int(engine.cache_count())
            except Exception:
                cache_n = 0
            try:
                pending_n = int(engine.pending_count())
            except Exception:
                pending_n = 0
            try:
                stats = getattr(engine, "stats", {}) or {}
                bank_hits = (
                    int(stats.get("cache_hits", 0))
                    + int(stats.get("adapter_hits", 0))
                    + int(stats.get("bank_hits", 0))
                )
                llm_hits = int(stats.get("llm_hits", 0))
                adapter_synced = int(stats.get("adapter_synced", 0))
            except Exception:
                pass
        return {
            "cache_count": cache_n,
            "pending_count": pending_n,
            "bank_hits": bank_hits,
            "llm_hits": llm_hits,
            "adapter_synced": adapter_synced,
        }

    def refresh_tiku_counts(self) -> tuple[int, int]:
        stats = self.get_tiku_stats()
        cache_n = stats["cache_count"]
        pending_n = stats["pending_count"]
        self._safe_emit(self.tiku_counts_changed, cache_n, pending_n)
        return cache_n, pending_n

    def shutdown(self) -> None:
        """Stop active workers, close browser fallback, and stop managed adapter."""
        self._closing = True
        self._stop_event.set()
        self._pause_event.clear()
        self.cancel_adapter_download()

        try:
            app_paths.unregister_log_listener(self._log_listener)
        except Exception:
            pass

        with self._adapter_op_lock:
            pending_adapter_threads = list(self._adapter_threads)
        deadline = time.monotonic() + 2.5
        for t in pending_adapter_threads:
            if t is threading.current_thread() or not t.is_alive():
                continue
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            try:
                t.join(timeout=remaining)
            except Exception:
                pass

        try:
            if self._cx is not None and hasattr(self._cx, "close_browser_fallback"):
                self._cx.close_browser_fallback()
        except Exception:
            pass

        try:
            if bool(self.config.tiku.adapter_auto_stop):
                self.adapter_mgr.stop()
        except Exception:
            pass
