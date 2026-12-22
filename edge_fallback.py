"""System Microsoft Edge lazy silent headless CDP fallback player.

Pure Python standard library implementation (zero extra pip dependencies):
- Discovers system Microsoft Edge (``msedge.exe``) without bundling a browser.
- Stores browser profile data portably under ``APP_DIR/data/browser_profile``.
- Launches in ``--headless=new`` mode by default (no popup, no taskbar icon,
  no console flash, muted audio, anti-background-throttling flags).
- Connects to DevTools Protocol (CDP) over loopback ``127.0.0.1`` using a
  minimal RFC 6455 WebSocket client.
- Injects ``requests.Session`` cookies and drives Chaoxing's real video iframe
  so the official player reports heartbeats itself.
"""

from __future__ import annotations

import atexit
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import app_paths

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_CLEAN_EDGE_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)

_WINDOWS_EDGE_CANDIDATES = (
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
)

# Hides navigator.webdriver in headless mode.
_STEALTH_JS = (
    "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
)


def find_edge_executable(custom_path: str = "") -> Path | None:
    """Locate an installed Microsoft Edge (or Chromium fallback) executable."""
    if custom_path:
        candidate = Path(custom_path).expanduser()
        if candidate.is_file():
            return candidate

    candidates: list[Path] = list(_WINDOWS_EDGE_CANDIDATES)
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        candidates.append(
            Path(local_app_data) / "Microsoft" / "Edge" / "Application" / "msedge.exe"
        )
    for path in candidates:
        if path.is_file():
            return path

    for name in ("msedge", "microsoft-edge", "chrome", "chromium"):
        found = shutil.which(name)
        if found:
            return Path(found)
    return None


def build_edge_launch_args(
    port: int,
    profile_dir: Path,
    show_window: bool = False,
) -> list[str]:
    """Build quiet, anti-popup, anti-occlusion Edge launch arguments."""
    args = [
        f"--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={int(port)}",
        "--remote-allow-origins=*",
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-sync",
        "--disable-extensions",
        "--disable-blink-features=AutomationControlled",
        "--disable-features=msWebOOUI,msPdfOOUI,msSmartScreenProtection,CalculateNativeWinOcclusion",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
        "--disable-background-timer-throttling",
        "--autoplay-policy=no-user-gesture-required",
        "--mute-audio",
        "--window-size=1020,660",
    ]
    if not show_window:
        args.extend(
            [
                "--headless=new",
                f"--user-agent={_CLEAN_EDGE_UA}",
            ]
        )
    args.append("about:blank")
    return args


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("WebSocket connection closed unexpectedly")
        buf.extend(chunk)
    return bytes(buf)


