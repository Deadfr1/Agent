import argparse
import hashlib
import logging
import re
import sys
import time
from datetime import datetime
from urllib.parse import urlsplit, urlunsplit

from app.config import get_settings
from app.db import Base, SessionLocal, engine
from app.ingest.catalog import import_catalog
from app.ingest.knowledge import import_examples, import_knowledge
from app.ingest.scheduler import run_catalog_scheduler
from app.models import IngestionRun, KbChunk

logger = logging.getLogger(__name__)
_URL_PATTERN = re.compile(r"https?://[^\s\"'<>]+")


def _safe_error_summary(error: Exception) -> str:
    def redact(match: re.Match[str]) -> str:
        try:
            parts = urlsplit(match.group(0))
            authority = parts.hostname or ""
            if ":" in authority:
                authority = f"[{authority}]"
            if parts.port:
                authority = f"{authority}:{parts.port}"
        except ValueError:
            return "[source URL]"
        return urlunsplit((parts.scheme, authority, parts.path, "", ""))

    summary = f"{type(error).__name__}: {_URL_PATTERN.sub(redact, str(error))}"
    return summary[:1000]


def _start_run(source: str) -> int:
    with SessionLocal() as db:
        run = IngestionRun(source=source, status="running")
        db.add(run)
        db.commit()
        db.refresh(run)
        return run.id


def _finish_run(run_id: int, **fields) -> None:
    with SessionLocal() as db:
        run = db.get(IngestionRun, run_id)
        if run is None:
            raise RuntimeError(f"Ingestion run {run_id} disappeared")
        for field, value in fields.items():
            setattr(run, field, value)
        run.finished_at = datetime.utcnow()
        db.commit()


def _knowledge_checksum(db) -> str:
    rows = db.query(KbChunk.source_url, KbChunk.metadata_json).all()
    content = sorted(
        (source_url, metadata.get("content_hash", ""))
        for source_url, metadata in rows
        if isinstance(metadata, dict)
        and metadata.get("kind") == "knowledge"
        and isinstance(metadata.get("content_hash"), str)
    )
    digest = hashlib.sha256()
    for source_url, content_hash in content:
        digest.update(source_url.encode("utf-8"))
        digest.update(b"\0")
        digest.update(content_hash.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def _catalog_result(db, settings) -> dict:
    result = import_catalog(db, settings.feed_url)
    return {
        "status": "succeeded",
        "item_count": result.created + result.updated,
        "created_count": result.created,
        "updated_count": result.updated,
        "deactivated_count": result.deactivated,
        "failed_count": 0,
        "checksum": result.checksum,
        "error_summary": None,
    }


def _knowledge_result(db, settings) -> dict:
    result = import_knowledge(
        db,
        settings.kb_urls,
        max_pages=settings.kb_max_pages,
        max_depth=settings.kb_max_depth,
    )
    error_summary = None
    if not result.complete:
        failed_urls = ", ".join(result.failed_urls[:10])
        error_summary = (
            "Knowledge refresh incomplete; "
            f"{len(result.failed_urls)} URL(s) failed or a crawl limit was reached"
        )
        if failed_urls:
            error_summary += f": {failed_urls}"
    return {
        "status": "succeeded" if result.complete else "failed",
        "item_count": result.chunks,
        "created_count": result.imported_pages,
        "updated_count": result.updated_pages,
        "deactivated_count": 0,
        "failed_count": len(result.failed_urls),
        "checksum": _knowledge_checksum(db),
        "error_summary": error_summary,
    }


def _run_import(source: str, operation) -> bool:
    run_id = _start_run(source)
    started = time.perf_counter()
    try:
        settings = get_settings()
        with SessionLocal() as db:
            fields = operation(db, settings)
    except Exception as error:
        summary = _safe_error_summary(error)
        logger.error("%s refresh failed: %s", source, summary)
        _finish_run(
            run_id,
            status="failed",
            failed_count=1,
            error_summary=summary,
            duration_ms=round((time.perf_counter() - started) * 1000),
        )
        print(f"{source}: failed: {summary}", file=sys.stderr)
        return False

    fields["duration_ms"] = round((time.perf_counter() - started) * 1000)
    _finish_run(run_id, **fields)
    if fields["error_summary"]:
        logger.error("%s refresh failed: %s", source, fields["error_summary"])
        print(f"{source}: failed: {fields['error_summary']}", file=sys.stderr)
        return False
    print(
        f"{source}: {fields['status']}; items={fields['item_count']}; "
        f"checksum={fields['checksum']}"
    )
    return fields["status"] == "succeeded"


def _refresh() -> None:
    Base.metadata.create_all(bind=engine)
    catalog_ok = _run_import("catalog", _catalog_result)
    knowledge_ok = _run_import("knowledge", _knowledge_result)
    if not catalog_ok or not knowledge_ok:
        raise SystemExit(1)


def _schedule_catalog_refresh(interval_hours: float) -> None:
    Base.metadata.create_all(bind=engine)
    run_catalog_scheduler(
        interval_hours,
        run_once=lambda: _run_import("catalog", _catalog_result),
        wait=time.sleep,
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog")
    sub.add_parser("knowledge")
    sub.add_parser("examples")
    sub.add_parser("refresh")
    sub.add_parser("schedule")
    args = parser.parse_args()
    settings = get_settings()

    if args.command == "refresh":
        _refresh()
        return
    if args.command == "schedule":
        _schedule_catalog_refresh(settings.catalog_refresh_interval_hours)
        return

    with SessionLocal() as db:
        if args.command == "catalog":
            print(import_catalog(db, settings.feed_url))
        elif args.command == "knowledge":
            result = import_knowledge(
                db,
                settings.kb_urls,
                max_pages=settings.kb_max_pages,
                max_depth=settings.kb_max_depth,
            )
            print(result)
            if not result.complete:
                raise SystemExit(1)
        else:
            print(import_examples(db, settings.dialog_examples_dir))


if __name__ == "__main__":
    main()
