import sys
from types import SimpleNamespace

import httpx
import pytest

from app.config import get_settings
from app.db import SessionLocal
from app.ingest import __main__ as ingest_cli
from app.ingest.knowledge import import_knowledge
from app.ingest.knowledge import KnowledgeImportResult
from app.models import KbChunk


ROOT = "https://docs.softline.com/ru-ru/"


def test_knowledge_roots_default_to_official_sources_when_unset_or_blank(monkeypatch):
    expected = (
        "https://docs.softline.com/ru-ru/",
        "https://store.softline.ru/delivery_info/",
    )

    monkeypatch.delenv("KB_URLS", raising=False)
    assert get_settings().kb_urls == expected

    monkeypatch.setenv("KB_URLS", "  ")
    assert get_settings().kb_urls == expected


def test_knowledge_roots_keep_explicit_configuration(monkeypatch):
    custom_roots = "https://docs.softline.com/ru-ru/subscriptions/"
    monkeypatch.setenv("KB_URLS", custom_roots)

    assert get_settings().kb_urls == (custom_roots,)


def test_crawler_deduplicates_docs_root_with_or_without_trailing_slash():
    root_alias = ROOT.rstrip("/")
    page = (
        "<html><main><h1>Root article</h1>"
        '<a href="/ru-ru">Root alias</a>'
        "<p>Public support information.</p></main></html>"
    )
    client, requests = _client({
        ROOT: page,
        root_alias: page,
    })

    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], client=client)
        chunks = (
            db.query(KbChunk)
            .filter(KbChunk.source_url.in_([ROOT, root_alias]))
            .all()
        )

    client.close()
    assert requests == [ROOT]
    assert result.imported_pages == 1
    assert len(chunks) == 1


def test_knowledge_crawl_limits_are_configurable(monkeypatch):
    monkeypatch.setenv("KB_MAX_PAGES", "42")
    monkeypatch.setenv("KB_MAX_DEPTH", "5")

    settings = get_settings()

    assert settings.kb_max_pages == 42
    assert settings.kb_max_depth == 5


def test_unapproved_roots_are_rejected_without_fetching():
    client, requests = _client({})

    with SessionLocal() as db:
        with pytest.raises(ValueError, match="approved Softline"):
            import_knowledge(db, ["https://evil.example/article/"], client=client)

    client.close()
    assert requests == []


def test_knowledge_cli_exits_nonzero_for_partial_crawl(monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["ingest", "knowledge"])
    monkeypatch.setattr(
        ingest_cli,
        "get_settings",
        lambda: SimpleNamespace(
            kb_urls=(ROOT,),
            kb_max_pages=10,
            kb_max_depth=3,
        ),
    )
    monkeypatch.setattr(
        ingest_cli,
        "import_knowledge",
        lambda *args, **kwargs: KnowledgeImportResult(
            imported_pages=0,
            updated_pages=0,
            chunks=0,
            failed_urls=[ROOT],
            complete=False,
        ),
    )

    with pytest.raises(SystemExit) as exc_info:
        ingest_cli.main()

    assert exc_info.value.code == 1
    assert "complete=False" in capsys.readouterr().out


def _client(pages):
    requests = []

    def handle(request):
        url = str(request.url)
        requests.append(url)
        response = pages[url]
        if isinstance(response, tuple):
            status, headers, body = response
            return httpx.Response(
                status,
                headers=headers,
                text=body,
                request=request,
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text=response,
            request=request,
        )

    return httpx.Client(transport=httpx.MockTransport(handle)), requests


