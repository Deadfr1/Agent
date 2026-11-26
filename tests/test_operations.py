import hashlib
import sys

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError

from app.db import SessionLocal, engine
from app.ingest import __main__ as ingest_cli
from app.ingest.catalog import ImportResult
from app.ingest.knowledge import KnowledgeImportResult
from app.main import app
from app import models
from app.models import KbChunk


def _ingestion_run_model():
    model = getattr(models, "IngestionRun", None)
    assert model is not None, "IngestionRun model has not been added"
    return model


def test_ready_reports_database_failure(monkeypatch):
    with TestClient(app) as client:
        assert client.get("/health").json() == {"status": "ok"}
        assert client.get("/ready").json() == {"status": "ready"}

        def unavailable():
            raise OperationalError("SELECT 1", {}, RuntimeError("offline"))

        monkeypatch.setattr(engine, "connect", unavailable)
        response = client.get("/ready")

    assert response.status_code == 503
    assert response.json() == {"detail": "Database is unavailable"}


def test_refresh_records_source_counts_and_checksums(monkeypatch):
    with SessionLocal() as db:
        db.add(
            KbChunk(
                title="Article",
                source_url="https://docs.softline.com/ru-ru/article",
                text="Article text",
                metadata_json={
                    "kind": "knowledge",
                    "content_hash": "content-digest",
                    "chunk_ordinal": 1,
                },
            )
        )
        db.commit()

    monkeypatch.setattr(
        ingest_cli,
        "import_catalog",
        lambda db, source: ImportResult(2, 3, 1, "c" * 64),
    )
    monkeypatch.setattr(
        ingest_cli,
        "import_knowledge",
        lambda db, roots, **kwargs: KnowledgeImportResult(2, 1, 7, [], True),
    )
    monkeypatch.setattr(sys, "argv", ["python", "refresh"])

    ingest_cli.main()

    ingestion_run = _ingestion_run_model()
    with SessionLocal() as db:
        runs = {
            run.source: run
            for run in db.query(ingestion_run).order_by(ingestion_run.id).all()
        }

    assert set(runs) == {"catalog", "knowledge"}
    assert runs["catalog"].status == "succeeded"
    assert runs["catalog"].item_count == 5
    assert runs["catalog"].created_count == 2
    assert runs["catalog"].updated_count == 3
    assert runs["catalog"].deactivated_count == 1
    assert runs["catalog"].checksum == "c" * 64
    assert runs["catalog"].error_summary is None
    assert runs["catalog"].finished_at is not None
    assert runs["catalog"].duration_ms >= 0
    assert runs["knowledge"].status == "succeeded"
    assert runs["knowledge"].item_count == 7
    assert runs["knowledge"].created_count == 2
    assert runs["knowledge"].updated_count == 1
    assert runs["knowledge"].failed_count == 0
    assert runs["knowledge"].checksum == hashlib.sha256(
        b"https://docs.softline.com/ru-ru/article\0content-digest\n"
    ).hexdigest()


def test_refresh_persists_failures_and_exits_nonzero(monkeypatch, caplog):
    def fail_catalog(db, source):
        raise RuntimeError(
            "feed rejected at https://store.softline.ru/feed?token=secret"
        )

    monkeypatch.setattr(ingest_cli, "import_catalog", fail_catalog)
    monkeypatch.setattr(
        ingest_cli,
        "import_knowledge",
        lambda db, roots, **kwargs: KnowledgeImportResult(
            1,
            0,
            2,
            ["https://docs.softline.com/ru-ru/missing"],
            False,
        ),
    )
    monkeypatch.setattr(sys, "argv", ["python", "refresh"])

    with pytest.raises(SystemExit) as exit_error:
        ingest_cli.main()

    assert exit_error.value.code == 1
    ingestion_run = _ingestion_run_model()
    with SessionLocal() as db:
        runs = {
            run.source: run
            for run in db.query(ingestion_run).order_by(ingestion_run.id).all()
        }

    assert runs["catalog"].status == "failed"
    assert runs["catalog"].failed_count == 1
    assert "RuntimeError" in runs["catalog"].error_summary
    assert "feed rejected" in runs["catalog"].error_summary
    assert "token=secret" not in runs["catalog"].error_summary
    assert "token=secret" not in caplog.text
    assert runs["knowledge"].status == "failed"
    assert runs["knowledge"].failed_count == 1
    assert "missing" in runs["knowledge"].error_summary
