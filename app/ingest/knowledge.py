from html.parser import HTMLParser
from pathlib import Path

import httpx
from sqlalchemy.orm import Session

from app.models import KbChunk
from app.pii import mask_pii


class _TextParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        if data.strip():
            self.parts.append(data.strip())


def import_knowledge(session: Session, urls: list[str]) -> int:
    imported = 0
    for url in urls:
        response = httpx.get(url, timeout=30, follow_redirects=True)
        response.raise_for_status()
        parser = _TextParser()
        parser.feed(response.text)
        text = "\n".join(parser.parts)
        if not text:
            continue
        session.add(
            KbChunk(
                title=url,
                source_url=url,
                text=text,
                metadata_json={"kind": "knowledge"},
            )
        )
        imported += 1
    session.commit()
    return imported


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
