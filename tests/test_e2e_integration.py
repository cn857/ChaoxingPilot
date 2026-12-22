# -*- coding: utf-8 -*-
"""端到端集成测试：验证 ChaoxingPilot 核心、TikuEngine、TikuAdapter 自动回写与同目录存储闭环。"""
import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

APP_ROOT = Path(__file__).resolve().parent.parent
if str(APP_ROOT) not in sys.path:
    sys.path.insert(0, str(APP_ROOT))

import types

import app_paths  # noqa: E402
from config_manager import AppConfig, ConfigManager, LlmModelConfig, TikuConfig  # noqa: E402
from tiku_engine import QuestionItem, TikuEngine  # noqa: E402

try:
    import bs4  # noqa: F401
except ImportError:
    _bs4 = types.ModuleType("bs4")
    _bs4.BeautifulSoup = object
    sys.modules["bs4"] = _bs4

from chaoxing import ChaoXing, ChaoXingError, TaskStoppedError  # noqa: E402


class _MockServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.store: dict[str, dict] = {}
        self.llm_calls = 0
        self.save_calls = 0
        self.fail_save = False


def _make_handler(state: _MockServerState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def _read_json(self):
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length > 0 else b"{}"
            return json.loads(raw.decode("utf-8"))

        def _send_json(self, code: int, body: dict):
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = self._read_json()
            if self.path.startswith("/adapter-service/search"):
                q = str(body.get("question") or "").strip()
                with state.lock:
                    hit = state.store.get(q)
                if hit:
                    self._send_json(
                        200,
                        {"answer": {"bestAnswer": list(hit["answer"])}},
                    )
                else:
                    self._send_json(200, {"answer": {"bestAnswer": []}})
                return

            if self.path.startswith("/adapter-service/questions"):
                with state.lock:
                    state.save_calls += 1
                    if state.fail_save:
                        self._send_json(500, {"code": 500, "msg": "mock failure"})
                        return
                    items = body if isinstance(body, list) else [body]
                    for item in items:
                        q = str(item.get("question") or "").strip()
                        ans_val = item.get("answer")
                        if isinstance(ans_val, str):
                            ans_val = json.loads(ans_val)
                        state.store[q] = {**item, "answer": ans_val}
                self._send_json(200, {"message": "成功创建1条数据"})
                return

            if self.path.startswith("/v1/chat/completions"):
                with state.lock:
                    state.llm_calls += 1
                self._send_json(
                    200,
                    {
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {"Answer": ["南京"]},
                                        ensure_ascii=False,
                                    )
                                }
                            }
                        ]
                    },
                )
                return

            self._send_json(404, {"msg": "not found"})

    return Handler


