# -*- coding: utf-8 -*-
"""Local bundled ``tikuAdapter.exe`` lifecycle manager."""

from __future__ import annotations

import atexit
import json
import os
import secrets
import shutil
import socket
import subprocess
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, IO
from urllib.parse import parse_qs, urlencode, urlparse

import app_paths

_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000 if os.name == "nt" else 0)
DEFAULT_ADAPTER_RELEASE_API = "https://api.github.com/repos/itihey/tikuAdapter/releases/latest"
DEFAULT_ADAPTER_MIRROR_PREFIXES = (
    "https://gh-proxy.com/",
    "https://ghfast.top/",
)
_OPTIONAL_ADAPTER_EXTRAS = ("LICENSE", "README.md", "config.yaml")


class LocalAdapterManager:
    """Manage a local bundled ``tikuAdapter/tikuAdapter.exe`` process.

    - Never kills an externally started instance occupying the target port.
    - Redirects stdout/stderr to ``APP_DIR/logs/tikuAdapter.log``.
    - Registers an ``atexit`` hook to avoid orphan processes when owned.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_file: IO[bytes] | None = None
        self._atexit_registered = False
        self._auto_stop_on_exit = True

    def exe_path(self) -> Path:
        return app_paths.get_adapter_exe_path()

    def exe_exists(self) -> bool:
        return self.exe_path().is_file()

    def db_path(self) -> Path:
        return app_paths.get_adapter_db_path()

    def set_auto_stop_on_exit(self, enabled: bool) -> None:
        with self._lock:
            self._auto_stop_on_exit = bool(enabled)

    @staticmethod
    def parse_host_port(adapter_url: str = "") -> tuple[str, int]:
        raw = (adapter_url or "").strip()
        if not raw:
            return "127.0.0.1", 8060
        if "://" not in raw:
            raw = "http://" + raw
        parsed = urlparse(raw)
        host = parsed.hostname or "127.0.0.1"
        try:
            parsed_port = parsed.port
        except ValueError:
            parsed_port = None
        if parsed_port is not None:
            port = parsed_port
        elif parsed.scheme == "https":
            port = 443
        else:
            port = 8060
        return host, port

    @classmethod
    def is_local_url(cls, adapter_url: str = "") -> bool:
        host, _ = cls.parse_host_port(adapter_url)
        return host.lower() in ("127.0.0.1", "localhost", "::1", "0.0.0.0")

    @staticmethod
    def is_port_open(host: str = "127.0.0.1", port: int = 8060, timeout: float = 0.4) -> bool:
        probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        try:
            with socket.create_connection((probe_host, int(port)), timeout=timeout):
                return True
        except OSError:
            return False

    def dashboard_url(self, adapter_url: str = "") -> str:
        raw = (adapter_url or "").strip()
        is_https = raw.lower().startswith("https://")
        host, port = self.parse_host_port(raw)
        display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        host_part = f"[{display_host}]" if ":" in display_host and not display_host.startswith("[") else display_host
        if is_https:
            return f"https://{host_part}" if int(port) == 443 else f"https://{host_part}:{port}"
        return f"http://{host_part}:{port}"

    @staticmethod
    def _fetch_dashboard_jwt(
        host: str,
        port: int,
        username: str,
        password: str,
        timeout: float = 2.5,
        scheme: str = "http",
    ) -> tuple[str, str]:
        proto = "https" if (scheme or "").strip().lower() == "https" else "http"
        probe_host = "127.0.0.1" if host in ("0.0.0.0", "") else host
        host_part = f"[{probe_host}]" if ":" in probe_host and not probe_host.startswith("[") else probe_host
        query = urlencode({"username": username, "password": password})
        login_url = f"{proto}://{host_part}:{int(port)}/adapter-service/user/login?{query}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        req = urllib.request.Request(login_url, method="GET")
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            return "", f"HTTP {exc.code}，请检查后台账号密码"
        except (urllib.error.URLError, OSError):
            return "", "服务未启动或无法连接"

        try:
            data = json.loads(raw_body)
        except (json.JSONDecodeError, ValueError):
            return "", "登录响应格式异常"
        if not isinstance(data, dict):
            return "", "登录响应格式异常"
        jwt = str(data.get("jwt") or "").strip()
        if not jwt or any(ch.isspace() or ch in ";\r\n" for ch in jwt):
            return "", "未获取到有效登录凭证"
        return jwt, ""

    def _is_managed_alive_locked(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _close_log_locked(self) -> None:
        if self._log_file is not None:
            try:
                self._log_file.close()
            except OSError:
                pass
            self._log_file = None

    def _on_atexit(self) -> None:
        with self._lock:
            should_stop = self._auto_stop_on_exit
        if should_stop:
            self.stop()

    def status(self, adapter_url: str = "") -> dict[str, Any]:
        host, port = self.parse_host_port(adapter_url)
        installed = self.exe_exists()
        with self._lock:
            managed = self._is_managed_alive_locked()
            pid = self._proc.pid if managed and self._proc is not None else None
        port_open = self.is_port_open(host, port)
        running = bool(managed or port_open)
        if not installed and not running:
            detail = "未安装内置组件（可直接使用本地缓存/LLM 或远程服务，也可导入或在线下载）"
        elif managed:
            detail = f"运行中（本程序托管，PID={pid}，{host}:{port}）"
        elif running:
            detail = f"运行中（外部实例，{host}:{port}）"
        else:
            detail = f"已停止（{self.exe_path().name}）"
        return {
            "installed": installed,
            "running": running,
            "managed": managed,
            "pid": pid,
            "host": host,
            "port": port,
            "dashboard_url": self.dashboard_url(adapter_url),
            "db_path": str(self.db_path()),
            "exe_path": str(self.exe_path()),
            "detail": detail,
        }

    def start(self, adapter_url: str = "", timeout_sec: float = 10.0) -> tuple[bool, str]:
        host, port = self.parse_host_port(adapter_url)
        if not self.is_local_url(adapter_url):
            return False, f"当前地址不是本机地址（{host}:{port}），无法由本地托管启动"

        with self._lock:
            if self._is_managed_alive_locked() and self._proc is not None:
                proc = self._proc
                if self.is_port_open(host, port):
                    return True, f"TikuAdapter 服务已在运行（PID={proc.pid}，{host}:{port}）"
                reused_proc = True
            else:
                reused_proc = False
                if self.is_port_open(host, port):
                    return True, f"检测到外部 TikuAdapter 服务已在运行（{host}:{port}），直接复用"

                exe = self.exe_path()
                if not exe.is_file():
                    return False, f"未找到 {exe}"

                log_path = app_paths.get_adapter_log_path()
                self._close_log_locked()
                log_file = log_path.open("ab")
                popen_kwargs: dict[str, Any] = {
                    "cwd": str(exe.parent),
                    "stdout": log_file,
                    "stderr": subprocess.STDOUT,
                    "stdin": subprocess.DEVNULL,
                }
                if os.name == "nt":
                    popen_kwargs["creationflags"] = _CREATE_NO_WINDOW
                try:
                    proc = subprocess.Popen([str(exe)], **popen_kwargs)
                except OSError as exc:
                    try:
                        log_file.close()
                    except OSError:
                        pass
                    return False, f"启动 tikuAdapter 失败：{exc}"

                self._proc = proc
                self._log_file = log_file
                if not self._atexit_registered:
                    atexit.register(self._on_atexit)
                    self._atexit_registered = True

        deadline = time.monotonic() + max(1.0, float(timeout_sec))
        while time.monotonic() < deadline:
            with self._lock:
                if self._proc is not proc:
                    return False, "TikuAdapter 启动已被停止"
                if proc.poll() is not None:
                    code = proc.returncode
                    self._proc = None
                    self._close_log_locked()
                    return False, f"tikuAdapter 启动后意外退出（exit={code}），请查看 logs/tikuAdapter.log"
            if self.is_port_open(host, port, timeout=0.3):
                label = "已就绪" if reused_proc else "已启动"
                return True, f"TikuAdapter {label}（PID={proc.pid}，{host}:{port}）"
            time.sleep(0.25)

        with self._lock:
            timed_out_same = self._proc is proc
        if timed_out_same:
            self.stop()
        return False, f"TikuAdapter 启动超时（{timeout_sec:.0f}s 内未监听 {host}:{port}），请查看 logs/tikuAdapter.log"

    def stop(self) -> tuple[bool, str]:
        with self._lock:
            proc = self._proc
            if proc is None:
                self._close_log_locked()
                return True, "没有由本程序托管的 TikuAdapter 进程"
            self._proc = None

        if proc.poll() is None:
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=3.0)
            except OSError as exc:
                with self._lock:
                    self._close_log_locked()
                return False, f"停止 TikuAdapter 失败：{exc}"

        with self._lock:
            self._close_log_locked()
        return True, "已停止托管的 TikuAdapter 服务"

    def open_dashboard(self, adapter_url: str = "") -> str:
        url = self.dashboard_url(adapter_url)
        webbrowser.open(url)
        return url

    def open_dashboard_auto_login(
        self,
        adapter_url: str = "",
        username: str = "",
        password: str = "",
        *,
        login_timeout: float = 2.5,
        sso_timeout: float = 15.0,
        browser_opener: Callable[[str], Any] | None = None,
    ) -> dict[str, Any]:
        """Log in to a local TikuAdapter instance and open the dashboard via a one-shot cookie redirect."""
        opener = browser_opener or webbrowser.open
        target_url = self.dashboard_url(adapter_url)
        host, port = self.parse_host_port(adapter_url)
        display_host = "127.0.0.1" if host in ("0.0.0.0", "") else host

        if not self.is_local_url(adapter_url):
            opener(target_url)
            return {
                "ok": True,
                "auto_login": False,
                "url": target_url,
                "message": f"远程地址暂不支持自动免登，已直接打开：{target_url}",
            }

        user = (username or "").strip()
        if not user:
            opener(target_url)
            return {
                "ok": True,
                "auto_login": False,
                "url": target_url,
                "message": f"未填写后台用户名，已直接打开：{target_url}",
            }

        scheme = "https" if (adapter_url or "").strip().lower().startswith("https://") else "http"
        jwt, err = self._fetch_dashboard_jwt(
            display_host,
            port,
            user,
            password or "",
            timeout=login_timeout,
            scheme=scheme,
        )
        if not jwt:
            opener(target_url)
            return {
                "ok": True,
                "auto_login": False,
                "url": target_url,
                "message": f"自动登录失败（{err}），已直接打开：{target_url}",
            }

        nonce = secrets.token_urlsafe(24)
        served_event = threading.Event()
        state_lock = threading.Lock()
        consumed = {"done": False}
        host_part = f"[{display_host}]" if ":" in display_host and not display_host.startswith("[") else display_host
        target_redirect = f"{scheme}://{host_part}:{int(port)}/"

        use_ipv6 = display_host == "::1"

        class _OneShotServer(ThreadingHTTPServer):
            allow_reuse_address = True
            daemon_threads = True
            address_family = socket.AF_INET6 if use_ipv6 else socket.AF_INET

        class _SsoHandler(BaseHTTPRequestHandler):
            timeout = 2.0

            def setup(self) -> None:
                super().setup()
                try:
                    self.connection.settimeout(2.0)
                except OSError:
                    pass

            def log_message(self, format: str, *args: Any) -> None:
                return

            def handle(self) -> None:
                try:
                    super().handle()
                except (socket.timeout, TimeoutError, OSError):
                    return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path != "/sso":
                    self.send_response(404)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                req_nonce = (parse_qs(parsed.query).get("nonce") or [""])[0]
                with state_lock:
                    valid = (
                        not consumed["done"]
                        and bool(req_nonce)
                        and secrets.compare_digest(req_nonce, nonce)
                    )
                    if valid:
                        consumed["done"] = True

                if not valid:
                    self.send_response(403)
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return

                self.send_response(302)
                self.send_header(
                    "Set-Cookie",
                    f"token={jwt}; Path=/; Max-Age=15552000; SameSite=Lax",
                )
                self.send_header("Location", target_redirect)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", "0")
                self.end_headers()
                served_event.set()

        bind_addr = ("::1", 0) if use_ipv6 else ("127.0.0.1", 0)
        try:
            server = _OneShotServer(bind_addr, _SsoHandler)
        except OSError as exc:
            opener(target_url)
            return {
                "ok": True,
                "auto_login": False,
                "url": target_url,
                "message": f"创建本地免登跳转失败（{exc}），已直接打开：{target_url}",
            }

        server.timeout = 0.25
        tmp_port = int(server.server_address[1])
        sso_url = f"http://{host_part}:{tmp_port}/sso?nonce={nonce}"

        def _serve() -> None:
            deadline = time.monotonic() + max(0.3, float(sso_timeout))
            try:
                while not served_event.is_set() and time.monotonic() < deadline:
                    server.handle_request()
            finally:
                try:
                    server.server_close()
                except OSError:
                    pass

        threading.Thread(target=_serve, daemon=True, name="adapter-sso-redirect").start()
        opener(sso_url)
        return {
            "ok": True,
            "auto_login": True,
            "url": target_url,
            "sso_url": sso_url,
            "message": f"已自动登录并打开 TikuAdapter Web 后台：{target_url}",
        }

    # ------------------------------------------------------------------
    # Optional runtime installation: local import & online download
    # ------------------------------------------------------------------

    @staticmethod
    def _is_valid_pe_exe(path: Path) -> bool:
        try:
            with path.open("rb") as fh:
                return fh.read(2) == b"MZ"
        except OSError:
            return False

    @staticmethod
    def _build_url_opener(proxy: str = "") -> urllib.request.OpenerDirector:
        p = (proxy or "").strip()
        if p:
            return urllib.request.build_opener(urllib.request.ProxyHandler({"http": p, "https": p}))
        return urllib.request.build_opener()

    @staticmethod
    def _pick_windows_release_asset(assets: list[dict[str, Any]]) -> tuple[str, str]:
        candidates: list[tuple[int, str, str]] = []
        for asset in assets:
            if not isinstance(asset, dict):
                continue
            name = str(asset.get("name") or "").strip()
            url = str(asset.get("browser_download_url") or "").strip()
            low = name.lower()
            if not name or not url or not url.lower().startswith(("http://", "https://")):
                continue
            if not (low.endswith(".zip") or low.endswith(".tar.gz") or low.endswith(".tgz") or low.endswith(".exe")):
                continue
            if "win" not in low and not low.endswith(".exe"):
                continue
            if any(bad in low for bad in ("arm64", "aarch64", "386", "i686", "linux", "darwin", "mac", "armv")):
                continue
            score = 0
            if any(arch in low for arch in ("amd64", "x86_64", "x64")):
                score += 10
            if low.endswith(".zip"):
                score += 4
            elif low.endswith(".tar.gz") or low.endswith(".tgz"):
                score += 3
            if "tikuadapter" in low or "tiku-adapter" in low:
                score += 2
            candidates.append((score, name, url))
        if not candidates:
            return "", ""
        candidates.sort(key=lambda item: item[0], reverse=True)
        _, best_name, best_url = candidates[0]
        return best_name, best_url

    @classmethod
    def _resolve_latest_release_asset(
        cls,
        api_url: str = DEFAULT_ADAPTER_RELEASE_API,
        proxy: str = "",
        timeout: float = 12.0,
    ) -> tuple[str, str, str]:
        opener = cls._build_url_opener(proxy)
        req = urllib.request.Request(
            api_url,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "ChaoxingPilot/1.0",
            },
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            return "", "", f"获取 GitHub Release 元数据失败：{exc}"
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            return "", "", "Release 响应不是有效 JSON"
        if not isinstance(data, dict):
            return "", "", "Release 响应格式异常"
        assets = data.get("assets")
        if not isinstance(assets, list):
            return "", "", "Release 缺少 assets 列表"
        name, url = cls._pick_windows_release_asset(assets)
        if not url:
            return "", "", "未在最新 Release 中找到 Windows x64 安装包"
        return name, url, ""

    @staticmethod
    def _copy_file_atomic(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(dst.parent), prefix=dst.name + ".", suffix=".tmp")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            shutil.copy2(src, tmp_path)
            os.replace(tmp_path, dst)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def _install_from_extracted_dir(
        self,
        extract_root: Path,
        target_dir: Path,
        target_exe: Path,
    ) -> tuple[bool, str]:
        exe_candidates = [p for p in extract_root.rglob("*.exe") if p.is_file()]
        if not exe_candidates:
            return False, "压缩包中未找到 tikuAdapter.exe"
        exe_candidates.sort(
            key=lambda p: (
                0 if p.name.lower() == "tikuadapter.exe" else 1,
                0 if "tikuadapter" in p.name.lower() else 1,
                len(p.parts),
            )
        )
        chosen_exe = exe_candidates[0]
        if not self._is_valid_pe_exe(chosen_exe):
            return False, f"压缩包内的 {chosen_exe.name} 不是有效的 Windows 可执行文件"

        self.stop()
        try:
            self._copy_file_atomic(chosen_exe, target_exe)
            for extra_name in _OPTIONAL_ADAPTER_EXTRAS:
                dst_extra = target_dir / extra_name
                if dst_extra.exists():
                    continue
                matches = [p for p in extract_root.rglob(extra_name) if p.is_file()]
                if matches:
                    self._copy_file_atomic(matches[0], dst_extra)
        except OSError as exc:
            return False, f"安装 TikuAdapter 文件失败：{exc}"

        return True, f"已从压缩包安装内置 TikuAdapter：{target_exe}"

    def import_local_adapter(self, source_path: str | Path) -> tuple[bool, str]:
        """Install ``tikuAdapter.exe`` from a local ``.exe``, ``.zip``, or ``.tar.gz``/``.tgz`` package.

        Existing ``tiku.db`` and ``config.yaml`` files are never overwritten.
        """
        src = Path(source_path)
        if not src.is_file():
            return False, f"未找到所选文件：{src}"

        low_name = src.name.lower()
        is_exe = low_name.endswith(".exe")
        is_zip = low_name.endswith(".zip")
        is_targz = low_name.endswith((".tar.gz", ".tgz"))
        if not (is_exe or is_zip or is_targz):
            return False, "仅支持导入 tikuAdapter.exe、.zip 或 .tar.gz/.tgz 压缩包"

        target_dir = app_paths.get_adapter_dir()
        target_exe = target_dir / "tikuAdapter.exe"

        if is_exe:
            if not self._is_valid_pe_exe(src):
                return False, "所选 .exe 文件头校验失败（非有效 Windows 可执行文件）"
            self.stop()
            try:
                self._copy_file_atomic(src, target_exe)
            except OSError as exc:
                return False, f"复制 tikuAdapter.exe 失败：{exc}"
            return True, f"已安装内置 TikuAdapter：{target_exe}"

        # Safe archive extraction (reject Zip-Slip/Tar-Slip & symlinks; preserve existing DB/config)
        with tempfile.TemporaryDirectory(prefix="tiku_import_") as td:
            extract_root = Path(td).resolve()
            if is_zip:
                try:
                    with zipfile.ZipFile(src, "r") as zf:
                        for info in zf.infolist():
                            norm_name = info.filename.replace("\\", "/")
                            if not norm_name or norm_name.startswith("/") or ":" in norm_name:
                                return False, f"压缩包包含非法路径：{info.filename}"
                            parts = Path(norm_name).parts
                            if ".." in parts:
                                return False, f"压缩包包含越界路径：{info.filename}"
                            dest = (extract_root / norm_name).resolve()
                            if dest != extract_root and extract_root not in dest.parents:
                                return False, f"压缩包路径校验失败：{info.filename}"
                            if info.is_dir():
                                dest.mkdir(parents=True, exist_ok=True)
                                continue
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with zf.open(info, "r") as rf, dest.open("wb") as wf:
                                shutil.copyfileobj(rf, wf)
                except zipfile.BadZipFile:
                    return False, "所选文件不是有效的 .zip 压缩包"
                except OSError as exc:
                    return False, f"解压压缩包失败：{exc}"
            else:
                try:
                    with tarfile.open(src, "r:gz") as tf:
                        for member in tf.getmembers():
                            if member.issym() or member.islnk():
                                return False, f"压缩包包含不安全的链接文件：{member.name}"
                            if not (member.isfile() or member.isdir()):
                                return False, f"压缩包包含不支持的特殊文件：{member.name}"
                            norm_name = member.name.replace("\\", "/")
                            while norm_name.startswith("./"):
                                norm_name = norm_name[2:]
                            if not norm_name or norm_name == ".":
                                continue
                            if norm_name.startswith("/") or ":" in norm_name:
                                return False, f"压缩包包含非法路径：{member.name}"
                            parts = Path(norm_name).parts
                            if ".." in parts:
                                return False, f"压缩包包含越界路径：{member.name}"
                            dest = (extract_root / norm_name).resolve()
                            if dest != extract_root and extract_root not in dest.parents:
                                return False, f"压缩包路径校验失败：{member.name}"
                            if member.isdir():
                                dest.mkdir(parents=True, exist_ok=True)
                                continue
                            rf = tf.extractfile(member)
                            if rf is None:
                                return False, f"无法读取压缩包内容：{member.name}"
                            dest.parent.mkdir(parents=True, exist_ok=True)
                            with rf, dest.open("wb") as wf:
                                shutil.copyfileobj(rf, wf)
                except (tarfile.TarError, EOFError, OSError) as exc:
                    return False, f"解压 .tar.gz 压缩包失败：{exc}"

            return self._install_from_extracted_dir(extract_root, target_dir, target_exe)

    def download_adapter_online(
        self,
        custom_url: str = "",
        proxy: str = "",
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[int, int, str], None] | None = None,
        timeout: float = 30.0,
    ) -> tuple[bool, str]:
        """Download and install official Windows x64 ``tikuAdapter`` with optional mirror/proxy."""
        raw_custom = (custom_url or "").strip()

        def _notify(downloaded: int, total: int, stage: str) -> None:
            if progress_cb is not None:
                try:
                    progress_cb(int(downloaded), int(total), stage)
                except Exception:
                    pass

        def _cancelled() -> bool:
            return cancel_event is not None and cancel_event.is_set()

        if _cancelled():
            return False, "已取消下载"

        candidates: list[str] = []
        low_custom = raw_custom.lower()
        is_direct_file = bool(
            low_custom.startswith(("http://", "https://"))
            and (urlparse(raw_custom).path.lower().endswith((".exe", ".zip", ".tar.gz", ".tgz")))
        )
        if is_direct_file:
            candidates.append(raw_custom)
        else:
            _notify(0, 0, "正在查询最新 Release 版本…")
            asset_name, direct_url, err = self._resolve_latest_release_asset(proxy=proxy)
            if not direct_url:
                return False, err or "未能解析下载地址"
            _notify(0, 0, f"发现安装包：{asset_name}")
            if raw_custom.startswith(("http://", "https://")):
                prefix = raw_custom if raw_custom.endswith("/") else raw_custom + "/"
                candidates.append(prefix + direct_url)
                candidates.append(direct_url)
            else:
                candidates.append(direct_url)
                for mirror in DEFAULT_ADAPTER_MIRROR_PREFIXES:
                    candidates.append(mirror + direct_url)

        target_dir = app_paths.get_adapter_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        opener = self._build_url_opener(proxy)
        last_err = ""

        for idx, url in enumerate(candidates, start=1):
            if _cancelled():
                return False, "已取消下载"
            tmp_path: Path | None = None
            final_tmp: Path | None = None
            try:
                _notify(0, 0, f"正在连接下载源（{idx}/{len(candidates)}）…")
                req = urllib.request.Request(url, headers={"User-Agent": "ChaoxingPilot/1.0"})
                with opener.open(req, timeout=timeout) as resp:
                    total_hdr = resp.headers.get("Content-Length") or "0"
                    try:
                        total = int(total_hdr)
                    except ValueError:
                        total = 0
                    fd, tmp_name = tempfile.mkstemp(dir=str(target_dir), prefix="tiku_dl_", suffix=".part")
                    os.close(fd)
                    tmp_path = Path(tmp_name)
                    downloaded = 0
                    with tmp_path.open("wb") as wf:
                        while True:
                            if _cancelled():
                                return False, "已取消下载"
                            chunk = resp.read(32768)
                            if not chunk:
                                break
                            wf.write(chunk)
                            downloaded += len(chunk)
                            _notify(downloaded, total, f"正在下载（{idx}/{len(candidates)}）…")

                if tmp_path is None or tmp_path.stat().st_size < 4:
                    last_err = f"下载内容为空（{url}）"
                    continue
                with tmp_path.open("rb") as rf:
                    magic = rf.read(4)
                if magic.startswith(b"PK\x03\x04"):
                    detected_suffix = ".zip"
                elif magic.startswith(b"\x1f\x8b"):
                    detected_suffix = ".tar.gz"
                elif magic.startswith(b"MZ"):
                    detected_suffix = ".exe"
                else:
                    last_err = f"下载文件格式无效（非 .zip、.tar.gz 或 .exe，来源：{url}）"
                    continue

                final_tmp = tmp_path.parent / (tmp_path.stem + detected_suffix)
                os.replace(tmp_path, final_tmp)
                tmp_path = None
                _notify(downloaded, downloaded, "正在校验并安装…")
                ok, msg = self.import_local_adapter(final_tmp)
                return ok, msg
            except Exception as exc:
                last_err = f"{type(exc).__name__}: {exc}"
            finally:
                for p in (tmp_path, final_tmp):
                    if p is not None and p.exists():
                        try:
                            p.unlink()
                        except OSError:
                            pass

        return False, f"所有下载源均失败：{last_err or '网络不可达'}"


_default_manager = LocalAdapterManager()


def get_default_manager() -> LocalAdapterManager:
    """Return the process-wide shared ``LocalAdapterManager`` instance."""
    return _default_manager