class _MinimalWebSocket:
    """Minimal pure-stdlib RFC 6455 client over plain loopback TCP."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        parsed = urlparse(ws_url)
        if parsed.scheme != "ws":
            raise ValueError(f"Unsupported WebSocket scheme: {parsed.scheme}")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 80
        path = parsed.path or "/"
        if parsed.query:
            path = f"{path}?{parsed.query}"

        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._send_lock = threading.Lock()
        self._closed = False
        self._extra = bytearray()

        ws_key = base64.b64encode(os.urandom(16)).decode("ascii")
        expected_accept = base64.b64encode(
            hashlib.sha1((ws_key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {ws_key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )
        self._sock.sendall(req.encode("ascii"))

        header_bytes = bytearray()
        while b"\r\n\r\n" not in header_bytes:
            chunk = self._sock.recv(4096)
            if not chunk:
                self.close()
                raise ConnectionError("WebSocket handshake failed: EOF")
            header_bytes.extend(chunk)
            if len(header_bytes) > 65536:
                self.close()
                raise ConnectionError("WebSocket handshake headers too large")

        sep_idx = header_bytes.index(b"\r\n\r\n") + 4
        raw_headers = header_bytes[:sep_idx].decode("iso-8859-1", errors="replace")
        self._extra.extend(header_bytes[sep_idx:])

        lines = raw_headers.split("\r\n")
        if not lines or "101" not in lines[0]:
            self.close()
            raise ConnectionError(f"WebSocket handshake rejected: {lines[0] if lines else ''}")

        headers: dict[str, str] = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()

        accept = headers.get("sec-websocket-accept", "")
        if accept != expected_accept:
            self.close()
            raise ConnectionError("Invalid Sec-WebSocket-Accept header")

    def _read_exact(self, n: int) -> bytes:
        if len(self._extra) >= n:
            out = bytes(self._extra[:n])
            del self._extra[:n]
            return out
        buf = bytearray(self._extra)
        self._extra.clear()
        remaining = n - len(buf)
        buf.extend(_recv_exact(self._sock, remaining))
        return bytes(buf)

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise ConnectionError("WebSocket is closed")
        mask_key = os.urandom(4)
        length = len(payload)
        header = bytearray()
        header.append(0x80 | (opcode & 0x0F))
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask_key)

        masked = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))
        with self._send_lock:
            self._sock.sendall(bytes(header) + masked)

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def recv_text(self, timeout: float | None = 15.0) -> str:
        if timeout is not None:
            self._sock.settimeout(timeout)

        fragments = bytearray()
        in_fragment = False

        while True:
            b0, b1 = self._read_exact(2)
            fin = (b0 & 0x80) != 0
            opcode = b0 & 0x0F
            masked = (b1 & 0x80) != 0
            length = b1 & 0x7F

            if length == 126:
                length = struct.unpack("!H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._read_exact(8))[0]

            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length > 0 else b""
            if masked:
                payload = bytes(b ^ mask_key[i & 3] for i, b in enumerate(payload))

            if opcode == 0x8:  # Close
                self.close()
                raise ConnectionError("WebSocket closed by remote peer")
            if opcode == 0x9:  # Ping -> auto Pong
                try:
                    self._send_frame(0xA, payload)
                except OSError:
                    pass
                continue
            if opcode == 0xA:  # Pong
                continue

            if opcode == 0x0:  # Continuation
                if in_fragment:
                    fragments.extend(payload)
                    if fin:
                        return fragments.decode("utf-8", errors="replace")
                continue

            if opcode in (0x1, 0x2):
                if fin and not in_fragment:
                    return payload.decode("utf-8", errors="replace")
                in_fragment = True
                fragments = bytearray(payload)
                if fin:
                    return fragments.decode("utf-8", errors="replace")

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._sock.close()
        except OSError:
            pass


class _CDPClient:
    """Thread-safe minimal Chrome DevTools Protocol JSON-RPC client."""

    def __init__(self, ws_url: str, timeout: float = 15.0) -> None:
        self._ws = _MinimalWebSocket(ws_url, timeout=timeout)
        self._lock = threading.Lock()
        self._next_id = 0

    def call(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        with self._lock:
            self._next_id += 1
            msg_id = self._next_id
            payload: dict[str, Any] = {"id": msg_id, "method": method}
            if params:
                payload["params"] = params
            self._ws.send_text(json.dumps(payload, ensure_ascii=False))

            deadline = time.monotonic() + max(0.5, timeout)
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"CDP call timed out: {method}")
                raw = self._ws.recv_text(timeout=remaining)
                try:
                    data = json.loads(raw)
                except ValueError:
                    continue
                if data.get("id") != msg_id:
                    continue
                if "error" in data and data["error"]:
                    err = data["error"]
                    raise RuntimeError(f"CDP error in {method}: {err}")
                result = data.get("result")
                return result if isinstance(result, dict) else {}

    def close(self) -> None:
        self._ws.close()


def _build_video_drive_js(target_object_id: str, action: str) -> str:
    """Return JS snippet that locates Chaoxing's video iframe and controls playback."""
    oid_json = json.dumps(target_object_id or "")
    action_json = json.dumps(action)
    return (
        "(function(targetOid, action){"
        "const iframes = Array.from(document.querySelectorAll("
        "'iframe.ans-attach-online, iframe[module=insertvideo]'"
        "));"
        "let picked = null;"
        "if (targetOid) {"
        "  picked = iframes.find(f => (f.getAttribute('data') || '').indexOf(targetOid) !== -1) || null;"
        "}"
        "if (!picked) {"
        "  picked = iframes.find(f => {"
        "    const p = f.parentElement;"
        "    return !(p && p.classList && p.classList.contains('ans-job-finished'));"
        "  }) || iframes[0] || null;"
        "}"
        "const parent = picked ? picked.parentElement : null;"
        "const finished = !!(parent && parent.classList && parent.classList.contains('ans-job-finished'));"
        "if (!picked) {"
        "  return {found: false, hasIframe: false, ready: document.readyState === 'complete',"
        "          currentTime: 0, duration: 0, ended: false, paused: true, finished: false};"
        "}"
        "let v = null;"
        "try { v = picked.contentDocument && picked.contentDocument.querySelector('video'); } catch (e) {}"
        "if (!v) {"
        "  return {found: false, hasIframe: true, ready: document.readyState === 'complete',"
        "          currentTime: 0, duration: 0, ended: false, paused: true, finished: finished};"
        "}"
        "if (action === 'play') {"
        "  v.muted = true;"
        "  try { v.playbackRate = 1; } catch (e) {}"
        "  const p = v.play();"
        "  if (p && p.catch) p.catch(() => {});"
        "} else if (action === 'pause') {"
        "  if (!v.paused) v.pause();"
        "}"
        "const d = Number(v.duration);"
        "return {"
        "  found: true,"
        "  hasIframe: true,"
        "  ready: document.readyState === 'complete',"
        "  currentTime: Number.isFinite(v.currentTime) ? v.currentTime : 0,"
        "  duration: Number.isFinite(d) ? d : 0,"
        "  ended: !!v.ended,"
        "  paused: !!v.paused,"
        "  finished: finished"
        "};"
        f"}})({oid_json}, {action_json})"
    )


