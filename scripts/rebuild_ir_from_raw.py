"""Rebuild ir_ocr.json from cached per-page raw PP-StructureV3 JSONs.

Lets an interrupted OCR run resume without re-OCR'ing completed pages:
  1. OCR only the missing pages:  ingest --mode ocr --pages 119-128
     (raw JSONs accumulate in work/<doc>/ocr_raw/)
  2. python scripts/rebuild_ir_from_raw.py work/<doc> [dpi]
     -> assembles work/<doc>/ir_ocr.json from ALL raw pages present.

Markdown per page is not stored in raw JSONs; the text emitter falls back to
block text automatically (same content, plainer formatting).

Run inside either container:
  docker run --rm -v "$PWD:/app" -w /app pii-redactor:nlp \
    python scripts/rebuild_ir_from_raw.py work/rhp
"""
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from pii_redactor.ingest.paddle_reader import _page_from_result  # noqa: E402
from pii_redactor.ir import DocumentIR  # noqa: E402


def main() -> None:
    workdir = Path(sys.argv[1])
    dpi = int(sys.argv[2]) if len(sys.argv) > 2 else 200
    raw_dir = workdir / "ocr_raw"

    files = sorted(raw_dir.glob("p*_res.json"))
    if not files:
        raise SystemExit(f"no raw pages in {raw_dir}")

    doc = DocumentIR(source_path=str(workdir), kind="pdf")
    for f in files:
        m = re.match(r"p0*(\d+)_res", f.stem)
        pno = int(m.group(1))
        raw = json.loads(f.read_text(encoding="utf-8"))
        root = raw.get("res", raw)
        width = float(root.get("width", 0) or 0)
        height = float(root.get("height", 0) or 0)
        doc.pages.append(_page_from_result(
            raw, pno, dpi, width, height, min_confidence=0.30))

    doc.pages.sort(key=lambda p: p.number)
    out = workdir / "ir_ocr.json"
    doc.save(out)
    print(f"rebuilt {out}: {len(doc.pages)} pages "
          f"({doc.pages[0].number}..{doc.pages[-1].number})")


if __name__ == "__main__":
    main()
