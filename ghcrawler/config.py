from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _int(name: str, default: int) -> int:
    value = os.environ.get(name)
    return int(value) if value else default


def _float(name: str, default: float) -> float:
    value = os.environ.get(name)
    return float(value) if value else default


def _path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    path = Path(value).expanduser() if value else default
    return path if path.is_absolute() else (PROJECT_ROOT / path)


@dataclass
class Config:
    db_path: Path = PROJECT_ROOT / "data" / "crawler.sqlite"
    model_path: Path = PROJECT_ROOT / "models" / "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
    github_token: str | None = None
    user_agent: str = "github-io-homepage-crawler/0.1 (+https://github.com)"
    concurrency: int = 8
    request_timeout: float = 30.0
    max_users: int = 200
    max_body_bytes: int = 2_000_000
    max_text_chars: int = 200_000
    min_text_chars: int = 200
    llm_context: int = 8192
    llm_gpu_layers: int = -1
    llm_threads: int = 8
    llm_max_tokens: int = 512
    llm_temperature: float = 0.2

    @classmethod
    def from_env(cls) -> "Config":
        token = os.environ.get("GITHUB_TOKEN") or None
        return cls(
            db_path=_path("DB_PATH", cls.db_path),
            model_path=_path("MODEL_PATH", cls.model_path),
            github_token=token,
            user_agent=os.environ.get("CRAWLER_USER_AGENT", cls.user_agent),
            concurrency=_int("HTTP_CONCURRENCY", cls.concurrency),
            request_timeout=_float("REQUEST_TIMEOUT", cls.request_timeout),
            max_users=_int("MAX_USERS", cls.max_users),
            max_body_bytes=_int("MAX_BODY_BYTES", cls.max_body_bytes),
            max_text_chars=_int("MAX_TEXT_CHARS", cls.max_text_chars),
            min_text_chars=_int("MIN_TEXT_CHARS", cls.min_text_chars),
            llm_context=_int("LLM_CONTEXT", cls.llm_context),
            llm_gpu_layers=_int("LLM_GPU_LAYERS", cls.llm_gpu_layers),
            llm_threads=_int("LLM_THREADS", cls.llm_threads),
            llm_max_tokens=_int("LLM_MAX_TOKENS", cls.llm_max_tokens),
            llm_temperature=_float("LLM_TEMPERATURE", cls.llm_temperature),
        )
