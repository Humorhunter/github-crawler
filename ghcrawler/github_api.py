from __future__ import annotations

import time
from dataclasses import dataclass

import requests

API_ROOT = "https://api.github.com"


@dataclass
class RateLimited(Exception):
    message: str
    reset_at: int | None = None

    def __str__(self) -> str:
        if self.reset_at:
            wait = max(0, self.reset_at - int(time.time()))
            return f"{self.message} (resets in {wait}s)"
        return self.message


def _headers(token: str | None, user_agent: str) -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": user_agent,
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def fetch_users(
    *,
    token: str | None,
    user_agent: str,
    since: int,
    per_page: int = 100,
    timeout: float = 30.0,
    session: requests.Session | None = None,
) -> list[dict]:
    http = session or requests
    response = http.get(
        f"{API_ROOT}/users",
        params={"since": since, "per_page": per_page},
        headers=_headers(token, user_agent),
        timeout=timeout,
    )
    if response.status_code == 200:
        return response.json()

    if response.status_code in (403, 429):
        reset = response.headers.get("X-RateLimit-Reset")
        remaining = response.headers.get("X-RateLimit-Remaining")
        if remaining == "0" or response.status_code == 429 or "rate limit" in response.text.lower():
            raise RateLimited(
                f"GitHub API rate limited ({response.status_code})",
                int(reset) if reset and reset.isdigit() else None,
            )

    if response.status_code == 401:
        raise RateLimited("GitHub token is invalid or expired")

    response.raise_for_status()
    return response.json()
