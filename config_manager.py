"""Typed dataclass configuration and atomic JSON persistence."""

from __future__ import annotations

import json
import math
import os
import shutil
import tempfile
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import app_paths

SUPPORTED_PROVIDERS: tuple[str, ...] = (
    "TikuGo",
    "TikuAdapter",
    "TikuYanxi",
    "TikuLike",
    "AI",
    "SiliconFlow",
)

SUPPORTED_SAVE_MODES: tuple[str, ...] = ("http", "sqlite", "both")

SUPPORTED_VIDEO_SPEEDS: tuple[float, ...] = (1.0, 1.25, 1.5, 1.75, 2.0)
MIN_VIDEO_SPEED: float = 1.0
MAX_VIDEO_SPEED: float = 2.0
DEFAULT_VIDEO_SPEED: float = 1.5


def _as_str(val: Any, default: str = "") -> str:
    if val is None:
        return default
    if isinstance(val, str):
        return val
    return str(val)


def _as_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    if isinstance(val, str):
        lowered = val.strip().lower()
        if lowered in ("1", "true", "yes", "y", "on"):
            return True
        if lowered in ("0", "false", "no", "n", "off", ""):
            return False
    return default


def _as_float(
    val: Any,
    default: float = 0.0,
    minimum: float | None = None,
    maximum: float | None = None,
) -> float:
    try:
        out = float(val)
    except (TypeError, ValueError):
        out = default
    if not math.isfinite(out):
        out = default
    if minimum is not None and out < minimum:
        return minimum
    if maximum is not None and out > maximum:
        return maximum
    return out


def clamp_video_speed(val: Any, default: float = DEFAULT_VIDEO_SPEED) -> float:
    return round(
        _as_float(val, default=default, minimum=MIN_VIDEO_SPEED, maximum=MAX_VIDEO_SPEED),
        2,
    )


def _as_str_list(val: Any, default: list[str]) -> list[str]:
    if isinstance(val, list):
        items = [str(item).strip() for item in val if str(item).strip()]
        return items
    if isinstance(val, str):
        items = [part.strip() for part in val.split(",") if part.strip()]
        return items if items else list(default)
    return list(default)


def _default_llm_models() -> list[LlmModelConfig]:
    return [
        LlmModelConfig(
            name="DeepSeek / OpenAI兼容",
            model="deepseek-chat",
            url="https://api.deepseek.com/v1",
            key="",
            enabled=True,
            min_interval=1.5,
        )
    ]


@dataclass
class LlmModelConfig:
    name: str = "OpenAI 兼容模型"
    model: str = ""
    url: str = "https://api.deepseek.com/v1"
    key: str = ""
    enabled: bool = True
    min_interval: float = 1.5

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "model": self.model,
            "url": self.url,
            "key": self.key,
            "enabled": self.enabled,
            "min_interval": self.min_interval,
        }

    @classmethod
    def from_dict(cls, data: Any) -> LlmModelConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            name=_as_str(data.get("name"), "OpenAI 兼容模型"),
            model=_as_str(data.get("model"), ""),
            url=_as_str(data.get("url"), "https://api.deepseek.com/v1"),
            key=_as_str(data.get("key"), ""),
            enabled=_as_bool(data.get("enabled"), True),
            min_interval=_as_float(data.get("min_interval"), 1.5, minimum=0.0),
        )


