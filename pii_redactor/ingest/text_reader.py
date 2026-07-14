"""Plain text / log-file reader -> DocumentIR.

Covers plain ticket-log sources: any .txt/.log/.md
source becomes one IR page of paragraph blocks (no geometry). Demonstrates
that swapping the data source touches ONLY the ingest layer.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from ..ir import Block, DocumentIR, Page

_WS = re.compile(r"[ \t]+")


def read(path: str, **_opts) -> DocumentIR:
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    raw = unicodedata.normalize("NFKC", raw)

    doc = DocumentIR(source_path=str(path), kind="text")
    page = Page(number=1, dpi=None, source="text")

    # paragraph = blank-line separated chunk; keeps NER context intact
    for para in re.split(r"\n\s*\n", raw):
        text = _WS.sub(" ", para).strip()
        if text:
            page.blocks.append(Block(text=text, label="text"))
    doc.pages.append(page)
    return doc
