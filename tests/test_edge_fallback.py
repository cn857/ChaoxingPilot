"""Unit and real-Edge smoke tests for edge_fallback."""

from __future__ import annotations

import base64
import hashlib
import json
import socket
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app_paths  # noqa: E402
import edge_fallback  # noqa: E402
from edge_fallback import (  # noqa: E402
    EdgeFallbackPlayer,
    _MinimalWebSocket,
    _WS_GUID,
    build_edge_launch_args,
    find_edge_executable,
)


def _recv_exact(conn: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("EOF")
        buf.extend(chunk)
    return bytes(buf)


def _server_send_frame(conn: socket.socket, opcode: int, payload: bytes) -> None:
    length = len(payload)
    header = bytearray([0x80 | (opcode & 0x0F)])
    if length < 126:
        header.append(length)
    elif length < 65536:
        header.append(126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(127)
        header.extend(struct.pack("!Q", length))
    conn.sendall(bytes(header) + payload)


def _server_recv_frame(conn: socket.socket) -> tuple[int, bytes]:
    b0, b1 = _recv_exact(conn, 2)
    opcode = b0 & 0x0F
    masked = (b1 & 0x80) != 0
    length = b1 & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack("!Q", _recv_exact(conn, 8))[0]
    mask = _recv_exact(conn, 4) if masked else b""
    payload = _recv_exact(conn, length) if length else b""
    if masked:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    return opcode, payload


class _MockCDP:
    def __init__(self, eval_states: list[dict]) -> None:
        self.calls: list[tuple[str, dict]] = []
        self._states = list(eval_states)
        self._idx = 0

    def call(self, method: str, params=None, timeout: float = 15.0) -> dict:
        self.calls.append((method, params or {}))
        if method == "Network.setCookie":
            return {"success": True}
        if method == "Runtime.evaluate":
            if self._idx < len(self._states):
                val = self._states[self._idx]
                self._idx += 1
            else:
                val = self._states[-1]
            return {"result": {"value": val}}
        return {}

    def close(self) -> None:
        pass


class TestEdgeFallbackUnit(unittest.TestCase):
    def test_build_edge_launch_args(self) -> None:
        profile = Path(tempfile.gettempdir()) / "cx_test_profile"
        headless_args = build_edge_launch_args(9222, profile, show_window=False)
        self.assertIn("--remote-debugging-address=127.0.0.1", headless_args)
        self.assertIn("--remote-debugging-port=9222", headless_args)
        self.assertIn("--remote-allow-origins=*", headless_args)
        self.assertIn(f"--user-data-dir={profile}", headless_args)
        self.assertIn("--no-first-run", headless_args)
        self.assertIn("--no-default-browser-check", headless_args)
        self.assertIn("--mute-audio", headless_args)
        self.assertIn("--disable-blink-features=AutomationControlled", headless_args)
        self.assertIn("--disable-backgrounding-occluded-windows", headless_args)
        self.assertIn("--headless=new", headless_args)
        self.assertTrue(any(a.startswith("--user-agent=") and "Headless" not in a for a in headless_args))

        visible_args = build_edge_launch_args(9223, profile, show_window=True)
        self.assertNotIn("--headless=new", visible_args)
        self.assertEqual(visible_args[-1], "about:blank")

    def test_minimal_websocket_handshake_large_payload_and_ping(self) -> None:
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        errors: list[Exception] = []
        received: list[str] = []

        def run_server() -> None:
            try:
                conn, _ = srv.accept()
                with conn:
                    req = bytearray()
                    while b"\r\n\r\n" not in req:
                        req.extend(conn.recv(4096))
                    text = req.decode("ascii")
                    key = ""
                    for line in text.split("\r\n"):
                        if line.lower().startswith("sec-websocket-key:"):
                            key = line.split(":", 1)[1].strip()
                            break
                    accept = base64.b64encode(
                        hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
                    ).decode("ascii")
                    resp = (
                        "HTTP/1.1 101 Switching Protocols\r\n"
                        "Upgrade: websocket\r\n"
                        "Connection: Upgrade\r\n"
                        f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
                    )
                    conn.sendall(resp.encode("ascii"))

                    op, payload = _server_recv_frame(conn)
                    self.assertEqual(op, 0x1)
                    received.append(payload.decode("utf-8"))

                    # Send Ping first, verify client replies Pong, then send >200B text frame.
                    _server_send_frame(conn, 0x9, b"ping!")
                    op_pong, pong_payload = _server_recv_frame(conn)
                    self.assertEqual(op_pong, 0xA)
                    self.assertEqual(pong_payload, b"ping!")

                    big_reply = json.dumps({"id": 1, "result": {"data": "x" * 300}})
                    _server_send_frame(conn, 0x1, big_reply.encode("utf-8"))
            except Exception as exc:
                errors.append(exc)
            finally:
                srv.close()

        t = threading.Thread(target=run_server, daemon=True)
        t.start()

        ws = _MinimalWebSocket(f"ws://127.0.0.1:{port}/devtools/page/1", timeout=5.0)
        try:
            ws.send_text("hello edge cdp")
            reply = ws.recv_text(timeout=5.0)
            parsed = json.loads(reply)
            self.assertEqual(parsed["id"], 1)
            self.assertEqual(len(parsed["result"]["data"]), 300)
        finally:
            ws.close()
        t.join(timeout=3.0)
        self.assertFalse(errors, f"server error: {errors}")
        self.assertEqual(received, ["hello edge cdp"])

    def test_inject_cookies_and_play_card_video_mock_cdp(self) -> None:
        states = [
            # preload="none": metadata not loaded yet
            {"found": True, "hasIframe": True, "ready": True, "currentTime": 0, "duration": 0, "ended": False, "paused": True, "finished": False},
            # ready with duration=60
            {"found": True, "hasIframe": True, "ready": True, "currentTime": 0, "duration": 60, "ended": False, "paused": False, "finished": False},
            # paused tick
            {"found": True, "hasIframe": True, "ready": True, "currentTime": 15, "duration": 60, "ended": False, "paused": True, "finished": False},
            # resumed tick
            {"found": True, "hasIframe": True, "ready": True, "currentTime": 40, "duration": 60, "ended": False, "paused": False, "finished": False},
            # ended
            {"found": True, "hasIframe": True, "ready": True, "currentTime": 60, "duration": 60, "ended": True, "paused": True, "finished": False},
        ]
        mock_cdp = _MockCDP(states)
        player = EdgeFallbackPlayer(profile_dir=Path(tempfile.gettempdir()) / "cx_mock_edge")
        player._cdp = mock_cdp

        count = player.inject_cookies(
            [
                {"name": "UID", "value": "123", "domain": "", "path": "", "secure": True},
                {"name": "fid", "value": "456", "domain": ".chaoxing.com", "path": "/", "expires": 2000000000},
                {"name": "", "value": "skip"},
            ]
        )
        self.assertEqual(count, 2)

        pause_seq = iter([True, False, False])
        progress_calls: list[tuple[int, int]] = []
        status_checks = [0]

        def status_cb() -> bool:
            status_checks[0] += 1
            return status_checks[0] >= 2

        with mock.patch.object(player, "is_alive", return_value=True):
            ok = player.play_card_video(
                cards_url="https://mooc1.chaoxing.com/mooc-ans/knowledge/cards?test=1",
                title="兜底测试视频",
                target_object_id="oid-1",
                sleep_cb=lambda _s: None,
                is_paused_cb=lambda: next(pause_seq, False),
                progress_cb=lambda cur, dur: progress_calls.append((cur, dur)),
                status_check_cb=status_cb,
            )

        self.assertTrue(ok)
        self.assertEqual(status_checks[0], 2)
        self.assertIn((0, 60), progress_calls)
        self.assertIn((15, 60), progress_calls)
        self.assertIn((60, 60), progress_calls)
        # Ensure pause action was emitted during paused tick.
        eval_exprs = [p.get("expression", "") for m, p in mock_cdp.calls if m == "Runtime.evaluate"]
        self.assertTrue(any('"pause"' in e for e in eval_exprs))


class TestRealEdgeLaunch(unittest.TestCase):
    def test_real_edge_headless_cdp_launch_and_cleanup(self) -> None:
        exe = find_edge_executable()
        if exe is None:
            self.skipTest("Microsoft Edge not installed")
        with tempfile.TemporaryDirectory() as tmp:
            profile_dir = Path(tmp) / "browser_profile"
            edge_log = Path(tmp) / "edge_fallback.log"
            with mock.patch.object(
                app_paths, "get_browser_profile_dir", return_value=profile_dir
            ), mock.patch.object(app_paths, "get_edge_log_path", return_value=edge_log):
                res = EdgeFallbackPlayer.test_launch(
                    show_window=False, edge_path=str(exe), timeout=20.0
                )
        self.assertTrue(res["ok"], f"Edge test launch failed: {res}")
        self.assertTrue(res["product"], f"Expected non-empty CDP product version: {res}")

    def test_start_close_race_proxy_bypass_and_dead_cdp_abort(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "msedge.exe"
            fake_exe.write_bytes(b"")
            edge_log = Path(tmp) / "edge.log"

            class FakeProc:
                pid = 9999
                returncode: int | None = None

                def poll(self) -> int | None:
                    return self.returncode

                def terminate(self) -> None:
                    self.returncode = 0

                def wait(self, timeout: float | None = None) -> int:
                    self.returncode = 0
                    return 0

                def kill(self) -> None:
                    self.returncode = -9

            # Concurrent close() during start() polling must return False without AttributeError.
            player = EdgeFallbackPlayer(profile_dir=Path(tmp) / "profile", edge_path=str(fake_exe))
            with mock.patch.object(
                edge_fallback, "find_edge_executable", return_value=fake_exe
            ), mock.patch.object(
                app_paths, "get_edge_log_path", return_value=edge_log
            ), mock.patch.object(
                edge_fallback.subprocess, "Popen", return_value=FakeProc()
            ), mock.patch.object(
                player, "_fetch_page_ws_url", side_effect=lambda _p: (player.close() or None)
            ):
                self.assertFalse(player.start(timeout=2.0))

            # _fetch_page_ws_url must bypass HTTP proxy via ProxyHandler({}).
            built_handlers: list[object] = []

            class DummyResp:
                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def read(self) -> bytes:
                    return b'[{"type":"page","webSocketDebuggerUrl":"ws://127.0.0.1:1/p"}]'

            class DummyOpener:
                def open(self, _url, timeout=2.0):
                    return DummyResp()

            def fake_build_opener(*handlers):
                built_handlers.extend(handlers)
                return DummyOpener()

            with mock.patch.object(
                edge_fallback.urllib.request, "build_opener", side_effect=fake_build_opener
            ):
                ws = player._fetch_page_ws_url(9222)
            self.assertEqual(ws, "ws://127.0.0.1:1/p")
            self.assertTrue(
                any(
                    isinstance(h, edge_fallback.urllib.request.ProxyHandler) and h.proxies == {}
                    for h in built_handlers
                )
            )

            # play_card_video must abort immediately when CDP/process dies.
            p2 = EdgeFallbackPlayer(profile_dir=Path(tmp) / "p2", edge_path=str(fake_exe))
            p2._proc = FakeProc()  # type: ignore[assignment]
            p2._cdp = mock.MagicMock()
            eval_calls = [0]

            def dead_eval(_expr, timeout=10.0):
                eval_calls[0] += 1
                p2._closed = True
                raise ConnectionError("closed")

            p2._eval_js = dead_eval  # type: ignore[assignment]
            ok = p2.play_card_video(
                "https://example.com", "T", duration_hint=120, sleep_cb=lambda _s: None
            )
            self.assertFalse(ok)
            self.assertEqual(eval_calls[0], 1)


if __name__ == "__main__":
    unittest.main()
