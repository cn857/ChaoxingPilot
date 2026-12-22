"""Multi-provider question-bank engine with local cache and TikuAdapter sync.

Implemented using Python stdlib only (no third-party HTTP dependencies required).
"""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import random
import re
import socket
import sqlite3
import ssl
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import app_paths
from config_manager import LlmModelConfig, TikuConfig

LogCallback = Callable[[str, str], None]

TYPE_TO_INT: dict[str, int] = {
    "single": 0,
    "multiple": 1,
    "completion": 2,
    "judgement": 3,
    "shortanswer": 4,
}
INT_TO_TYPE: dict[int, str] = {v: k for k, v in TYPE_TO_INT.items()}

_DEFAULT_TRUE_WORDS = frozenset({"true", "t", "1", "对", "正确", "√", "是", "yes", "y"})
_DEFAULT_FALSE_WORDS = frozenset(
    {"false", "f", "0", "错", "错误", "×", "否", "no", "n", "不对", "不正确"}
)

_OPTION_PREFIX_RE = re.compile(r"^[A-Za-z]\s*[.、:：)）]\s*")
_NEGATION_MARKERS: tuple[str, ...] = ("不", "非", "无", "没")
_INLINE_PUNCT_RE = re.compile(r"[.,!?;:，。！？；：]")
_NORM_PUNCT_RE = re.compile(r"""[，。！？；：,.!?;:()（）\[\]【】"“”‘’\-_/\\|]""")
_WHITESPACE_RE = re.compile(r"\s+")
_LEADING_NUM_RE = re.compile(r"^\d+")
_SCORE_SUFFIX_RE = re.compile(r"（\d+\.\d+分）$")
_HASH_BLANK_RE = re.compile(r"##([^#\r\n]+?)##")
_CUT_CHARS: tuple[str, ...] = (
    "\n",
    ",",
    "，",
    "|",
    "\r",
    "\t",
    "#",
    "*",
    "-",
    "_",
    "+",
    "@",
    "~",
    "/",
    "\\",
    ".",
    "&",
    " ",
    "、",
)

THROTTLE_TTL_SECONDS = 600.0
_throttle_lock = threading.Lock()
_throttle_registry: dict[str, tuple[str, float]] = {}

_VERIFIED_SSL_CTX = ssl.create_default_context()
_UNVERIFIED_SSL_CTX = ssl.create_default_context()
_UNVERIFIED_SSL_CTX.check_hostname = False
_UNVERIFIED_SSL_CTX.verify_mode = ssl.CERT_NONE

_ADAPTER_LOGIN_RETRY_COOLDOWN = 15.0


def _is_loopback_host(url: str) -> bool:
    parsed = urllib.parse.urlparse(url or "")
    host = (parsed.hostname or "").strip().lower()
    return host in ("127.0.0.1", "localhost", "::1")


def _get_throttled_reason(name: str) -> str | None:
    now = time.monotonic()
    with _throttle_lock:
        entry = _throttle_registry.get(name)
        if entry is None:
            return None
        msg, at = entry
        if now - at < THROTTLE_TTL_SECONDS:
            return msg
        _throttle_registry.pop(name, None)
        return None


def _mark_throttled(name: str, msg: str) -> bool:
    """Record a process-level throttle marker. Returns True if newly added."""
    with _throttle_lock:
        is_new = name not in _throttle_registry
        _throttle_registry[name] = (msg, time.monotonic())
        return is_new


def clear_throttle_state(name: str | None = None) -> None:
    """Clear process-level throttle circuit breaker state (useful for tests/reset)."""
    with _throttle_lock:
        if name is None:
            _throttle_registry.clear()
        else:
            _throttle_registry.pop(name, None)


def normalize_qtype(qtype: str | int | None, type_name: str = "") -> str:
    """Map numeric/string/Chinese question types to tikuAdapter canonical names."""
    if isinstance(qtype, bool):
        qtype = int(qtype)
    if isinstance(qtype, int) and qtype in INT_TO_TYPE:
        return INT_TO_TYPE[qtype]

    raw = str(qtype or "").strip().lower()
    if raw in TYPE_TO_INT:
        return raw
    if raw.isdigit() and int(raw) in INT_TO_TYPE:
        return INT_TO_TYPE[int(raw)]

    combined = f"{raw} {(type_name or '').strip().lower()}"
    if "判断" in combined or "judge" in combined or "true_false" in combined:
        return "judgement"
    if "多选" in combined or "multi" in combined or "不定项" in combined:
        return "multiple"
    if "填空" in combined or "fill" in combined or "completion" in combined:
        return "completion"
    if "单选" in combined or "single" in combined:
        return "single"
    if any(k in combined for k in ("简答", "问答", "论述", "计算", "分析", "short", "essay")):
        return "shortanswer"
    return "shortanswer"


def normalize_title(title: str) -> str:
    """Strip leading question number and trailing ``（X.X分）`` suffix."""
    s = _LEADING_NUM_RE.sub("", (title or "").strip())
    s = _SCORE_SUFFIX_RE.sub("", s)
    return s.strip()


def strip_option_prefix(option: str) -> str:
    """Strip leading option label such as ``A. `` or ``B、``."""
    return _OPTION_PREFIX_RE.sub("", option or "").strip()


def clean_answer_text(s: str) -> str:
    """Remove leading option letter prefix (if length > 1) and inline punctuation."""
    out = (s or "").strip()
    if len(out) > 1:
        out = _OPTION_PREFIX_RE.sub("", out)
    out = _INLINE_PUNCT_RE.sub("", out)
    return out.strip()


def normalize_text(text: str) -> str:
    """Normalize text for similarity and exact option comparison."""
    s = text or ""
    for src, dst in (("⻛", "风"), ("⻔", "门"), ("⻋", "车"), ("⻢", "马")):
        s = s.replace(src, dst)
    s = _OPTION_PREFIX_RE.sub("", s)
    s = _WHITESPACE_RE.sub("", s)
    s = _NORM_PUNCT_RE.sub("", s)
    return s.lower()


def is_subsequence(a: str, o: str) -> bool:
    """Return True if ``a`` is a case-insensitive subsequence of ``o``."""
    if not a:
        return False
    it = iter(o.lower())
    return all(ch in it for ch in a.lower())


