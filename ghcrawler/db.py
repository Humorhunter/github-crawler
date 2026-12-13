from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  github_id   INTEGER PRIMARY KEY,
  login       TEXT NOT NULL UNIQUE,
  enriched_at TEXT
);

CREATE TABLE IF NOT EXISTS sites (
  id              INTEGER PRIMARY KEY,
  host            TEXT NOT NULL UNIQUE,
  login           TEXT NOT NULL,
  url             TEXT NOT NULL,
  final_url       TEXT,
  state           TEXT NOT NULL,
  http_status     INTEGER,
  title           TEXT,
  description     TEXT,
  lang            TEXT,
  content_hash    TEXT,
  first_seen_at   TEXT NOT NULL,
  last_checked_at TEXT
);

CREATE TABLE IF NOT EXISTS pages (
  id            INTEGER PRIMARY KEY,
  site_id       INTEGER NOT NULL REFERENCES sites(id),
  url           TEXT NOT NULL UNIQUE,
  path          TEXT NOT NULL DEFAULT '/',
  http_status   INTEGER,
  content_type  TEXT,
  etag          TEXT,
  last_modified TEXT,
  text          TEXT,
  text_hash     TEXT,
  fetched_at    TEXT,
  UNIQUE (site_id, path)
);

CREATE TABLE IF NOT EXISTS summaries (
  id             INTEGER PRIMARY KEY,
  page_id        INTEGER NOT NULL REFERENCES pages(id),
  model          TEXT NOT NULL,
  prompt_version TEXT NOT NULL,
  summary        TEXT NOT NULL,
  topics         TEXT,
  tech_stack     TEXT,
  content_type   TEXT,
  contact        TEXT,
  lang           TEXT,
  created_at     TEXT NOT NULL,
  UNIQUE (page_id, model, prompt_version)
);

