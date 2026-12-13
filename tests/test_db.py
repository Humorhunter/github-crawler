import tempfile
import unittest
from pathlib import Path

from ghcrawler.db import (
    connect,
    refresh_search,
    search,
    stats,
    upsert_page,
    upsert_site,
    upsert_summary,
)
from ghcrawler.extract import extract_page, is_placeholder


class DatabaseTest(unittest.TestCase):
    def test_upsert_and_search(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            conn = connect(Path(tmp) / "test.sqlite")
            site_id = upsert_site(
                conn,
                host="alice.github.io",
                login="alice",
                url="https://alice.github.io/",
                state="valid",
                http_status=200,
                title="Alice writes about Rust",
            )
            page_id = upsert_page(
                conn,
                site_id=site_id,
                url="https://alice.github.io/",
                path="/",
                http_status=200,
                content_type="text/html",
                etag=None,
                last_modified=None,
                text="Distributed systems and Rust programming.",
                text_hash="abc",
            )
            upsert_summary(
                conn,
                page_id=page_id,
                model="test-model",
                prompt_version="v1",
                summary="A blog about Rust and distributed systems.",
                topics=["rust", "distributed systems"],
                tech_stack=["tokio"],
                content_type="blog",
                contact={"email": None, "links": []},
                lang="en",
            )
            refresh_search(conn, site_id)

            self.assertEqual(len(search(conn, "rust")), 1)
            self.assertEqual(len(search(conn, topic="distributed")), 1)
            self.assertEqual(len(search(conn, tech="tokio")), 1)
            self.assertEqual(len(search(conn, "python")), 0)
            self.assertEqual(stats(conn)["summaries"], 1)
            conn.close()

    def test_extract_and_placeholder(self) -> None:
        html = "<html lang='en'><head><title>Alice</title></head><body><p>" + ("hello world " * 40) + "</p></body></html>"
        extracted = extract_page(html, "https://alice.github.io/", min_chars=50, max_chars=10000)
        self.assertEqual(extracted.title, "Alice")
        self.assertEqual(extracted.lang, "en")
        self.assertGreater(len(extracted.text), 50)
        self.assertTrue(is_placeholder("<html>There isn't a GitHub Pages site here.</html>"))
        self.assertFalse(is_placeholder("<html>a normal page</html>"))


if __name__ == "__main__":
    unittest.main()
