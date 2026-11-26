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
            print(import_knowledge(db, list(settings.kb_urls)))
        else:
            print(import_examples(db, settings.dialog_examples_dir))


if __name__ == "__main__":
    main()
