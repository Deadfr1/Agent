import hashlib
import logging
import posixpath
import re
import time
from collections import deque
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from typing import Sequence
from urllib.parse import unquote, urljoin, urlsplit, urlunsplit

import httpx
from sqlalchemy.orm import Session

from app.models import KbChunk
from app.pii import mask_pii


logger = logging.getLogger(__name__)
_MAX_CHUNK_LENGTH = 1200
_CHUNK_OVERLAP = 150
_APPROVED_ROOTS = {
    "docs.softline.com": "/ru-ru",
    "store.softline.ru": "/delivery_info",
}


class _ArticleParser(HTMLParser):
    _BLOCK_TAGS = {
        "address", "blockquote", "dd", "div", "dl", "dt", "h1", "h2", "h3",
        "li", "ol", "p", "pre", "section", "table", "td", "th", "tr", "ul",
    }
    _HEADING_TAGS = {"h1", "h2", "h3"}
    _SKIP_TAGS = {
        "aside", "button", "footer", "form", "head", "iframe", "nav", "noscript",
        "script", "style", "svg", "title",
    }
    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }
    _SKIP_HINTS = {
        "banner", "chat", "cookie", "footer", "menu", "modal", "navigation",
        "popup", "sidebar", "widget",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[str] = []
        self.headings: list[tuple[int, str]] = []
        self.document_title: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._heading_buffers: list[tuple[str, int, list[str]]] = []
        self._length = 0

    def _append(self, text: str) -> None:
        self.parts.append(text)
        self._length += len(text)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attributes = dict(attrs)
        inherited_skip = self._stack[-1][1] if self._stack else False
        identifiers = f"{attributes.get('id', '')} {attributes.get('class', '')}".lower()
        skip = inherited_skip or tag in self._SKIP_TAGS or any(
            hint in identifiers for hint in self._SKIP_HINTS
        )

        if tag == "a" and not skip and attributes.get("href"):
            self.links.append(attributes["href"])

        if tag in self._VOID_TAGS:
            if not skip and tag == "br":
                self._append("\n")
            return

        self._stack.append((tag, skip))
        if skip:
            return

        if tag in self._BLOCK_TAGS:
            self._append("\n")
        if tag in self._HEADING_TAGS:
            self._heading_buffers.append((tag, self._length, []))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        index = next(
            (i for i in range(len(self._stack) - 1, -1, -1) if self._stack[i][0] == tag),
            None,
        )
        if index is None:
            return

        was_skipped = self._stack[index][1]
        del self._stack[index:]
        if was_skipped:
            return

        if tag in self._HEADING_TAGS and self._heading_buffers:
            heading_tag, start, parts = self._heading_buffers.pop()
            if heading_tag == tag:
                heading = " ".join(" ".join(parts).split())
                if heading:
                    self.headings.append((start, heading))
        if tag in self._BLOCK_TAGS:
            self._append("\n")

    def handle_data(self, data: str) -> None:
        if any(tag == "title" for tag, _ in self._stack):
            self.document_title.append(data)
            return
        if any(skipped for _, skipped in self._stack):
            return
        self._append(data)
        if self._heading_buffers:
            self._heading_buffers[-1][2].append(data)


@dataclass(frozen=True)
class KnowledgeImportResult:
    imported_pages: int
    updated_pages: int
    chunks: int
    failed_urls: list[str]
    complete: bool


def _normalise_path(path: str) -> str:
    decoded = unquote(path or "/")
    if "\\" in decoded or any(ord(char) < 32 for char in decoded):
        raise ValueError("Invalid knowledge URL path")
    normalised = posixpath.normpath(decoded)
    if not normalised.startswith("/"):
        normalised = f"/{normalised}"
    if normalised == "/ru-ru":
        return "/ru-ru/"
    if path.endswith("/") and normalised != "/":
        normalised += "/"
    return normalised


def _approved_roots(roots: Sequence[str]) -> tuple[list[str], list[tuple[str, str]]]:
    if not roots:
        raise ValueError("No knowledge roots configured")

    canonical_roots: list[str] = []
    allowed: list[tuple[str, str]] = []
    for root in roots:
        parts = urlsplit(root.strip())
        try:
            port = parts.port
        except ValueError as exc:
            raise ValueError("Invalid knowledge root") from exc
        if (
            parts.scheme.lower() != "https"
            or not parts.hostname
            or parts.username
            or parts.password
            or port not in (None, 443)
        ):
            raise ValueError("Knowledge roots must be public HTTPS URLs")

        host = parts.hostname.lower()
        path = _normalise_path(parts.path)
        approved_prefix = _APPROVED_ROOTS.get(host)
        if not approved_prefix or not (
            path == approved_prefix or path.startswith(f"{approved_prefix}/")
        ):
            raise ValueError("Knowledge roots must be within approved Softline sources")
        prefix = path.rstrip("/") or "/"
        allowed.append((host, prefix))
        canonical_roots.append(urlunsplit(("https", host, path, "", "")))

    return list(dict.fromkeys(canonical_roots)), allowed


def _canonical_url(url: str, allowed: list[tuple[str, str]]) -> str | None:
    parts = urlsplit(url)
    try:
        port = parts.port
        path = _normalise_path(parts.path)
    except ValueError:
        return None
    if (
        parts.scheme.lower() != "https"
        or not parts.hostname
        or parts.username
        or parts.password
        or port not in (None, 443)
    ):
        return None

    host = parts.hostname.lower()
    for allowed_host, prefix in allowed:
        if host != allowed_host:
            continue
        if path == prefix or path.startswith(f"{prefix.rstrip('/')}/"):
            return urlunsplit(("https", host, path, "", ""))
    return None


def _fetch_page(
    client: httpx.Client,
    url: str,
    allowed: list[tuple[str, str]],
) -> tuple[str, str]:
    current_url = url
    for _ in range(6):
        time.sleep(0.1)
        response = client.get(current_url, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                response.raise_for_status()
            redirected_url = _canonical_url(urljoin(current_url, location), allowed)
            if not redirected_url:
                raise ValueError("Knowledge redirect is outside approved sources")
            current_url = redirected_url
            continue

        response.raise_for_status()
        final_url = _canonical_url(str(response.url), allowed)
        if not final_url:
            raise ValueError("Knowledge response is outside approved sources")
        content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
        if content_type not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("Knowledge source is not HTML")
        return final_url, response.text

    raise ValueError("Too many knowledge redirects")


def _normalise_text(text: str) -> str:
    lines = [re.sub(r"[ \t\f\v]+", " ", line).strip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def _page_content(
    parser: _ArticleParser,
    url: str,
) -> tuple[str, str, list[tuple[int, str]]]:
    text = _normalise_text("".join(parser.parts))
    title = next((heading for _, heading in parser.headings if heading), "")
    if not title:
        title = _normalise_text("".join(parser.document_title))
    if not title:
        title = urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1] or url

    headings: list[tuple[int, str]] = []
    search_from = 0
    for _, heading in parser.headings:
        position = text.find(heading, search_from)
        if position >= 0:
            headings.append((position, heading))
            search_from = position + len(heading)
    return title, text, headings


def _chunks(
    title: str,
    text: str,
    headings: list[tuple[int, str]],
) -> list[tuple[str, str]]:
    chunks: list[tuple[str, str]] = []
    start = 0
    while start < len(text):
        end = min(start + _MAX_CHUNK_LENGTH, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + _MAX_CHUNK_LENGTH // 2, end)
            if boundary <= start:
                boundary = text.rfind(" ", start + _MAX_CHUNK_LENGTH // 2, end)
            if boundary > start:
                end = boundary

        content = text[start:end].strip()
        if content:
            section = title
            for position, heading in headings:
                if position > start:
                    break
                section = heading
            chunk_title = title if section == title else f"{title} — {section}"
            chunks.append((chunk_title, content))

        if end >= len(text):
            break
        start = max(start + 1, end - _CHUNK_OVERLAP)
    return chunks


def _classify_page(url: str) -> tuple[str, str]:
    parts = urlsplit(url)
    path = parts.path.lower()
    if parts.hostname == "store.softline.ru":
        return "store_delivery", "store_customer"
    if "subscription" in path:
        return "subscriptions", "public_docs"
    if "checkout" in path:
        return "checkout", "public_docs"
    if "payment" in path:
        return "payments", "public_docs"
    if "softline-id" in path or "softline_id" in path:
        return "softline_id", "public_docs"
    if "merchant" in path or "/api" in path:
        return "merchant_api", "merchant"
    return "softline_docs", "public_docs"


def import_knowledge(
    session: Session,
    roots: Sequence[str],
    max_pages: int = 1000,
    max_depth: int = 8,
    client: httpx.Client | None = None,
) -> KnowledgeImportResult:
    if max_pages < 1 or max_depth < 0:
        raise ValueError("Knowledge crawl limits are invalid")
    canonical_roots, allowed = _approved_roots(roots)
    owns_client = client is None
    if client is None:
        client = httpx.Client(timeout=30)

    queue = deque((root, 0) for root in canonical_roots)
    queued = set(canonical_roots)
    visited: set[str] = set()
    failed_urls: list[str] = []
    imported_pages = 0
    updated_pages = 0
    chunk_count = 0
    attempted = 0
    limit_reached = False

    try:
        while queue and attempted < max_pages:
            url, depth = queue.popleft()
            if url in visited:
                continue
            visited.add(url)
            attempted += 1

            try:
                final_url, html = _fetch_page(client, url, allowed)
                parser = _ArticleParser()
                parser.feed(html)
                parser.close()
                title, text, headings = _page_content(parser, final_url)
                chunks = _chunks(title, text, headings)
                if not chunks:
                    raise ValueError("Knowledge page contains no article text")
            except (httpx.HTTPError, UnicodeError, ValueError) as exc:
                logger.warning("Knowledge import failed for %s: %s", url, exc)
                failed_urls.append(url)
                continue

            visited.add(final_url)
            existing = session.query(KbChunk).filter_by(source_url=final_url).all()
            knowledge_rows = [
                row for row in existing
                if isinstance(row.metadata_json, dict)
                and row.metadata_json.get("kind") == "knowledge"
            ]
            product_domain, audience = _classify_page(final_url)
            try:
                for row in knowledge_rows:
                    session.delete(row)
                for ordinal, (chunk_title, content) in enumerate(chunks, start=1):
                    metadata = {
                        "kind": "knowledge",
                        "chunk_ordinal": ordinal,
                        "content_hash": hashlib.sha256(
                            content.encode("utf-8")
                        ).hexdigest(),
                        "product_domain": product_domain,
                        "audience": audience,
                        "section": chunk_title,
                    }
                    session.add(
                        KbChunk(
                            title=chunk_title,
                            source_url=final_url,
                            text=content,
                            metadata_json=metadata,
                        )
                    )
                session.commit()
            except Exception:
                session.rollback()
                raise

            if knowledge_rows:
                updated_pages += 1
            else:
                imported_pages += 1
            chunk_count += len(chunks)

            links = []
            for href in parser.links:
                candidate = _canonical_url(urljoin(final_url, href), allowed)
                if candidate and candidate not in visited and candidate not in queued:
                    links.append(candidate)

            if depth >= max_depth:
                if links:
                    limit_reached = True
                continue
            for candidate in links:
                queue.append((candidate, depth + 1))
                queued.add(candidate)
    finally:
        if owns_client:
            client.close()

    if any(url not in visited for url, _ in queue):
        limit_reached = True
    return KnowledgeImportResult(
        imported_pages=imported_pages,
        updated_pages=updated_pages,
        chunks=chunk_count,
        failed_urls=failed_urls,
        complete=not failed_urls and not limit_reached,
    )


def import_examples(session: Session, directory: str) -> int:
    path = Path(directory)
    if not path.is_dir():
        return 0
    imported = 0
    for file in sorted(path.iterdir()):
        if not file.is_file():
            continue
        text = mask_pii(file.read_text(encoding="utf-8"))
        if text:
            session.add(
                KbChunk(
                    title=file.stem,
                    source_url=f"masked-example://{file.name}",
                    text=text,
                    metadata_json={"kind": "example", "category": file.stem},
                )
            )
            imported += 1
    session.commit()
    return imported