class EdgeFallbackPlayer:
    """Manages a single lazily launched system Edge process for silent video playback."""

    def __init__(
        self,
        profile_dir: Path | None = None,
        show_window: bool = False,
        edge_path: str = "",
        log_cb: Callable[[str], None] | None = None,
    ) -> None:
        self.profile_dir = (
            Path(profile_dir) if profile_dir is not None else app_paths.get_browser_profile_dir()
        )
        self.show_window = bool(show_window)
        self.edge_path = edge_path
        self._log_cb = log_cb
        self._lock = threading.RLock()
        self._port: int | None = None
        self._proc: subprocess.Popen[bytes] | None = None
        self._log_fp: Any = None
        self._cdp: _CDPClient | None = None
        self._atexit_registered = False
        self._closed = False

    def _log(self, msg: str) -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(msg)
            except Exception:
                pass

    def is_alive(self) -> bool:
        with self._lock:
            return (
                not self._closed
                and self._proc is not None
                and self._proc.poll() is None
                and self._cdp is not None
            )

    def _fetch_page_ws_url(self, port: int) -> str | None:
        url = f"http://127.0.0.1:{port}/json/list"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(url, timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except (urllib.error.URLError, OSError, ValueError):
            return None
        if not isinstance(data, list):
            return None
        for item in data:
            if (
                isinstance(item, dict)
                and item.get("type") == "page"
                and item.get("webSocketDebuggerUrl")
            ):
                return str(item["webSocketDebuggerUrl"])
        return None

    def start(self, timeout: float = 15.0) -> bool:
        if self.is_alive():
            return True
        self.close()
        with self._lock:
            self._closed = False

        exe = find_edge_executable(self.edge_path)
        if exe is None:
            self._log("未检测到本机 Microsoft Edge（msedge.exe），无法启动浏览器兜底。")
            return False

        self.profile_dir.mkdir(parents=True, exist_ok=True)
        port = _pick_free_port()
        args = build_edge_launch_args(port, self.profile_dir, show_window=self.show_window)
        cmd = [str(exe), *args]

        log_path = app_paths.get_edge_log_path()
        creationflags = 0
        if sys.platform == "win32" and not self.show_window:
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            log_fp = log_path.open("ab")
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=log_fp,
                stderr=log_fp,
                creationflags=creationflags,
            )
            with self._lock:
                if self._closed:
                    # close() arrived concurrently while spawning; tear down immediately.
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                    try:
                        log_fp.close()
                    except OSError:
                        pass
                    return False
                self._log_fp = log_fp
                self._proc = proc
                self._port = port
                if not self._atexit_registered:
                    atexit.register(self.close)
                    self._atexit_registered = True
        except OSError as exc:
            self._log(f"启动 Edge 失败：{exc}")
            self.close()
            return False

        deadline = time.monotonic() + max(2.0, timeout)
        ws_url: str | None = None
        while time.monotonic() < deadline:
            with self._lock:
                if self._closed or self._proc is not proc:
                    return False
            if proc.poll() is not None:
                self._log(f"Edge 进程启动后提前退出（退出码 {proc.returncode}）。")
                self.close()
                return False
            ws_url = self._fetch_page_ws_url(port)
            if ws_url:
                break
            time.sleep(0.25)

        if not ws_url:
            self._log("等待 Edge CDP 调试端口超时。")
            self.close()
            return False

        try:
            cdp = _CDPClient(ws_url, timeout=15.0)
            cdp.call("Page.enable")
            cdp.call("Network.enable")
            cdp.call("Runtime.enable")
            cdp.call(
                "Page.addScriptToEvaluateOnNewDocument",
                {"source": _STEALTH_JS},
            )
            with self._lock:
                if self._closed or self._proc is not proc:
                    cdp.close()
                    return False
                self._cdp = cdp
            return True
        except Exception as exc:
            self._log(f"连接 Edge CDP 失败：{exc}")
            self.close()
            return False

    def inject_cookies(self, cookies: list[dict[str, Any]]) -> int:
        if self._cdp is None:
            return 0
        injected = 0
        for item in cookies:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            value = str(item.get("value") or "")
            domain = str(item.get("domain") or "").strip() or ".chaoxing.com"
            path = str(item.get("path") or "").strip() or "/"
            secure = bool(item.get("secure", False))
            params: dict[str, Any] = {
                "name": name,
                "value": value,
                "domain": domain,
                "path": path,
                "secure": secure,
            }
            expires = item.get("expires")
            if isinstance(expires, (int, float)) and expires > 0:
                params["expires"] = float(expires)
            try:
                res = self._cdp.call("Network.setCookie", params, timeout=5.0)
                if res.get("success", True):
                    injected += 1
            except Exception:
                continue
        return injected

    def _eval_js(self, expression: str, timeout: float = 10.0) -> Any:
        if self._cdp is None:
            return None
        res = self._cdp.call(
            "Runtime.evaluate",
            {"expression": expression, "returnByValue": True},
            timeout=timeout,
        )
        remote = res.get("result")
        if isinstance(remote, dict):
            return remote.get("value")
        return None

    def play_card_video(
        self,
        cards_url: str,
        title: str,
        target_object_id: str = "",
        duration_hint: int = 0,
        sleep_cb: Callable[[float], None] = time.sleep,
        is_paused_cb: Callable[[], bool] | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
        status_check_cb: Callable[[], bool] | None = None,
    ) -> bool:
        if not self.is_alive() or self._cdp is None:
            return False

        try:
            self._cdp.call("Page.navigate", {"url": cards_url}, timeout=20.0)
        except Exception as exc:
            self._log(f"Edge 导航卡片页失败：{exc}")
            return False

        play_js = _build_video_drive_js(target_object_id, "play")
        pause_js = _build_video_drive_js(target_object_id, "pause")

        # Wait up to 25s for video element metadata (continuously calling play()
        # so Chaoxing's preload="none" video loads duration instead of deadlocking).
        duration = max(0, int(duration_hint or 0))
        ready_deadline = time.monotonic() + 25.0
        no_iframe_hits = 0
        consecutive_errors = 0
        video_ready = False
        while time.monotonic() < ready_deadline:
            if not self.is_alive():
                self._log(f"Edge 进程或 CDP 连接已断开：{title}")
                return False
            sleep_cb(0.8)
            if not self.is_alive():
                self._log(f"Edge 进程或 CDP 连接已断开：{title}")
                return False
            try:
                state = self._eval_js(play_js, timeout=8.0)
            except Exception:
                consecutive_errors += 1
                if not self.is_alive() or consecutive_errors >= 3:
                    self._log(f"Edge CDP 连续异常，已中止等待：{title}")
                    return False
                continue
            consecutive_errors = 0
            if not isinstance(state, dict):
                continue
            if state.get("finished"):
                if progress_cb and duration > 0:
                    progress_cb(duration, duration)
                return True
            if state.get("found") and float(state.get("duration") or 0) > 0:
                duration = int(float(state["duration"]))
                video_ready = True
                break
            if state.get("ready") and not state.get("hasIframe"):
                no_iframe_hits += 1
                if no_iframe_hits >= 3:
                    self._log(f"Edge 页面未找到视频播放器：{title}")
                    return False

        if not video_ready:
            self._log(f"Edge 等待视频元数据超时：{title}")
            return False

        if progress_cb:
            progress_cb(0, duration)

        end_deadline = time.monotonic() + max(60, duration + 180)
        ended_cleanly = False
        consecutive_errors = 0
        while time.monotonic() < end_deadline:
            if not self.is_alive():
                self._log(f"Edge 进程或 CDP 连接已断开：{title}")
                return False
            sleep_cb(2.0)
            if not self.is_alive():
                self._log(f"Edge 进程或 CDP 连接已断开：{title}")
                return False
            paused_now = bool(is_paused_cb()) if is_paused_cb is not None else False
            try:
                state = self._eval_js(pause_js if paused_now else play_js, timeout=8.0)
            except Exception:
                consecutive_errors += 1
                if not self.is_alive() or consecutive_errors >= 3:
                    self._log(f"Edge CDP 连续异常，已中止播放：{title}")
                    return False
                continue
            consecutive_errors = 0
            if not isinstance(state, dict):
                continue
            cur = int(float(state.get("currentTime") or 0))
            st_dur = int(float(state.get("duration") or 0))
            if st_dur > 0:
                duration = st_dur
            cur = min(cur, duration) if duration > 0 else cur
            if progress_cb and duration > 0:
                progress_cb(cur, duration)
            if state.get("finished") or state.get("ended") or (
                duration > 0 and cur >= max(0, duration - 1)
            ):
                ended_cleanly = True
                break

        if not ended_cleanly:
            self._log(f"Edge 播放超时：{title}")
            return False

        if progress_cb and duration > 0:
            progress_cb(duration, duration)

        # Post-end buffer (max 4 x 1.5s) allowing the official player to flush heartbeats.
        for _ in range(4):
            if not self.is_alive():
                break
            sleep_cb(1.5)
            if status_check_cb is not None:
                try:
                    if status_check_cb():
                        return True
                except Exception:
                    pass
            try:
                st = self._eval_js(play_js, timeout=6.0)
                if isinstance(st, dict) and st.get("finished"):
                    return True
            except Exception:
                pass
        return ended_cleanly

    @classmethod
    def test_launch(
        cls,
        show_window: bool = False,
        edge_path: str = "",
        timeout: float = 15.0,
    ) -> dict[str, Any]:
        exe = find_edge_executable(edge_path)
        if exe is None:
            return {
                "ok": False,
                "edge_path": "",
                "product": "",
                "message": "未检测到本机 Microsoft Edge（msedge.exe）。",
            }
        player = cls(show_window=show_window, edge_path=str(exe))
        try:
            if not player.start(timeout=timeout):
                return {
                    "ok": False,
                    "edge_path": str(exe),
                    "product": "",
                    "message": f"启动 Edge 失败，请查看日志：{app_paths.get_edge_log_path()}",
                }
            product = ""
            if player._cdp is not None:
                ver = player._cdp.call("Browser.getVersion", timeout=5.0)
                product = str(ver.get("product") or "")
            mode_label = "有窗口" if show_window else "无头静默 (--headless=new)"
            return {
                "ok": True,
                "edge_path": str(exe),
                "product": product,
                "message": f"Edge 启动成功 [{mode_label}]：{product or exe.name}",
            }
        except Exception as exc:
            return {
                "ok": False,
                "edge_path": str(exe),
                "product": "",
                "message": f"Edge CDP 测试异常：{exc}",
            }
        finally:
            player.close()

    def close(self) -> None:
        with self._lock:
            if self._closed and self._proc is None and self._cdp is None and self._log_fp is None:
                return
            self._closed = True
            cdp = self._cdp
            self._cdp = None
            proc = self._proc
            self._proc = None
            log_fp = self._log_fp
            self._log_fp = None
            self._port = None
            atexit_reg = self._atexit_registered
            self._atexit_registered = False

        if cdp is not None:
            try:
                cdp.call("Browser.close", timeout=2.0)
            except Exception:
                pass
            try:
                cdp.close()
            except Exception:
                pass

        if proc is not None:
            try:
                proc.wait(timeout=3.0)
            except Exception:
                try:
                    proc.terminate()
                    proc.wait(timeout=2.0)
                except Exception:
                    killed_tree = False
                    if sys.platform == "win32" and proc.poll() is None:
                        try:
                            subprocess.run(
                                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                                stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                timeout=5.0,
                            )
                            killed_tree = True
                        except Exception:
                            killed_tree = False
                    if not killed_tree or proc.poll() is None:
                        try:
                            proc.kill()
                        except Exception:
                            pass

        if log_fp is not None:
            try:
                log_fp.close()
            except OSError:
                pass

        if atexit_reg:
            try:
                atexit.unregister(self.close)
            except Exception:
                pass