def test_crawler_stays_within_approved_path_and_redirect_scope():
    child_url = "https://docs.softline.com/ru-ru/child/"
    redirect_url = "https://docs.softline.com/ru-ru/redirect/"
    client, requests = _client({
        ROOT: (
            "<html><main><h1>Root article</h1>"
            '<a href="/ru-ru/child/">Child</a>'
            '<a href="/ru-ruish/escape/">Bad path</a>'
            '<a href="https://evil.example/article">External</a>'
            '<a href="/ru-ru/redirect/">Redirect</a></main></html>'
        ),
        child_url: "<html><main><h1>Child article</h1><p>Published policy.</p></main></html>",
        redirect_url: (
            302,
            {"location": "https://evil.example/redirected"},
            "",
        ),
    })

    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], client=client)

    client.close()
    assert requests == [ROOT, child_url, redirect_url]
    assert result.imported_pages == 2
    assert result.failed_urls == [redirect_url]
    assert result.complete is False


def test_redirected_page_does_not_make_completed_crawl_look_truncated():
    alias_url = "https://docs.softline.com/ru-ru/alias/"
    target_url = "https://docs.softline.com/ru-ru/target/"
    client, _ = _client({
        ROOT: (
            "<html><main><h1>Root</h1>"
            '<a href="/ru-ru/alias/">Alias</a>'
            '<a href="/ru-ru/target/">Target</a></main></html>'
        ),
        alias_url: (
            302,
            {"location": target_url},
            "",
        ),
        target_url: "<html><main><h1>Target</h1><p>Current policy.</p></main></html>",
    })

    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], max_pages=2, client=client)

    client.close()
    assert result.imported_pages == 2
    assert result.complete is True


def test_article_extraction_skips_navigation_and_widgets():
    client, _ = _client({
        ROOT: (
            "<html><body><nav>nav secret</nav><main>"
            "<h1>Delivery policy</h1><p>Keep this article text.</p>"
            '<div class="support-chat-widget">chat secret</div>'
            "<script>script secret</script><footer>footer secret</footer>"
            "</main></body></html>"
        ),
    })

    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], client=client)
        chunks = db.query(KbChunk).filter_by(source_url=ROOT).all()

    client.close()
    text = "\n".join(chunk.text for chunk in chunks)
    assert result.complete is True
    assert len(chunks) == 1
    assert "Keep this article text." in text
    assert "secret" not in text


def test_document_title_alone_is_not_imported_as_article_content():
    client, _ = _client({
        ROOT: "<html><head><title>Softline page title</title></head><body></body></html>",
    })

    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], client=client)
        chunks = db.query(KbChunk).filter_by(source_url=ROOT).all()

    client.close()
    assert result.failed_urls == [ROOT]
    assert result.chunks == 0
    assert chunks == []


def test_reimport_replaces_chunks_without_duplicates():
    client, _ = _client({
        ROOT: (
            "<html><main><h1>Initial article</h1><p>"
            + ("A" * 1300)
            + "</p></main></html>"
        ),
    })
    with SessionLocal() as db:
        first = import_knowledge(db, [ROOT], client=client)
    client.close()
    assert first.chunks > 1

    client, _ = _client({
        ROOT: "<html><main><h1>Updated article</h1><p>New article text.</p></main></html>",
    })
    with SessionLocal() as db:
        second = import_knowledge(db, [ROOT], client=client)
        chunks = db.query(KbChunk).filter_by(source_url=ROOT).all()

    client.close()
    assert second.imported_pages == 0
    assert second.updated_pages == 1
    assert second.chunks == 1
    assert len(chunks) == 1
    assert "New article text." in chunks[0].text
    assert "A" * 50 not in chunks[0].text


def test_failed_page_retains_previous_chunks():
    client, _ = _client({
        ROOT: "<html><main><h1>Existing</h1><p>Last known-good policy.</p></main></html>",
    })
    with SessionLocal() as db:
        import_knowledge(db, [ROOT], client=client)
    client.close()

    client, _ = _client({
        ROOT: (
            503,
            {"content-type": "text/plain"},
            "temporarily unavailable",
        ),
    })
    with SessionLocal() as db:
        result = import_knowledge(db, [ROOT], client=client)
        chunks = db.query(KbChunk).filter_by(source_url=ROOT).all()

    client.close()
    assert result.failed_urls == [ROOT]
    assert result.complete is False
    assert len(chunks) == 1
    assert "Last known-good policy." in chunks[0].text
