"""Native text-layer PDF reader (PyMuPDF) -> DocumentIR.

Runs ALONGSIDE the OCR reader for PDFs (multi-modal sweep): native text is
ground truth where it exists — it catches characters OCR garbles (a missed
glyph in an email = a leak) — while OCR catches image-embedded PII the text
layer doesn't have. Detections from both feed one mapping table.

Coordinates are PDF points (dpi=None), directly usable by page.search_for.
"""
from __future__ import annotations

import re
import unicodedata

import fitz  # PyMuPDF

from ..ir import Block, DocumentIR, Line, Page

_WS = re.compile(r"[ \t]+")


def _clean(text: str) -> str:
    text = unicodedata.normalize("NFKC", text)
    return _WS.sub(" ", text).strip()


def read(path: str, **_opts) -> DocumentIR:
    doc = DocumentIR(source_path=str(path), kind="pdf")
    with fitz.open(str(path)) as pdf:
        for pno, page in enumerate(pdf, start=1):
            ir_page = Page(number=pno, width=page.rect.width,
                           height=page.rect.height, dpi=None, source="native")
            # "dict" gives block -> line -> span hierarchy with bboxes
            for raw_block in page.get_text("dict", sort=True)["blocks"]:
                if raw_block.get("type") != 0:      # 0 = text, 1 = image
                    continue
                lines: list[Line] = []
                for raw_line in raw_block.get("lines", []):
                    text = _clean("".join(s.get("text", "")
                                          for s in raw_line.get("spans", [])))
                    if text:
                        lines.append(Line(text=text,
                                          bbox=tuple(raw_line["bbox"])))
                if not lines:
                    continue
                block = Block(
                    text=_dehyphenate(" ".join(l.text for l in lines)),
                    label="text",
                    bbox=tuple(raw_block["bbox"]),
                )
                block.lines = lines
                ir_page.blocks.append(block)
            doc.pages.append(ir_page)
    return doc


_HYPHEN_WRAP = re.compile(r"(\w)- (\w)")


def _dehyphenate(text: str) -> str:
    """Re-join words hyphen-split across line wraps ('Interna- tional')."""
    return _HYPHEN_WRAP.sub(r"\1\2", text)
