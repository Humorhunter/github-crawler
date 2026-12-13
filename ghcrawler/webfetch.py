from __future__ import annotations

import threading
from dataclasses import dataclass, field
from urllib.parse import urlparse
from urllib.robotparser import RobotFileParser

import requests


@dataclass
class FetchResult:
    url: str
    final_url: str | None = None
    status: int | None = None
    content_type: str | None = None
    html: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    error: str | None = None
    headers: dict[str, str] = field(default_factory=dict)


_thread_local = threading.local()


def _session() -> requests.Session:
    session = getattr(_thread_local, "session", None)
    if session is None:
        session = requests.Session()
        _thread_local.session = session
    return session


def _positive_int(value: str | None) -> int | None:
    if value and value.isdigit():
        return int(value)
    return None


class RobotsCache:
    def __init__(self, user_agent: str, timeout: float = 10.0) -> None:
        self.user_agent = user_agent
        self.timeout = timeout
        self._cache: dict[str, RobotFileParser] = {}
        self._lock = threading.Lock()

    def allowed(self, url: str) -> bool:
        parsed = urlparse(url)
        origin = f"{parsed.scheme}://{parsed.netloc}"
        parser = self._get(origin)
        return parser.can_fetch(self.user_agent, url)

    def _get(self, origin: str) -> RobotFileParser:
        with self._lock:
            cached = self._cache.get(origin)
        if cached is not None:
            return cached

        parser = RobotFileParser()
        parser.set_url(f"{origin}/robots.txt")
        try:
            response = _session().get(
                f"{origin}/robots.txt",
                headers={"User-Agent": self.user_agent},
                timeout=self.timeout,
            )
            if response.status_code < 400:
                parser.parse(response.text.splitlines())
            else:
                parser.parse([])
        except requests.RequestException:
            parser.parse([])

        with self._lock:
            self._cache[origin] = parser
        return parser


def fetch_html(
    url: str,
    *,
    user_agent: str,
    timeout: float,
    max_bytes: int,
) -> FetchResult:
    try:
        response = _session().get(
            url,
            headers={
                "User-Agent": user_agent,
                "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.1",
            },
            timeout=(10.0, timeout),
            allow_redirects=True,
        )
    except requests.RequestException as exc:
        return FetchResult(url=url, error=str(exc))

    result = FetchResult(
        url=url,
        final_url=response.url,
        status=response.status_code,
        content_type=response.headers.get("Content-Type"),
        etag=response.headers.get("ETag"),
        last_modified=response.headers.get("Last-Modified"),
        headers={k.lower(): v for k, v in response.headers.items()},
    )

    if response.status_code != 200:
        response.close()
        return result

    if not _is_html(result.content_type):
        response.close()
        return result

    chunks: list[bytes] = []
    size = 0
    try:
        for chunk in response.iter_content(chunk_size=65536):
            if not chunk:
                continue
            size += len(chunk)
            if size > max_bytes:
                allowed = max_bytes - (size - len(chunk))
                if allowed > 0:
                    chunks.append(chunk[:allowed])
                break
            chunks.append(chunk)
    except requests.RequestException as exc:
        result.error = str(exc)
        return result
    finally:
        response.close()

    raw = b"".join(chunks)
    result.html = _decode(raw, response.encoding)
    return result


def _is_html(content_type: str | None) -> bool:
    if not content_type:
        return False
    lowered = content_type.lower()
    return "text/html" in lowered or "application/xhtml+xml" in lowered


def _decode(raw: bytes, encoding: str | None) -> str:
    candidates = []
    if encoding:
        candidates.append(encoding)
    candidates.extend(["utf-8", "gb18030", "big5", "windows-1252"])
    for candidate in candidates:
        try:
            text = raw.decode(candidate)
        except (LookupError, UnicodeDecodeError):
            continue
        if text.count("\ufffd") <= max(1, len(text) // 1000):
            return text
    return raw.decode("utf-8", errors="replace")
