import argparse

from app.config import get_settings
from app.db import SessionLocal
from app.ingest.catalog import import_catalog
from app.ingest.knowledge import import_examples, import_knowledge


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("catalog")
    sub.add_parser("knowledge")
    sub.add_parser("examples")
    args = parser.parse_args()
    settings = get_settings()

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