def similarity(a: str, b: str) -> float:
    """Sequence similarity aligned with ``difflib.SequenceMatcher.ratio``."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def best_option_by_similarity(
    target: str,
    options: list[tuple[str, str]] | list[str],
    threshold: float = 0.8,
) -> str:
    """Return the ``data_value``/letter of the best-matching option above ``threshold``."""
    pair = _best_option_pair_by_similarity(target, options, threshold)
    return pair[0] if pair is not None else ""


def _coerce_option_pairs(options: list[tuple[str, str]] | list[str]) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for opt in options:
        if isinstance(opt, tuple) and len(opt) >= 2:
            val, txt = str(opt[0]).strip(), str(opt[1]).strip()
            pairs.append((val, txt))
        else:
            raw = str(opt).strip()
            if not raw:
                continue
            val = raw[0]
            pairs.append((val, raw))
    return pairs


def _best_option_pair_by_similarity(
    target: str,
    options: list[tuple[str, str]] | list[str],
    threshold: float = 0.8,
) -> tuple[str, str] | None:
    if not target or not options:
        return None
    target_norm = normalize_text(target)
    if not target_norm:
        return None
    best_pair: tuple[str, str] | None = None
    best_score = 0.0
    for val, raw_txt in _coerce_option_pairs(options):
        clean_txt = strip_option_prefix(raw_txt)
        opt_norm = normalize_text(clean_txt)
        if not opt_norm:
            continue
        score = similarity(target_norm, opt_norm)
        if _has_negation_conflict(target_norm, opt_norm):
            continue
        if score > best_score:
            best_score = score
            best_pair = (val, clean_txt)
    if best_pair is not None and best_score >= threshold:
        return best_pair
    return None


def judgement_value(answer: str, cfg: TikuConfig | None = None) -> int:
    """Normalize a judgement answer: ``1`` true, ``0`` false, ``-1`` unknown."""
    val = (answer or "").strip().lower()
    if not val:
        return -1
    true_words = set(_DEFAULT_TRUE_WORDS)
    false_words = set(_DEFAULT_FALSE_WORDS)
    if cfg is not None:
        true_words.update(cfg.true_words())
        false_words.update(cfg.false_words())
    if val in true_words:
        return 1
    if val in false_words:
        return 0
    return -1


def cut(answer: str) -> list[str]:
    """Split a multi-part answer string by the first matching delimiter."""
    text = answer or ""
    for ch in _CUT_CHARS:
        if ch not in text:
            continue
        parts = [p.strip() for p in text.split(ch) if p.strip()]
        if parts:
            return parts
    stripped = text.strip()
    return [stripped] if stripped else []


def _check_single(answer: str) -> bool:
    text = (answer or "").strip()
    if not text:
        return False
    for sep in ("\n", "|", "#", "\t", "\r", "、"):
        parts = [p for p in text.split(sep) if p.strip()]
        if len(parts) > 1:
            return False
    return True


def check_answer(answer: str, q_type: str, cfg: TikuConfig | None = None) -> bool:
    """Validate whether ``answer`` is compatible with normalized question type."""
    nt = normalize_qtype(q_type)
    if nt == "single":
        return _check_single(answer)
    if nt == "multiple":
        return bool(cut(answer))
    if nt == "completion":
        return bool((answer or "").strip())
    if nt == "judgement":
        return judgement_value(answer, cfg) != -1
    return bool((answer or "").strip())


def normalize_chat_endpoint(endpoint: str) -> str:
    """Allow passing either a base URL (``.../v1``) or full ``.../chat/completions``."""
    e = (endpoint or "").strip().rstrip("/")
    if not e:
        return ""
    if e.endswith("/chat/completions"):
        return e
    return f"{e}/chat/completions"


def normalize_models_endpoint(url: str) -> str:
    """Normalize an OpenAI-compatible base or completions URL to its ``/models`` endpoint."""
    base = (url or "").strip().rstrip("/")
    if not base:
        return ""
    lower = base.lower()
    if lower.endswith("/chat/completions"):
        return base[: -len("/chat/completions")] + "/models"
    if lower.endswith("/completions"):
        return base[: -len("/completions")] + "/models"
    if lower.endswith("/models"):
        return base
    return f"{base}/models"


def _is_local_llm_url(url: str) -> bool:
    raw = (url or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if "ollama" in low:
        return True
    parsed = urllib.parse.urlparse(raw if "://" in raw else f"http://{raw}")
    host = (parsed.hostname or "").strip().lower()
    return host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")


def _extract_model_ids(payload: Any) -> list[str]:
    """Extract deduplicated, sorted model IDs from common OpenAI-compatible payloads."""
    raw_items: list[Any] = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            raw_items = payload["data"]
        elif isinstance(payload.get("models"), list):
            raw_items = payload["models"]
    elif isinstance(payload, list):
        raw_items = payload

    ids: set[str] = set()
    for item in raw_items:
        if isinstance(item, str):
            val = item.strip()
            if val:
                ids.add(val)
        elif isinstance(item, dict):
            val = str(item.get("id") or item.get("name") or "").strip()
            if val:
                ids.add(val)
    return sorted(ids)


def _format_llm_http_error(status: int, body: str = "", *, for_models: bool = False) -> str:
    if status in (401, 403):
        return f"Key 无效或无权限（HTTP {status}）"
    if status == 404:
        if for_models:
            return "不支持 /models 接口，请手动输入模型名（HTTP 404）"
        return "模型不存在或路径错误（HTTP 404）"
    if status == 429:
        return "额度不足或限流（HTTP 429）"
    brief = (body or "").strip()[:160]
    return f"HTTP {status}: {brief}" if brief else f"HTTP {status}"


def _format_llm_exc_error(exc: Exception, timeout: float) -> str:
    reason = getattr(exc, "reason", None)
    if (
        isinstance(exc, TimeoutError)
        or isinstance(reason, TimeoutError)
        or "timed out" in str(exc).lower()
        or "timeout" in str(exc).lower()
    ):
        return f"请求超时（{timeout:g}s）"
    return f"网络异常：{exc}"


def fetch_llm_models(
    url: str,
    api_key: str = "",
    http_proxy: str = "",
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Fetch available model IDs from an OpenAI-compatible ``/models`` endpoint."""
    used_url = normalize_models_endpoint(url)
    if not used_url:
        return {
            "ok": False,
            "models": [],
            "endpoint": "",
            "message": "请先填写接口地址",
        }

    headers: dict[str, str] = {"Accept": "application/json"}
    key_clean = (api_key or "").strip()
    if key_clean:
        headers["Authorization"] = f"Bearer {key_clean}"

    try:
        status, body = _http_request(
            "GET",
            used_url,
            headers=headers,
            timeout=timeout,
            proxy=http_proxy,
        )
    except Exception as exc:
        return {
            "ok": False,
            "models": [],
            "endpoint": used_url,
            "message": _format_llm_exc_error(exc, timeout),
        }

    if status == 404:
        parsed = urllib.parse.urlparse(used_url)
        if "/v1" not in (parsed.path or "").lower():
            base_without_models = (
                used_url[: -len("/models")]
                if used_url.lower().endswith("/models")
                else used_url.rstrip("/")
            )
            retry_url = f"{base_without_models}/v1/models"
            try:
                status, body = _http_request(
                    "GET",
                    retry_url,
                    headers=headers,
                    timeout=timeout,
                    proxy=http_proxy,
                )
                used_url = retry_url
            except Exception as exc:
                return {
                    "ok": False,
                    "models": [],
                    "endpoint": retry_url,
                    "message": _format_llm_exc_error(exc, timeout),
                }

    if status != 200:
        return {
            "ok": False,
            "models": [],
            "endpoint": used_url,
            "message": _format_llm_http_error(status, body, for_models=True),
        }

    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, ValueError):
        return {
            "ok": False,
            "models": [],
            "endpoint": used_url,
            "message": "响应非 JSON 格式，请手动输入模型名",
        }

    models = _extract_model_ids(payload)
    if not models:
        return {
            "ok": False,
            "models": [],
            "endpoint": used_url,
            "message": "未获取到可用模型，请手动输入模型名",
        }

    return {
        "ok": True,
        "models": models,
        "endpoint": used_url,
        "message": f"获取到 {len(models)} 个模型",
    }


def test_single_llm(
    url: str,
    api_key: str,
    model: str,
    http_proxy: str = "",
    timeout: float = 20.0,
    provider_style: str = "ai",
) -> dict[str, Any]:
    """Probe a single LLM endpoint/model with the standard single-choice question."""
    url_clean = (url or "").strip()
    key_clean = (api_key or "").strip()
    model_clean = (model or "").strip()

    if not url_clean:
        return {
            "ok": False,
            "status": "error",
            "elapsed_ms": 0,
            "answer": "",
            "raw": "",
            "message": "请先填写接口地址",
        }
    if not model_clean:
        return {
            "ok": False,
            "status": "error",
            "elapsed_ms": 0,
            "answer": "",
            "raw": "",
            "message": "请先填写或选择模型名",
        }
    if not key_clean and not _is_local_llm_url(url_clean):
        return {
            "ok": False,
            "status": "error",
            "elapsed_ms": 0,
            "answer": "",
            "raw": "",
            "message": "请先填写 API Key",
        }

    cfg = TikuConfig(http_proxy=(http_proxy or "").strip())
    engine = TikuEngine(cfg)
    sample = QuestionItem(
        qid="llm_probe",
        stem="中国的首都是哪里？",
        options=[("A", "北京"), ("B", "上海"), ("C", "广州"), ("D", "深圳")],
        qtype="single",
        type_name="单选题",
    )

    style = (provider_style or "ai").strip().lower()
    if style == "siliconflow":
        system_prompt = _siliconflow_system_prompt("single")
    else:
        system_prompt = _ai_system_prompt("single")
    user_prompt = engine._build_user_prompt(sample)
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    endpoint = normalize_chat_endpoint(url_clean)
    body: dict[str, Any] = {
        "model": model_clean,
        "messages": messages,
        "stream": False,
    }
    if style == "siliconflow":
        body.update(
            {
                "max_tokens": 512,
                "temperature": 0.7,
                "top_p": 0.7,
                "response_format": {"type": "text"},
            }
        )
    elif (
        "api.deepseek.com" in endpoint.lower()
        and model_clean.lower().startswith("deepseek-v4")
    ):
        body["thinking"] = {"type": "disabled"}

    t0 = time.perf_counter()
    content, err = engine._chat_completion(
        endpoint,
        key_clean,
        body,
        min_interval=0.0,
        bucket=f"probe:{model_clean}",
        timeout=timeout,
    )
    elapsed_ms = int((time.perf_counter() - t0) * 1000)

    if content is None:
        http_match = re.match(r"^HTTP\s+(\d+)(?::\s*(.*))?$", (err or "").strip(), re.S)
        if http_match:
            code = int(http_match.group(1))
            detail = http_match.group(2) or ""
            status_kind = "throttled" if code == 429 else "error"
            msg = _format_llm_http_error(code, detail, for_models=False)
        else:
            status_kind = "error"
            err_text = (err or "请求失败").strip()
            if "timed out" in err_text.lower() or "timeout" in err_text.lower():
                msg = f"请求超时（{timeout:g}s）"
            else:
                msg = err_text
        return {
            "ok": False,
            "status": status_kind,
            "elapsed_ms": elapsed_ms,
            "answer": "",
            "raw": "",
            "message": msg,
        }

    raw_preview = " ".join(content.strip().split())[:100]
    parsed = parse_ai_answer(content, "single")
    if parsed:
        matched = engine._resolve_answer(sample, [parsed])
        if matched is not None:
            ans_disp = f"{','.join(matched[0])} ({','.join(matched[1])})"
            return {
                "ok": True,
                "status": "hit",
                "elapsed_ms": elapsed_ms,
                "answer": ans_disp,
                "raw": raw_preview,
                "message": f"可用 ({elapsed_ms}ms) · 答案: {ans_disp}",
            }

    return {
        "ok": False,
        "status": "unparsed",
        "elapsed_ms": elapsed_ms,
        "answer": "",
        "raw": raw_preview,
        "message": f"已响应 ({elapsed_ms}ms)，但无法解析标准选项（{raw_preview}）",
    }


