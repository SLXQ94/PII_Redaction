"""Pipeline orchestration — the two-pass assembler flow.

  ingest   (ocr and/or native)  PDF/text -> DocumentIR JSON      [cached]
  analyze  (pass 1)             IRs -> detections -> mapping table
  apply    (pass 2)             mapping -> redacted .md/.txt/.pdf
  verify                        leak re-scan on redacted text

The OCR step runs in the `pii-redactor:ocr` image; everything else in
`pii-redactor:nlp` (dependency worlds are incompatible — see Dockerfile).
The IR JSON on disk is the contract between them.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

import yaml

from .ir import DocumentIR

log = logging.getLogger(__name__)

IR_OCR = "ir_ocr.json"
IR_NATIVE = "ir_native.json"


def load_policy(path: str | None) -> dict:
    default = Path(__file__).parent.parent / "config" / "policy.yaml"
    policy = yaml.safe_load(Path(path or default).read_text(encoding="utf-8"))
    secret = os.environ.get("PII_REDACTOR_SECRET")
    if secret:
        policy["mapping_secret"] = secret
    return policy


# ── ingest ───────────────────────────────────────────────────────────────
def cmd_ingest(input_path: str, workdir: str, mode: str, policy: dict,
               pages: list | None = None) -> None:
    wd = Path(workdir)
    wd.mkdir(parents=True, exist_ok=True)
    suffix = Path(input_path).suffix.lower()

    if suffix in (".txt", ".log", ".md"):
        from .ingest.text_reader import read
        read(input_path).save(wd / IR_NATIVE)
        log.info("text IR saved")
        return

    if mode in ("native", "both"):
        from .ingest.native_reader import read as read_native
        read_native(input_path).save(wd / IR_NATIVE)
        log.info("native IR saved -> %s", wd / IR_NATIVE)

    if mode in ("ocr", "both"):
        from .ingest.paddle_reader import read as read_ocr
        ocr_cfg = policy.get("ocr", {})
        ir = read_ocr(
            input_path,
            dpi=ocr_cfg.get("dpi", 200),
            min_confidence=ocr_cfg.get("min_confidence", 0.30),
            chunk_pages=ocr_cfg.get("chunk_pages", 24),
            raw_dir=str(wd / "ocr_raw"),
            pages=pages,
        )
        ir.save(wd / IR_OCR)
        log.info("OCR IR saved -> %s", wd / IR_OCR)


def _load_irs(workdir: str) -> list:
    irs = []
    for name in (IR_OCR, IR_NATIVE):
        p = Path(workdir) / name
        if p.exists():
            irs.append(DocumentIR.load(p))
    if not irs:
        raise SystemExit(f"no IR files in {workdir} — run `ingest` first")
    return irs


# ── analyze (pass 1) ─────────────────────────────────────────────────────
def cmd_analyze(workdir: str, policy: dict) -> None:
    from .detect.engine import analyze_document, build_analyzer, detections_to_json
    from .mapping.table import MappingTable

    irs = _load_irs(workdir)
    analyzer = build_analyzer(policy)
    all_dets = []
    for ir in irs:
        source = ir.pages[0].source if ir.pages else "?"
        log.info("analyzing IR (%s), %d pages", source, len(ir.pages))
        all_dets.extend(analyze_document(ir, policy, analyzer=analyzer))

    table = MappingTable(policy["mapping_secret"])
    table.build(all_dets)
    table.save(workdir)
    (Path(workdir) / "detections.json").write_text(
        json.dumps(detections_to_json(all_dets), ensure_ascii=False),
        encoding="utf-8")

    by_type: dict = {}
    for d in all_dets:
        by_type[d.entity_type] = by_type.get(d.entity_type, 0) + 1
    log.info("detections by type: %s", json.dumps(by_type, indent=1))


# ── apply (pass 2) ───────────────────────────────────────────────────────
def cmd_apply(input_path: str, workdir: str, outdir: str,
              make_pdf: bool = True) -> None:
    from .apply.text_out import emit_redacted_text

    wd, od = Path(workdir), Path(outdir)
    od.mkdir(parents=True, exist_ok=True)
    pairs = json.loads((wd / "replacements.json").read_text(encoding="utf-8"))

    irs = _load_irs(workdir)
    ir_primary = irs[0]                       # OCR IR preferred (markdown)
    md, txt = emit_redacted_text(ir_primary, pairs)
    stem = Path(input_path).stem.replace(" ", "_")
    (od / f"{stem}.redacted.md").write_text(md, encoding="utf-8")
    (od / f"{stem}.redacted.txt").write_text(txt, encoding="utf-8")
    log.info("redacted text/markdown written to %s", od)

    if make_pdf and Path(input_path).suffix.lower() == ".pdf":
        from .apply.pdf_out import emit_redacted_pdf
        ocr_ir = next((ir for ir in irs
                       if ir.pages and ir.pages[0].source == "ocr"), ir_primary)
        stats = emit_redacted_pdf(input_path,
                                  str(od / f"{stem}.redacted.pdf"),
                                  ocr_ir, pairs)
        (od / "pdf_stats.json").write_text(json.dumps(stats), encoding="utf-8")


# ── verify ───────────────────────────────────────────────────────────────
def cmd_verify(input_path: str, workdir: str, outdir: str,
               policy: dict) -> None:
    from .evaluate.leak_scan import scan

    stem = Path(input_path).stem.replace(" ", "_")
    redacted = (Path(outdir) / f"{stem}.redacted.txt").read_text(encoding="utf-8")
    report = scan(redacted, workdir, policy)
    out = Path(outdir) / "leak_report.json"
    out.write_text(json.dumps(report, indent=1, ensure_ascii=False),
                   encoding="utf-8")
    print(json.dumps({k: report[k] for k in
                      ("direct_leak_count", "residual_count",
                       "expected_fake_hits", "verdict")}, indent=1))
    if report["verdict"] != "PASS":
        raise SystemExit(1)
