"""Unit tests for app_paths, config_manager, and tiku_engine."""

from __future__ import annotations

import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

# Ensure project root is importable regardless of cwd.
ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app_paths  # noqa: E402
from config_manager import (  # noqa: E402
    AppConfig,
    ConfigManager,
    DEFAULT_VIDEO_SPEED,
    LlmModelConfig,
    TaskOptionsConfig,
    TikuConfig,
    clamp_video_speed,
)
from tiku_engine import (  # noqa: E402
    QuestionItem,
    TikuEngine,
    best_option_by_similarity,
    check_answer,
    clear_throttle_state,
    derive_save_url,
    fetch_llm_models,
    judgement_value,
    normalize_chat_endpoint,
    normalize_models_endpoint,
    normalize_qtype,
    normalize_title,
    parse_ai_answer,
    strip_option_prefix,
    test_single_llm,
)
import tiku_engine  # noqa: E402


class _MockServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.adapter_hits: list[dict[str, Any]] = []
        self.saved_questions: list[dict[str, Any]] = []
        self.llm_requests: list[dict[str, Any]] = []
        self.auth_headers: list[str] = []
        self.fail_save: bool = False
        self.adapter_answers: dict[str, list[str]] = {}
        self.llm_reply: str = '{"Answer": ["北京"]}'
        self.llm_status: int = 200
        self.models_status: int = 200
        self.models_payload: Any = {"data": [{"id": "model-b"}, {"id": "model-a"}, {"id": "model-a"}]}
        self.models_raw: bytes | None = None
        self.v1_models_only: bool = False
        self.models_requests: list[tuple[str, str]] = []


def _make_handler(state: _MockServerState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            auth = self.headers.get("Authorization", "")
            path = self.path.split("?", 1)[0]
            if path in ("/models", "/v1/models"):
                with state.lock:
                    state.models_requests.append((path, auth))
                    v1_only = state.v1_models_only
                    status = state.models_status
                    payload = state.models_payload
                    raw_override = state.models_raw
                if v1_only and path == "/models":
                    self._send_json(404, {"error": "not found"})
                    return
                if raw_override is not None:
                    self.send_response(status)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(raw_override)))
                    self.end_headers()
                    self.wfile.write(raw_override)
                    return
                self._send_json(status, payload)
                return
            self._send_json(404, {"error": f"unknown GET path {self.path}"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8") if length > 0 else "{}"
            try:
                body = json.loads(raw)
            except json.JSONDecodeError:
                body = {}
            auth = self.headers.get("Authorization", "")

            if self.path.startswith("/adapter-service/search"):
                with state.lock:
                    state.adapter_hits.append(body)
                    q = str(body.get("question", ""))
                    best = state.adapter_answers.get(q)
                if best:
                    self._send_json(
                        200,
                        {
                            "plat": 0,
                            "question": q,
                            "answer": {"bestAnswer": best},
                        },
                    )
                else:
                    self._send_json(200, {"plat": 0, "question": q, "answer": {"bestAnswer": []}})
                return

            if self.path.startswith("/adapter-service/questions"):
                with state.lock:
                    state.auth_headers.append(auth)
                    fail = state.fail_save
                    if not fail:
                        items = body if isinstance(body, list) else [body]
                        for item in items:
                            norm = dict(item)
                            if isinstance(norm.get("answer"), str):
                                norm["answer"] = json.loads(norm["answer"])
                            if isinstance(norm.get("options"), str):
                                norm["options"] = json.loads(norm["options"])
                            state.saved_questions.append(norm)
                if fail:
                    self._send_json(503, {"code": 503, "message": "temporary outage"})
                else:
                    self._send_json(201, {"code": 0, "message": "ok", "success": True})
                return

            if self.path.endswith("/chat/completions"):
                with state.lock:
                    state.llm_requests.append(body)
                    status = state.llm_status
                    reply = state.llm_reply
                if status != 200:
                    self._send_json(status, {"error": "mock error"})
                    return
                self._send_json(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "role": "assistant",
                                    "content": reply,
                                }
                            }
                        ]
                    },
                )
                return

            self._send_json(404, {"error": f"unknown path {self.path}"})

    return Handler