def derive_save_url(adapter_url: str, adapter_save_url: str = "") -> str:
    """Return explicit save URL or derive same-origin ``/adapter-service/questions``."""
    explicit = (adapter_save_url or "").strip()
    if explicit:
        return explicit
    raw = (adapter_url or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if not parsed.scheme or not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}/adapter-service/questions"


def _strip_md_wrapper(text: str) -> str:
    t = (text or "").strip()
    if t.startswith("```"):
        lines = t.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            inner = "\n".join(lines[1:-1]).strip()
            return inner
        rest = t[3:]
        if rest.lower().startswith("json"):
            rest = rest[4:]
        end = rest.rfind("```")
        if end != -1:
            return rest[:end].strip()
    return t


def parse_ai_answer(content: str, q_type: str = "") -> str | None:
    """Parse LLM answer supporting both JSON ``{"Answer": [...]}`` and ``##...##`` blanks."""
    text = (content or "").strip()
    if not text:
        return None

    # 1. Try JSON extraction (with optional markdown code fence stripping and raw_decode scan).
    stripped = _strip_md_wrapper(text)
    json_objs: list[Any] = []
    decoder = json.JSONDecoder()
    for candidate in (stripped, text) if text != stripped else (stripped,):
        try:
            json_objs.append(json.loads(candidate))
            continue
        except (json.JSONDecodeError, ValueError):
            pass
        pos = 0
        while True:
            idx = candidate.find("{", pos)
            if idx == -1:
                break
            try:
                obj, end = decoder.raw_decode(candidate, idx)
                json_objs.append(obj)
                pos = end
            except (json.JSONDecodeError, ValueError):
                pos = idx + 1

    for obj in json_objs:
        if isinstance(obj, dict):
            if "Answer" in obj and obj["Answer"] is not None:
                ans = obj["Answer"]
            else:
                ans = obj.get("answer")
            if isinstance(ans, list):
                items: list[str] = []
                for a in ans:
                    if a is None:
                        continue
                    if isinstance(a, bool):
                        items.append("true" if a else "false")
                    else:
                        s = str(a).strip()
                        if s:
                            items.append(s)
                if items:
                    return "\n".join(items)
            elif isinstance(ans, bool):
                return "true" if ans else "false"
            elif isinstance(ans, str) and ans.strip():
                return ans.strip()

    # 2. Try ##...## extraction (especially for fill-in-blank completion questions).
    hash_items = [m.strip() for m in _HASH_BLANK_RE.findall(text) if m.strip()]
    if hash_items:
        return "\n".join(hash_items)

    # 3. For completion/shortanswer, accept concise plain text if no JSON/hash wrapper matched.
    nt = normalize_qtype(q_type) if q_type else ""
    if nt in ("completion", "shortanswer"):
        plain = stripped.strip()
        return plain if plain else None

    return None


def _ai_system_prompt(q_type: str) -> str:
    nt = normalize_qtype(q_type)
    if nt == "single":
        return (
            "本题为单选题，你只能选择一个选项，请根据题目和选项回答问题，"
            '以json格式输出正确的选项内容，示例回答：{"Answer": ["答案"]}。'
            "不要输出选项前的ABCD字母，除此之外不要输出任何多余的内容，也不要使用MD语法。"
        )
    if nt == "multiple":
        return (
            "本题为多选题，你必须选择两个或以上选项，请根据题目和选项回答问题，"
            '以json格式输出正确的选项内容，示例回答：{"Answer": ["答案1", "答案2"]}。'
            "不要输出选项前的ABCD字母，除此之外不要输出任何多余的内容，也不要使用MD语法。"
        )
    if nt == "completion":
        return (
            "本题为填空题，请根据题目和上下文直接给出每个空的答案，"
            "使用 ##答案## 格式输出，每个空一对 ##，例如：##第一空## ##第二空##。"
            "也支持JSON格式：{\"Answer\": [\"答案1\", \"答案2\"]}。"
            "除此之外不要输出任何多余解释。"
        )
    if nt == "judgement":
        return (
            "本题为判断题，你只能回答正确或者错误，请根据题目回答问题，"
            '以json格式输出正确的答案，示例回答：{"Answer": ["正确"]}。'
            "除此之外不要输出任何多余的内容，也不要使用MD语法。"
        )
    return (
        "本题为简答题，请根据题目给出简洁准确的答案，"
        '以json格式输出正确的答案，示例回答：{"Answer": ["这是我的答案"]}。'
        "除此之外不要输出任何多余的内容，也不要使用MD语法。"
    )


def _siliconflow_system_prompt(q_type: str) -> str:
    nt = normalize_qtype(q_type)
    if nt == "single":
        return (
            "本题为单选题，请根据题目和选项选择唯一正确答案，输出的是选项的具体内容，"
            '而不是内容前的ABCD，并以JSON格式输出：示例回答：{"Answer": ["正确选项内容"]}。'
            "除此之外不要输出任何多余的内容，也不要使用MD语法。"
        )
    if nt == "multiple":
        return (
            "本题为多选题，请选择所有正确选项，输出的是选项的具体内容，而不是内容前的ABCD，"
            '以JSON格式输出：示例回答：{"Answer": ["选项1","选项2"]}。'
            "除此之外不要输出任何多余的内容，也不要使用MD语法。"
        )
    if nt == "completion":
        return (
            "本题为填空题，请直接给出填空内容，使用 ##答案## 格式（每空一对 ##），"
            '或以JSON格式输出：{"Answer": ["答案文本"]}。除此之外不要输出任何多余的内容。'
        )
    if nt == "judgement":
        return (
            "本题为判断题，请回答'正确'或'错误'，以JSON格式输出："
            '示例回答：{"Answer": ["正确"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。'
        )
    return (
        "本题为简答题，请根据题目给出答案，以JSON格式输出："
        '示例回答：{"Answer": ["答案文本"]}。除此之外不要输出任何多余的内容，也不要使用MD语法。'
    )


def _write_text_atomic(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        for attempt in range(10):
            try:
                os.replace(tmp_path, str(path))
                break
            except PermissionError:
                if attempt == 9:
                    raise
                time.sleep(0.005 * (attempt + 1))
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _safe_type_int(val: Any, default: int = 4) -> int:
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _pending_key(obj: dict[str, Any]) -> tuple[int, str]:
    return (_safe_type_int(obj.get("type", 4), 4), str(obj.get("question") or ""))


def _has_negation_conflict(a: str, b: str) -> bool:
    return any((m in a) != (m in b) for m in _NEGATION_MARKERS)


def _http_request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    json_body: Any = None,
    form_body: dict[str, str] | None = None,
    timeout: float = 30.0,
    proxy: str = "",
) -> tuple[int, str]:
    """Perform an HTTP request using Python stdlib ``urllib.request``.

    Returns ``(status_code, response_text)``. Raises ``urllib.error.URLError``
    or ``TimeoutError``/``OSError`` on transport failure.
    """
    req_headers: dict[str, str] = {"User-Agent": "ChaoxingPilot/1.0"}
    if headers:
        req_headers.update(headers)

    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    elif form_body is not None:
        data = urllib.parse.urlencode(form_body).encode("utf-8")
        req_headers.setdefault(
            "Content-Type", "application/x-www-form-urlencoded; charset=utf-8"
        )

    handlers: list[urllib.request.BaseHandler] = []
    proxy_clean = (proxy or "").strip()
    if proxy_clean:
        handlers.append(
            urllib.request.ProxyHandler({"http": proxy_clean, "https": proxy_clean})
        )
    ssl_ctx = _UNVERIFIED_SSL_CTX if _is_loopback_host(url) else _VERIFIED_SSL_CTX
    handlers.append(urllib.request.HTTPSHandler(context=ssl_ctx))
    opener = urllib.request.build_opener(*handlers)

    req = urllib.request.Request(url=url, data=data, headers=req_headers, method=method.upper())
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", 200))
            body = resp.read().decode("utf-8", errors="replace")
            return status, body
    except urllib.error.HTTPError as exc:
        body = ""
        try:
            body = exc.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        return int(exc.code), body


def _is_adapter_write_ok(status: int, body_text: str) -> tuple[bool, str]:
    if status not in (200, 201):
        brief = body_text.strip()[:160]
        return False, f"HTTP {status}: {brief}" if brief else f"HTTP {status}"
    stripped = (body_text or "").strip()
    if not stripped:
        return True, f"HTTP {status}"
    try:
        parsed = json.loads(stripped)
    except (json.JSONDecodeError, ValueError):
        return True, f"HTTP {status}"
    if isinstance(parsed, dict):
        if parsed.get("success") is False:
            msg = parsed.get("message") or parsed.get("msg") or "success=false"
            return False, str(msg)
        if "code" in parsed:
            code = parsed["code"]
            if code not in (0, 1, 200, "0", "1", "200", None):
                msg = parsed.get("message") or parsed.get("msg") or f"code={code}"
                return False, str(msg)
    return True, f"HTTP {status}"


@dataclass
class QuestionItem:
    qid: str
    stem: str
    options: list[tuple[str, str]]
    qtype: str
    type_name: str = ""
    course_name: str = ""
    blanks: int = 0

    def resolved_qtype(self) -> str:
        return normalize_qtype(self.qtype, self.type_name)

    def type_int(self) -> int:
        return TYPE_TO_INT.get(self.resolved_qtype(), 4)

    def option_texts(self) -> list[str]:
        return [strip_option_prefix(text) for _, text in self.options]

    def display_options(self) -> list[str]:
        out: list[str] = []
        for val, text in self.options:
            clean = strip_option_prefix(text)
            if len(val) == 1 and val.isalpha():
                out.append(f"{val.upper()}. {clean}")
            else:
                out.append(clean or val)
        return out