CREATE TABLE IF NOT EXISTS attempts (
  id         INTEGER PRIMARY KEY,
  kind       TEXT NOT NULL,
  target     TEXT NOT NULL,
  outcome    TEXT NOT NULL,
  detail     TEXT,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS kv (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS search_fts USING fts5(
  host, title, summary, topics, tech_stack, content_type, body,
  tokenize = 'unicode61'
);

CREATE INDEX IF NOT EXISTS idx_sites_state ON sites(state);
CREATE INDEX IF NOT EXISTS idx_pages_site ON pages(site_id);
CREATE INDEX IF NOT EXISTS idx_summaries_page ON summaries(page_id);
CREATE INDEX IF NOT EXISTS idx_attempts_kind ON attempts(kind, outcome);
"""


def now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def connect(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    init_db(conn)
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.commit()


def kv_get(conn: sqlite3.Connection, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def kv_set(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO kv(key, value) VALUES(?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )
    conn.commit()


def record_attempt(
    conn: sqlite3.Connection,
    kind: str,
    target: str,
    outcome: str,
    detail: str | None = None,
) -> None:
    conn.execute(
        "INSERT INTO attempts(kind, target, outcome, detail, created_at) VALUES(?, ?, ?, ?, ?)",
        (kind, target, outcome, detail, now()),
    )
    conn.commit()


def upsert_user(conn: sqlite3.Connection, github_id: int, login: str) -> None:
    conn.execute(
        "INSERT INTO users(github_id, login, enriched_at) VALUES(?, ?, ?) "
        "ON CONFLICT(github_id) DO UPDATE SET login = excluded.login, enriched_at = excluded.enriched_at",
        (github_id, login, now()),
    )


def upsert_site(
    conn: sqlite3.Connection,
    *,
    host: str,
    login: str,
    url: str,
    state: str,
    http_status: int | None = None,
    title: str | None = None,
    description: str | None = None,
    lang: str | None = None,
    content_hash: str | None = None,
    final_url: str | None = None,
) -> int:
    timestamp = now()
    conn.execute(
        """
        INSERT INTO sites(host, login, url, final_url, state, http_status, title, description,
                          lang, content_hash, first_seen_at, last_checked_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(host) DO UPDATE SET
          login = excluded.login,
          url = excluded.url,
          final_url = COALESCE(excluded.final_url, sites.final_url),
          state = excluded.state,
          http_status = excluded.http_status,
          title = COALESCE(excluded.title, sites.title),
          description = COALESCE(excluded.description, sites.description),
          lang = COALESCE(excluded.lang, sites.lang),
          content_hash = COALESCE(excluded.content_hash, sites.content_hash),
          last_checked_at = excluded.last_checked_at
        """,
        (
            host,
            login,
            url,
            final_url,
            state,
            http_status,
            title,
            description,
            lang,
            content_hash,
            timestamp,
            timestamp,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM sites WHERE host = ?", (host,)).fetchone()
    return int(row["id"])


def upsert_page(
    conn: sqlite3.Connection,
    *,
    site_id: int,
    url: str,
    path: str,
    http_status: int | None,
    content_type: str | None,
    etag: str | None,
    last_modified: str | None,
    text: str,
    text_hash: str,
) -> int:
    fetched_at = now()
    conn.execute(
        """
        INSERT INTO pages(site_id, url, path, http_status, content_type, etag, last_modified,
                          text, text_hash, fetched_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(url) DO UPDATE SET
          http_status = excluded.http_status,
          content_type = excluded.content_type,
          etag = excluded.etag,
          last_modified = excluded.last_modified,
          text = excluded.text,
          text_hash = excluded.text_hash,
          fetched_at = excluded.fetched_at
        """,
        (
            site_id,
            url,
            path,
            http_status,
            content_type,
            etag,
            last_modified,
            text,
            text_hash,
            fetched_at,
        ),
    )
    conn.commit()
    row = conn.execute("SELECT id FROM pages WHERE url = ?", (url,)).fetchone()
    return int(row["id"])


def upsert_summary(
    conn: sqlite3.Connection,
    *,
    page_id: int,
    model: str,
    prompt_version: str,
    summary: str,
    topics: Iterable[str],
    tech_stack: Iterable[str],
    content_type: str,
    contact: dict[str, Any],
    lang: str,
) -> int:
    conn.execute(
        """
        INSERT INTO summaries(page_id, model, prompt_version, summary, topics, tech_stack,
                              content_type, contact, lang, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(page_id, model, prompt_version) DO UPDATE SET
          summary = excluded.summary,
          topics = excluded.topics,
          tech_stack = excluded.tech_stack,
          content_type = excluded.content_type,
          contact = excluded.contact,
          lang = excluded.lang,
          created_at = excluded.created_at
        """,
        (
            page_id,
            model,
            prompt_version,
            summary,
            json.dumps(list(topics), ensure_ascii=False),
            json.dumps(list(tech_stack), ensure_ascii=False),
            content_type,
            json.dumps(contact, ensure_ascii=False),
            lang,
            now(),
        ),
    )
    conn.commit()
    row = conn.execute(
        "SELECT id FROM summaries WHERE page_id = ? AND model = ? AND prompt_version = ?",
        (page_id, model, prompt_version),
    ).fetchone()
    return int(row["id"])


def refresh_search(conn: sqlite3.Connection, site_id: int) -> None:
    site = conn.execute("SELECT host, title FROM sites WHERE id = ?", (site_id,)).fetchone()
    if site is None:
        return
    page = conn.execute(
        "SELECT text FROM pages WHERE site_id = ? ORDER BY fetched_at DESC LIMIT 1",
        (site_id,),
    ).fetchone()
    summary = conn.execute(
        """
        SELECT sm.summary, sm.topics, sm.tech_stack, sm.content_type
        FROM summaries sm
        JOIN pages p ON p.id = sm.page_id
        WHERE p.site_id = ?
        ORDER BY sm.created_at DESC
        LIMIT 1
        """,
        (site_id,),
    ).fetchone()
    conn.execute("DELETE FROM search_fts WHERE rowid = ?", (site_id,))
    conn.execute(
        """
        INSERT INTO search_fts(rowid, host, title, summary, topics, tech_stack, content_type, body)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            site_id,
            site["host"],
            site["title"] or "",
            summary["summary"] if summary else "",
            summary["topics"] if summary else "",
            summary["tech_stack"] if summary else "",
            summary["content_type"] if summary else "",
            (page["text"] if page else "") or "",
        ),
    )
    conn.commit()


def pending_summary_sites(
    conn: sqlite3.Connection,
    model: str,
    prompt_version: str,
    limit: int,
) -> list[sqlite3.Row]:
    return list(
        conn.execute(
            """
            SELECT s.id AS site_id, s.host, s.url, s.title, s.description,
                   p.id AS page_id, p.text
            FROM sites s
            JOIN pages p ON p.site_id = s.id
            WHERE s.state = 'valid'
              AND NOT EXISTS (
                SELECT 1 FROM summaries sm
                WHERE sm.page_id = p.id AND sm.model = ? AND sm.prompt_version = ?
              )
            ORDER BY s.id
            LIMIT ?
            """,
            (model, prompt_version, limit),
        )
    )


def list_sites(conn: sqlite3.Connection, limit: int = 20, state: str | None = None) -> list[sqlite3.Row]:
    if state:
        rows = conn.execute(
            "SELECT * FROM sites WHERE state = ? ORDER BY last_checked_at DESC LIMIT ?",
            (state, limit),
        )
    else:
        rows = conn.execute(
            "SELECT * FROM sites ORDER BY last_checked_at DESC LIMIT ?",
            (limit,),
        )
    return list(rows)


def _fts_query(query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", query)
    return " ".join(f'"{token}"' for token in tokens)


def search(
    conn: sqlite3.Connection,
    query: str = "",
    *,
    topic: str | None = None,
    tech: str | None = None,
    content_type: str | None = None,
    limit: int = 20,
) -> list[sqlite3.Row]:
    clauses: list[str] = []
    params: list[Any] = []
    if topic:
        clauses.append("f.topics LIKE ?")
        params.append(f"%{topic}%")
    if tech:
        clauses.append("f.tech_stack LIKE ?")
        params.append(f"%{tech}%")
    if content_type:
        clauses.append("f.content_type = ?")
        params.append(content_type)
    where = f" AND {' AND '.join(clauses)}" if clauses else ""

    if query.strip():
        fts = _fts_query(query)
        if not fts:
            return []
        sql = f"""
            SELECT s.host, s.title, s.url, s.state, s.last_checked_at,
                   f.summary, f.topics, f.tech_stack, f.content_type,
                   bm25(search_fts, 0.0, 3.0, 2.0, 1.5, 1.5, 1.0, 1.0) AS rank
            FROM search_fts f
            JOIN sites s ON s.id = f.rowid
            WHERE search_fts MATCH ?{where}
            ORDER BY rank
            LIMIT ?
        """
        params = [fts] + params + [limit]
        return list(conn.execute(sql, params))

    sql = f"""
        SELECT s.host, s.title, s.url, s.state, s.last_checked_at,
               f.summary, f.topics, f.tech_stack, f.content_type,
               0.0 AS rank
        FROM search_fts f
        JOIN sites s ON s.id = f.rowid
        WHERE 1=1{where}
        ORDER BY s.last_checked_at DESC
        LIMIT ?
    """
    params = params + [limit]
    return list(conn.execute(sql, params))


def stats(conn: sqlite3.Connection) -> dict[str, Any]:
    states = {
        row["state"]: row["count"]
        for row in conn.execute("SELECT state, COUNT(*) AS count FROM sites GROUP BY state")
    }
    outcomes = [
        dict(row)
        for row in conn.execute(
            "SELECT kind, outcome, COUNT(*) AS count FROM attempts GROUP BY kind, outcome ORDER BY kind, outcome"
        )
    ]
    summary_count = conn.execute("SELECT COUNT(*) AS count FROM summaries").fetchone()["count"]
    page_count = conn.execute("SELECT COUNT(*) AS count FROM pages").fetchone()["count"]
    return {
        "states": states,
        "attempts": outcomes,
        "summaries": summary_count,
        "pages": page_count,
        "github_cursor": kv_get(conn, "github_cursor"),
        "valid_rate": (states.get("valid", 0) / sum(states.values())) if states else 0.0,
    }