@dataclass
class TikuConfig:
    enabled: bool = True
    providers: list[str] = field(default_factory=lambda: ["TikuGo", "TikuAdapter", "AI"])
    adapter_url: str = "http://localhost:8060/adapter-service/search"
    adapter_cache_enabled: bool = True
    adapter_save_mode: str = "http"
    adapter_save_url: str = ""
    adapter_save_token: str = ""
    adapter_username: str = "admin"
    adapter_password: str = "123456"
    adapter_sqlite_path: str = ""
    adapter_cache_unverified: bool = True
    adapter_auto_start: bool = True
    adapter_auto_stop: bool = True
    tokens: str = ""
    like_search: bool = False
    like_vision: bool = True
    like_model: str = "glm-4.5-air"
    go_authorization: str = ""
    go_min_interval: float = 1.0
    siliconflow_key: str = ""
    siliconflow_model: str = "Qwen/Qwen2.5-7B-Instruct"
    siliconflow_endpoint: str = "https://api.siliconflow.cn/v1/chat/completions"
    llm_models: list[LlmModelConfig] = field(default_factory=_default_llm_models)
    http_proxy: str = ""
    delay: float = 0.5
    cover_rate: float = 0.0
    true_list: str = "正确,对,√,是,true,t,1,yes,y"
    false_list: str = "错误,错,×,否,不对,不正确,false,f,0,no,n"

    def token_list(self) -> list[str]:
        return [tok.strip() for tok in self.tokens.split(",") if tok.strip()]

    def true_words(self) -> list[str]:
        return [w.strip().lower() for w in self.true_list.split(",") if w.strip()]

    def false_words(self) -> list[str]:
        return [w.strip().lower() for w in self.false_list.split(",") if w.strip()]

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "providers": list(self.providers),
            "adapter_url": self.adapter_url,
            "adapter_cache_enabled": self.adapter_cache_enabled,
            "adapter_save_mode": self.adapter_save_mode,
            "adapter_save_url": self.adapter_save_url,
            "adapter_save_token": self.adapter_save_token,
            "adapter_username": self.adapter_username,
            "adapter_password": self.adapter_password,
            "adapter_sqlite_path": self.adapter_sqlite_path,
            "adapter_cache_unverified": self.adapter_cache_unverified,
            "adapter_auto_start": self.adapter_auto_start,
            "adapter_auto_stop": self.adapter_auto_stop,
            "tokens": self.tokens,
            "like_search": self.like_search,
            "like_vision": self.like_vision,
            "like_model": self.like_model,
            "go_authorization": self.go_authorization,
            "go_min_interval": self.go_min_interval,
            "siliconflow_key": self.siliconflow_key,
            "siliconflow_model": self.siliconflow_model,
            "siliconflow_endpoint": self.siliconflow_endpoint,
            "llm_models": [m.to_dict() for m in self.llm_models],
            "http_proxy": self.http_proxy,
            "delay": self.delay,
            "cover_rate": self.cover_rate,
            "true_list": self.true_list,
            "false_list": self.false_list,
        }

    @classmethod
    def from_dict(cls, data: Any) -> TikuConfig:
        if not isinstance(data, dict):
            return cls()
        default = cls()
        raw_save_mode = _as_str(data.get("adapter_save_mode"), default.adapter_save_mode).strip().lower()
        if raw_save_mode not in SUPPORTED_SAVE_MODES:
            raw_save_mode = default.adapter_save_mode

        raw_models = data.get("llm_models")
        if isinstance(raw_models, list):
            models = [LlmModelConfig.from_dict(item) for item in raw_models if isinstance(item, dict)]
            if raw_models and not models:
                models = _default_llm_models()
        else:
            models = _default_llm_models()

        if "providers" in data:
            providers = _as_str_list(data.get("providers"), [])
        else:
            providers = list(default.providers)

        return cls(
            enabled=_as_bool(data.get("enabled"), default.enabled),
            providers=providers,
            adapter_url=_as_str(data.get("adapter_url"), default.adapter_url),
            adapter_cache_enabled=_as_bool(
                data.get("adapter_cache_enabled"), default.adapter_cache_enabled
            ),
            adapter_save_mode=raw_save_mode,
            adapter_save_url=_as_str(data.get("adapter_save_url"), default.adapter_save_url),
            adapter_save_token=_as_str(data.get("adapter_save_token"), default.adapter_save_token),
            adapter_username=_as_str(data.get("adapter_username"), default.adapter_username),
            adapter_password=_as_str(data.get("adapter_password"), default.adapter_password),
            adapter_sqlite_path=_as_str(data.get("adapter_sqlite_path"), default.adapter_sqlite_path),
            adapter_cache_unverified=_as_bool(
                data.get("adapter_cache_unverified"), default.adapter_cache_unverified
            ),
            adapter_auto_start=_as_bool(
                data.get("adapter_auto_start"), default.adapter_auto_start
            ),
            adapter_auto_stop=_as_bool(
                data.get("adapter_auto_stop"), default.adapter_auto_stop
            ),
            tokens=_as_str(data.get("tokens"), default.tokens),
            like_search=_as_bool(data.get("like_search"), default.like_search),
            like_vision=_as_bool(data.get("like_vision"), default.like_vision),
            like_model=_as_str(data.get("like_model"), default.like_model),
            go_authorization=_as_str(data.get("go_authorization"), default.go_authorization),
            go_min_interval=_as_float(data.get("go_min_interval"), default.go_min_interval, minimum=0.0),
            siliconflow_key=_as_str(data.get("siliconflow_key"), default.siliconflow_key),
            siliconflow_model=_as_str(data.get("siliconflow_model"), default.siliconflow_model),
            siliconflow_endpoint=_as_str(
                data.get("siliconflow_endpoint"), default.siliconflow_endpoint
            ),
            llm_models=models,
            http_proxy=_as_str(data.get("http_proxy"), default.http_proxy),
            delay=_as_float(data.get("delay"), default.delay, minimum=0.0),
            cover_rate=_as_float(data.get("cover_rate"), default.cover_rate, minimum=0.0),
            true_list=_as_str(data.get("true_list"), default.true_list),
            false_list=_as_str(data.get("false_list"), default.false_list),
        )


