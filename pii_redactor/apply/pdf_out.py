"""Pass 2 (PDF): true redaction + in-place fake text, via PyMuPDF.

For every mapped surface form:
  * pages with a native text layer  -> exact rects from page.search_for()
  * OCR-only content (scanned ID cards, image-embedded text) -> char-
    proportional sub-rects of the OCR line boxes, converted pixel->point
Then one apply_redactions(images=PDF_REDACT_IMAGE_PIXELS) per page physically
removes the original text operators AND blanks overlapping image pixels
(nothing recoverable), and insert_htmlbox stamps the fake into each box.

ID-document pages additionally get textless-region masking: any sizeable area
of an image-dominant page without recognized text (face photo, QR code,
signature, hologram) is blanked — a QR encoding the PAN would otherwise
defeat the text redaction.
"""
from __future__ import annotations

import html
import logging

import fitz  # PyMuPDF

from ..ir import DocumentIR

log = logging.getLogger(__name__)

_MASK_FILL = (0.85, 0.85, 0.85)
_TEXT_FILL = (1.0, 1.0, 1.0)


def _px_to_pt(page: fitz.Page, ir_w: float, ir_h: float,
              bbox: tuple) -> fitz.Rect:
    """OCR pixel rect -> PDF point rect (handles CropBox origin/rotation)."""
    M = page.rect.torect(fitz.IRect(0, 0, int(ir_w), int(ir_h)))
    return fitz.Rect(*bbox) * ~M


def _subrect_for_span(line_bbox: tuple, line_text: str,
                      start: int, end: int, pad: float = 2.0) -> tuple:
    """Char-proportional horizontal slice of a line bbox for text[start:end]."""
    x0, y0, x1, y1 = line_bbox
    n = max(len(line_text), 1)
    w = x1 - x0
    return (x0 + w * (start / n) - pad, y0 - pad,
            x0 + w * (end / n) + pad, y1 + pad)


def _compact(s: str) -> tuple:
    """Strip whitespace, returning (compact_string, index_map_to_original)."""
    out, idx = [], []
    for i, ch in enumerate(s):
        if not ch.isspace():
            out.append(ch)
            idx.append(i)
    return "".join(out).casefold(), idx


def _find_ocr_rects(page: fitz.Page, ir_page, surface: str) -> list:
    """Locate `surface` in the page's OCR lines; return PDF-point rects.
    Whitespace-insensitive: boxed ID digits OCR as '1 2 3 4...' while the
    mapped surface may read '1234 5678...' — both must locate. If a match
    covers most of a line, redact the whole line bbox (safer on skewed or
    widely-spaced content than a proportional slice)."""
    rects = []
    needle, _ = _compact(surface)
    if not needle:
        return rects
    for block in ir_page.blocks:
        for line in block.lines:
            if not line.bbox:
                continue
            hay, idx_map = _compact(line.text)
            pos = hay.find(needle)
            while pos != -1:
                start = idx_map[pos]
                end = idx_map[pos + len(needle) - 1] + 1
                if (end - start) >= 0.7 * len(line.text.strip()):
                    px = tuple(line.bbox)          # full line
                else:
                    px = _subrect_for_span(line.bbox, line.text, start, end)
                rects.append(_px_to_pt(page, ir_page.width, ir_page.height, px))
                pos = hay.find(needle, pos + 1)
    return rects


