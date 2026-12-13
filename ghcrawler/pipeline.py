from __future__ import annotations

import sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from urllib.parse import urlparse

import requests

from .config import Config
from .db import (
    kv_get,
    kv_set,
    pending_summary_sites,
    record_attempt,
    refresh_search,
    upsert_page,
    upsert_site,
    upsert_summary,
    upsert_user,
)
from .extract import ExtractResult, extract_page, is_placeholder
from .github_api import RateLimited, fetch_users
from .summarizer import Summarizer
from .webfetch import FetchResult, RobotsCache, fetch_html


@dataclass
class Inspection:
    github_id: int
    login: str
    host: str
    url: str
    state: str
    fetch: FetchResult | None = None
    extracted: ExtractResult | None = None
    error: str | None = None


OUTCOME = {
    "valid": "ok",
    "invalid": "invalid",
    "blocked": "blocked",
    "error": "error",
}


class Crawler:
    def __init__(self, config: Config, conn: sqlite3.Connection) -> None:
        self.config = config
        self.conn = conn
        self.robots = RobotsCache(config.user_agent)
        self._summarizer: Summarizer | None = None

    def _get_summarizer(self) -> Summarizer:
        if self._summarizer is None:
            self._summarizer = Summarizer(
                self.config.model_path,
                context=self.config.llm_context,
                gpu_layers=self.config.llm_gpu_layers,
                threads=self.config.llm_threads,
                max_tokens=self.config.llm_max_tokens,
                temperature=self.config.llm_temperature,
            )
        return self._summarizer

    def _inspect(self, user: dict) -> Inspection:
        login = user["login"]
        host = f"{login.lower()}.github.io"
        url = f"https://{host}/"
        inspection = Inspection(
            github_id=int(user["id"]),
            login=login,
            host=host,
            url=url,
            state="error",
        )
        try:
            if not self.robots.allowed(url):
                inspection.state = "blocked"
                inspection.error = "disallowed by robots.txt"
                return inspection

            result = fetch_html(
                url,
                user_agent=self.config.user_agent,
                timeout=self.config.request_timeout,
                max_bytes=self.config.max_body_bytes,
            )
            inspection.fetch = result
            if result.error:
                inspection.state = "error"
                inspection.error = result.error
                return inspection
            if result.status in (404, 410):
                inspection.state = "invalid"
                inspection.error = f"HTTP {result.status}"
                return inspection
            if result.status != 200:
                inspection.state = "invalid" if result.status and 400 <= result.status < 500 else "error"
                inspection.error = f"HTTP {result.status}"
                return inspection
            if not result.html:
                inspection.state = "invalid"
                inspection.error = "empty or non-HTML body"
                return inspection
            if is_placeholder(result.html):
                inspection.state = "invalid"
                inspection.error = "GitHub Pages placeholder"
                return inspection

            final_host = urlparse(result.final_url or url).netloc.lower()
            if final_host != host and not self.robots.allowed(result.final_url or url):
                inspection.state = "blocked"
                inspection.error = "redirect target disallowed by robots.txt"
                return inspection

            extracted = extract_page(
                result.html,
                result.final_url or url,
                min_chars=self.config.min_text_chars,
                max_chars=self.config.max_text_chars,
            )
            inspection.extracted = extracted
            if len(extracted.text) < self.config.min_text_chars:
                inspection.state = "invalid"
                inspection.error = f"only {len(extracted.text)} chars of text"
            else:
                inspection.state = "valid"
        except Exception as exc:
            inspection.state = "error"
            inspection.error = str(exc)
        return inspection

    def _persist(self, inspection: Inspection, summarize: bool) -> None:
        fetched = inspection.fetch
        extracted = inspection.extracted
        site_id = upsert_site(
            self.conn,
            host=inspection.host,
            login=inspection.login,
            url=inspection.url,
            state=inspection.state,
            http_status=fetched.status if fetched else None,
            title=extracted.title if extracted else None,
            description=extracted.description if extracted else None,
            lang=extracted.lang if extracted else None,
            content_hash=extracted.text_hash if extracted else None,
            final_url=fetched.final_url if fetched else None,
        )
        record_attempt(
            self.conn,
            "probe",
            inspection.url,
            OUTCOME.get(inspection.state, "error"),
            inspection.error,
        )

        if inspection.state != "valid" or extracted is None or fetched is None:
            return

        page_id = upsert_page(
            self.conn,
            site_id=site_id,
            url=fetched.final_url or inspection.url,
            path="/",
            http_status=fetched.status,
            content_type=fetched.content_type,
            etag=fetched.etag,
            last_modified=fetched.last_modified,
            text=extracted.text,
            text_hash=extracted.text_hash,
        )
        record_attempt(self.conn, "fetch", inspection.url, "ok", f"{len(extracted.text)} chars")
        refresh_search(self.conn, site_id)
        if not summarize:
            return

        try:
            summarizer = self._get_summarizer()
            summary = summarizer.summarize(
                title=extracted.title,
                description=extracted.description,
                url=fetched.final_url or inspection.url,
                text=extracted.text,
            )
        except Exception as exc:
            record_attempt(self.conn, "summary", inspection.host, "error", str(exc)[:1000])
            print(f"  summary failed for {inspection.host}: {exc}")
            return

        upsert_summary(
            self.conn,
            page_id=page_id,
            model=summarizer.model_name,
            prompt_version=summarizer.prompt_version,
            summary=summary.summary,
            topics=summary.topics,
            tech_stack=summary.tech_stack,
            content_type=summary.content_type,
            contact=summary.contact.model_dump(),
            lang=summary.lang,
        )
        record_attempt(self.conn, "summary", inspection.host, "ok", None)
        refresh_search(self.conn, site_id)
        print(f"  summarized {inspection.host}: {summary.summary[:120]}")

    def crawl(self, *, max_users: int | None = None, summarize: bool = True) -> None:
        limit = max_users or self.config.max_users
        cursor = int(kv_get(self.conn, "github_cursor", "0") or 0)
        if summarize:
            self._get_summarizer()

        processed = 0
        session = requests.Session()
        while processed < limit:
            batch_size = min(100, limit - processed)
            try:
                users = fetch_users(
                    token=self.config.github_token,
                    user_agent=self.config.user_agent,
                    since=cursor,
                    per_page=batch_size,
                    timeout=self.config.request_timeout,
                    session=session,
                )
            except RateLimited as exc:
                record_attempt(self.conn, "enumerate", f"since={cursor}", "rate_limited", str(exc))
                print(f"stopping: {exc}")
                break
            except requests.RequestException as exc:
                record_attempt(self.conn, "enumerate", f"since={cursor}", "error", str(exc))
                print(f"stopping: GitHub API request failed: {exc}")
                break

            if not users:
                print("no more GitHub users returned")
                break

            record_attempt(self.conn, "enumerate", f"since={cursor}", "ok", f"{len(users)} users")
            for user in users:
                upsert_user(self.conn, int(user["id"]), user["login"])
            self.conn.commit()

            with ThreadPoolExecutor(max_workers=self.config.concurrency) as pool:
                futures = {pool.submit(self._inspect, user): user for user in users}
                for future in as_completed(futures):
                    inspection = future.result()
                    self._persist(inspection, summarize)
                    processed += 1
                    print(
                        f"[{processed}/{limit}] {inspection.state:8s} {inspection.host}"
                        + (f"  ({inspection.error})" if inspection.error else "")
                    )

            cursor = int(users[-1]["id"])
            kv_set(self.conn, "github_cursor", str(cursor))
            print(f"cursor -> {cursor}")

        print(f"crawl finished: processed {processed} users, cursor {cursor}")

    def summarize_pending(self, limit: int) -> None:
        summarizer = self._get_summarizer()
        rows = pending_summary_sites(
            self.conn,
            summarizer.model_name,
            summarizer.prompt_version,
            limit,
        )
        if not rows:
            print("no pending summaries")
            return
        for row in rows:
            try:
                summary = summarizer.summarize(
                    title=row["title"] or "",
                    description=row["description"] or "",
                    url=row["url"],
                    text=row["text"] or "",
                )
            except Exception as exc:
                record_attempt(self.conn, "summary", row["host"], "error", str(exc)[:1000])
                print(f"summary failed for {row['host']}: {exc}")
                continue
            upsert_summary(
                self.conn,
                page_id=int(row["page_id"]),
                model=summarizer.model_name,
                prompt_version=summarizer.prompt_version,
                summary=summary.summary,
                topics=summary.topics,
                tech_stack=summary.tech_stack,
                content_type=summary.content_type,
                contact=summary.contact.model_dump(),
                lang=summary.lang,
            )
            record_attempt(self.conn, "summary", row["host"], "ok", None)
            refresh_search(self.conn, int(row["site_id"]))
            print(f"summarized {row['host']}: {summary.summary[:120]}")