@dataclass
class AnswerResult:
    picked: list[str]
    answer_texts: list[str]
    source: str
    from_adapter: bool = False
    is_fallback: bool = False
    prompt: str = ""
    raw_answer: str = ""


class TikuEngine:
    """Multi-provider question-bank query engine with cache and TikuAdapter sync."""

    def __init__(
        self,
        cfg: TikuConfig,
        log_cb: LogCallback | None = None,
        cache_path: Path | None = None,
        pending_path: Path | None = None,
    ) -> None:
        self.cfg = cfg
        self._log_cb = log_cb
        self.cache_path = Path(cache_path) if cache_path is not None else app_paths.get_cache_path()
        self.pending_path = (
            Path(pending_path) if pending_path is not None else app_paths.get_pending_sync_path()
        )
        self._cache_lock = threading.Lock()
        self._pending_lock = threading.Lock()
        self._rate_lock = threading.Lock()
        self._stats_lock = threading.Lock()
        self._cache: dict[str, Any] = self._load_cache()
        self._last_llm_at: dict[str, float] = {}
        self._last_go_at: float | None = None
        self._yanxi_token_idx = 0
        self._adapter_jwt: str = ""
        self._adapter_jwt_lock = threading.Lock()
        self._adapter_login_failed_at: float | None = None
        self._local_adapter_offline_at: float | None = None
        self._local_adapter_offline_lock = threading.Lock()
        self.stats: dict[str, int] = {
            "cache_hits": 0,
            "adapter_hits": 0,
            "bank_hits": 0,
            "llm_hits": 0,
            "fallbacks": 0,
            "cached_writes": 0,
            "adapter_synced": 0,
            "pending_queued": 0,
        }

    def _log(self, msg: str, level: str = "info") -> None:
        if self._log_cb is not None:
            try:
                self._log_cb(level, msg)
            except Exception:
                pass
        else:
            app_paths.log_message(msg, level=level)

    def _bump_stat(self, key: str, delta: int = 1) -> None:
        with self._stats_lock:
            self.stats[key] = self.stats.get(key, 0) + delta

    # ---------------- Local cache ----------------

    def _load_cache(self) -> dict[str, Any]:
        if not self.cache_path.exists():
            return {}
        try:
            raw = self.cache_path.read_text(encoding="utf-8-sig")
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError, ValueError):
            return {}

    def _save_cache_locked(self) -> None:
        payload = json.dumps(self._cache, ensure_ascii=False, indent=2)
        _write_text_atomic(self.cache_path, payload)

    def _lookup_cache(self, q: QuestionItem) -> list[str] | None:
        key = normalize_title(q.stem)
        if not key:
            return None
        with self._cache_lock:
            entry = self._cache.get(key)
        if entry is None:
            return None

        nt = q.resolved_qtype()
        type_int = q.type_int()

        if isinstance(entry, dict):
            stored_type = entry.get("type")
            if stored_type is not None:
                if normalize_qtype(stored_type) != nt:
                    return None
            ans = entry.get("answer")
            if isinstance(ans, list):
                items = [str(a).strip() for a in ans if str(a).strip()]
                return items if items else None
            if isinstance(ans, str) and ans.strip():
                return [ans.strip()]
            return None

        if isinstance(entry, list):
            items = [str(a).strip() for a in entry if str(a).strip()]
            return items if items else None

        if isinstance(entry, str) and entry.strip():
            raw = entry.strip()
            if not check_answer(raw, nt, self.cfg):
                return None
            if nt == "multiple":
                return cut(raw)
            if nt == "completion":
                return _split_completion_answers(raw, q.blanks)
            return [raw]

        _ = type_int
        return None

    def cache_count(self) -> int:
        with self._cache_lock:
            return len(self._cache)

    def pending_count(self) -> int:
        with self._pending_lock:
            return len(self._read_pending_locked())

    # ---------------- Query pipeline ----------------

    def query(
        self,
        q: QuestionItem,
        wrong_answers: list[str] | None = None,
        skip_cache: bool = False,
        skip_banks: bool = False,
    ) -> AnswerResult:
        """Query cache -> configured providers chain for a single question."""
        nt = q.resolved_qtype()
        wrong_list = [str(w).strip() for w in (wrong_answers or []) if str(w).strip()]
        if wrong_list:
            skip_cache = True
            skip_banks = True

        # 1. Local cache
        if not skip_cache:
            cached_texts = self._lookup_cache(q)
            if cached_texts:
                matched = self._resolve_answer(q, cached_texts)
                if matched is not None:
                    picked, norm_texts = matched
                    self._bump_stat("cache_hits")
                    return AnswerResult(
                        picked=picked,
                        answer_texts=norm_texts,
                        source="cache",
                        raw_answer="\n".join(cached_texts),
                    )

        # 2. Provider chain
        providers = list(self.cfg.providers or [])
        last_prompt = ""
        for provider in providers:
            p = (provider or "").strip()
            if not p:
                continue
            is_llm = p in ("AI", "SiliconFlow")
            if skip_banks and not is_llm:
                continue

            if _get_throttled_reason(p) is not None:
                continue

            raw, source_label, prompt_used, err = self._query_provider(
                p, q, wrong_list=wrong_list
            )
            if prompt_used:
                last_prompt = prompt_used
            if err and not raw:
                self._log(f"题库 {p} 未返回有效答案：{err}", level="debug")
                continue
            if not raw:
                continue

            if nt == "completion":
                items = _split_completion_answers(raw, q.blanks)
            elif not check_answer(raw, nt, self.cfg):
                continue
            else:
                items = cut(raw) if nt == "multiple" else [raw.strip()]

            matched = self._resolve_answer(q, items)
            if matched is None:
                continue
            picked, norm_texts = matched

            if p == "TikuAdapter":
                self._bump_stat("adapter_hits")
            elif is_llm:
                self._bump_stat("llm_hits")
            else:
                self._bump_stat("bank_hits")

            return AnswerResult(
                picked=picked,
                answer_texts=norm_texts,
                source=source_label,
                from_adapter=(p == "TikuAdapter"),
                is_fallback=False,
                prompt=prompt_used,
                raw_answer=raw,
            )

        # 3. Fallback (never cached)
        self._bump_stat("fallbacks")
        return AnswerResult(
            picked=_random_fallback_picked(q),
            answer_texts=[],
            source="fallback",
            from_adapter=False,
            is_fallback=True,
            prompt=last_prompt,
            raw_answer="",
        )

    def _query_provider(
        self,
        provider: str,
        q: QuestionItem,
        *,
        wrong_list: list[str] | None = None,
    ) -> tuple[str | None, str, str, str]:
        """Return ``(raw_answer, source_label, prompt_used, error_detail)``."""
        if provider == "TikuAdapter":
            raw, err = self._query_adapter(q)
            return raw, "TikuAdapter", "", err
        if provider == "TikuGo":
            raw, err = self._query_go(q)
            return raw, "TikuGo", "", err
        if provider == "TikuYanxi":
            raw, err = self._query_yanxi(q)
            return raw, "TikuYanxi", "", err
        if provider == "TikuLike":
            raw, err = self._query_like(q)
            return raw, "TikuLike", "", err
        if provider == "AI":
            raw, model_name, prompt, err = self._query_ai(q, wrong_list=wrong_list)
            label = f"AI:{model_name}" if model_name else "AI"
            return raw, label, prompt, err
        if provider == "SiliconFlow":
            raw, model_name, prompt, err = self._query_siliconflow(q, wrong_list=wrong_list)
            label = f"SiliconFlow:{model_name}" if model_name else "SiliconFlow"
            return raw, label, prompt, err
        return None, provider, "", f"未知题库: {provider}"

    # ---------------- Individual providers ----------------

    def reset_local_adapter_offline_cache(self) -> None:
        """Clear cached offline state after user installs/starts local TikuAdapter."""
        with self._local_adapter_offline_lock:
            self._local_adapter_offline_at = None

    def _is_local_adapter_offline(self, url: str) -> bool:
        """Fast-skip uninstalled local TikuAdapter when its port is not listening.

        Always returns ``False`` for remote hosts, when ``tikuAdapter.exe`` is
        installed locally, or when the local TCP port is actively listening.
        """
        raw = (url or "").strip()
        if not raw:
            return False
        parsed = urllib.parse.urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
        if host not in ("127.0.0.1", "localhost", "::1", "0.0.0.0"):
            return False
        try:
            if app_paths.get_adapter_exe_path().is_file():
                self.reset_local_adapter_offline_cache()
                return False
        except OSError:
            pass
        now = time.monotonic()
        with self._local_adapter_offline_lock:
            if (
                self._local_adapter_offline_at is not None
                and (now - self._local_adapter_offline_at) < 20.0
            ):
                return True
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is None:
            port = 443 if parsed.scheme.lower() == "https" else 8060
        probe_host = "127.0.0.1" if host in ("localhost", "0.0.0.0", "") else host
        try:
            with socket.create_connection((probe_host, int(port)), timeout=0.15):
                self.reset_local_adapter_offline_cache()
                return False
        except OSError:
            with self._local_adapter_offline_lock:
                self._local_adapter_offline_at = time.monotonic()
            return True

    def _query_adapter(self, q: QuestionItem) -> tuple[str | None, str]:
        url = (self.cfg.adapter_url or "").strip()
        if not url:
            return None, "未配置 adapter_url"
        if self._is_local_adapter_offline(url):
            return None, "本地 TikuAdapter 未安装且未运行（已自动跳过）"
        body = {
            "question": normalize_title(q.stem),
            "options": q.option_texts(),
            "type": q.type_int(),
        }
        try:
            status, text = _http_request(
                "POST",
                url,
                json_body=body,
                timeout=30.0,
                proxy=self.cfg.http_proxy,
            )
        except Exception as exc:
            return None, f"网络异常: {exc}"
        if status != 200:
            return None, f"HTTP {status}: {text[:120]}"
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            return None, f"响应非JSON: {exc}"
        if not isinstance(data, dict):
            return None, "响应格式异常"
        ans_obj = data.get("answer")
        best = ans_obj.get("bestAnswer") if isinstance(ans_obj, dict) else None
        if isinstance(best, list):
            items = [str(a).strip() for a in best if str(a).strip()]
            if items:
                return "\n".join(items), ""
        elif isinstance(best, str) and best.strip():
            return best.strip(), ""
        return None, "题库未收录"

    def _query_go(self, q: QuestionItem) -> tuple[str | None, str]:
        retry_times = 3
        retry_backoff = 1.2
        min_interval = max(0.0, float(self.cfg.go_min_interval or 0.0))
        title = normalize_title(q.stem)
        headers: dict[str, str] = {}
        if (self.cfg.go_authorization or "").strip():
            headers["Authorization"] = self.cfg.go_authorization.strip()

        last_err = ""
        for attempt in range(1, retry_times + 1):
            wait = 0.0
            with self._rate_lock:
                now = time.monotonic()
                if self._last_go_at is not None:
                    wait = max(0.0, min_interval - (now - self._last_go_at))
                self._last_go_at = now + wait
            if wait > 0:
                time.sleep(wait)

            try:
                status, text = _http_request(
                    "POST",
                    "https://q.icodef.com/wyn-nb?v=4",
                    headers=headers,
                    form_body={"question": title},
                    timeout=30.0,
                    proxy=self.cfg.http_proxy,
                )
            except Exception as exc:
                last_err = f"网络异常: {exc}"
                if attempt < retry_times:
                    time.sleep(max(retry_backoff * attempt, min_interval))
                    continue
                return None, last_err

            if status != 200:
                return None, f"HTTP {status}: {text[:120]}"
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError) as exc:
                return None, f"响应非JSON: {exc}"

            code_raw = data.get("code") if isinstance(data, dict) else None
            try:
                code = int(code_raw) if code_raw is not None else None
            except (TypeError, ValueError):
                code = None
            answer = str(data.get("data") or "").strip() if isinstance(data, dict) else ""
            msg = str(data.get("msg") or "").strip() if isinstance(data, dict) else ""

            if code == 1 and answer and "李恒雅" not in answer:
                return answer, ""

            throttle_keywords = ("流控限制", "速度太快", "并发限制", "忙不过来")
            is_throttled = any(k in answer or k in msg for k in throttle_keywords)
            if is_throttled:
                reason = msg or answer
                if attempt < retry_times:
                    time.sleep(max(retry_backoff * attempt, min_interval))
                    continue
                if _mark_throttled("TikuGo", reason):
                    self._log(f"题库 TikuGo 触发流控/额度限制：{reason}（10 分钟内不再重试）", "warning")
                return None, f"流控限制: {reason}"

            return None, msg or "题库未收录"

        return None, last_err or "题库未收录"

    def _query_yanxi(self, q: QuestionItem) -> tuple[str | None, str]:
        tokens = self.cfg.token_list()
        if not tokens:
            return None, "未配置言溪 token"
        title = normalize_title(q.stem)
        last_err = ""
        for _ in range(len(tokens)):
            with self._rate_lock:
                token = tokens[self._yanxi_token_idx % len(tokens)]
                self._yanxi_token_idx += 1
            query_str = urllib.parse.urlencode({"question": title, "token": token})
            url = f"https://tk.enncy.cn/query?{query_str}"
            try:
                status, text = _http_request(
                    "GET", url, timeout=30.0, proxy=self.cfg.http_proxy
                )
            except Exception as exc:
                last_err = f"网络异常: {exc}"
                continue
            if status != 200:
                last_err = f"HTTP {status}"
                continue
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError) as exc:
                last_err = f"响应非JSON: {exc}"
                continue
            if not isinstance(data, dict):
                last_err = "响应格式异常"
                continue
            data_obj = data.get("data")
            ans_raw = str(data_obj.get("answer") or "") if isinstance(data_obj, dict) else ""
            code = data.get("code")
            if code != 1:
                if code == 0 and "次数不足" in ans_raw:
                    last_err = "token次数不足"
                    continue
                return None, ans_raw or str(data.get("msg") or "") or "题库未收录"
            ans = ans_raw.strip()
            if ans:
                return ans, ""
            return None, "题库未收录"
        return None, last_err or "言溪查询失败"

    def _query_like(self, q: QuestionItem) -> tuple[str | None, str]:
        tokens = self.cfg.token_list()
        if not tokens:
            return None, "未配置 LIKE token"
        nt = q.resolved_qtype()
        prefix_map = {
            "single": "【单选题】",
            "multiple": "【多选题】",
            "completion": "【填空题】",
            "judgement": "【判断题】",
        }
        prefix = prefix_map.get(nt, "【其他类型题目】")
        query_text = f"{prefix}{normalize_title(q.stem)}\n"
        if nt in ("single", "multiple") and q.options:
            query_text += f"选项为: {', '.join(q.display_options())}\n"

        last_err = ""
        for token in tokens:
            body = {
                "query": query_text,
                "model": self.cfg.like_model,
                "search": bool(self.cfg.like_search),
                "vision": bool(self.cfg.like_vision),
            }
            try:
                status, text = _http_request(
                    "POST",
                    "https://app.datam.site/api/v1/query",
                    headers={"Authorization": f"Bearer {token}"},
                    json_body=body,
                    timeout=180.0,
                    proxy=self.cfg.http_proxy,
                )
            except Exception as exc:
                last_err = f"网络异常: {exc}"
                continue
            if status != 200:
                last_err = f"HTTP {status}: {text[:120]}"
                continue
            try:
                data = json.loads(text)
            except (json.JSONDecodeError, ValueError) as exc:
                last_err = f"响应非JSON: {exc}"
                continue
            if not isinstance(data, dict):
                last_err = "响应格式异常"
                continue
            results_obj = data.get("results")
            output = results_obj.get("output") if isinstance(results_obj, dict) else None
            if not isinstance(output, dict):
                last_err = "响应格式异常"
                continue
            lqtype = output.get("questionType")
            answer = output.get("answer") or {}
            if not isinstance(answer, dict):
                continue
            extracted = ""
            if lqtype == "CHOICE":
                opts = answer.get("selectedOptions")
                if isinstance(opts, list):
                    extracted = "\n".join(str(o).strip() for o in opts if str(o).strip())
            elif lqtype == "FILL_IN_BLANK":
                blanks = answer.get("blanks")
                if isinstance(blanks, list):
                    extracted = "\n".join(str(b).strip() for b in blanks if str(b).strip())
            elif lqtype == "JUDGMENT":
                if isinstance(answer.get("isCorrect"), bool):
                    extracted = "正确" if answer["isCorrect"] else "错误"
            else:
                extracted = str(answer.get("otherText") or "").strip()
            if extracted:
                return extracted, ""
            last_err = "题库未收录"
        return None, last_err or "LIKE查询失败"

    def _build_user_prompt(self, q: QuestionItem, wrong_list: list[str] | None = None) -> str:
        nt = q.resolved_qtype()
        parts = [f"题目：{normalize_title(q.stem)}"]
        if nt in ("single", "multiple") and q.options:
            parts.append("选项：" + "\n".join(q.option_texts()))
        elif nt == "completion" and q.blanks > 0:
            parts.append(f"提示：本题共有 {q.blanks} 个空。")
        if wrong_list:
            parts.append(
                "注意：以下历史答案已被判错，请仔细重新思考并避开这些错误答案："
                + "；".join(wrong_list)
            )
        return "\n".join(parts)

    def _rate_limit_llm(self, bucket: str, min_interval: float) -> None:
        interval = max(0.0, float(min_interval or 0.0))
        if interval <= 0.0:
            return
        wait = 0.0
        with self._rate_lock:
            now = time.monotonic()
            prev = self._last_llm_at.get(bucket)
            if prev is not None:
                wait = max(0.0, interval - (now - prev))
            self._last_llm_at[bucket] = now + wait
        if wait > 0:
            time.sleep(wait)

    def _chat_completion(
        self,
        endpoint: str,
        key: str,
        body: dict[str, Any],
        min_interval: float,
        bucket: str,
        timeout: float = 120.0,
    ) -> tuple[str | None, str]:
        self._rate_limit_llm(bucket, min_interval)
        key_clean = (key or "").strip()
        headers = {"Authorization": f"Bearer {key_clean}"} if key_clean else {}
        try:
            status, text = _http_request(
                "POST",
                endpoint,
                headers=headers,
                json_body=body,
                timeout=timeout,
                proxy=self.cfg.http_proxy,
            )
        except Exception as exc:
            return None, f"网络异常: {exc}"
        if status != 200:
            return None, f"HTTP {status}: {text.strip()[:160]}"
        try:
            data = json.loads(text)
        except (json.JSONDecodeError, ValueError) as exc:
            return None, f"响应非JSON: {exc}"
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return None, "响应缺少 choices[0].message.content"
        if not isinstance(content, str) or not content.strip():
            return None, "模型返回空内容"
        return content, ""

    def _enabled_llm_models(self) -> list[LlmModelConfig]:
        out: list[LlmModelConfig] = []
        for m in self.cfg.llm_models or []:
            url_clean = (m.url or "").strip()
            if (
                m.enabled
                and url_clean
                and (m.model or "").strip()
                and ((m.key or "").strip() or _is_local_llm_url(url_clean))
            ):
                out.append(m)
        return out

    def _query_ai(
        self, q: QuestionItem, *, wrong_list: list[str] | None = None
    ) -> tuple[str | None, str, str, str]:
        models = self._enabled_llm_models()
        if not models:
            return None, "", "", "未配置可用的 AI 模型（需填写 url/model/key 且已启用）"

        nt = q.resolved_qtype()
        system_prompt = _ai_system_prompt(nt)
        user_prompt = self._build_user_prompt(q, wrong_list=wrong_list)
        messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
        if wrong_list:
            messages.append(
                {
                    "role": "system",
                    "content": (
                        "你上一次作答中有错误，请根据题目与已排除的错误答案仔细思考错因，"
                        "纠正判断，本次务必作答正确。"
                    ),
                }
            )
        messages.append({"role": "user", "content": user_prompt})
        full_prompt = f"[system]\n{system_prompt}\n[user]\n{user_prompt}"

        last_err = ""
        for m in models:
            endpoint = normalize_chat_endpoint(m.url)
            body: dict[str, Any] = {
                "model": m.model.strip(),
                "messages": messages,
                "stream": False,
            }
            if (
                "api.deepseek.com" in endpoint.lower()
                and m.model.strip().lower().startswith("deepseek-v4")
            ):
                body["thinking"] = {"type": "disabled"}

            content, err = self._chat_completion(
                endpoint,
                m.key.strip(),
                body,
                m.min_interval,
                bucket=f"ai:{m.model.strip()}",
            )
            if content is None:
                last_err = f"{m.model}: {err}"
                continue
            parsed = parse_ai_answer(content, nt)
            if parsed:
                return parsed, m.model.strip(), full_prompt, ""
            last_err = f"{m.model}: 无法解析模型输出"

        return None, "", full_prompt, last_err or "AI模型均失败"

    def _query_siliconflow(
        self, q: QuestionItem, *, wrong_list: list[str] | None = None
    ) -> tuple[str | None, str, str, str]:
        key = (self.cfg.siliconflow_key or "").strip()
        model = (self.cfg.siliconflow_model or "").strip()
        endpoint = normalize_chat_endpoint(self.cfg.siliconflow_endpoint)
        if not key or not model or not endpoint:
            return None, model, "", "未配置硅基流动 key/model/endpoint"

        nt = q.resolved_qtype()
        system_prompt = _siliconflow_system_prompt(nt)
        user_prompt = self._build_user_prompt(q, wrong_list=wrong_list)
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        full_prompt = f"[system]\n{system_prompt}\n[user]\n{user_prompt}"
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": False,
            "max_tokens": 4096,
            "temperature": 0.7,
            "top_p": 0.7,
            "response_format": {"type": "text"},
        }
        content, err = self._chat_completion(
            endpoint,
            key,
            body,
            max(0.0, float(self.cfg.delay or 0.0)),
            bucket=f"sf:{model}",
        )
        if content is None:
            return None, model, full_prompt, err
        parsed = parse_ai_answer(content, nt)
        if parsed:
            return parsed, model, full_prompt, ""
        return None, model, full_prompt, "无法解析硅基流动输出"

    # ---------------- Option matching & normalization ----------------

    def _match_single_option(
        self, candidate: str, options: list[tuple[str, str]]
    ) -> tuple[str, str] | None:
        cleaned = clean_answer_text(candidate)
        cand_norm = normalize_text(cleaned)

        # 1. Exact normalized option text match.
        if cand_norm:
            for val, raw_txt in options:
                opt_clean = strip_option_prefix(raw_txt)
                if normalize_text(opt_clean) == cand_norm:
                    return val, opt_clean

        # 2. Direct option letter fallback (map back to option TEXT for answer_texts).
        raw_upper = candidate.strip().upper().rstrip(".、:：)）")
        if len(raw_upper) == 1 and raw_upper.isalpha():
            for val, raw_txt in options:
                if val.strip().upper() == raw_upper:
                    return val, strip_option_prefix(raw_txt)

        # 3. SequenceMatcher similarity fallback (>= 0.8).
        sim_pair = _best_option_pair_by_similarity(cleaned or candidate, options, threshold=0.8)
        if sim_pair is not None:
            return sim_pair

        # 4. Subsequence match (only against cleaned option text, never raw_txt prefix;
        # require length >= 2 and reject negation polarity conflicts).
        if len(cand_norm) >= 2:
            for val, raw_txt in options:
                opt_clean = strip_option_prefix(raw_txt)
                opt_norm = normalize_text(opt_clean)
                if not opt_norm or _has_negation_conflict(cand_norm, opt_norm):
                    continue
                if is_subsequence(cand_norm, opt_norm):
                    return val, opt_clean

        return None

    def _resolve_answer(
        self, q: QuestionItem, items: list[str]
    ) -> tuple[list[str], list[str]] | None:
        """Convert candidate answer strings to ``(picked_values, plain_answer_texts)``."""
        nt = q.resolved_qtype()
        clean_items = [str(i).strip() for i in items if str(i).strip()]
        if not clean_items:
            return None

        if nt == "single":
            if not q.options:
                return None
            # Prefer exact/text matching on full joined answer first.
            target = clean_items[0]
            pair = self._match_single_option(target, q.options)
            if pair is None:
                return None
            val, opt_text = pair
            return [val], [opt_text or val]

        if nt == "multiple":
            if not q.options:
                return None
            expanded: list[str] = []
            val_set = {v.strip().upper() for v, _ in q.options}
            opt_norm_set = {
                normalize_text(strip_option_prefix(raw_txt))
                for _, raw_txt in q.options
            }
            for item in clean_items:
                stripped = item.strip()
                item_norm = normalize_text(clean_answer_text(stripped))
                # Expand compact letter strings like "ABC" only when the whole string
                # does not exactly match any option text.
                if (
                    len(stripped) > 1
                    and stripped.isalpha()
                    and stripped.isascii()
                    and item_norm not in opt_norm_set
                    and all(ch.upper() in val_set for ch in stripped)
                ):
                    expanded.extend(list(stripped.upper()))
                else:
                    expanded.append(stripped)

            matched_map: dict[str, str] = {}
            for part in expanded:
                pair = self._match_single_option(part, q.options)
                if pair is not None:
                    val, opt_text = pair
                    matched_map.setdefault(val, opt_text or val)

            if not matched_map:
                return None
            sorted_vals = sorted(matched_map.keys())
            return sorted_vals, [matched_map[v] for v in sorted_vals]

        if nt == "judgement":
            jv = judgement_value(clean_items[0], self.cfg)
            if jv == -1:
                return None
            canonical_text = "正确" if jv == 1 else "错误"
            picked_val = "true" if jv == 1 else "false"
            if q.options:
                for val, raw_txt in q.options:
                    lv = val.strip().lower()
                    lt = strip_option_prefix(raw_txt).strip().lower()
                    if jv == 1 and (lv in ("true", "1", "t") or judgement_value(lt, self.cfg) == 1):
                        picked_val = val
                        break
                    if jv == 0 and (lv in ("false", "0", "f") or judgement_value(lt, self.cfg) == 0):
                        picked_val = val
                        break
            return [picked_val], [canonical_text]

        if nt == "completion":
            blanks = _split_completion_answers("\n".join(clean_items), q.blanks)
            if not blanks:
                return None
            return list(blanks), list(blanks)

        # shortanswer / default
        joined = "\n".join(clean_items).strip()
        if not joined:
            return None
        return [joined], [joined]

    # ---------------- Write-back & pending queue ----------------

    def record_answer(
        self,
        q: QuestionItem,
        answer_texts: list[str],
        source: str,
        verified: bool = False,
        from_adapter: bool = False,
        is_fallback: bool = False,
    ) -> dict[str, Any]:
        """Persist answer to local cache and optionally sync to TikuAdapter HTTP/SQLite."""
        cleaned = [str(a).strip() for a in (answer_texts or []) if str(a).strip()]
        if is_fallback or not cleaned:
            return {
                "cached_local": False,
                "synced_adapter": False,
                "queued_pending": False,
                "detail": "跳过兜底或空答案",
            }

        norm_stem = normalize_title(q.stem)
        type_int = q.type_int()

        # 1. Local cache (atomic write)
        with self._cache_lock:
            self._cache[norm_stem] = {
                "type": type_int,
                "answer": cleaned,
                "source": source,
            }
            self._save_cache_locked()
        self._bump_stat("cached_writes")

        # 2. Remote TikuAdapter cache policy
        if not verified and not self.cfg.adapter_cache_unverified:
            return {
                "cached_local": True,
                "synced_adapter": False,
                "queued_pending": False,
                "detail": "未判分，仅写入本地缓存",
            }

        if not self.cfg.adapter_cache_enabled or from_adapter:
            detail = "答案来自 TikuAdapter，无需回写" if from_adapter else "已关闭 TikuAdapter 回写"
            return {
                "cached_local": True,
                "synced_adapter": False,
                "queued_pending": False,
                "detail": detail,
            }

        payload = {
            "type": type_int,
            "question": norm_stem,
            "options": q.option_texts(),
            "answer": cleaned,
            "plat": 0,
            "source": source,
            "course_name": q.course_name or "",
        }

        mode = (self.cfg.adapter_save_mode or "http").strip().lower()
        http_ok = False
        sqlite_ok = False
        queued_pending = False
        details: list[str] = []

        if mode in ("http", "both"):
            save_url = derive_save_url(self.cfg.adapter_url, self.cfg.adapter_save_url)
            if not save_url:
                details.append("HTTP跳过：未配置 save_url/adapter_url")
            elif self._is_local_adapter_offline(save_url):
                details.append("未安装本地 TikuAdapter，已仅保存本地缓存")
            else:
                ok, msg = self._post_adapter_question(save_url, payload)
                if ok:
                    http_ok = True
                    details.append(f"HTTP回写成功({msg})")
                else:
                    self._enqueue_pending(payload)
                    queued_pending = True
                    self._bump_stat("pending_queued")
                    details.append(f"HTTP回写失败已入队({msg})")

        if mode in ("sqlite", "both"):
            ok, msg = self._upsert_sqlite_question(payload)
            if ok:
                sqlite_ok = True
                details.append(f"SQLite回写成功({msg})")
            else:
                details.append(f"SQLite回写跳过/失败({msg})")

        synced = http_ok or sqlite_ok
        if synced:
            self._bump_stat("adapter_synced")

        return {
            "cached_local": True,
            "synced_adapter": synced,
            "queued_pending": queued_pending,
            "detail": "；".join(details) if details else "已写入本地缓存",
        }

    def _build_native_adapter_batch(self, payload: dict[str, Any]) -> list[dict[str, Any]]:
        """Format payload as official tikuAdapter CreateQuestion JSON array."""
        options_val = payload.get("options") or []
        answer_val = payload.get("answer") or []
        return [
            {
                "question": str(payload.get("question") or ""),
                "type": int(payload.get("type", 0)),
                "options": options_val
                if isinstance(options_val, str)
                else json.dumps(options_val, ensure_ascii=False),
                "answer": answer_val
                if isinstance(answer_val, str)
                else json.dumps(answer_val, ensure_ascii=False),
                "plat": int(payload.get("plat", 0)),
                "course_name": str(payload.get("course_name") or ""),
                "extra": str(payload.get("extra") or ""),
            }
        ]

    def _adapter_auth_header(self, save_url: str, force_login: bool = False) -> str:
        token = (self.cfg.adapter_save_token or "").strip()
        if token:
            if token.count(".") == 2 and not token.lower().startswith("bearer "):
                return token
            if token.lower().startswith("bearer "):
                return token
            return f"Bearer {token}"

        with self._adapter_jwt_lock:
            if self._adapter_jwt and not force_login:
                return self._adapter_jwt
            if (
                not force_login
                and self._adapter_login_failed_at is not None
                and (time.monotonic() - self._adapter_login_failed_at) < _ADAPTER_LOGIN_RETRY_COOLDOWN
            ):
                return ""

        username = (getattr(self.cfg, "adapter_username", "") or "").strip()
        password = getattr(self.cfg, "adapter_password", "") or ""
        if not username:
            return ""
        parsed = urllib.parse.urlparse(save_url)
        if not parsed.scheme or not parsed.netloc:
            return ""
        query = urllib.parse.urlencode({"username": username, "password": password})
        login_url = f"{parsed.scheme}://{parsed.netloc}/adapter-service/user/login?{query}"
        try:
            status, body = _http_request(
                "GET",
                login_url,
                timeout=4.0,
                proxy=self.cfg.http_proxy,
            )
        except Exception:
            with self._adapter_jwt_lock:
                self._adapter_login_failed_at = time.monotonic()
            return ""
        if status != 200 or not body:
            with self._adapter_jwt_lock:
                self._adapter_login_failed_at = time.monotonic()
            return ""
        try:
            data = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            with self._adapter_jwt_lock:
                self._adapter_login_failed_at = time.monotonic()
            return ""
        jwt = str(data.get("jwt") or "").strip() if isinstance(data, dict) else ""
        with self._adapter_jwt_lock:
            if jwt:
                self._adapter_jwt = jwt
                self._adapter_login_failed_at = None
            else:
                self._adapter_login_failed_at = time.monotonic()
        return jwt

    def _post_adapter_question(self, save_url: str, payload: dict[str, Any]) -> tuple[bool, str]:
        def _send(body_obj: Any, auth: str) -> tuple[int, str]:
            headers: dict[str, str] = {}
            if auth:
                headers["Authorization"] = auth
            return _http_request(
                "POST",
                save_url,
                headers=headers,
                json_body=body_obj,
                timeout=6.0,
                proxy=self.cfg.http_proxy,
            )

        auth = self._adapter_auth_header(save_url)
        native_body = self._build_native_adapter_batch(payload)
        try:
            status, body = _send(native_body, auth)
            if status in (401, 403) and not (self.cfg.adapter_save_token or "").strip():
                with self._adapter_jwt_lock:
                    self._adapter_jwt = ""
                    self._adapter_login_failed_at = None
                auth = self._adapter_auth_header(save_url, force_login=True)
                if auth:
                    status, body = _send(native_body, auth)
            if status in (400, 415, 422):
                status, body = _send(payload, auth)
        except Exception as exc:
            return False, str(exc)
        return _is_adapter_write_ok(status, body)

    def _resolve_sqlite_path(self) -> Path | None:
        raw_path = (self.cfg.adapter_sqlite_path or "").strip()
        if raw_path:
            return Path(raw_path)
        if app_paths.get_adapter_exe_path().is_file():
            return app_paths.get_adapter_db_path()
        return None

    def _upsert_sqlite_question(self, payload: dict[str, Any]) -> tuple[bool, str]:
        db_path = self._resolve_sqlite_path()
        if db_path is None:
            return False, "未配置 adapter_sqlite_path"
        if not db_path.exists() and not db_path.parent.exists():
            return False, f"路径不存在: {db_path}"

        try:
            conn = sqlite3.connect(str(db_path), timeout=10.0)
        except sqlite3.Error as exc:
            return False, str(exc)

        try:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS tiku (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    type INTEGER,
                    question TEXT,
                    options TEXT,
                    answer TEXT,
                    plat INTEGER DEFAULT 0
                )
                """
            )
            cur.execute("PRAGMA table_info(tiku)")
            cols = {row[1] for row in cur.fetchall()}

            qtype = int(payload["type"])
            question = str(payload["question"])
            options_json = json.dumps(payload.get("options") or [], ensure_ascii=False)
            answer_json = json.dumps(payload.get("answer") or [], ensure_ascii=False)
            plat = int(payload.get("plat", 0))
            source = str(payload.get("source") or "")
            course_name = str(payload.get("course_name") or "")
            extra = str(payload.get("extra") or "")
            row_hash = hashlib.md5(f"{qtype}|{question}".encode("utf-8")).hexdigest()

            cur.execute(
                "SELECT id FROM tiku WHERE type = ? AND question = ? LIMIT 1",
                (qtype, question),
            )
            existing = cur.fetchone()

            if existing is not None:
                row_id = existing[0]
                set_parts = ["options = ?", "answer = ?"]
                values: list[Any] = [options_json, answer_json]
                if "plat" in cols:
                    set_parts.append("plat = ?")
                    values.append(plat)
                if "source" in cols:
                    set_parts.append("source = ?")
                    values.append(source)
                if "course_name" in cols:
                    set_parts.append("course_name = ?")
                    values.append(course_name)
                if "extra" in cols:
                    set_parts.append("extra = ?")
                    values.append(extra)
                values.append(row_id)
                cur.execute(
                    f"UPDATE tiku SET {', '.join(set_parts)} WHERE id = ?",
                    values,
                )
                action = "updated"
            else:
                ins_cols = ["type", "question", "options", "answer"]
                ins_vals: list[Any] = [qtype, question, options_json, answer_json]
                if "plat" in cols:
                    ins_cols.append("plat")
                    ins_vals.append(plat)
                if "hash" in cols:
                    ins_cols.append("hash")
                    ins_vals.append(row_hash)
                if "course_name" in cols:
                    ins_cols.append("course_name")
                    ins_vals.append(course_name)
                if "extra" in cols:
                    ins_cols.append("extra")
                    ins_vals.append(extra)
                if "source" in cols:
                    ins_cols.append("source")
                    ins_vals.append(source)
                placeholders = ", ".join(["?"] * len(ins_cols))
                cur.execute(
                    f"INSERT INTO tiku ({', '.join(ins_cols)}) VALUES ({placeholders})",
                    ins_vals,
                )
                action = "inserted"
            conn.commit()
            return True, action
        except sqlite3.Error as exc:
            return False, str(exc)
        finally:
            conn.close()

    def _read_pending_locked(self) -> list[dict[str, Any]]:
        if not self.pending_path.exists():
            return []
        items: dict[tuple[int, str], dict[str, Any]] = {}
        try:
            text = self.pending_path.read_text(encoding="utf-8")
        except OSError:
            return []
        for line in text.splitlines():
            s = line.strip()
            if not s:
                continue
            try:
                obj = json.loads(s)
            except (json.JSONDecodeError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            key = _pending_key(obj)
            if key[1]:
                items[key] = obj
        return list(items.values())

    def _write_pending_locked(self, entries: list[dict[str, Any]]) -> None:
        if not entries:
            if self.pending_path.exists():
                _write_text_atomic(self.pending_path, "")
            return
        lines = [json.dumps(e, ensure_ascii=False) for e in entries]
        _write_text_atomic(self.pending_path, "\n".join(lines) + "\n")

    def _enqueue_pending(self, payload: dict[str, Any]) -> None:
        with self._pending_lock:
            existing = self._read_pending_locked()
            dedup: dict[tuple[int, str], dict[str, Any]] = {
                _pending_key(e): e for e in existing
            }
            key = _pending_key(payload)
            dedup[key] = payload
            self._write_pending_locked(list(dedup.values()))

    def sync_pending_queue(self) -> dict[str, int]:
        """Replay ``pending_sync.jsonl`` to the configured HTTP save URL."""
        save_url = derive_save_url(self.cfg.adapter_url, self.cfg.adapter_save_url)
        with self._pending_lock:
            entries = self._read_pending_locked()
        total = len(entries)
        if total == 0:
            return {"total": 0, "synced": 0, "failed": 0}
        if not save_url:
            return {"total": total, "synced": 0, "failed": total}

        synced = 0
        failed = 0
        synced_map: dict[tuple[int, str], dict[str, Any]] = {}
        for entry in entries:
            ok, _ = self._post_adapter_question(save_url, entry)
            if ok:
                synced += 1
                synced_map[_pending_key(entry)] = entry
            else:
                failed += 1

        with self._pending_lock:
            current = self._read_pending_locked()
            remaining = [
                e
                for e in current
                if _pending_key(e) not in synced_map or e != synced_map[_pending_key(e)]
            ]
            self._write_pending_locked(remaining)
        if synced:
            self._bump_stat("adapter_synced", synced)
        return {"total": total, "synced": synced, "failed": failed}

    # ---------------- Diagnostics ----------------

    def test_connection(self) -> dict[str, Any]:
        """Probe every configured provider using a standard sample question."""
        sample = QuestionItem(
            qid="probe",
            stem="中国的首都是哪里？",
            options=[("A", "北京"), ("B", "上海"), ("C", "广州"), ("D", "深圳")],
            qtype="single",
            type_name="单选题",
        )
        results: list[dict[str, Any]] = []
        any_ok = False

        for provider in self.cfg.providers or []:
            p = (provider or "").strip()
            if not p:
                continue
            throttled = _get_throttled_reason(p)
            if throttled is not None:
                results.append(
                    {
                        "provider": p,
                        "ok": False,
                        "status": "throttled",
                        "answer": "",
                        "detail": throttled,
                    }
                )
                continue

            raw, label, _, err = self._query_provider(p, sample)
            if raw:
                matched = self._resolve_answer(sample, [raw])
                ans_disp = (
                    f"{','.join(matched[0])} ({','.join(matched[1])})"
                    if matched is not None
                    else raw
                )
                any_ok = True
                results.append(
                    {
                        "provider": label,
                        "ok": True,
                        "status": "hit",
                        "answer": ans_disp,
                        "detail": "连接正常并命中示例题",
                    }
                )
            else:
                status = "miss" if err in ("题库未收录", "") else "error"
                ok = status == "miss"
                if ok:
                    any_ok = True
                results.append(
                    {
                        "provider": p,
                        "ok": ok,
                        "status": status,
                        "answer": "",
                        "detail": err or "未返回答案",
                    }
                )

        if not results:
            msg = "未配置任何题库 provider"
        elif any_ok:
            hit_count = sum(1 for r in results if r["status"] == "hit")
            msg = f"测试完成：{len(results)} 个源，{hit_count} 个命中示例题"
        else:
            msg = f"测试完成：{len(results)} 个源均不可用"
        return {"ok": any_ok, "results": results, "message": msg}

    def test_adapter_write(self) -> dict[str, Any]:
        """Verify TikuAdapter HTTP and/or SQLite write capability."""
        mode = (self.cfg.adapter_save_mode or "http").strip().lower()
        details: list[str] = []
        http_ok = True
        sqlite_ok = True

        if mode in ("http", "both"):
            save_url = derive_save_url(self.cfg.adapter_url, self.cfg.adapter_save_url)
            if not save_url:
                http_ok = False
                details.append("HTTP：未配置 save_url/adapter_url")
            else:
                probe_payload = {
                    "type": 0,
                    "question": "__chaoxing_auto_write_probe__",
                    "options": ["北京", "上海"],
                    "answer": ["北京"],
                    "plat": 0,
                    "source": "probe",
                }
                ok, msg = self._post_adapter_question(save_url, probe_payload)
                http_ok = ok
                details.append(f"HTTP({'成功' if ok else '失败'}): {msg}")

        if mode in ("sqlite", "both"):
            db_path = self._resolve_sqlite_path()
            if db_path is None:
                sqlite_ok = False
                details.append("SQLite：未配置 adapter_sqlite_path")
            else:
                if not db_path.exists() and not db_path.parent.exists():
                    sqlite_ok = False
                    details.append(f"SQLite：路径不存在 {db_path}")
                else:
                    try:
                        conn = sqlite3.connect(str(db_path), timeout=10.0)
                        try:
                            cur = conn.cursor()
                            cur.execute(
                                """
                                CREATE TABLE IF NOT EXISTS tiku (
                                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                                    type INTEGER,
                                    question TEXT,
                                    options TEXT,
                                    answer TEXT,
                                    plat INTEGER DEFAULT 0
                                )
                                """
                            )
                            cur.execute("PRAGMA table_info(tiku)")
                            cols = [row[1] for row in cur.fetchall()]
                            conn.commit()
                            # Roll back probe write so no junk row remains in SQLite.
                            col_set = set(cols)
                            probe_cols = ["type", "question", "options", "answer"]
                            probe_vals: list[Any] = [
                                0,
                                "__chaoxing_auto_write_probe__",
                                json.dumps(["北京", "上海"], ensure_ascii=False),
                                json.dumps(["北京"], ensure_ascii=False),
                            ]
                            if "plat" in col_set:
                                probe_cols.append("plat")
                                probe_vals.append(0)
                            if "hash" in col_set:
                                probe_cols.append("hash")
                                probe_vals.append(
                                    hashlib.md5(
                                        b"0|__chaoxing_auto_write_probe__"
                                    ).hexdigest()
                                )
                            if "course_name" in col_set:
                                probe_cols.append("course_name")
                                probe_vals.append("")
                            if "extra" in col_set:
                                probe_cols.append("extra")
                                probe_vals.append("")
                            placeholders = ", ".join(["?"] * len(probe_cols))
                            cur.execute(
                                f"INSERT INTO tiku ({', '.join(probe_cols)}) VALUES ({placeholders})",
                                probe_vals,
                            )
                            conn.rollback()
                            details.append(f"SQLite(成功): 表结构可读可写 cols={cols}")
                        finally:
                            conn.close()
                    except sqlite3.Error as exc:
                        sqlite_ok = False
                        details.append(f"SQLite(失败): {exc}")

        if mode == "http":
            overall_ok = http_ok
        elif mode == "sqlite":
            overall_ok = sqlite_ok
        else:
            overall_ok = http_ok and sqlite_ok

        return {
            "ok": overall_ok,
            "mode": mode,
            "detail": "；".join(details) if details else "未选择写入模式",
        }


def _split_completion_answers(raw: str, expected_blanks: int = 0) -> list[str]:
    text = (raw or "").strip()
    if not text:
        return []
    hash_items = [m.strip() for m in _HASH_BLANK_RE.findall(text) if m.strip()]
    if hash_items:
        return hash_items
    lines = [line.strip() for line in re.split(r"[\r\n]+", text) if line.strip()]
    if len(lines) > 1:
        return lines
    if expected_blanks == 1:
        return [text]
    if "#" in text:
        parts = [p.strip() for p in text.split("#") if p.strip()]
        if parts:
            return parts
    if "|" in text:
        parts = [p.strip() for p in text.split("|") if p.strip()]
        if parts:
            return parts
    return [text]


def _random_fallback_picked(q: QuestionItem) -> list[str]:
    nt = q.resolved_qtype()
    if nt == "single":
        if not q.options:
            return []
        return [random.choice(q.options)[0]]
    if nt == "multiple":
        if not q.options:
            return []
        count = len(q.options)
        pick_n = count if count <= 1 else random.randint(min(2, count), min(4, count))
        chosen = random.sample([v for v, _ in q.options], pick_n)
        return sorted(set(chosen))
    if nt == "judgement":
        if q.options:
            return [random.choice(q.options)[0]]
        return [random.choice(["true", "false"])]
    return []
