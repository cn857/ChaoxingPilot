# -*- coding: utf-8 -*-
"""Tests for LocalAdapterManager and real bundled tikuAdapter.exe HTTP roundtrip."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import parse_qs, urlparse

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import adapter_manager  # noqa: E402
import app_paths  # noqa: E402
from config_manager import TikuConfig  # noqa: E402
from tiku_engine import QuestionItem, TikuEngine  # noqa: E402


def _free_port_8060_available() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 8060), timeout=0.2):
            return False
    except OSError:
        return True


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http_get_no_redirect(url: str, timeout: float = 2.0) -> tuple[int, dict[str, str]]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirectHandler())
    req = urllib.request.Request(url, method="GET")
    try:
        with opener.open(req, timeout=timeout) as resp:
            return int(resp.status), {k.lower(): v for k, v in resp.headers.items()}
    except urllib.error.HTTPError as exc:
        try:
            return int(exc.code), {k.lower(): v for k, v in exc.headers.items()}
        finally:
            exc.close()


def _start_mock_login_server(expected_user: str = "admin", expected_pwd: str = "secret", jwt_token: str = "eyJmock.payload.sig") -> tuple[HTTPServer, int]:
    class _MockLoginHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            return

        def do_GET(self):
            parsed = urlparse(self.path)
            if parsed.path != "/adapter-service/user/login":
                self.send_response(404)
                self.end_headers()
                return
            qs = parse_qs(parsed.query)
            u = (qs.get("username") or [""])[0]
            p = (qs.get("password") or [""])[0]
            if u == expected_user and p == expected_pwd:
                body = json.dumps({"jwt": jwt_token}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()

    server = HTTPServer(("127.0.0.1", 0), _MockLoginHandler)
    port = int(server.server_address[1])
    threading.Thread(target=server.serve_forever, daemon=True, name="mock-login-server").start()
    return server, port


class TestAdapterManager(unittest.TestCase):
    def test_parse_host_port_and_local_url(self) -> None:
        mgr = adapter_manager.LocalAdapterManager()
        self.assertEqual(mgr.parse_host_port(""), ("127.0.0.1", 8060))
        self.assertEqual(
            mgr.parse_host_port("http://localhost:8060/adapter-service/search"),
            ("localhost", 8060),
        )
        self.assertEqual(
            mgr.parse_host_port("https://tiku.example.com/adapter-service/search"),
            ("tiku.example.com", 443),
        )
        self.assertTrue(mgr.is_local_url("http://127.0.0.1:8060/adapter-service/search"))
        self.assertTrue(mgr.is_local_url("http://localhost:9000/search"))
        self.assertFalse(mgr.is_local_url("https://tiku.example.com/search"))
        self.assertEqual(
            mgr.dashboard_url("http://localhost:8060/adapter-service/search"),
            "http://localhost:8060",
        )
        self.assertEqual(
            mgr.dashboard_url("https://tiku.example.com/adapter-service/search"),
            "https://tiku.example.com",
        )
        # Malformed / out-of-range ports must not raise ValueError.
        self.assertEqual(
            mgr.parse_host_port("http://localhost:abc/adapter-service/search"),
            ("localhost", 8060),
        )
        self.assertEqual(
            mgr.parse_host_port("https://localhost:99999/adapter-service/search"),
            ("localhost", 443),
        )

    def test_start_no_duplicate_spawn_and_stop_during_start(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as tmp:
            fake_exe = Path(tmp) / "tikuAdapter.exe"
            fake_exe.write_bytes(b"")
            fake_log = Path(tmp) / "adapter.log"
            mgr = adapter_manager.LocalAdapterManager()
            spawned: list[object] = []

            class FakeProc:
                def __init__(self, pid: int) -> None:
                    self.pid = pid
                    self.returncode: int | None = None
                    self.terminated = False

                def poll(self) -> int | None:
                    return self.returncode

                def terminate(self) -> None:
                    self.terminated = True
                    self.returncode = 0

                def wait(self, timeout: float | None = None) -> int:
                    self.returncode = 0
                    return 0

            def fake_popen(*_a, **_kw):
                p = FakeProc(5000 + len(spawned))
                spawned.append(p)
                return p

            with mock.patch.object(app_paths, "get_adapter_exe_path", return_value=fake_exe), mock.patch.object(
                app_paths, "get_adapter_log_path", return_value=fake_log
            ), mock.patch.object(mgr, "is_port_open", return_value=False), mock.patch.object(
                adapter_manager.subprocess, "Popen", side_effect=fake_popen
            ):
                # Timeout cleans up the spawned process instead of leaking it.
                ok1, msg1 = mgr.start("http://127.0.0.1:18060/adapter-service/search", timeout_sec=0.35)
                self.assertFalse(ok1)
                self.assertIn("超时", msg1)
                self.assertEqual(len(spawned), 1)
                self.assertTrue(spawned[0].terminated)  # type: ignore[attr-defined]

                # Concurrent start while managed process is alive & booting reuses it (no 2nd Popen).
                spawned.clear()
                results: list[tuple[bool, str]] = []
                def run_start() -> None:
                    results.append(
                        mgr.start("http://127.0.0.1:18060/adapter-service/search", timeout_sec=1.0)
                    )
                t1 = threading.Thread(target=run_start)
                t2 = threading.Thread(target=run_start)
                t1.start()
                time.sleep(0.08)
                t2.start()
                time.sleep(0.08)
                mgr.stop()
                t1.join(timeout=3.0)
                t2.join(timeout=3.0)
                self.assertEqual(len(spawned), 1)
                self.assertTrue(any("停止" in m for _, m in results), results)

    def test_sso_https_scheme_and_idle_tcp_not_blocking(self) -> None:
        from unittest import mock

        mgr = adapter_manager.LocalAdapterManager()
        captured_schemes: list[str] = []

        def fake_fetch(host, port, u, p, timeout=2.5, scheme="http"):
            captured_schemes.append(scheme)
            return "eyJhttps.tok", ""

        opened_https: list[str] = []
        with mock.patch.object(mgr, "_fetch_dashboard_jwt", side_effect=fake_fetch):
            res_https = mgr.open_dashboard_auto_login(
                "https://127.0.0.1:18443/adapter-service/search",
                "admin",
                "pw",
                sso_timeout=2.0,
                browser_opener=opened_https.append,
            )
        self.assertEqual(captured_schemes, ["https"])
        self.assertEqual(res_https["url"], "https://127.0.0.1:18443")
        status, headers = _http_get_no_redirect(opened_https[0], timeout=2.0)
        self.assertEqual(status, 302)
        self.assertEqual(headers.get("location"), "https://127.0.0.1:18443/")

        # An idle TCP connection must not block a legitimate /sso request.
        opened_conc: list[str] = []
        with mock.patch.object(mgr, "_fetch_dashboard_jwt", return_value=("eyJconc.tok", "")):
            mgr.open_dashboard_auto_login(
                "http://127.0.0.1:18061/adapter-service/search",
                "admin",
                "pw",
                sso_timeout=3.0,
                browser_opener=opened_conc.append,
            )
        parsed = urlparse(opened_conc[0])
        idle_sock = socket.create_connection((parsed.hostname or "127.0.0.1", parsed.port or 0), timeout=2.0)
        try:
            status2, _ = _http_get_no_redirect(opened_conc[0], timeout=1.2)
            self.assertEqual(status2, 302)
        finally:
            idle_sock.close()

    def test_open_dashboard_auto_login_sso_cookie_and_one_shot(self) -> None:
        server, mock_port = _start_mock_login_server("admin", "secret", "eyJmock.payload.sig")
        try:
            mgr = adapter_manager.LocalAdapterManager()
            captured: list[str] = []
            res = mgr.open_dashboard_auto_login(
                f"http://127.0.0.1:{mock_port}/adapter-service/search",
                "admin",
                "secret",
                sso_timeout=5.0,
                browser_opener=captured.append,
            )
            self.assertTrue(res["ok"])
            self.assertTrue(res["auto_login"])
            self.assertEqual(len(captured), 1)
            sso_url = captured[0]
            self.assertIn("/sso?nonce=", sso_url)
            self.assertNotIn("secret", sso_url)
            self.assertNotIn("eyJmock", sso_url)

            parsed_sso = urlparse(sso_url)
            base_sso = f"{parsed_sso.scheme}://{parsed_sso.netloc}"

            # Unknown path returns 404 without consuming the one-shot server
            code_404, _ = _http_get_no_redirect(f"{base_sso}/favicon.ico")
            self.assertEqual(code_404, 404)

            # Invalid nonce returns 403 without consuming the one-shot server
            code_403, _ = _http_get_no_redirect(f"{base_sso}/sso?nonce=badnonce")
            self.assertEqual(code_403, 403)

            # Valid nonce returns 302 with non-HttpOnly token cookie and redirects to /
            code_302, headers = _http_get_no_redirect(sso_url)
            self.assertEqual(code_302, 302)
            self.assertEqual(headers.get("location"), f"http://127.0.0.1:{mock_port}/")
            self.assertEqual(headers.get("cache-control"), "no-store")
            cookie_hdr = headers.get("set-cookie", "")
            self.assertIn("token=eyJmock.payload.sig", cookie_hdr)
            self.assertIn("Path=/", cookie_hdr)
            self.assertIn("Max-Age=15552000", cookie_hdr)
            self.assertIn("SameSite=Lax", cookie_hdr)
            self.assertNotIn("httponly", cookie_hdr.lower())

            # Temporary port closes promptly after being served
            closed = False
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                if not mgr.is_port_open("127.0.0.1", parsed_sso.port or 0, timeout=0.15):
                    closed = True
                    break
                time.sleep(0.05)
            self.assertTrue(closed, "One-shot SSO server did not close after serving request")
        finally:
            server.shutdown()
            server.server_close()

    def test_open_dashboard_auto_login_fallbacks_and_timeout(self) -> None:
        mgr = adapter_manager.LocalAdapterManager()

        # Remote URL falls back directly
        opened_remote: list[str] = []
        r_remote = mgr.open_dashboard_auto_login(
            "https://tiku.example.com/adapter-service/search",
            "admin",
            "123456",
            browser_opener=opened_remote.append,
        )
        self.assertTrue(r_remote["ok"])
        self.assertFalse(r_remote["auto_login"])
        self.assertEqual(opened_remote, ["https://tiku.example.com"])

        # Empty username falls back directly
        opened_empty: list[str] = []
        r_empty = mgr.open_dashboard_auto_login(
            "http://127.0.0.1:8060/adapter-service/search",
            "  ",
            "123456",
            browser_opener=opened_empty.append,
        )
        self.assertTrue(r_empty["ok"])
        self.assertFalse(r_empty["auto_login"])
        self.assertEqual(opened_empty, ["http://127.0.0.1:8060"])

        # Unreachable local port falls back directly
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            dead_port = s.getsockname()[1]
        opened_dead: list[str] = []
        r_dead = mgr.open_dashboard_auto_login(
            f"http://127.0.0.1:{dead_port}/adapter-service/search",
            "admin",
            "123456",
            login_timeout=0.5,
            browser_opener=opened_dead.append,
        )
        self.assertTrue(r_dead["ok"])
        self.assertFalse(r_dead["auto_login"])
        self.assertEqual(opened_dead, [f"http://127.0.0.1:{dead_port}"])

        # Unvisited SSO server closes after timeout
        server, mock_port = _start_mock_login_server("admin", "123456", "eyJtimeout.token")
        try:
            opened_timeout: list[str] = []
            r_to = mgr.open_dashboard_auto_login(
                f"http://127.0.0.1:{mock_port}/adapter-service/search",
                "admin",
                "123456",
                sso_timeout=0.35,
                browser_opener=opened_timeout.append,
            )
            self.assertTrue(r_to["auto_login"])
            sso_port = urlparse(opened_timeout[0]).port or 0
            closed = False
            deadline = time.monotonic() + 1.5
            while time.monotonic() < deadline:
                if not mgr.is_port_open("127.0.0.1", sso_port, timeout=0.15):
                    closed = True
                    break
                time.sleep(0.05)
            self.assertTrue(closed, "One-shot SSO server did not close after timeout")
        finally:
            server.shutdown()
            server.server_close()

    def test_paths_under_app_dir(self) -> None:
        self.assertTrue(str(app_paths.get_adapter_exe_path()).startswith(str(APP_ROOT)))
        self.assertTrue(str(app_paths.get_adapter_db_path()).startswith(str(APP_ROOT)))
        self.assertTrue(str(app_paths.get_adapter_log_path()).startswith(str(APP_ROOT)))

    def test_adapter_dir_prefers_data_and_falls_back_to_legacy(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with mock.patch.object(app_paths, "get_app_dir", return_value=root):
                # Clean dir defaults to data/tikuAdapter without creating it
                self.assertEqual(app_paths.get_adapter_dir(), root / "data" / "tikuAdapter")
                self.assertFalse((root / "data" / "tikuAdapter").exists())

                # Legacy root tikuAdapter works as fallback
                legacy = root / "tikuAdapter"
                legacy.mkdir()
                (legacy / "tikuAdapter.exe").write_bytes(b"legacy")
                self.assertEqual(app_paths.get_adapter_dir(), legacy)

                # data/tikuAdapter wins when present
                nested = root / "data" / "tikuAdapter"
                nested.mkdir(parents=True)
                (nested / "tikuAdapter.exe").write_bytes(b"nested")
                self.assertEqual(app_paths.get_adapter_dir(), nested)

    def test_base_font_prefers_bundle_without_creating_fonts_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "app"
            meipass = Path(td) / "bundle"
            bundled_font = meipass / "fonts" / "SourceHanSansCN-Normal.otf"
            bundled_font.parent.mkdir(parents=True)
            bundled_font.write_bytes(b"font")
            root.mkdir()
            with mock.patch.object(app_paths.sys, "frozen", True, create=True), \
                 mock.patch.object(app_paths.sys, "_MEIPASS", str(meipass), create=True), \
                 mock.patch.object(app_paths, "get_app_dir", return_value=root):
                resolved = app_paths.get_base_font_path()
                self.assertEqual(resolved, bundled_font.resolve())
                self.assertFalse((root / "fonts").exists())

    def test_import_local_adapter_exe_and_zip_preserves_db(self) -> None:
        import zipfile

        mgr = adapter_manager.LocalAdapterManager()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target_dir = root / "data" / "tikuAdapter"
            with mock.patch.object(app_paths, "get_adapter_dir", return_value=target_dir), \
                 mock.patch.object(app_paths, "get_adapter_exe_path", return_value=target_dir / "tikuAdapter.exe"):
                # 1) Invalid non-MZ .exe rejected
                bad_exe = root / "bad.exe"
                bad_exe.write_bytes(b"not-a-pe-file")
                ok, msg = mgr.import_local_adapter(bad_exe)
                self.assertFalse(ok)
                self.assertIn("文件头", msg)

                # 2) Valid PE .exe installed atomically
                good_exe = root / "tikuAdapter.exe"
                good_exe.write_bytes(b"MZ" + b"X" * 128)
                ok, msg = mgr.import_local_adapter(good_exe)
                self.assertTrue(ok, msg)
                self.assertEqual((target_dir / "tikuAdapter.exe").read_bytes(), good_exe.read_bytes())

                # Create existing DB and config that MUST NOT be overwritten by zip import
                (target_dir / "tiku.db").write_bytes(b"USER_DB")
                (target_dir / "config.yaml").write_text("user_config: true\n", encoding="utf-8")

                # 3) Zip-Slip rejected
                slip_zip = root / "slip.zip"
                with zipfile.ZipFile(slip_zip, "w") as zf:
                    zf.writestr("../evil.exe", b"MZ" + b"E" * 10)
                ok, msg = mgr.import_local_adapter(slip_zip)
                self.assertFalse(ok)
                self.assertIn("越界", msg)

                # 4) Valid addon zip installs exe + LICENSE while preserving tiku.db & config.yaml
                addon_zip = root / "addon.zip"
                with zipfile.ZipFile(addon_zip, "w") as zf:
                    zf.writestr("data/tikuAdapter/tikuAdapter.exe", b"MZ" + b"Z" * 128)
                    zf.writestr("data/tikuAdapter/LICENSE", "MIT")
                    zf.writestr("data/tikuAdapter/config.yaml", "overwrite: bad\n")
                ok, msg = mgr.import_local_adapter(addon_zip)
                self.assertTrue(ok, msg)
                self.assertTrue((target_dir / "tikuAdapter.exe").read_bytes().startswith(b"MZ" + b"Z"))
                self.assertEqual((target_dir / "LICENSE").read_text(encoding="utf-8"), "MIT")
                self.assertEqual((target_dir / "tiku.db").read_bytes(), b"USER_DB")
                self.assertEqual((target_dir / "config.yaml").read_text(encoding="utf-8"), "user_config: true\n")

    def test_pick_windows_release_asset_supports_tar_gz_and_prefers_amd64(self) -> None:
        mgr = adapter_manager.LocalAdapterManager()
        real_style_assets = [
            {
                "name": "checksums.txt",
                "browser_download_url": "https://example.com/checksums.txt",
            },
            {
                "name": "tikuAdapter_0.1.0-beta.41_darwin_amd64.tar.gz",
                "browser_download_url": "https://example.com/tikuAdapter_0.1.0-beta.41_darwin_amd64.tar.gz",
            },
            {
                "name": "tikuAdapter_0.1.0-beta.41_linux_amd64.tar.gz",
                "browser_download_url": "https://example.com/tikuAdapter_0.1.0-beta.41_linux_amd64.tar.gz",
            },
            {
                "name": "tikuAdapter_0.1.0-beta.41_linux_armv6.tar.gz",
                "browser_download_url": "https://example.com/tikuAdapter_0.1.0-beta.41_linux_armv6.tar.gz",
            },
            {
                "name": "tikuAdapter_0.1.0-beta.41_windows_arm64.tar.gz",
                "browser_download_url": "https://example.com/tikuAdapter_0.1.0-beta.41_windows_arm64.tar.gz",
            },
            {
                "name": "tikuAdapter_0.1.0-beta.41_windows_amd64.tar.gz",
                "browser_download_url": "https://example.com/tikuAdapter_0.1.0-beta.41_windows_amd64.tar.gz",
            },
        ]
        name, url = mgr._pick_windows_release_asset(real_style_assets)
        self.assertEqual(name, "tikuAdapter_0.1.0-beta.41_windows_amd64.tar.gz")
        self.assertEqual(url, "https://example.com/tikuAdapter_0.1.0-beta.41_windows_amd64.tar.gz")

        both_assets = [
            {
                "name": "tikuAdapter_0.1.0_windows_amd64.tar.gz",
                "browser_download_url": "https://example.com/win.tar.gz",
            },
            {
                "name": "tikuAdapter_0.1.0_windows_amd64.zip",
                "browser_download_url": "https://example.com/win.zip",
            },
        ]
        name_both, url_both = mgr._pick_windows_release_asset(both_assets)
        self.assertEqual(name_both, "tikuAdapter_0.1.0_windows_amd64.zip")
        self.assertEqual(url_both, "https://example.com/win.zip")

    def test_import_local_adapter_tar_gz_and_tar_slip_protection(self) -> None:
        import io
        import tarfile

        mgr = adapter_manager.LocalAdapterManager()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            target_dir = root / "data" / "tikuAdapter"
            with mock.patch.object(app_paths, "get_adapter_dir", return_value=target_dir), \
                 mock.patch.object(app_paths, "get_adapter_exe_path", return_value=target_dir / "tikuAdapter.exe"):
                target_dir.mkdir(parents=True)
                (target_dir / "tiku.db").write_bytes(b"USER_DB")
                (target_dir / "config.yaml").write_text("user_config: true\n", encoding="utf-8")

                # 1) Valid .tar.gz installs exe + LICENSE while preserving tiku.db & config.yaml
                good_tgz = root / "tikuAdapter_0.1.0_windows_amd64.tar.gz"
                with tarfile.open(good_tgz, "w:gz") as tf:
                    exe_bytes = b"MZ" + b"T" * 128
                    info_exe = tarfile.TarInfo("tikuAdapter.exe")
                    info_exe.size = len(exe_bytes)
                    tf.addfile(info_exe, io.BytesIO(exe_bytes))

                    lic_bytes = b"MIT-TAR"
                    info_lic = tarfile.TarInfo("LICENSE")
                    info_lic.size = len(lic_bytes)
                    tf.addfile(info_lic, io.BytesIO(lic_bytes))

                    cfg_bytes = b"overwrite: bad\n"
                    info_cfg = tarfile.TarInfo("config.yaml")
                    info_cfg.size = len(cfg_bytes)
                    tf.addfile(info_cfg, io.BytesIO(cfg_bytes))

                ok, msg = mgr.import_local_adapter(good_tgz)
                self.assertTrue(ok, msg)
                self.assertEqual((target_dir / "tikuAdapter.exe").read_bytes(), exe_bytes)
                self.assertEqual((target_dir / "LICENSE").read_text(encoding="utf-8"), "MIT-TAR")
                self.assertEqual((target_dir / "tiku.db").read_bytes(), b"USER_DB")
                self.assertEqual((target_dir / "config.yaml").read_text(encoding="utf-8"), "user_config: true\n")

                # 2) Tar-Slip rejected
                slip_tgz = root / "slip.tar.gz"
                with tarfile.open(slip_tgz, "w:gz") as tf:
                    bad_bytes = b"MZ" + b"E" * 10
                    info_bad = tarfile.TarInfo("../evil.exe")
                    info_bad.size = len(bad_bytes)
                    tf.addfile(info_bad, io.BytesIO(bad_bytes))
                ok_slip, msg_slip = mgr.import_local_adapter(slip_tgz)
                self.assertFalse(ok_slip)
                self.assertIn("越界", msg_slip)

                # 3) Symlink member rejected
                sym_tgz = root / "sym.tar.gz"
                with tarfile.open(sym_tgz, "w:gz") as tf:
                    info_sym = tarfile.TarInfo("link.exe")
                    info_sym.type = tarfile.SYMTYPE
                    info_sym.linkname = "C:\\Windows\\System32\\cmd.exe"
                    tf.addfile(info_sym)
                ok_sym, msg_sym = mgr.import_local_adapter(sym_tgz)
                self.assertFalse(ok_sym)
                self.assertIn("链接", msg_sym)

    def test_build_exe_tar_gz_and_sha256sums(self) -> None:
        import tarfile
        import build_exe

        args = build_exe._parse_args(["--all-variants", "--use-current-python"])
        self.assertTrue(args.all_variants)
        self.assertTrue(args.use_current_python)
        self.assertFalse(args.zip)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dist_root = root / "dist"
            dist_dir = dist_root / "ChaoxingPilot"
            (dist_dir / ".internal").mkdir(parents=True)
            (dist_dir / "ChaoxingPilot.exe").write_bytes(b"MZ" + b"P" * 32)
            (dist_dir / ".internal" / "mod.txt").write_text("ok", encoding="utf-8")

            with mock.patch.object(build_exe, "DIST_ROOT", dist_root), \
                 mock.patch.object(build_exe, "DIST_DIR", dist_dir):
                name, sha = build_exe._build_tar_gz("ChaoxingPilot-Lite.tar.gz")
                self.assertEqual(name, "ChaoxingPilot-Lite.tar.gz")
                self.assertEqual(len(sha), 64)
                archive = dist_root / name
                self.assertTrue(archive.is_file())
                with tarfile.open(archive, "r:gz") as tf:
                    names = tf.getnames()
                self.assertIn("ChaoxingPilot/ChaoxingPilot.exe", names)
                self.assertIn("ChaoxingPilot/.internal/mod.txt", names)

                sums_path = build_exe._write_sha256sums([(name, sha)])
                self.assertEqual(sums_path.read_text(encoding="utf-8"), f"{sha}  {name}\n")

    def test_fetch_tiku_adapter_checksum_parsing_and_verification(self) -> None:
        import hashlib
        import io
        import tarfile
        from scripts import fetch_tiku_adapter

        tgz_buf = io.BytesIO()
        with tarfile.open(fileobj=tgz_buf, mode="w:gz") as tf:
            exe_data = b"MZ" + b"A" * 64
            ti = tarfile.TarInfo("tikuAdapter.exe")
            ti.size = len(exe_data)
            tf.addfile(ti, io.BytesIO(exe_data))
            lic_data = b"MIT"
            tl = tarfile.TarInfo("LICENSE")
            tl.size = len(lic_data)
            tf.addfile(tl, io.BytesIO(lic_data))
        tgz_bytes = tgz_buf.getvalue()
        good_sha = hashlib.sha256(tgz_bytes).hexdigest()
        bad_sha = "0" * 64

        parsed = fetch_tiku_adapter.parse_checksums_text(
            f"# comment\n{good_sha}  ./tikuAdapter_0.1.0_windows_amd64.tar.gz\n{bad_sha} *other.tar.gz\n"
        )
        self.assertEqual(parsed["tikuAdapter_0.1.0_windows_amd64.tar.gz"], good_sha)
        self.assertEqual(parsed["other.tar.gz"], bad_sha)

        checksums_state = {"text": f"{good_sha}  tikuAdapter_0.1.0_windows_amd64.tar.gz\n"}

        class _MockReleaseHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.endswith("/checksums.txt"):
                    body = checksums_state["text"].encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path.endswith(".tar.gz"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(tgz_bytes)))
                    self.end_headers()
                    self.wfile.write(tgz_bytes)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

        srv = HTTPServer(("127.0.0.1", 0), _MockReleaseHandler)
        port = srv.server_address[1]
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            meta = {
                "tag_name": "v0.1.0-test",
                "assets": [
                    {
                        "name": "checksums.txt",
                        "browser_download_url": f"http://127.0.0.1:{port}/checksums.txt",
                    },
                    {
                        "name": "tikuAdapter_0.1.0_windows_amd64.tar.gz",
                        "browser_download_url": f"http://127.0.0.1:{port}/tikuAdapter_0.1.0_windows_amd64.tar.gz",
                    },
                ],
            }
            with tempfile.TemporaryDirectory() as td:
                dest = Path(td) / "tikuAdapter"
                info = fetch_tiku_adapter.fetch_and_install_adapter(dest_dir=dest, release_data=meta)
                self.assertTrue(info["checksum_verified"])
                self.assertEqual(info["sha256"], good_sha)
                self.assertEqual((dest / "tikuAdapter.exe").read_bytes(), b"MZ" + b"A" * 64)
                self.assertEqual((dest / "LICENSE").read_text(encoding="utf-8"), "MIT")

                # Tampered checksum must fail closed
                checksums_state["text"] = f"{bad_sha}  tikuAdapter_0.1.0_windows_amd64.tar.gz\n"
                with self.assertRaisesRegex(RuntimeError, "SHA256 mismatch"):
                    fetch_tiku_adapter.fetch_and_install_adapter(dest_dir=dest, release_data=meta)
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ensure_internal_dir_hidden_sets_only_hidden_attr(self) -> None:
        if sys.platform != "win32":
            self.skipTest("Windows-only hidden attribute check")
        import ctypes

        with tempfile.TemporaryDirectory() as td:
            internal_dir = Path(td) / ".internal"
            internal_dir.mkdir()
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.GetFileAttributesW.argtypes = [ctypes.c_wchar_p]
            kernel32.GetFileAttributesW.restype = ctypes.c_uint32
            attrs_before = int(kernel32.GetFileAttributesW(str(internal_dir)))
            self.assertFalse(attrs_before & 0x02)

            self.assertTrue(app_paths.ensure_internal_dir_hidden(internal_dir))
            attrs_after = int(kernel32.GetFileAttributesW(str(internal_dir)))
            self.assertTrue(attrs_after & 0x02, f"Expected HIDDEN bit set, got {hex(attrs_after)}")
            self.assertFalse(attrs_after & 0x04, f"SYSTEM bit must not be set, got {hex(attrs_after)}")

    def test_download_adapter_online_direct_mirror_and_cancel(self) -> None:
        import io
        import tarfile
        import zipfile

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("tikuAdapter.exe", b"MZ" + b"D" * 1024)
            zf.writestr("LICENSE", "MIT")
        zip_bytes = buf.getvalue()

        tgz_buf = io.BytesIO()
        with tarfile.open(fileobj=tgz_buf, mode="w:gz") as tf:
            tgz_exe = b"MZ" + b"G" * 1024
            info_exe = tarfile.TarInfo("tikuAdapter.exe")
            info_exe.size = len(tgz_exe)
            tf.addfile(info_exe, io.BytesIO(tgz_exe))
            tgz_lic = b"MIT-GZ"
            info_lic = tarfile.TarInfo("LICENSE")
            info_lic.size = len(tgz_lic)
            tf.addfile(info_lic, io.BytesIO(tgz_lic))
        tgz_bytes = tgz_buf.getvalue()

        class _DlHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                if self.path.endswith("/tikuAdapter.zip"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(zip_bytes)))
                    self.end_headers()
                    self.wfile.write(zip_bytes)
                    return
                if self.path.endswith("/tikuAdapter_windows_amd64.tar.gz"):
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(tgz_bytes)))
                    self.end_headers()
                    self.wfile.write(tgz_bytes)
                    return
                self.send_response(404)
                self.end_headers()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                pass

        srv = HTTPServer(("127.0.0.1", 0), _DlHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            mgr = adapter_manager.LocalAdapterManager()
            with tempfile.TemporaryDirectory() as td:
                target_dir = Path(td) / "data" / "tikuAdapter"
                with mock.patch.object(app_paths, "get_adapter_dir", return_value=target_dir), \
                     mock.patch.object(app_paths, "get_adapter_exe_path", return_value=target_dir / "tikuAdapter.exe"):
                    # 1) Direct URL streaming download (.zip) + progress callback
                    progress_events: list[tuple[int, int, str]] = []
                    ok, msg = mgr.download_adapter_online(
                        custom_url=f"http://127.0.0.1:{port}/tikuAdapter.zip",
                        progress_cb=lambda d, tot, st: progress_events.append((d, tot, st)),
                    )
                    self.assertTrue(ok, msg)
                    self.assertTrue((target_dir / "tikuAdapter.exe").is_file())
                    self.assertTrue(any(d > 0 for d, _, _ in progress_events))

                    # 2) Direct URL streaming download (.tar.gz) + gzip magic detection
                    tgz_progress: list[tuple[int, int, str]] = []
                    ok_gz, msg_gz = mgr.download_adapter_online(
                        custom_url=f"http://127.0.0.1:{port}/tikuAdapter_windows_amd64.tar.gz",
                        progress_cb=lambda d, tot, st: tgz_progress.append((d, tot, st)),
                    )
                    self.assertTrue(ok_gz, msg_gz)
                    self.assertEqual((target_dir / "tikuAdapter.exe").read_bytes(), b"MZ" + b"G" * 1024)
                    self.assertTrue(any(d > 0 for d, _, _ in tgz_progress))

                    # 3) Pre-cancelled download aborts cleanly without leaving temp files
                    ev = threading.Event()
                    ev.set()
                    ok_c, msg_c = mgr.download_adapter_online(
                        custom_url=f"http://127.0.0.1:{port}/tikuAdapter.zip",
                        cancel_event=ev,
                    )
                    self.assertFalse(ok_c)
                    self.assertIn("取消", msg_c)
                    self.assertEqual(list(target_dir.glob("tiku_dl_*")), [])
        finally:
            srv.shutdown()
            srv.server_close()

    def test_non_local_start_rejected(self) -> None:
        mgr = adapter_manager.LocalAdapterManager()
        ok, msg = mgr.start("https://remote.example.com/adapter-service/search")
        self.assertFalse(ok)
        self.assertIn("本机", msg)

    def test_real_bundled_exe_http_cache_roundtrip(self) -> None:
        exe = app_paths.get_adapter_exe_path()
        if not exe.is_file():
            self.skipTest("Bundled tikuAdapter.exe not present")
        if not _free_port_8060_available():
            self.skipTest("Port 8060 already in use")

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            log_path = td_path / "adapter.log"
            lf = log_path.open("wb")
            proc = subprocess.Popen(
                [str(exe)],
                cwd=str(td_path),
                stdout=lf,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                creationflags=0x08000000 if os.name == "nt" else 0,
            )
            try:
                mgr = adapter_manager.LocalAdapterManager()
                ready = False
                for _ in range(40):
                    if proc.poll() is not None:
                        break
                    if mgr.is_port_open("127.0.0.1", 8060, timeout=0.25):
                        ready = True
                        break
                    import time

                    time.sleep(0.25)
                self.assertTrue(ready, "tikuAdapter.exe failed to listen on 127.0.0.1:8060")

                cfg = TikuConfig(
                    enabled=True,
                    providers=["TikuAdapter"],
                    adapter_url="http://127.0.0.1:8060/adapter-service/search?use=local",
                    adapter_cache_enabled=True,
                    adapter_save_mode="http",
                    adapter_save_url="http://127.0.0.1:8060/adapter-service/questions",
                    adapter_username="admin",
                    adapter_password="123456",
                    adapter_cache_unverified=True,
                    delay=0.0,
                )
                engine1 = TikuEngine(
                    cfg,
                    cache_path=td_path / "cache1.json",
                    pending_path=td_path / "pending1.jsonl",
                )
                q1 = QuestionItem(
                    qid="1",
                    stem="中国的首都是哪里？",
                    options=[("A", "北京"), ("B", "上海"), ("C", "广州"), ("D", "深圳")],
                    qtype="0",
                    type_name="单选题",
                )
                rec = engine1.record_answer(q1, ["北京"], source="AI:test", verified=True)
                self.assertTrue(rec["synced_adapter"], f"record failed: {rec}")
                self.assertFalse(rec["queued_pending"])

                # Cold local cache + shuffled options must hit bundled tikuAdapter.exe!
                engine2 = TikuEngine(
                    cfg,
                    cache_path=td_path / "cache2.json",
                    pending_path=td_path / "pending2.jsonl",
                )
                q2 = QuestionItem(
                    qid="2",
                    stem="中国的首都是哪里？",
                    options=[("A", "深圳"), ("B", "广州"), ("C", "上海"), ("D", "北京")],
                    qtype="0",
                    type_name="单选题",
                )
                res = engine2.query(q2)
                self.assertTrue(res.from_adapter, f"expected adapter hit, got {res}")
                self.assertEqual(res.source, "TikuAdapter")
                self.assertEqual(res.picked, ["D"])
                self.assertEqual(res.answer_texts, ["北京"])

                # Probe write helper also works
                wtest = engine2.test_adapter_write()
                self.assertTrue(wtest["ok"], f"write test failed: {wtest}")

                # Real bundled tikuAdapter.exe SSO auto-login redirect returns real JWT cookie
                captured_sso: list[str] = []
                sso_res = mgr.open_dashboard_auto_login(
                    "http://127.0.0.1:8060/adapter-service/search",
                    "admin",
                    "123456",
                    sso_timeout=5.0,
                    browser_opener=captured_sso.append,
                )
                self.assertTrue(sso_res["auto_login"], f"real SSO failed: {sso_res}")
                code_302, hdrs = _http_get_no_redirect(captured_sso[0])
                self.assertEqual(code_302, 302)
                self.assertEqual(hdrs.get("location"), "http://127.0.0.1:8060/")
                cookie_hdr = hdrs.get("set-cookie", "")
                self.assertIn("token=", cookie_hdr)
                self.assertNotIn("token=;", cookie_hdr)
                self.assertNotIn("httponly", cookie_hdr.lower())
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3.0)
                lf.close()


if __name__ == "__main__":
    unittest.main()