class TestAppPathsAndLogger(unittest.TestCase):
    def test_app_dir_independent_of_cwd(self) -> None:
        expected = Path(app_paths.__file__).resolve().parent
        original_cwd = os.getcwd()
        with tempfile.TemporaryDirectory() as tmp:
            try:
                os.chdir(tmp)
                self.assertEqual(app_paths.get_app_dir(), expected)
                self.assertEqual(app_paths.get_config_path(), expected / "config.json")
                self.assertEqual(app_paths.get_cookies_path(), expected / "cookies.json")
                self.assertEqual(app_paths.get_logs_dir(), expected / "logs")
                self.assertEqual(app_paths.get_data_dir(), expected / "data")
                self.assertEqual(app_paths.get_cache_path(), expected / "data" / "answer_cache.json")
                self.assertEqual(
                    app_paths.get_pending_sync_path(), expected / "data" / "pending_sync.jsonl"
                )
                self.assertEqual(app_paths.get_fonts_dir(), expected / "fonts")
                self.assertEqual(
                    app_paths.get_browser_profile_dir(), expected / "data" / "browser_profile"
                )
                self.assertFalse(hasattr(app_paths, "get_report_dir"))
                self.assertFalse(hasattr(app_paths, "get_exam_log_dir"))
                self.assertFalse((expected / "错题报告").exists())
                self.assertFalse((expected / "考试答题日志").exists())
            finally:
                os.chdir(original_cwd)

    def test_frozen_app_dir(self) -> None:
        fake_exe = str(Path(tempfile.gettempdir()) / "portable_app" / "ChaoxingPilot.exe")
        with mock.patch.object(sys, "frozen", True, create=True), mock.patch.object(
            sys, "executable", fake_exe
        ):
            self.assertEqual(app_paths.get_app_dir(), Path(fake_exe).resolve().parent)

    def test_logger_no_duplicate_handlers_and_safe_listeners(self) -> None:
        received: list[tuple[str, str]] = []

        def good_cb(level: str, msg: str) -> None:
            received.append((level, msg))

        def bad_cb(level: str, msg: str) -> None:
            raise RuntimeError("boom")

        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            logger_name = "chaoxing_auto_test_logger"
            with mock.patch.object(app_paths, "get_logs_dir", return_value=logs_dir):
                l1 = app_paths.setup_logger(logger_name)
                count1 = len(l1.handlers)
                l2 = app_paths.setup_logger(logger_name)
                self.assertIs(l1, l2)
                self.assertEqual(len(l2.handlers), count1)

                app_paths.register_log_listener(bad_cb)
                app_paths.register_log_listener(good_cb)
                app_paths.register_log_listener(good_cb)  # dedup
                try:
                    l1.info("hello portable logger")
                    self.assertEqual(len(received), 1)
                    self.assertEqual(received[0][0], "info")
                    self.assertIn("hello portable logger", received[0][1])
                finally:
                    app_paths.unregister_log_listener(bad_cb)
                    app_paths.unregister_log_listener(good_cb)
                    for h in list(l1.handlers):
                        h.close()
                        l1.removeHandler(h)