def _mask_inked_textless_regions(page: fitz.Page, ir_page,
                                 grid: int = 40,
                                 ink_threshold: int = 242,
                                 min_area_frac: float = 0.0006) -> list:
    """On image-dominant pages, blank every region that CONTAINS INK but has
    NO recognized text: photos, QR codes, signatures, stamps, and handwritten
    values OCR failed to read (unverifiable content cannot be trusted to stay).
    Renders the page once, grid-scans mean luminance per cell, subtracts cells
    overlapping OCR lines, merges the rest into rectangles."""
    pix = page.get_pixmap(dpi=72, colorspace=fitz.csGRAY)
    pw, ph = pix.width, pix.height
    samples = pix.samples
    cw, ch = pw / grid, ph / grid
    if cw <= 0 or ch <= 0:
        return []

    # cell ink detection: any sampled pixel darker than threshold
    inky = [[False] * grid for _ in range(grid)]
    for r in range(grid):
        for c in range(grid):
            y0, y1 = int(r * ch), min(int((r + 1) * ch), ph)
            x0, x1 = int(c * cw), min(int((c + 1) * cw), pw)
            for y in range(y0, y1, 2):
                row = y * pw
                if any(samples[row + x] < ink_threshold
                       for x in range(x0, x1, 2)):
                    inky[r][c] = True
                    break

    # subtract cells covered by recognized OCR lines (pixel space of ir_page)
    sx, sy = pw / max(ir_page.width, 1), ph / max(ir_page.height, 1)
    for b in ir_page.blocks:
        for l in b.lines:
            if not l.bbox:
                continue
            lx0, ly0, lx1, ly1 = l.bbox
            for r in range(int(ly0 * sy / ch), min(int(ly1 * sy / ch) + 1, grid)):
                for c in range(int(lx0 * sx / cw), min(int(lx1 * sx / cw) + 1, grid)):
                    if 0 <= r < grid and 0 <= c < grid:
                        inky[r][c] = False

    # merge remaining inky cells into row-run rectangles
    masks = []
    page_area = pw * ph
    for r in range(grid):
        c = 0
        while c < grid:
            if inky[r][c]:
                c0 = c
                while c < grid and inky[r][c]:
                    c += 1
                px = (c0 * cw / sx, r * ch / sy, c * cw / sx, (r + 1) * ch / sy)
                area_px = (c - c0) * cw * ch
                if area_px >= min_area_frac * page_area:
                    masks.append(_px_to_pt(page, ir_page.width,
                                           ir_page.height, px))
            else:
                c += 1
    return masks


def _risk_class(line, person_tokens: frozenset = frozenset(),
                median_height: float = 0.0) -> str:
    """ID-scan defense in depth. Returns:
      'handwriting' — low-confidence OCR, a lone token of a mapped person's
          name (signature ink: 'Mohan' when 'MOHAN KUMAR' is mapped), or a
          short line far TALLER than the page's median text (cursive ink
          scans display-sized: signatures, handwritten fields). Padded,
          unconditional masks — ink exceeds the OCR bbox.
      'machine'     — digit-heavy rows, pure digit/space rows (boxed form
          digits), MRZ-like lines. Masked unless a replacement already covers
          them.
      ''            — not risky."""
    text = line.text.strip()
    digits = sum(c.isdigit() for c in text)
    compact_len = max(len(text.replace(" ", "")), 1)
    if line.confidence < 0.75:
        return "handwriting"
    if (text.isalpha() and 3 <= len(text) <= 25
            and text.casefold() in person_tokens):
        return "handwriting"
    if (median_height and line.bbox and len(text.split()) <= 2
            and (line.bbox[3] - line.bbox[1]) > 2.0 * median_height):
        return "handwriting"
    if digits >= 6 and digits >= 0.5 * compact_len:
        return "machine"
    if digits >= 2 and all(c.isdigit() or c.isspace() for c in text):
        return "machine"
    if "<<<" in text:
        return "machine"
    return ""


