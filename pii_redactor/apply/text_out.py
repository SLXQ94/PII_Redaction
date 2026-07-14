"""Pass 2 (text): global search-and-replace of every mapped surface form.

The assembler payoff: detection only has to find each value ONCE anywhere in
the document (pass 1); pass 2 then replaces EVERY occurrence globally — the
'ctrl+F2 all instances' behavior — including occurrences the detector missed
in low-context spots (tables, headers). One compiled alternation, longest
surface first, whitespace-flexible, case-insensitive with case projection.
"""
from __future__ import annotations

import logging
import re

from ..ir import DocumentIR

log = logging.getLogger(__name__)

_WS = re.compile(r"\s+")


def _canon(s: str) -> str:
    return _WS.sub(" ", s).strip().casefold()


def build_replacer(pairs: list):
    """pairs: [(surface, fake, entity_type)] -> callable(text) -> text.

    Surfaces are matched case-insensitively with \\s+ between tokens (line
    wraps, double spaces survive OCR) and guarded boundaries so 'DIN 123'
    never matches inside a longer number/word.
    """
    lookup: dict = {}
    alternatives: list = []
    # longest first => alternation prefers the longest match at any position
    for surface, fake, etype in sorted(pairs, key=lambda p: -len(p[0])):
        key = _canon(surface)
        if key in lookup or not key:
            continue
        lookup[key] = (fake, etype)
        if surface.isdigit() and len(surface) >= 6:
            # long digit runs (DIN, Aadhaar, account nos) get split by OCR
            # and table cells ('0013507 0') — tolerate whitespace anywhere
            esc = r"\s*".join(re.escape(c) for c in surface)
            alternatives.append(rf"(?<!\d)(?:{esc})(?!\d)")
            continue
        esc = re.escape(surface)
        esc = re.sub(r"\\\s|\\ ", r"\\s+", esc)         # spaces -> \s+
        head = r"(?<![\w@])" if surface[0].isalnum() else ""
        tail = r"(?![\w@])" if surface[-1].isalnum() else ""
        alternatives.append(f"{head}(?:{esc}){tail}")

    if not alternatives:
        return lambda text: text, lookup

    pattern = re.compile("|".join(alternatives), re.IGNORECASE)

    def project_case(matched: str, fake: str) -> str:
        if matched.isupper() and any(c.isalpha() for c in matched):
            return fake.upper()
        return fake

    def replace(text: str) -> str:
        def _sub(m: re.Match) -> str:
            matched = m.group(0)
            entry = lookup.get(_canon(matched))
            if entry is None:                            # split digit runs
                entry = lookup.get(re.sub(r"\s", "", _canon(matched)))
            if entry is None:
                return matched                           # defensive
            return project_case(matched, entry[0])
        return pattern.sub(_sub, text)

    return replace, lookup


def emit_redacted_text(ir: DocumentIR, pairs: list) -> tuple:
    """Returns (redacted_markdown, redacted_plaintext)."""
    replace, _ = build_replacer(pairs)

    md_parts, txt_parts = [], []
    for page in ir.pages:
        header = f"\n\n<!-- page {page.number} -->\n"
        if page.markdown:
            md_parts.append(header + replace(page.markdown))
        page_txt = "\n".join(b.text for b in page.blocks if b.text)
        txt_parts.append(f"\n\n===== page {page.number} =====\n"
                         + replace(page_txt))
        if not page.markdown:
            md_parts.append(header + replace(page_txt))

    return "".join(md_parts).strip(), "".join(txt_parts).strip()