class TestConfigManager(unittest.TestCase):
    def test_roundtrip_and_defaults(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = AppConfig()
            cfg.account.username = "13800138000"
            cfg.tiku.providers = ["TikuAdapter", "AI"]
            cfg.tiku.adapter_save_mode = "both"
            cfg.tiku.llm_models.append(
                LlmModelConfig(
                    name="TestModel",
                    model="gpt-4o-mini",
                    url="http://127.0.0.1:9999/v1",
                    key="sk-test",
                    enabled=True,
                    min_interval=0.0,
                )
            )
            ConfigManager.save(cfg, cfg_path)
            loaded = ConfigManager.load(cfg_path)
            self.assertEqual(loaded.account.username, "13800138000")
            self.assertEqual(loaded.tiku.providers, ["TikuAdapter", "AI"])
            self.assertEqual(loaded.tiku.adapter_save_mode, "both")
            self.assertEqual(len(loaded.tiku.llm_models), 2)
            self.assertEqual(loaded.tiku.llm_models[1].model, "gpt-4o-mini")
            # Default template must not contain a real leaked key.
            self.assertEqual(loaded.tiku.llm_models[0].key, "")

    def test_missing_partial_and_corrupt_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "missing.json"
            cfg_missing = ConfigManager.load(missing)
            self.assertTrue(cfg_missing.tiku.enabled)

            partial = Path(tmp) / "partial.json"
            partial.write_text(
                json.dumps(
                    {
                        "extra_top": 123,
                        "tiku": {
                            "providers": "TikuGo,AI",
                            "delay": "not-a-float",
                            "adapter_save_mode": "invalid-mode",
                            "extra_field": True,
                        },
                    }
                ),
                encoding="utf-8",
            )
            cfg_partial = ConfigManager.load(partial)
            self.assertEqual(cfg_partial.tiku.providers, ["TikuGo", "AI"])
            self.assertEqual(cfg_partial.tiku.delay, 0.5)
            self.assertEqual(cfg_partial.tiku.adapter_save_mode, "http")

            corrupt = Path(tmp) / "corrupt.json"
            corrupt.write_text("{broken json!!!", encoding="utf-8")
            with mock.patch.object(app_paths, "log_message"):
                cfg_corrupt = ConfigManager.load(corrupt)
            self.assertEqual(cfg_corrupt.ui.appearance_mode, "System")
            baks = list(Path(tmp).glob("corrupt.json.corrupt.*.bak"))
            self.assertEqual(len(baks), 1)
            self.assertEqual(baks[0].read_text(encoding="utf-8"), "{broken json!!!")

            bom = Path(tmp) / "bom.json"
            bom.write_bytes('\ufeff{"task": {"video_speed": 2.0}}'.encode("utf-8"))
            cfg_bom = ConfigManager.load(bom)
            self.assertEqual(cfg_bom.task.video_speed, 2.0)

    def test_concurrent_config_save_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            errors: list[Exception] = []

            def worker(idx: int) -> None:
                cfg = AppConfig()
                cfg.account.username = f"user_{idx}"
                for _ in range(20):
                    try:
                        ConfigManager.save(cfg, cfg_path)
                    except Exception as exc:  # pragma: no cover
                        errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(errors, [])
            loaded = ConfigManager.load(cfg_path)
            self.assertTrue(loaded.account.username.startswith("user_"))
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_video_speed_default_roundtrip_and_clamp(self) -> None:
        self.assertEqual(DEFAULT_VIDEO_SPEED, 1.5)
        default_opts = TaskOptionsConfig()
        self.assertEqual(default_opts.video_speed, 1.5)
        self.assertTrue(default_opts.browser_fallback)
        self.assertFalse(default_opts.browser_show_window)
        self.assertEqual(clamp_video_speed(0.2), 1.0)
        self.assertEqual(clamp_video_speed(4.0), 2.0)
        self.assertEqual(clamp_video_speed("invalid"), 1.5)
        self.assertEqual(clamp_video_speed(float("nan")), 1.5)

        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = Path(tmp) / "config.json"
            cfg = AppConfig()
            cfg.task.video_speed = 1.75
            cfg.task.browser_fallback = False
            cfg.task.browser_show_window = True
            ConfigManager.save(cfg, cfg_path)
            loaded = ConfigManager.load(cfg_path)
            self.assertEqual(loaded.task.video_speed, 1.75)
            self.assertFalse(loaded.task.browser_fallback)
            self.assertTrue(loaded.task.browser_show_window)


class TestTikuHelpers(unittest.TestCase):
    def test_qtype_and_helpers(self) -> None:
        self.assertEqual(normalize_qtype(0), "single")
        self.assertEqual(normalize_qtype("1"), "multiple")
        self.assertEqual(normalize_qtype("2"), "completion")
        self.assertEqual(normalize_qtype("3"), "judgement")
        self.assertEqual(normalize_qtype("unknown", "判断题"), "judgement")
        self.assertEqual(normalize_qtype("", "多选题"), "multiple")
        self.assertEqual(normalize_title("1. 中国的首都是哪里（2.0分）"), ". 中国的首都是哪里")
        self.assertEqual(
            normalize_chat_endpoint("https://api.deepseek.com/v1"),
            "https://api.deepseek.com/v1/chat/completions",
        )
        self.assertEqual(
            normalize_models_endpoint("https://api.deepseek.com/v1"),
            "https://api.deepseek.com/v1/models",
        )

    def test_option_matching_and_prefix_regressions(self) -> None:
        # P1 #1: Explicit separator required for stripping option prefixes.
        self.assertEqual(strip_option_prefix("A. Apple"), "Apple")
        self.assertEqual(strip_option_prefix("B、北京"), "北京")
        self.assertEqual(strip_option_prefix("C) Cloud"), "Cloud")
        self.assertEqual(strip_option_prefix("Apple"), "Apple")
        self.assertEqual(strip_option_prefix("Beijing"), "Beijing")
        self.assertEqual(strip_option_prefix("cat"), "cat")
        self.assertEqual(strip_option_prefix("bat"), "bat")

        with tempfile.TemporaryDirectory() as tmp:
            eng = TikuEngine(
                TikuConfig(),
                cache_path=Path(tmp) / "cache.json",
                pending_path=Path(tmp) / "pending.jsonl",
            )
            # English words with different first letters must not collide.
            self.assertEqual(
                eng._match_single_option("bat", [("A", "cat"), ("B", "bat")]),
                ("B", "bat"),
            )
            # P1 #2: Direct option letter precedes subsequence match.
            self.assertEqual(
                eng._match_single_option("B", [("A", "Big data"), ("B", "Cloud")]),
                ("B", "Cloud"),
            )
            # Negation polarity conflict must reject subsequence match.
            self.assertIsNone(
                eng._match_single_option("正确", [("A", "不正确"), ("B", "非常正确")])
            )
            self.assertEqual(
                eng._match_single_option("非常正确", [("A", "不正确"), ("B", "非常正确")]),
                ("B", "非常正确"),
            )
            # Single-char subsequence must not match unrelated option.
            self.assertIsNone(
                eng._match_single_option("中", [("A", "中华人民共和国"), ("B", "美国")])
            )
            # P2 C9: single/multiple check_answer allows judgement words as option text.
            self.assertTrue(check_answer("1", "single"))
            self.assertTrue(check_answer("正确", "single"))
            self.assertTrue(check_answer("是", "single"))
            self.assertTrue(check_answer("true", "multiple"))
            # P2 C13: "BAD" must not expand into ["A","B","D"] when "BAD" is an exact option.
            q_word = QuestionItem(
                "w1",
                "Select word",
                [("A", "Alpha"), ("B", "BAD"), ("C", "Gamma"), ("D", "Delta")],
                "multiple",
            )
            self.assertEqual(eng._resolve_answer(q_word, ["BAD"]), (["B"], ["BAD"]))

    def test_pending_queue_lost_update_and_invalid_type(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            cache_p = Path(tmp) / "cache.json"
            pend_p = Path(tmp) / "pending.jsonl"
            # BOM cache load must work.
            cache_p.write_bytes(
                '\ufeff{"Q_BOM": {"type": 0, "answer": ["北京"]}}'.encode("utf-8")
            )
            eng = TikuEngine(
                TikuConfig(adapter_url="http://127.0.0.1:19999/adapter-service/search"),
                cache_path=cache_p,
                pending_path=pend_p,
            )
            self.assertEqual(eng.cache_count(), 1)

            # Invalid non-numeric type in JSONL must not crash.
            pend_p.write_text(
                '{"type": "abc", "question": "Q_BAD", "options": [], "answer": ["X"]}\n',
                encoding="utf-8",
            )
            self.assertEqual(eng.pending_count(), 1)

            # Concurrent enqueue during sync must not be lost.
            pend_p.write_text("", encoding="utf-8")
            eng._enqueue_pending({"type": 0, "question": "Q1", "options": [], "answer": ["A"]})
            in_post = threading.Event()
            release_post = threading.Event()

            def slow_post(url: str, payload: dict[str, Any]) -> tuple[bool, str]:
                in_post.set()
                release_post.wait(timeout=3.0)
                return True, "HTTP 200"

            with mock.patch.object(eng, "_post_adapter_question", side_effect=slow_post):
                t = threading.Thread(target=eng.sync_pending_queue)
                t.start()
                self.assertTrue(in_post.wait(timeout=2.0))
                eng._enqueue_pending(
                    {"type": 0, "question": "Q2_NEW", "options": [], "answer": ["B"]}
                )
                release_post.set()
                t.join(timeout=3.0)

            self.assertEqual(eng.pending_count(), 1)
            self.assertIn("Q2_NEW", pend_p.read_text(encoding="utf-8"))

            # Concurrent _write_text_atomic must succeed with zero errors.
            atom_p = Path(tmp) / "atomic.json"
            atom_errors: list[Exception] = []

            def writer(idx: int) -> None:
                for j in range(20):
                    try:
                        tiku_engine._write_text_atomic(atom_p, json.dumps({"i": idx, "j": j}))
                    except Exception as exc:  # pragma: no cover
                        atom_errors.append(exc)

            threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
            for th in threads:
                th.start()
            for th in threads:
                th.join()
            self.assertEqual(atom_errors, [])
            self.assertEqual(list(Path(tmp).glob("*.tmp")), [])

    def test_batch3_tiku_and_config_regressions(self) -> None:
        # C27: malformed non-empty llm_models falls back to defaults; explicit [] stays [].
        cfg_bad = AppConfig.from_dict({"tiku": {"llm_models": ["bad", 123]}})
        self.assertGreaterEqual(len(cfg_bad.tiku.llm_models), 1)
        cfg_empty = AppConfig.from_dict({"tiku": {"llm_models": []}})
        self.assertEqual(cfg_empty.tiku.llm_models, [])

        # C10: keyless local Ollama URL allowed in _enabled_llm_models.
        with tempfile.TemporaryDirectory() as tmp:
            eng = TikuEngine(
                TikuConfig(
                    adapter_url="http://127.0.0.1:19999/adapter-service/search",
                    adapter_username="admin",
                    adapter_password="pw",
                    tokens="tok",
                    llm_models=[
                        LlmModelConfig(
                            name="Ollama",
                            model="qwen2.5",
                            url="http://127.0.0.1:11434/v1",
                            key="",
                            enabled=True,
                        )
                    ],
                ),
                cache_path=Path(tmp) / "c.json",
                pending_path=Path(tmp) / "p.jsonl",
            )
            self.assertEqual(len(eng._enabled_llm_models()), 1)

            # C12: parse_ai_answer filters None, accepts scalar bool, scans raw_decode JSON.
            self.assertEqual(
                parse_ai_answer('{"Answer": [null, "北京"]}', "multiple"), "北京"
            )
            self.assertEqual(
                parse_ai_answer('{"Answer": true}', "judgement"), "true"
            )
            self.assertEqual(
                parse_ai_answer('思考 {x} {"Answer": ["北京"]}', "single"), "北京"
            )

            # C11: non-dict truthy JSON must not crash; Yanxi code=-1 must not return error text.
            q = QuestionItem("9", "Q", [("A", "x")], "single")
            with mock.patch.object(
                tiku_engine, "_http_request", return_value=(200, '{"answer": "oops"}')
            ):
                self.assertIsNone(eng._query_adapter(q)[0])
            with mock.patch.object(
                tiku_engine,
                "_http_request",
                return_value=(200, '{"code": -1, "data": {"answer": "参数错误请充值"}}'),
            ):
                self.assertIsNone(eng._query_yanxi(q)[0])
            with mock.patch.object(
                tiku_engine, "_http_request", return_value=(200, '{"results": "oops"}')
            ):
                self.assertIsNone(eng._query_like(q)[0])

            # C14: external HTTPS verifies certificates; loopback allows self-signed.
            seen_ctxs: list[object] = []

            class DummyResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *_a):
                    return False

                def read(self) -> bytes:
                    return b"{}"

            class DummyOpener:
                def open(self, _req, timeout=30.0):
                    return DummyResp()

            def fake_build_opener(*handlers):
                for h in handlers:
                    if isinstance(h, tiku_engine.urllib.request.HTTPSHandler):
                        seen_ctxs.append(h._context)
                return DummyOpener()

            with mock.patch.object(
                tiku_engine.urllib.request, "build_opener", side_effect=fake_build_opener
            ):
                tiku_engine._http_request("GET", "https://api.example.com/v1/models")
                tiku_engine._http_request("GET", "https://127.0.0.1:8443/health")
            self.assertIs(seen_ctxs[0], tiku_engine._VERIFIED_SSL_CTX)
            self.assertIs(seen_ctxs[1], tiku_engine._UNVERIFIED_SSL_CTX)

            # C15: transient login failure uses cooldown TTL (not permanent latch) & 403 retries login.
            login_calls = [0]

            def mock_http(method, url, **kw):
                if "/user/login" in url:
                    login_calls[0] += 1
                    if login_calls[0] == 1:
                        raise OSError("booting")
                    return 200, '{"jwt": "good.jwt.tok"}'
                auth = (kw.get("headers") or {}).get("Authorization", "")
                if auth == "good.jwt.tok":
                    return 200, '{"success": true}'
                return 403, '{"msg": "forbidden"}'

            with mock.patch.object(tiku_engine, "_http_request", side_effect=mock_http):
                ok, _ = eng._post_adapter_question(
                    "http://127.0.0.1:19999/adapter-service/questions",
                    {"type": 0, "question": "Q", "options": [], "answer": ["A"]},
                )
            self.assertTrue(ok)
            self.assertEqual(login_calls[0], 2)
        self.assertEqual(
            normalize_models_endpoint("https://api.deepseek.com/v1/chat/completions"),
            "https://api.deepseek.com/v1/models",
        )
        self.assertEqual(
            normalize_models_endpoint("https://api.deepseek.com/v1/completions"),
            "https://api.deepseek.com/v1/models",
        )
        self.assertEqual(
            normalize_models_endpoint("https://api.deepseek.com/v1/models"),
            "https://api.deepseek.com/v1/models",
        )
        self.assertEqual(
            normalize_models_endpoint("  https://api.deepseek.com/v1/  "),
            "https://api.deepseek.com/v1/models",
        )
        self.assertEqual(
            derive_save_url("http://localhost:8060/adapter-service/search"),
            "http://localhost:8060/adapter-service/questions",
        )
        self.assertEqual(
            derive_save_url(
                "http://localhost:8060/adapter-service/search",
                "http://custom:9000/save",
            ),
            "http://custom:9000/save",
        )
        self.assertEqual(judgement_value("正确"), 1)
        self.assertEqual(judgement_value("错误"), 0)
        self.assertEqual(judgement_value("北京"), -1)
        self.assertTrue(check_answer("北京, 中国", "single"))
        self.assertFalse(check_answer("北京\n上海", "single"))
        self.assertEqual(
            best_option_by_similarity("北京市", [("D", "北京"), ("A", "上海")], 0.8),
            "D",
        )
        self.assertEqual(
            parse_ai_answer("```json\n{\"Answer\": [\"北京\", \"上海\"]}\n```"),
            "北京\n上海",
        )
        self.assertEqual(parse_ai_answer("##第一空## ##第二空##", "completion"), "第一空\n第二空")


class TestTikuEngineIntegration(unittest.TestCase):
    def setUp(self) -> None:
        clear_throttle_state()
        self.state = _MockServerState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp = Path(self.tmpdir.name)
        self.cache_path = self.tmp / "data" / "answer_cache.json"
        self.pending_path = self.tmp / "data" / "pending_sync.jsonl"
        self.sqlite_path = self.tmp / "tiku.db"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmpdir.cleanup()

    def _make_cfg(self, **overrides: Any) -> TikuConfig:
        cfg = TikuConfig(
            enabled=True,
            providers=["TikuAdapter", "AI"],
            adapter_url=f"{self.base_url}/adapter-service/search",
            adapter_save_url="",
            adapter_save_token="tok-123",
            adapter_cache_enabled=True,
            adapter_save_mode="http",
            adapter_sqlite_path=str(self.sqlite_path),
            adapter_cache_unverified=True,
            llm_models=[
                LlmModelConfig(
                    name="MockLLM",
                    model="mock-chat",
                    url=f"{self.base_url}/v1",
                    key="sk-mock",
                    enabled=True,
                    min_interval=0.0,
                )
            ],
            delay=0.0,
        )
        for k, v in overrides.items():
            setattr(cfg, k, v)
        return cfg

    def test_adapter_shuffled_options_and_cache_hit(self) -> None:
        q = QuestionItem(
            qid="q1",
            stem="中国的首都是哪里？",
            options=[("C", "上海"), ("A", "广州"), ("D", "北京"), ("B", "深圳")],
            qtype="single",
        )
        self.state.adapter_answers["中国的首都是哪里？"] = ["北京"]
        engine = TikuEngine(
            self._make_cfg(), cache_path=self.cache_path, pending_path=self.pending_path
        )

        res = engine.query(q)
        self.assertFalse(res.is_fallback)
        self.assertTrue(res.from_adapter)
        self.assertEqual(res.source, "TikuAdapter")
        self.assertEqual(res.picked, ["D"])
        self.assertEqual(res.answer_texts, ["北京"])
        self.assertEqual(engine.stats["adapter_hits"], 1)

        # Save to local cache (from_adapter=True must NOT write back remotely).
        rec = engine.record_answer(
            q, res.answer_texts, res.source, verified=True, from_adapter=True
        )
        self.assertTrue(rec["cached_local"])
        self.assertFalse(rec["synced_adapter"])
        self.assertEqual(len(self.state.saved_questions), 0)

        # Subsequent query hits cache without contacting adapter again.
        hits_before = len(self.state.adapter_hits)
        res2 = engine.query(q)
        self.assertEqual(res2.source, "cache")
        self.assertEqual(res2.picked, ["D"])
        self.assertEqual(len(self.state.adapter_hits), hits_before)
        self.assertEqual(engine.stats["cache_hits"], 1)

    def test_multiple_choice_sort_and_dedup(self) -> None:
        q = QuestionItem(
            qid="q2",
            stem="以下哪些是直辖市？",
            options=[("A", "北京"), ("B", "广州"), ("C", "上海"), ("D", "重庆")],
            qtype="multiple",
        )
        self.state.adapter_answers["以下哪些是直辖市？"] = ["重庆", "北京", "上海", "北京"]
        engine = TikuEngine(
            self._make_cfg(), cache_path=self.cache_path, pending_path=self.pending_path
        )
        res = engine.query(q)
        self.assertEqual(res.picked, ["A", "C", "D"])
        self.assertEqual(res.answer_texts, ["北京", "上海", "重庆"])

    def test_judgement_normalization(self) -> None:
        q = QuestionItem(
            qid="q3",
            stem="地球是圆的。",
            options=[("true", "对"), ("false", "错")],
            qtype="judgement",
        )
        self.state.adapter_answers["地球是圆的。"] = ["对"]
        engine = TikuEngine(
            self._make_cfg(), cache_path=self.cache_path, pending_path=self.pending_path
        )
        res = engine.query(q)
        self.assertEqual(res.picked, ["true"])
        self.assertEqual(res.answer_texts, ["正确"])

    def test_adapter_miss_falls_back_to_llm_json_and_hash_blanks(self) -> None:
        engine = TikuEngine(
            self._make_cfg(), cache_path=self.cache_path, pending_path=self.pending_path
        )

        # Single choice via LLM JSON.
        q_single = QuestionItem(
            qid="q4",
            stem="太阳从哪边升起？",
            options=[("A", "西边"), ("B", "东边"), ("C", "南边")],
            qtype="single",
        )
        self.state.llm_reply = '```json\n{"Answer": ["东边"]}\n```'
        res_s = engine.query(q_single)
        self.assertEqual(res_s.source, "AI:mock-chat")
        self.assertEqual(res_s.picked, ["B"])
        self.assertEqual(res_s.answer_texts, ["东边"])

        # Completion via LLM ##...## format.
        q_comp = QuestionItem(
            qid="q5",
            stem="水是由____和____组成的。",
            options=[],
            qtype="completion",
            blanks=2,
        )
        self.state.llm_reply = "##氢## ##氧##"
        res_c = engine.query(q_comp)
        self.assertEqual(res_c.source, "AI:mock-chat")
        self.assertEqual(res_c.picked, ["氢", "氧"])
        self.assertEqual(res_c.answer_texts, ["氢", "氧"])
        self.assertEqual(engine.stats["llm_hits"], 2)

    def test_wrong_answers_skip_cache_and_banks(self) -> None:
        q = QuestionItem(
            qid="q6",
            stem="2+2等于几？",
            options=[("A", "3"), ("B", "4"), ("C", "5")],
            qtype="single",
        )
        self.state.adapter_answers["2+2等于几？"] = ["3"]
        self.state.llm_reply = '{"Answer": ["4"]}'
        engine = TikuEngine(
            self._make_cfg(), cache_path=self.cache_path, pending_path=self.pending_path
        )
        engine.record_answer(q, ["3"], "cache", verified=False, from_adapter=True)

        adapter_before = len(self.state.adapter_hits)
        llm_before = len(self.state.llm_requests)
        res = engine.query(q, wrong_answers=["3"])
        self.assertEqual(len(self.state.adapter_hits), adapter_before)
        self.assertEqual(len(self.state.llm_requests), llm_before + 1)
        self.assertIn("3", json.dumps(self.state.llm_requests[-1], ensure_ascii=False))
        self.assertEqual(res.picked, ["B"])
        self.assertEqual(res.answer_texts, ["4"])

    def test_record_answer_skips_fallback_and_writes_http_and_sqlite(self) -> None:
        q = QuestionItem(
            qid="q7",
            stem="Python 的创始人是谁？",
            options=[("A", "Guido"), ("B", "Linus")],
            qtype="single",
        )
        cfg = self._make_cfg(adapter_save_mode="both")
        engine = TikuEngine(cfg, cache_path=self.cache_path, pending_path=self.pending_path)

        # Fallback must be ignored.
        fb = engine.record_answer(q, ["Guido"], "fallback", verified=False, is_fallback=True)
        self.assertFalse(fb["cached_local"])
        self.assertFalse(fb["synced_adapter"])
        self.assertEqual(engine.cache_count(), 0)

        # Normal write hits local cache, HTTP mock, and SQLite.
        rec = engine.record_answer(q, ["Guido"], "AI:mock-chat", verified=True)
        self.assertTrue(rec["cached_local"])
        self.assertTrue(rec["synced_adapter"])
        self.assertFalse(rec["queued_pending"])
        self.assertEqual(self.state.auth_headers[-1], "Bearer tok-123")
        self.assertEqual(len(self.state.saved_questions), 1)
        self.assertEqual(self.state.saved_questions[0]["answer"], ["Guido"])

        # Update same question in SQLite -> should upsert instead of duplicating.
        engine.record_answer(q, ["Guido van Rossum"], "AI:mock-chat", verified=True)
        conn = sqlite3.connect(str(self.sqlite_path))
        try:
            rows = conn.execute("SELECT type, question, answer FROM tiku").fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertEqual(json.loads(rows[0][2]), ["Guido van Rossum"])

    def test_http_failure_queues_pending_and_replays(self) -> None:
        q = QuestionItem(
            qid="q8",
            stem="光速大约是多少？",
            options=[("A", "30万km/s"), ("B", "3万km/s")],
            qtype="single",
        )
        engine = TikuEngine(
            self._make_cfg(adapter_save_mode="http"),
            cache_path=self.cache_path,
            pending_path=self.pending_path,
        )
        self.state.fail_save = True

        # Deduplicated enqueue on failure.
        r1 = engine.record_answer(q, ["30万km/s"], "AI:mock-chat", verified=True)
        r2 = engine.record_answer(q, ["30万km/s"], "AI:mock-chat", verified=True)
        self.assertTrue(r1["queued_pending"])
        self.assertTrue(r2["queued_pending"])
        self.assertEqual(engine.pending_count(), 1)

        # Recover server and replay queue.
        self.state.fail_save = False
        sync_res = engine.sync_pending_queue()
        self.assertEqual(sync_res, {"total": 1, "synced": 1, "failed": 0})
        self.assertEqual(engine.pending_count(), 0)
        self.assertEqual(len(self.state.saved_questions), 1)

    def test_diagnostics_connection_and_write(self) -> None:
        self.state.adapter_answers["中国的首都是哪里？"] = ["北京"]
        self.state.llm_reply = '{"Answer": ["北京"]}'
        engine = TikuEngine(
            self._make_cfg(adapter_save_mode="both"),
            cache_path=self.cache_path,
            pending_path=self.pending_path,
        )
        conn_res = engine.test_connection()
        self.assertTrue(conn_res["ok"])
        self.assertEqual(len(conn_res["results"]), 2)
        self.assertTrue(all(item["ok"] for item in conn_res["results"]))

        write_res = engine.test_adapter_write()
        self.assertTrue(write_res["ok"])
        self.assertEqual(write_res["mode"], "both")
        # SQLite probe rolled back so no junk row remains.
        conn = sqlite3.connect(str(self.sqlite_path))
        try:
            count = conn.execute("SELECT COUNT(*) FROM tiku").fetchone()[0]
        finally:
            conn.close()
        self.assertEqual(count, 0)

    def test_fetch_llm_models_variants(self) -> None:
        # 1) Success on /v1/models with dedup + alphabetical sort
        res_ok = fetch_llm_models(f"{self.base_url}/v1", api_key="sk-test", timeout=5.0)
        self.assertTrue(res_ok["ok"], res_ok)
        self.assertEqual(res_ok["models"], ["model-a", "model-b"])
        self.assertEqual(res_ok["endpoint"], f"{self.base_url}/v1/models")
        self.assertEqual(self.state.models_requests[-1], ("/v1/models", "Bearer sk-test"))

        # 2) 404 on /models falls back to /v1/models
        self.state.models_requests.clear()
        self.state.v1_models_only = True
        self.state.models_payload = {"data": [{"id": "fallback-model"}]}
        res_fb = fetch_llm_models(self.base_url, api_key="sk-fb", timeout=5.0)
        self.assertTrue(res_fb["ok"], res_fb)
        self.assertEqual(res_fb["models"], ["fallback-model"])
        self.assertEqual(res_fb["endpoint"], f"{self.base_url}/v1/models")
        self.assertEqual(
            [p for p, _ in self.state.models_requests],
            ["/models", "/v1/models"],
        )
        self.state.v1_models_only = False

        # 3) 401 unauthorized error
        self.state.models_status = 401
        self.state.models_payload = {"error": {"message": "invalid api key"}}
        res_401 = fetch_llm_models(f"{self.base_url}/v1", api_key="bad-key", timeout=5.0)
        self.assertFalse(res_401["ok"])
        self.assertEqual(res_401["models"], [])
        self.assertTrue(
            any(tok in res_401["message"] for tok in ("401", "Key", "密钥", "无效", "鉴权")),
            res_401["message"],
        )

        # 4) Non-JSON response error
        self.state.models_status = 200
        self.state.models_raw = b"<html><body>Not JSON</body></html>"
        res_html = fetch_llm_models(f"{self.base_url}/v1", api_key="sk-test", timeout=5.0)
        self.assertFalse(res_html["ok"])
        self.assertEqual(res_html["models"], [])
        self.assertTrue(res_html["message"])

    def test_single_llm_probe_statuses(self) -> None:
        # 1) Hit with elapsed_ms
        self.state.llm_status = 200
        self.state.llm_reply = '{"Answer": ["北京"]}'
        res_hit = test_single_llm(
            f"{self.base_url}/v1", "sk-test", "mock-chat", timeout=5.0
        )
        self.assertTrue(res_hit["ok"], res_hit)
        self.assertEqual(res_hit["status"], "hit")
        self.assertIsInstance(res_hit["elapsed_ms"], int)
        self.assertGreaterEqual(res_hit["elapsed_ms"], 0)
        self.assertIn("北京", res_hit["answer"])

        # 2) Responded but unparsed
        self.state.llm_status = 200
        self.state.llm_reply = "我不太确定这道题的答案"
        res_unparsed = test_single_llm(
            f"{self.base_url}/v1", "sk-test", "mock-chat", timeout=5.0
        )
        self.assertFalse(res_unparsed["ok"])
        self.assertEqual(res_unparsed["status"], "unparsed")
        self.assertIsInstance(res_unparsed["elapsed_ms"], int)

        # 3) 401 / 404 / 429 error classification
        for code, keywords in (
            (401, ("401", "Key", "密钥", "无效", "鉴权")),
            (404, ("404", "模型", "路径", "不存在")),
            (429, ("429", "限流", "额度")),
        ):
            self.state.llm_status = code
            res_err = test_single_llm(
                f"{self.base_url}/v1", "sk-test", "mock-chat", timeout=5.0
            )
            self.assertFalse(res_err["ok"], f"code={code}: {res_err}")
            if code == 429:
                self.assertEqual(res_err["status"], "throttled", res_err)
            else:
                self.assertEqual(res_err["status"], "error", res_err)
            self.assertTrue(
                any(tok in res_err["message"] for tok in keywords),
                f"code={code}, msg={res_err['message']}",
            )

    def test_uninstalled_local_adapter_fast_skip_and_no_pending_bloat(self) -> None:
        import socket as _sock

        # Allocate a closed ephemeral localhost port
        with _sock.socket(_sock.AF_INET, _sock.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            closed_port = s.getsockname()[1]

        with mock.patch.object(app_paths, "get_adapter_exe_path", return_value=self.cache_path.parent / "nonexistent_adapter.exe"):
            cfg = TikuConfig(
                enabled=True,
                providers=["TikuAdapter"],
                adapter_url=f"http://localhost:{closed_port}/adapter-service/search",
                adapter_cache_enabled=True,
                adapter_save_mode="http",
                adapter_cache_unverified=True,
                delay=0.0,
            )
            engine = TikuEngine(
                cfg,
                cache_path=self.cache_path,
                pending_path=self.pending_path,
            )
            q = QuestionItem(
                qid="q_lite",
                stem="Lite模式下无本地Adapter应跳过",
                options=[("A", "选项1"), ("B", "选项2")],
                qtype="single",
            )
            raw, err = engine._query_adapter(q)
            self.assertIsNone(raw)
            self.assertIn("自动跳过", err)

            rec = engine.record_answer(q, ["选项1"], "AI:mock-chat", verified=True)
            self.assertTrue(rec["cached_local"])
            self.assertFalse(rec["synced_adapter"])
            self.assertFalse(rec["queued_pending"])
            self.assertEqual(engine.pending_count(), 0)


if __name__ == "__main__":
    unittest.main()
