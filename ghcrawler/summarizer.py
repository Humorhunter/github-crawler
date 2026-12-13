from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

PROMPT_VERSION = "v1"

CONTENT_TYPES = ("blog", "portfolio", "resume", "project", "academic", "other")

SYSTEM_PROMPT = """You summarize personal homepages found at *.github.io.
Return ONLY a single JSON object with this exact shape:
{
  "summary": "2-4 factual sentences in English",
  "topics": ["up to 6 short lowercase topic tags"],
  "tech_stack": ["technologies explicitly mentioned on the page"],
  "content_type": "blog|portfolio|resume|project|academic|other",
  "lang": "the page language code",
  "contact": {"email": "email or null", "links": ["personal links explicitly shown"]}
}
Rules:
- Use English for the summary even if the page is in another language.
- Do not invent facts, names, employers, or technologies.
- Keep summary at most 4 sentences.
- topics and tech_stack contain short strings only.
- contact.email is null when no email is shown.
- Output JSON only, with no markdown fences and no commentary."""


class Contact(BaseModel):
    email: str | None = None
    links: list[str] = Field(default_factory=list)

    @field_validator("email", mode="before")
    @classmethod
    def _email(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("links", mode="before")
    @classmethod
    def _links(cls, value: Any) -> list[str]:
        return _clean_list(value, limit=10)


class SummaryOut(BaseModel):
    summary: str
    topics: list[str] = Field(default_factory=list)
    tech_stack: list[str] = Field(default_factory=list)
    content_type: str = "other"
    lang: str = "en"
    contact: Contact = Field(default_factory=Contact)

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, value: Any) -> str:
        return str(value or "").strip()

    @field_validator("topics", "tech_stack", mode="before")
    @classmethod
    def _tags(cls, value: Any) -> list[str]:
        return _clean_list(value, limit=8)

    @field_validator("content_type", mode="before")
    @classmethod
    def _content_type(cls, value: Any) -> str:
        text = str(value or "").strip().lower()
        return text if text in CONTENT_TYPES else "other"

    @field_validator("lang", mode="before")
    @classmethod
    def _lang(cls, value: Any) -> str:
        return str(value or "en").strip().lower() or "en"

    @field_validator("contact", mode="before")
    @classmethod
    def _contact(cls, value: Any) -> Any:
        if value is None:
            return {}
        if isinstance(value, str):
            return {"email": value}
        return value


def _clean_list(value: Any, *, limit: int) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, (list, tuple, set)):
        return []
    result = []
    seen = set()
    for item in value:
        text = str(item).strip()
        key = text.lower()
        if text and key not in seen:
            seen.add(key)
            result.append(text)
        if len(result) >= limit:
            break
    return result


class Summarizer:
    def __init__(
        self,
        model_path: Path,
        *,
        context: int = 8192,
        gpu_layers: int = -1,
        threads: int = 8,
        max_tokens: int = 512,
        temperature: float = 0.2,
    ) -> None:
        if not model_path.exists():
            raise FileNotFoundError(
                f"model not found: {model_path}\nRun scripts/download_model.sh to fetch it."
            )
        from llama_cpp import Llama

        self.model_path = model_path
        self.model_name = model_path.stem
        self.prompt_version = PROMPT_VERSION
        self.context = context
        self.max_tokens = max_tokens
        self.temperature = temperature
        kwargs = {
            "model_path": str(model_path),
            "n_ctx": context,
            "n_threads": threads,
            "n_batch": 512,
            "verbose": False,
            "seed": 42,
        }
        try:
            self.llm = Llama(n_gpu_layers=gpu_layers, **kwargs)
        except Exception as exc:
            if gpu_layers == 0:
                raise
            print(f"GPU load failed ({exc}); falling back to CPU")
            self.llm = Llama(n_gpu_layers=0, **kwargs)

    def summarize(self, *, title: str, description: str, url: str, text: str) -> SummaryOut:
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    f"URL: {url}\n"
                    f"TITLE: {title}\n"
                    f"DESCRIPTION: {description}\n\n"
                    f"PAGE TEXT:\n{self._truncate(text)}"
                ),
            },
        ]
        content = self._complete(messages)
        try:
            return _parse_summary(content)
        except Exception:
            repair = messages + [
                {"role": "assistant", "content": content},
                {
                    "role": "user",
                    "content": "That output was not valid JSON. Return only a valid JSON object matching the schema.",
                },
            ]
            return _parse_summary(self._complete(repair))

    def _truncate(self, text: str) -> str:
        max_input_tokens = max(256, self.context - self.max_tokens - 1024)
        probe = text[: max_input_tokens * 6]
        tokens = self.llm.tokenize(probe.encode("utf-8"), add_bos=False)
        if len(tokens) <= max_input_tokens:
            return probe
        return self.llm.detokenize(tokens[:max_input_tokens]).decode("utf-8", errors="ignore")

    def _complete(self, messages: list[dict[str, str]]) -> str:
        kwargs = {
            "messages": messages,
            "temperature": self.temperature,
            "top_p": 0.9,
            "max_tokens": self.max_tokens,
            "response_format": {"type": "json_object"},
        }
        try:
            response = self.llm.create_chat_completion(**kwargs)
        except Exception:
            kwargs.pop("response_format", None)
            response = self.llm.create_chat_completion(**kwargs)
        message = response["choices"][0]["message"]
        return (message.get("content") or "").strip()


def _parse_summary(content: str) -> SummaryOut:
    text = content.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise ValueError("no JSON object in model output")
    payload = json.loads(text[start : end + 1])
    return SummaryOut.model_validate(payload)
