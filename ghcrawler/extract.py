from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

import trafilatura
from bs4 import BeautifulSoup
from readability import Document

PLACEHOLDER_MARKERS = (
    "there isn't a github pages site here",
    "there is no github pages site here",
)


@dataclass
class ExtractResult:
    title: str
    description: str
    lang: str
    text: str
    text_hash: str


def is_placeholder(html: str) -> bool:
    lowered = html.lower()
    return any(marker in lowered for marker in PLACEHOLDER_MARKERS)


def extract_page(html: str, url: str, *, min_chars: int, max_chars: int) -> ExtractResult:
    soup = BeautifulSoup(html, "lxml")
    title = _title(soup)
    description = _description(soup)
    lang = _lang(soup)

    text = _trafilatura_text(html, url)
    if len(text) < min_chars:
        fallback = _readability_text(html)
        if len(fallback) > len(text):
            text = fallback
        if len(text) < min_chars:
            body = _body_text(html)
            if len(body) > len(text):
                text = body

    text = _normalize(text)[:max_chars]
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    return ExtractResult(
        title=title,
        description=description,
        lang=lang,
        text=text,
        text_hash=digest,
    )


def _trafilatura_text(html: str, url: str) -> str:
    try:
        extracted = trafilatura.extract(
            html,
            url=url,
            output_format="txt",
            include_comments=False,
            include_tables=False,
            favor_precision=True,
        )
    except Exception:
        return ""
    return extracted or ""


def _readability_text(html: str) -> str:
    try:
        document = Document(html)
        summary = document.summary(html_partial=True)
    except Exception:
        return ""
    try:
        return BeautifulSoup(summary, "lxml").get_text("\n", strip=True)
    except Exception:
        return ""


def _body_text(html: str) -> str:
    try:
        soup = BeautifulSoup(html, "lxml")
    except Exception:
        return ""
    for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "form", "svg"]):
        tag.decompose()
    body = soup.body or soup
    return body.get_text("\n", strip=True)


def _title(soup: BeautifulSoup) -> str:
    for selector in (
        ('meta[property="og:title"]', "content"),
        ('meta[name="twitter:title"]', "content"),
    ):
        tag = soup.select_one(selector[0])
        if tag and tag.get(selector[1]):
            return _clean_inline(tag.get(selector[1]))
    if soup.title and soup.title.string:
        return _clean_inline(soup.title.string)
    return ""


def _description(soup: BeautifulSoup) -> str:
    for selector in (
        ('meta[name="description"]', "content"),
        ('meta[property="og:description"]', "content"),
        ('meta[name="twitter:description"]', "content"),
    ):
        tag = soup.select_one(selector[0])
        if tag and tag.get(selector[1]):
            return _clean_inline(tag.get(selector[1]))
    return ""


def _lang(soup: BeautifulSoup) -> str:
    if soup.html and soup.html.get("lang"):
        return _clean_inline(soup.html.get("lang"))
    meta = soup.select_one('meta[http-equiv="content-language"]')
    if meta and meta.get("content"):
        return _clean_inline(meta.get("content"))
    return ""


def _clean_inline(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _normalize(text: str) -> str:
    lines = [re.sub(r"[ \t\u00a0]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)
