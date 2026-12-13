from __future__ import annotations

import argparse
import json
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

from . import __version__
from .config import Config
from .db import connect, list_sites, search, stats
from .pipeline import Crawler


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ghcrawler",
        description="Discover and summarize *.github.io personal homepages.",
    )
    parser.add_argument("--db", help="SQLite database path")
    parser.add_argument("--model", help="GGUF model path")
    parser.add_argument("--token", help="GitHub token (or set GITHUB_TOKEN)")
    parser.add_argument("--user-agent", help="crawler User-Agent")
    parser.add_argument("--concurrency", type=int, help="HTTP worker count")
    parser.add_argument("--version", action="version", version=__version__)

    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="create the database")

    crawl = sub.add_parser("crawl", help="enumerate users, fetch, extract, summarize")
    crawl.add_argument("--max-users", type=int, help="maximum users to process this run")
    crawl.add_argument("--no-summarize", action="store_true", help="skip the local LLM")

    summarize = sub.add_parser("summarize", help="summarize valid pages missing a summary")
    summarize.add_argument("--limit", type=int, default=20)

    query = sub.add_parser("search", help="full-text search over the index")
    query.add_argument("query", nargs="*", help="search terms")
    query.add_argument("--topic")
    query.add_argument("--tech")
    query.add_argument("--content-type")
    query.add_argument("--limit", type=int, default=20)
    query.add_argument("--json", action="store_true")

    sub.add_parser("stats", help="show crawl statistics")

    listing = sub.add_parser("list", help="list sites")
    listing.add_argument("--limit", type=int, default=20)
    listing.add_argument("--state", choices=["valid", "invalid", "blocked", "error", "pending"])

    return parser


def _config(args: argparse.Namespace) -> Config:
    config = Config.from_env()
    overrides = {}
    if args.db:
        overrides["db_path"] = Path(args.db).expanduser()
    if args.model:
        overrides["model_path"] = Path(args.model).expanduser()
    if args.token:
        overrides["github_token"] = args.token
    if args.user_agent:
        overrides["user_agent"] = args.user_agent
    if args.concurrency:
        overrides["concurrency"] = args.concurrency
    if overrides:
        config = replace(config, **overrides)
    return config


def _tags(value: str | None) -> list[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return [value]
    return parsed if isinstance(parsed, list) else []


def _print_results(rows: list) -> None:
    if not rows:
        print("no matches")
        return
    for row in rows:
        print(f"\n{row['host']}  |  {row['title'] or '(untitled)'}")
        if row["summary"]:
            print(textwrap.fill(row["summary"], width=100, initial_indent="  ", subsequent_indent="  "))
        meta = []
        topics = _tags(row["topics"])
        tech = _tags(row["tech_stack"])
        if topics:
            meta.append("topics: " + ", ".join(topics))
        if tech:
            meta.append("tech: " + ", ".join(tech))
        if row["content_type"]:
            meta.append("type: " + row["content_type"])
        if meta:
            print("  " + " | ".join(meta))
        print("  " + row["url"])


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    config = _config(args)

    if args.command == "init":
        conn = connect(config.db_path)
        conn.close()
        print(f"initialized {config.db_path}")
        return 0

    conn = connect(config.db_path)
    crawler = Crawler(config, conn)

    try:
        if args.command == "crawl":
            crawler.crawl(max_users=args.max_users, summarize=not args.no_summarize)
        elif args.command == "summarize":
            crawler.summarize_pending(args.limit)
        elif args.command == "search":
            rows = search(
                conn,
                " ".join(args.query),
                topic=args.topic,
                tech=args.tech,
                content_type=args.content_type,
                limit=args.limit,
            )
            if args.json:
                print(json.dumps([dict(row) for row in rows], indent=2, ensure_ascii=False))
            else:
                _print_results(rows)
        elif args.command == "stats":
            print(json.dumps(stats(conn), indent=2, ensure_ascii=False))
        elif args.command == "list":
            for row in list_sites(conn, limit=args.limit, state=args.state):
                print(f"{row['state']:8s} {row['host']:40s} {row['title'] or ''}")
        return 0
    except FileNotFoundError as exc:
        print(exc, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130
    finally:
        conn.close()