class TestE2EIntegration(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.tmp_dir = Path(self.tmp.name)
        self.state = _MockServerState()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _make_handler(self.state))
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_app_paths_anchored_to_app_dir(self) -> None:
        prev_cwd = os.getcwd()
        try:
            os.chdir(str(self.tmp_dir))
            self.assertEqual(app_paths.get_app_dir().resolve(), APP_ROOT.resolve())
            self.assertTrue(str(app_paths.get_config_path()).startswith(str(APP_ROOT)))
            self.assertTrue(str(app_paths.get_logs_dir()).startswith(str(APP_ROOT)))
            self.assertTrue(str(app_paths.get_cache_path()).startswith(str(APP_ROOT)))
            self.assertTrue(str(app_paths.get_cookies_path()).startswith(str(APP_ROOT)))
        finally:
            os.chdir(prev_cwd)

    def test_chaoxing_full_cache_roundtrip_and_shuffled_options(self) -> None:
        sqlite_path = self.tmp_dir / "tiku.db"
        cfg = AppConfig()
        cfg.tiku = TikuConfig(
            enabled=True,
            providers=["TikuAdapter", "AI"],
            adapter_url=f"{self.base}/adapter-service/search",
            adapter_cache_enabled=True,
            adapter_save_mode="both",
            adapter_save_url=f"{self.base}/adapter-service/questions",
            adapter_sqlite_path=str(sqlite_path),
            adapter_cache_unverified=True,
            delay=0.0,
            llm_models=[
                LlmModelConfig(
                    name="MockLLM",
                    model="mock-model",
                    url=f"{self.base}/v1",
                    key="sk-mock",
                    enabled=True,
                    min_interval=0.0,
                )
            ],
        )

        cache1 = self.tmp_dir / "cache1.json"
        pending1 = self.tmp_dir / "pending1.jsonl"
        events: list[dict] = []
        engine1 = TikuEngine(cfg.tiku, cache_path=cache1, pending_path=pending1)
        cx = ChaoXing(
            "13800000000",
            "secret",
            config=cfg,
            tiku_engine=engine1,
            event_cb=events.append,
        )

        # 第一次查询：TikuAdapter 未命中 -> 回退 LLM -> 返回选项 B（"南京"）
        q1 = QuestionItem(
            qid="101",
            stem="1. 江苏省的省会是哪里？（2.0分）",
            options=[("A", "苏州"), ("B", "南京"), ("C", "无锡"), ("D", "常州")],
            qtype="0",
            type_name="单选题",
        )
        res1 = cx._solve_question(q1)
        self.assertEqual(res1.picked, ["B"])
        self.assertEqual(res1.answer_texts, ["南京"])
        self.assertFalse(res1.from_adapter)
        self.assertFalse(res1.is_fallback)
        self.assertEqual(self.state.llm_calls, 1)

        # 判分后调用 _record_tiku_answer -> 写入本地缓存 + Mock TikuAdapter + SQLite
        info = cx._record_tiku_answer(
            q1,
            res1.answer_texts,
            source=res1.source,
            verified=True,
            from_adapter=res1.from_adapter,
            is_fallback=res1.is_fallback,
        )
        self.assertIsNotNone(info)
        self.assertTrue(info["cached_local"])
        self.assertTrue(info["synced_adapter"])
        self.assertFalse(info["queued_pending"])

        # 验证 tiku_cache 事件字段已正确传递 synced=True, queued=False
        cache_events = [e for e in events if e.get("kind") == "tiku_cache"]
        self.assertEqual(len(cache_events), 1)
        self.assertTrue(cache_events[0]["synced"])
        self.assertFalse(cache_events[0]["queued"])

        # 验证 SQLite tiku.db 已写入正文答案而非字母 "B"
        conn = sqlite3.connect(str(sqlite_path))
        try:
            rows = conn.execute("SELECT question, answer FROM tiku").fetchall()
        finally:
            conn.close()
        self.assertEqual(len(rows), 1)
        self.assertIn("南京", rows[0][1])

        # 第二次查询：使用全新本地缓存 + 乱序选项，应直接命中 TikuAdapter，LLM 调用次数不增加
        cache2 = self.tmp_dir / "cache2.json"
        pending2 = self.tmp_dir / "pending2.jsonl"
        engine2 = TikuEngine(cfg.tiku, cache_path=cache2, pending_path=pending2)
        q2 = QuestionItem(
            qid="102",
            stem="1. 江苏省的省会是哪里？（2.0分）",
            options=[("A", "常州"), ("B", "无锡"), ("C", "苏州"), ("D", "南京")],
            qtype="0",
            type_name="单选题",
        )
        res2 = engine2.query(q2)
        self.assertTrue(res2.from_adapter)
        self.assertEqual(res2.source, "TikuAdapter")
        self.assertEqual(res2.picked, ["D"])
        self.assertEqual(res2.answer_texts, ["南京"])
        self.assertEqual(self.state.llm_calls, 1)

    def test_pending_queue_retry_when_adapter_recovers(self) -> None:
        cfg = TikuConfig(
            enabled=True,
            providers=["TikuAdapter"],
            adapter_url=f"{self.base}/adapter-service/search",
            adapter_cache_enabled=True,
            adapter_save_mode="http",
            adapter_save_url=f"{self.base}/adapter-service/questions",
            adapter_cache_unverified=True,
            delay=0.0,
        )
        engine = TikuEngine(
            cfg,
            cache_path=self.tmp_dir / "c.json",
            pending_path=self.tmp_dir / "p.jsonl",
        )
        q = QuestionItem(
            qid="201",
            stem="水的化学式是什么？",
            options=[("A", "CO2"), ("B", "H2O")],
            qtype="0",
        )
        self.state.fail_save = True
        r = engine.record_answer(q, ["H2O"], source="AI:mock", verified=True)
        self.assertTrue(r["cached_local"])
        self.assertFalse(r["synced_adapter"])
        self.assertTrue(r["queued_pending"])
        self.assertEqual(engine.pending_count(), 1)

        self.state.fail_save = False
        sync_res = engine.sync_pending_queue()
        self.assertEqual(sync_res["total"], 1)
        self.assertEqual(sync_res["synced"], 1)
        self.assertEqual(sync_res["failed"], 0)
        self.assertEqual(engine.pending_count(), 0)

    def test_pause_and_stop_event_semantics(self) -> None:
        stop_ev = threading.Event()
        pause_ev = threading.Event()  # set = paused, clear = running
        cx = ChaoXing(
            "u",
            "p",
            config=AppConfig(),
            stop_event=stop_ev,
            pause_event=pause_ev,
        )
        # 未暂停时应立即通过
        t0 = time.monotonic()
        cx._check_control()
        self.assertLess(time.monotonic() - t0, 0.2)

        # 暂停后 0.35s 恢复
        pause_ev.set()

        def resume():
            time.sleep(0.35)
            pause_ev.clear()

        threading.Thread(target=resume, daemon=True).start()
        t1 = time.monotonic()
        cx._check_control()
        self.assertGreaterEqual(time.monotonic() - t1, 0.25)

        # 停止信号立即抛 TaskStoppedError（即使处于暂停状态）
        pause_ev.set()
        stop_ev.set()
        with self.assertRaises(TaskStoppedError):
            cx._check_control()

    def test_cli_entrypoints_and_exceptions_exist(self) -> None:
        self.assertTrue(callable(ChaoXing.main))
        self.assertTrue(callable(ChaoXing.courses))
        self.assertTrue(callable(ChaoXing.progress))
        self.assertTrue(callable(ChaoXing.get_over_courses))
        self.assertTrue(callable(ChaoXing.do_over_exam))
        self.assertTrue(issubclass(TaskStoppedError, ChaoXingError))

    def test_video_speed_resolution_and_downgrade(self) -> None:
        # 正常倍速 + 自定义 reportTimeInterval
        speed, interval, reason = ChaoXing._resolve_video_playback_params(
            2.0, {"property": {"doublespeed": 1}}, {"schooldoublespeed": 1, "reportTimeInterval": 45}
        )
        self.assertEqual((speed, interval, reason), (2.0, 45, None))

        # 学校禁倍速 -> 自动回落 1.0x
        speed, interval, reason = ChaoXing._resolve_video_playback_params(
            1.75, {"property": {"doublespeed": 1}}, {"schooldoublespeed": 0, "reportTimeInterval": "invalid"}
        )
        self.assertEqual(speed, 1.0)
        self.assertEqual(interval, 60)
        self.assertIn("schooldoublespeed", reason or "")

        # 单视频禁倍速 -> 自动回落 1.0x
        speed, interval, reason = ChaoXing._resolve_video_playback_params(
            1.5, {"property": {"doublespeed": "0"}}, {"schooldoublespeed": 1, "reportTimeInterval": 30}
        )
        self.assertEqual(speed, 1.0)
        self.assertEqual(interval, 30)
        self.assertIn("doublespeed", reason or "")

        # 越界倍速裁剪到 [1.0, 2.0]
        speed_hi, _, _ = ChaoXing._resolve_video_playback_params(5.0, {}, {})
        speed_lo, _, _ = ChaoXing._resolve_video_playback_params(0.5, {}, {})
        self.assertEqual(speed_hi, 2.0)
        self.assertEqual(speed_lo, 1.0)

    def test_finish_one_video_speed_and_end_buffer_retry(self) -> None:
        events: list[dict] = []
        cfg = AppConfig()
        cfg.task.video_speed = 2.0
        cx = ChaoXing("u", "p", config=cfg, event_cb=events.append)
        cx.fid = "100"

        fake_clock = [1000.0]
        sent_logs: list[tuple[int, int]] = []  # (playing, isdrag)
        sleeps: list[float] = []
        status_calls = [0]

        def fake_time() -> float:
            return fake_clock[0]

        def fake_sleep(sec: float) -> None:
            sleeps.append(sec)
            fake_clock[0] += sec

        def fake_get_status(obj_id, fid):
            status_calls[0] += 1
            return {"dtoken": f"tok-{status_calls[0]}", "duration": 120, "isPassed": False}

        end_attempts = [0]

        def fake_send_log(attachment, defaults, dtoken, playing, isdrag, duration=0):
            sent_logs.append((playing, isdrag))
            if isdrag == 4:
                end_attempts[0] += 1
                # 首次 isdrag=4 返回未通过，前 2 次补报也未通过，第 3 次补报通过
                return {"isPassed": end_attempts[0] >= 4}
            return {"isPassed": False}

        attachment = {
            "objectId": "obj-1",
            "jobid": "job-1",
            "property": {"name": "演示视频", "doublespeed": 1},
            "playTime": 0,
        }
        defaults = {"fid": "100", "schooldoublespeed": 1, "reportTimeInterval": 60}

        with patch("chaoxing.time.monotonic", side_effect=fake_time), patch.object(
            cx, "_sleep", side_effect=fake_sleep
        ), patch.object(cx, "_ChaoXing__get_video_status", side_effect=fake_get_status), patch.object(
            cx, "_ChaoXing__send_log", side_effect=fake_send_log
        ):
            passed = cx._ChaoXing__finish_one_video(attachment, defaults)

        self.assertTrue(passed)
        # 120s 视频在 2.0x 下应约 60 次 1s tick 到片尾
        playback_ticks = [s for s in sleeps if s == 1]
        self.assertEqual(len(playback_ticks), 60)
        # 片尾缓冲重试了 3 次 5s 等待
        buffer_sleeps = [s for s in sleeps if s == 5]
        self.assertEqual(len(buffer_sleeps), 3)
        # 确认开局 isdrag=3、中途心跳 isdrag=2、片尾 isdrag=4
        self.assertEqual(sent_logs[0], (0, 3))
        self.assertIn((60, 2), sent_logs)
        self.assertEqual(sent_logs[-1], (120, 4))
        self.assertEqual(end_attempts[0], 4)
        # 确认 video_progress 事件携带了 effective_speed=2.0
        vp_events = [p for p in events if p.get("kind") == "video_progress"]
        self.assertTrue(vp_events)
        self.assertTrue(all(p.get("speed") == 2.0 for p in vp_events))

    def test_video_adaptive_downgrade_and_edge_fallback(self) -> None:
        sample_marg = {
            "defaults": {"fid": "100", "schooldoublespeed": 1},
            "attachments": [
                {"type": "video", "jobid": "j1", "objectId": "o1", "property": {"name": "V1"}},
                {"type": "video", "jobid": "j2", "objectId": "o2", "property": {"name": "V2"}},
            ],
        }

        # Case 1: 2.0x 失败 -> 课程级降回 1.0x 并重试当前视频；1.0x 再失败 -> 切换 Edge 接管后续视频
        cfg1 = AppConfig()
        cfg1.task.video_speed = 2.0
        cfg1.task.browser_fallback = True
        cx1 = ChaoXing("u", "p", config=cfg1)
        proto_calls: list[tuple[str, bool]] = []
        edge_calls: list[str] = []

        def fake_proto(att, defs, force_1x=False):
            proto_calls.append((att["objectId"], bool(force_1x)))
            cx1._last_video_effective_speed = 1.0 if force_1x else 2.0
            return False

        def fake_edge(tid, att, defs):
            edge_calls.append(att["objectId"])
            return True

        with patch.object(cx1, "_ChaoXing__get_marg", return_value=sample_marg), patch.object(
            cx1, "_ChaoXing__finish_one_video", side_effect=fake_proto
        ), patch.object(cx1, "_play_video_in_edge", side_effect=fake_edge):
            ok = cx1.finish_video("chap-1")

        self.assertTrue(ok)
        self.assertTrue(cx1._course_force_1x)
        self.assertTrue(cx1._course_use_browser)
        self.assertEqual(proto_calls, [("o1", False), ("o1", True)])
        self.assertEqual(edge_calls, ["o1", "o2"])

        # Case 2: browser_fallback=False 时 1.0x 失败 -> 快速止损跳过后续视频
        cfg2 = AppConfig()
        cfg2.task.video_speed = 1.0
        cfg2.task.browser_fallback = False
        cx2 = ChaoXing("u", "p", config=cfg2)
        proto_calls2: list[str] = []

        def fake_proto2(att, defs, force_1x=False):
            proto_calls2.append(att["objectId"])
            cx2._last_video_effective_speed = 1.0
            return False

        with patch.object(cx2, "_ChaoXing__get_marg", return_value=sample_marg), patch.object(
            cx2, "_ChaoXing__finish_one_video", side_effect=fake_proto2
        ):
            ok2 = cx2.finish_video("chap-1")

        self.assertFalse(ok2)
        self.assertTrue(cx2._course_video_aborted)
        self.assertEqual(proto_calls2, ["o1"])

    def test_exam_fill_and_work_escape_regressions(self) -> None:
        from unittest.mock import MagicMock
        from tiku_engine import AnswerResult

        cx = ChaoXing("u", "p", config=AppConfig())

        # __parse_exam_page must collect <textarea> fields.
        exam_html = (
            '<form id="submitTest">'
            '<input name="questionId" value="42">'
            '<input name="type42" value="2">'
            '<input name="typeName42" value="填空题">'
            '<input name="tempSave" value="true">'
            '<textarea name="answerEditor421"></textarea>'
            '<h3 class="mark_name">Fill two blanks</h3>'
            '</form>'
        )
        parsed = cx._ChaoXing__parse_exam_page(exam_html, "https://mooc1.chaoxing.com/exam")
        self.assertIsNotNone(parsed)
        self.assertIn(("answerEditor421", ""), parsed["fields"])

        # __do_exam preserves fill-in-blank order and passes list to __save_exam_question,
        # which populates escaped answerEditor<qid><j> / answer<qid><j>.
        captured_posts: list[dict] = []

        def fake_risky(method, url, data=None, headers=None):
            captured_posts.append(dict(data or []))
            resp = MagicMock()
            resp.status_code = 200
            resp.json.return_value = {"status": "success", "data": "1|100|enc"}
            return resp

        cx.tiku_engine = MagicMock()
        cx.tiku_engine.query.return_value = AnswerResult(
            picked=["北京", "a < b & c"],
            answer_texts=["北京", "a < b & c"],
            source="AI:mock",
        )
        cx.no_submit = True
        with patch.object(cx, "_ChaoXing__risky_req", side_effect=fake_risky):
            cx._ChaoXing__do_exam(
                {
                    "total": 1,
                    "rt": 100,
                    "class_id": "1",
                    "course_id": "2",
                    "exam_id": "3",
                    "cpi": "4",
                },
                parsed,
            )

        self.assertEqual(len(captured_posts), 1)
        posted = captured_posts[0]
        self.assertEqual(posted.get("answerEditor421"), "<p>北京</p>")
        self.assertEqual(posted.get("answerEditor422"), "<p>a &lt; b &amp; c</p>")

        # __do_work handles non-numeric qid and escapes HTML in fill answers.
        work_html = (
            '<form id="submitForm" action="/work/submit">'
            '<div class="questionLi" data="q_abc" typename="填空题">'
            '<input id="answertypeq_abc" value="2">'
            '<h3 class="mark_name">Blank</h3>'
            '<input name="tiankongsizeq_abc" value="1">'
            '</div></form>'
        )
        work_posts: list[dict] = []

        def fake_work_req(method, url, data=None, headers=None):
            resp = MagicMock()
            resp.url = "https://mooc1.chaoxing.com/work"
            if method == "GET":
                resp.text = work_html
            else:
                work_posts.append(dict(data or {}))
                resp.json.return_value = {"status": True, "msg": "ok"}
                resp.text = '{"status": true}'
            return resp

        cx.tiku_engine.query.return_value = AnswerResult(
            picked=["<script>&x"], answer_texts=["<script>&x"], source="AI:mock"
        )
        with patch.object(cx, "_ChaoXing__risky_req", side_effect=fake_work_req):
            ok = cx._ChaoXing__do_work({"url": "https://mooc1.chaoxing.com/work"}, submit=False)
        self.assertTrue(ok)
        self.assertEqual(work_posts[0].get("answerEditorq_abc1"), "<p>&lt;script&gt;&amp;x</p>")

    def test_load_cookies_utf8_bom(self) -> None:
        cx = ChaoXing("u1", "p1", config=AppConfig())
        with tempfile.TemporaryDirectory() as tmp:
            cookie_p = Path(tmp) / "cookies.json"
            payload = {
                "username": "u1",
                "cookies": [{"name": "UID", "value": "123", "domain": ".chaoxing.com"}],
            }
            cookie_p.write_bytes(("\ufeff" + json.dumps(payload)).encode("utf-8"))
            with patch.object(app_paths, "get_cookies_path", return_value=cookie_p):
                self.assertTrue(cx.load_cookies())
            self.assertEqual(cx.session.cookies.get("UID"), "123")

    def test_finish_video_transient_status_error_no_course_downgrade(self) -> None:
        cfg = AppConfig()
        cfg.task.video_speed = 1.5
        cfg.task.browser_fallback = False
        cx = ChaoXing("u", "p", config=cfg)
        marg = {
            "defaults": {"fid": "100", "schooldoublespeed": 1},
            "attachments": [
                {"type": "video", "jobid": "j1", "objectId": "o1", "property": {"name": "V1"}},
                {"type": "video", "jobid": "j2", "objectId": "o2", "property": {"name": "V2"}},
            ],
        }
        status_calls: list[str] = []

        def fake_vs(oid, fid):
            status_calls.append(oid)
            if oid == "o1":
                raise RuntimeError("transient 500")
            return {"dtoken": "tok", "duration": 60, "isPassed": True}

        with patch.object(cx, "_ChaoXing__get_marg", return_value=marg), patch.object(
            cx, "_ChaoXing__get_video_status", side_effect=fake_vs
        ):
            ok = cx.finish_video("chap-1")

        self.assertFalse(ok)
        self.assertEqual(status_calls, ["o1", "o2"])
        self.assertFalse(cx._course_force_1x)
        self.assertFalse(cx._course_use_browser)
        self.assertFalse(cx._course_video_aborted)

    def test_req_with_retry_default_timeout(self) -> None:
        from unittest.mock import MagicMock

        cx = ChaoXing("u", "p", config=AppConfig())
        seen_kw: dict = {}

        def fake_request(method, url, **kw):
            seen_kw.update(kw)
            return MagicMock(status_code=200)

        with patch.object(cx.session, "request", side_effect=fake_request):
            cx._ChaoXing__req_with_retry("GET", "https://example.com")
        self.assertEqual(seen_kw.get("timeout"), (10, 30))

    def test_submit_quiz_and_work_query_separator(self) -> None:
        import contextlib
        import io
        from unittest.mock import MagicMock

        cx = ChaoXing("u", "p", config=AppConfig())
        html_no_q = '<form id="form1" action="/mooc/submit"><input name="a" value="1"></form>'
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            cx._ChaoXing__submit_quiz(
                html_no_q, "https://mooc1.chaoxing.com/page", [], {}, dry_run=True
            )
        out = buf.getvalue()
        self.assertIn("action=https://mooc1.chaoxing.com/mooc/submit?ua=pc", out)

        html_with_q = '<form id="form1" action="/mooc/submit?x=1"><input name="a" value="1"></form>'
        buf2 = io.StringIO()
        with contextlib.redirect_stdout(buf2):
            cx._ChaoXing__submit_quiz(
                html_with_q, "https://mooc1.chaoxing.com/page", [], {}, dry_run=True
            )
        self.assertIn("action=https://mooc1.chaoxing.com/mooc/submit?x=1&ua=pc", buf2.getvalue())

        work_html = '<form id="submitForm" action="/work/submit"></form>'
        seen_urls: list[str] = []

        def fake_work(method, url, data=None, headers=None):
            seen_urls.append(url)
            resp = MagicMock()
            resp.url = "https://mooc1.chaoxing.com/work"
            resp.text = work_html if method == "GET" else '{"status": true}'
            resp.json.return_value = {"status": True}
            return resp

        with patch.object(cx, "_ChaoXing__risky_req", side_effect=fake_work):
            cx._ChaoXing__do_work({"url": "https://mooc1.chaoxing.com/work"}, submit=False)
        self.assertTrue(
            seen_urls[1].startswith("https://mooc1.chaoxing.com/work/submit?pyFlag=1"),
            seen_urls[1],
        )


if __name__ == "__main__":
    unittest.main()
