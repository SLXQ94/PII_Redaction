"""Intermediate Representation (IR) — the unified JSON every reader produces.

Every ingested source (OCR'd PDF, native-text PDF, plain text, CSV, ...) is
normalized into a DocumentIR so the detection/mapping/apply layers never need
to know where the text came from. Coordinates:

  * source == "ocr"    -> pixel space at Page.dpi (top-left origin, y down)
  * source == "native" -> PDF points (top-left origin, y down — PyMuPDF space)
  * source == "text"   -> no geometry (bbox None)
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Optional

BBox = Optional[tuple]  # (x0, y0, x1, y1) or None


@dataclass
class Line:
    """One recognized text line with its geometry."""
    text: str
    bbox: BBox = None
    confidence: float = 1.0


@dataclass
class Block:
    """A reading-order paragraph/table/figure block. Unit of PII analysis."""
    text: str                     # cleaned, joined text (tables: cell texts joined)
    label: str = "text"           # text | title | table | image | figure | seal | ...
    bbox: BBox = None
    lines: list = field(default_factory=list)   # list[Line] — geometry for PDF pass 2
    html: str = ""                # tables: original pred_html (kept for markdown emit)


@dataclass
class Page:
    number: int                   # 1-based
    width: float = 0.0
    height: float = 0.0
    dpi: Optional[int] = None     # None => bbox in PDF points (native)
    source: str = "ocr"           # ocr | native | text
    blocks: list = field(default_factory=list)  # list[Block]
    markdown: str = ""            # reading-order markdown of the page (OCR reader)


@dataclass
class DocumentIR:
    source_path: str
    kind: str                     # pdf | text
    pages: list = field(default_factory=list)   # list[Page]

    # ── (de)serialization ────────────────────────────────────────────────
    def save(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(asdict(self), ensure_ascii=False), encoding="utf-8"
        )

    @classmethod
    def load(cls, path: str | Path) -> "DocumentIR":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        doc = cls(source_path=raw["source_path"], kind=raw["kind"])
        for p in raw["pages"]:
            page = Page(
                number=p["number"], width=p["width"], height=p["height"],
                dpi=p["dpi"], source=p["source"], markdown=p.get("markdown", ""),
            )
            for b in p["blocks"]:
                blk = Block(
                    text=b["text"], label=b["label"],
                    bbox=tuple(b["bbox"]) if b["bbox"] else None,
                    html=b.get("html", ""),
                )
                blk.lines = [
                    Line(text=l["text"],
                         bbox=tuple(l["bbox"]) if l["bbox"] else None,
                         confidence=l.get("confidence", 1.0))
                    for l in b.get("lines", [])
                ]
                page.blocks.append(blk)
            doc.pages.append(page)
        return doc

    def iter_blocks(self):
        """Yield (page, block) pairs across the document."""
        for page in self.pages:
            for block in page.blocks:
                yield page, block