def _mask_risky_lines(page: fitz.Page, ir_page, targets: list,
                      native_text: str = "",
                      person_tokens: frozenset = frozenset()) -> list:
    """Mask risky OCR lines. On image-dominant pages every line is in scope.
    On MIXED pages (native text + embedded card image), scope is the lines
    ABSENT from the native text layer — if OCR sees text the text layer
    doesn't have, that text is baked into an image (ID card, stamp, MRZ).
    Lines already covered by a replacement rect are left to the fake-stamping
    path."""
    masks = []
    native_compact = _compact(native_text)[0] if native_text else ""
    heights = sorted(l.bbox[3] - l.bbox[1] for b in ir_page.blocks
                     for l in b.lines if l.bbox)
    median_height = heights[len(heights) // 2] if heights else 0.0

    for block in ir_page.blocks:
        for line in block.lines:
            if not line.bbox:
                continue
            risk = _risk_class(line, person_tokens, median_height)
            if not risk:
                continue
            if native_compact:
                line_compact = _compact(line.text)[0]
                if line_compact and line_compact in native_compact:
                    continue                    # lives in the text layer
            bbox = line.bbox
            if risk == "handwriting":           # ink exceeds the OCR bbox
                pad = 0.6 * (bbox[3] - bbox[1])
                bbox = (bbox[0] - pad, bbox[1] - pad,
                        bbox[2] + pad, bbox[3] + pad)
            rect = _px_to_pt(page, ir_page.width, ir_page.height, bbox)
            if risk == "handwriting" or not any(
                    _mostly_covered(rect, r) for r, _ in targets):
                masks.append(rect)
    return masks


def _mostly_covered(rect: fitz.Rect, other: fitz.Rect,
                    threshold: float = 0.5) -> bool:
    """True when `other` covers most of `rect` — merely touching a nearby
    replacement box must not suppress a mask."""
    inter = fitz.Rect(rect) & other
    if inter.is_empty or rect.get_area() == 0:
        return False
    return inter.get_area() / rect.get_area() >= threshold


def emit_redacted_pdf(src_path: str, out_path: str, ir: DocumentIR,
                      pairs: list, native_char_threshold: int = 50) -> dict:
    """Produce the redacted PDF. Returns per-page stats."""
    ir_by_number = {p.number: p for p in ir.pages}
    stats = {"text_redactions": 0, "image_masks": 0, "pages": 0}
    person_tokens = frozenset(
        tok.casefold() for surface, _fake, etype in pairs
        if etype == "PERSON" for tok in surface.split() if len(tok) >= 3)

    with fitz.open(src_path) as doc:
        for pno, page in enumerate(doc, start=1):
            ir_page = ir_by_number.get(pno)
            native_text = page.get_text("text")
            has_native = len(native_text.strip()) >= native_char_threshold
            page_canon = " ".join(native_text.split()).casefold()

            targets: list = []  # (rect, fake or None-for-mask)

            for surface, fake, _etype in pairs:
                canon = " ".join(surface.split()).casefold()
                rects: list = []
                if has_native and canon in page_canon:
                    rects = page.search_for(surface)
                if not rects and ir_page is not None:
                    # OCR fallback also covers values the native layer holds
                    # only in mangled form (table-split digits etc.)
                    rects = _find_ocr_rects(page, ir_page, surface)
                for rect in rects:
                    targets.append((rect, fake))

            mask_rects = []
            if ir_page is not None:
                if not has_native:
                    mask_rects = _mask_inked_textless_regions(page, ir_page)
                    mask_rects += _mask_risky_lines(
                        page, ir_page, targets, person_tokens=person_tokens)
                else:
                    # mixed page: embedded scans (ID cards) are still risky
                    mask_rects = _mask_risky_lines(
                        page, ir_page, targets, native_text=native_text,
                        person_tokens=person_tokens)

            if not targets and not mask_rects:
                continue

            for rect, _fake in targets:
                if not rect.is_empty:
                    page.add_redact_annot(rect, fill=_TEXT_FILL,
                                          cross_out=False)
            for rect in mask_rects:
                if not rect.is_empty:
                    page.add_redact_annot(rect, fill=_MASK_FILL,
                                          cross_out=False)

            page.apply_redactions(images=fitz.PDF_REDACT_IMAGE_PIXELS)

            for rect, fake in targets:
                if rect.is_empty or not fake:
                    continue
                fs = max(6, min(11, int(rect.height * 0.62)))
                page.insert_htmlbox(
                    rect,
                    f'<span style="font-family:sans-serif;'
                    f'font-size:{fs}px;color:#111">{html.escape(fake)}</span>',
                    scale_low=0)

            stats["text_redactions"] += len(targets)
            stats["image_masks"] += len(mask_rects)
            stats["pages"] += 1
            if pno % 16 == 0:
                log.info("pdf pass 2: page %d done", pno)

        doc.save(out_path, garbage=4, deflate=True)
    log.info("redacted PDF written: %s (%s)", out_path, stats)
    return stats
