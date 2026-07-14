"""PaddleOCR PP-StructureV3 reader — PDFs (and standalone images) -> DocumentIR.

Why OCR even for text-layer PDFs: complex layouts/tables get mangled by naive
text extraction (split cells, column bleed), and image-embedded PII (scanned ID
cards) is invisible to a text-layer read. PP-StructureV3 gives layout blocks in
reading order + table structure + line-level boxes, all in pixel coordinates.

Coordinate integrity: we do NOT let PaddleOCR rasterize the PDF at an unknown
DPI. We render each page ourselves with PyMuPDF at a KNOWN dpi and feed images,
so OCR pixel space is exactly `dpi` and pass-2 pixel->point conversion is exact.

CPU notes (researched):
  * lightweight models + formula/chart off  => ~4-10 s/page on a laptop CPU
  * known memory growth on long runs        => re-create pipeline per chunk
  * first run downloads model weights       => mount /root/.paddlex as a volume
"""
from __future__ import annotations

import gc
import logging
import re
import tempfile
import unicodedata
from pathlib import Path

from ..ir import Block, DocumentIR, Line, Page

log = logging.getLogger(__name__)

_WS = re.compile(r"[ \t]+")
_TAG = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    """NFKC + whitespace collapse. Applied before analysis so the analyzer and
    the emitted text agree on one canonical form."""
    text = unicodedata.normalize("NFKC", text)
    return _WS.sub(" ", text).strip()


def _html_to_text(html: str) -> str:
    """Flatten table HTML to cell texts separated by ' | ' / newlines."""
    html = re.sub(r"</t[dh]>", " | ", html)
    html = re.sub(r"</tr>", "\n", html)
    return _clean(_TAG.sub(" ", html).replace("&nbsp;", " "))


def _build_pipeline(cpu_threads: int = 10):
    from paddleocr import PPStructureV3  # heavy import — keep inside

    return PPStructureV3(
        device="cpu",
        enable_mkldnn=True,
        cpu_threads=cpu_threads,
        layout_detection_model_name="PP-DocLayout-S",
        text_detection_model_name="PP-OCRv5_mobile_det",
        text_recognition_model_name="PP-OCRv5_mobile_rec",
        use_doc_orientation_classify=False,
        use_doc_unwarping=False,
        use_textline_orientation=False,
        use_table_recognition=True,
        use_formula_recognition=False,
        use_chart_recognition=False,
        use_seal_recognition=False,
    )


def _page_from_result(res_json: dict, page_number: int, dpi: int,
                      width: float, height: float,
                      min_confidence: float, markdown_text: str = "") -> Page:
    """Convert one PP-StructureV3 per-page JSON into an IR Page."""
    data = res_json.get("res", res_json)  # save_to_json nests under "res" sometimes

    ocr = data.get("overall_ocr_res", {}) or {}
    rec_texts = ocr.get("rec_texts", []) or []
    rec_scores = ocr.get("rec_scores", []) or []
    rec_boxes = ocr.get("rec_boxes", []) or []

    lines: list[Line] = []
    for i, txt in enumerate(rec_texts):
        score = rec_scores[i] if i < len(rec_scores) else 1.0
        if score < min_confidence:
            continue
        box = rec_boxes[i] if i < len(rec_boxes) else None
        bbox = tuple(float(v) for v in box) if box is not None else None
        txt = _clean(txt)
        if txt:
            lines.append(Line(text=txt, bbox=bbox, confidence=float(score)))

    page = Page(number=page_number, width=width, height=height,
                dpi=dpi, source="ocr", markdown=markdown_text)

    def lines_in(bbox) -> list[Line]:
        if not bbox:
            return []
        x0, y0, x1, y1 = bbox
        out = []
        for l in lines:
            if not l.bbox:
                continue
            cx = (l.bbox[0] + l.bbox[2]) / 2
            cy = (l.bbox[1] + l.bbox[3]) / 2
            if x0 - 2 <= cx <= x1 + 2 and y0 - 2 <= cy <= y1 + 2:
                out.append(l)
        return out

    used_line_ids: set[int] = set()
    for blk in data.get("parsing_res_list", []) or []:
        label = blk.get("block_label", "text")
        content = blk.get("block_content", "") or ""
        bbox = blk.get("block_bbox")
        bbox = tuple(float(v) for v in bbox) if bbox else None
        html = content if label == "table" and "<" in content else ""
        text = _html_to_text(content) if html else _clean(content)
        block = Block(text=text, label=label, bbox=bbox, html=html)
        block.lines = lines_in(bbox)
        for l in block.lines:
            used_line_ids.add(id(l))
        if text or block.lines or label in ("image", "figure", "seal"):
            page.blocks.append(block)

    # Orphan OCR lines not covered by any parsing block (recall safety net)
    orphans = [l for l in lines if id(l) not in used_line_ids]
    if orphans:
        blk = Block(text=" ".join(l.text for l in orphans), label="orphan_lines")
        blk.lines = orphans
        page.blocks.append(blk)

    return page