@dataclass
class TaskOptionsConfig:
    mode: str = "all"
    full_score: bool = False
    no_submit: bool = False
    show_prompt: bool = False
    video_speed: float = DEFAULT_VIDEO_SPEED
    browser_fallback: bool = True
    browser_show_window: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "full_score": self.full_score,
            "no_submit": self.no_submit,
            "show_prompt": self.show_prompt,
            "video_speed": self.video_speed,
            "browser_fallback": self.browser_fallback,
            "browser_show_window": self.browser_show_window,
        }

    @classmethod
    def from_dict(cls, data: Any) -> TaskOptionsConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            mode=_as_str(data.get("mode"), "all"),
            full_score=_as_bool(data.get("full_score"), False),
            no_submit=_as_bool(data.get("no_submit"), False),
            show_prompt=_as_bool(data.get("show_prompt"), False),
            video_speed=clamp_video_speed(data.get("video_speed"), DEFAULT_VIDEO_SPEED),
            browser_fallback=_as_bool(data.get("browser_fallback"), True),
            browser_show_window=_as_bool(data.get("browser_show_window"), False),
        )


@dataclass
class AccountConfig:
    username: str = ""
    password: str = ""
    remember_password: bool = True
    auto_restore_cookies: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "username": self.username,
            "password": self.password,
            "remember_password": self.remember_password,
            "auto_restore_cookies": self.auto_restore_cookies,
        }

    @classmethod
    def from_dict(cls, data: Any) -> AccountConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            username=_as_str(data.get("username"), ""),
            password=_as_str(data.get("password"), ""),
            remember_password=_as_bool(data.get("remember_password"), True),
            auto_restore_cookies=_as_bool(data.get("auto_restore_cookies"), True),
        )


@dataclass
class UiConfig:
    appearance_mode: str = "System"
    window_geometry: str = "1120x740"
    notify_on_finish: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "appearance_mode": self.appearance_mode,
            "window_geometry": self.window_geometry,
            "notify_on_finish": self.notify_on_finish,
        }

    @classmethod
    def from_dict(cls, data: Any) -> UiConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            appearance_mode=_as_str(data.get("appearance_mode"), "System"),
            window_geometry=_as_str(data.get("window_geometry"), "1120x740"),
            notify_on_finish=_as_bool(data.get("notify_on_finish"), True),
        )


@dataclass
class AppConfig:
    account: AccountConfig = field(default_factory=AccountConfig)
    task: TaskOptionsConfig = field(default_factory=TaskOptionsConfig)
    tiku: TikuConfig = field(default_factory=TikuConfig)
    ui: UiConfig = field(default_factory=UiConfig)

    def to_dict(self) -> dict[str, Any]:
        return {
            "account": self.account.to_dict(),
            "task": self.task.to_dict(),
            "tiku": self.tiku.to_dict(),
            "ui": self.ui.to_dict(),
        }

    @classmethod
    def from_dict(cls, data: Any) -> AppConfig:
        if not isinstance(data, dict):
            return cls()
        return cls(
            account=AccountConfig.from_dict(data.get("account")),
            task=TaskOptionsConfig.from_dict(data.get("task")),
            tiku=TikuConfig.from_dict(data.get("tiku")),
            ui=UiConfig.from_dict(data.get("ui")),
        )


class ConfigManager:
    """Loads and atomically persists ``AppConfig`` JSON files."""

    _lock = threading.RLock()

    @classmethod
    def load(cls, path: Path | None = None) -> AppConfig:
        target = Path(path) if path is not None else app_paths.get_config_path()
        with cls._lock:
            if not target.exists():
                return AppConfig()
            try:
                raw = target.read_text(encoding="utf-8-sig")
                parsed = json.loads(raw)
            except (json.JSONDecodeError, ValueError):
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup_path = target.with_name(f"{target.name}.corrupt.{ts}.bak")
                backup_note = ""
                try:
                    shutil.copy2(target, backup_path)
                    backup_note = f"（已备份至：{backup_path}）"
                except OSError:
                    pass
                app_paths.log_message(
                    f"配置文件解析失败，已使用默认配置：{target}{backup_note}",
                    level="warning",
                )
                return AppConfig()
            except OSError:
                app_paths.log_message(
                    f"配置文件读取失败，已使用默认配置：{target}",
                    level="warning",
                )
                return AppConfig()
            return AppConfig.from_dict(parsed)

    @classmethod
    def save(cls, cfg: AppConfig, path: Path | None = None) -> None:
        target = Path(path) if path is not None else app_paths.get_config_path()
        payload = json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2)
        with cls._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(
                prefix=f".{target.name}.",
                suffix=".tmp",
                dir=str(target.parent),
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(payload)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(tmp_path, str(target))
            except Exception:
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass
                raise