def read(path: str, dpi: int = 200, min_confidence: float = 0.30,
         chunk_pages: int = 24, cpu_threads: int = 10,
         raw_dir: str | None = None, pages: list[int] | None = None) -> DocumentIR:
    """OCR a PDF (or standalone image) into DocumentIR.

    pages: optional 1-based page subset (for testing/iteration).
    raw_dir: if set, saves PP-StructureV3 raw per-page JSON there (debug/audit).
    """
    src = Path(path)
    doc = DocumentIR(source_path=str(src), kind="pdf")

    if src.suffix.lower() != ".pdf":
        # standalone image (e.g. scanned ID card): pixel space is the image itself
        from PIL import Image
        w, h = Image.open(str(src)).size
        pipeline = _build_pipeline(cpu_threads)
        for res in pipeline.predict(str(src)):
            md = _markdown_of(res)
            doc.pages.append(_page_from_result(
                res.json, 1, dpi, float(w), float(h), min_confidence, md))
            if raw_dir:
                res.save_to_json(save_path=raw_dir)
        return doc

    import fitz  # PyMuPDF

    with fitz.open(str(src)) as pdf:
        total = pdf.page_count
    page_numbers = pages or list(range(1, total + 1))

    for chunk_start in range(0, len(page_numbers), chunk_pages):
        chunk = page_numbers[chunk_start:chunk_start + chunk_pages]
        log.info("OCR pages %s..%s of %d", chunk[0], chunk[-1], total)

        with tempfile.TemporaryDirectory() as tmp:
            # render at KNOWN dpi -> OCR pixel space == our pixel space
            img_paths, dims = [], {}
            with fitz.open(str(src)) as pdf:
                for pno in chunk:
                    pg = pdf[pno - 1]
                    pix = pg.get_pixmap(dpi=dpi)
                    out = Path(tmp) / f"p{pno:04d}.png"
                    pix.save(str(out))
                    img_paths.append(str(out))
                    dims[str(out)] = (float(pix.width), float(pix.height), pno)

            pipeline = _build_pipeline(cpu_threads)
            for img_path in img_paths:
                w, h, pno = dims[img_path]
                for res in pipeline.predict(img_path):
                    md = _markdown_of(res)
                    doc.pages.append(_page_from_result(
                        res.json, pno, dpi, w, h, min_confidence, md))
                    if raw_dir:
                        Path(raw_dir).mkdir(parents=True, exist_ok=True)
                        res.save_to_json(save_path=raw_dir)
            del pipeline
            gc.collect()

    doc.pages.sort(key=lambda p: p.number)
    return doc


def _markdown_of(res) -> str:
    """Extract markdown text from a PP-StructureV3 result across API variants."""
    try:
        md = res.markdown
        if isinstance(md, dict):
            return md.get("markdown_texts", "") or ""
        return str(md)
    except Exception:  # pragma: no cover — API drift guard
        return ""
