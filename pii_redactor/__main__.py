"""CLI: python -m pii_redactor <command> ...

  ingest   --input doc.pdf --workdir wd --mode ocr|native|both [--pages 1-8]
  analyze  --workdir wd
  apply    --input doc.pdf --workdir wd --outdir out [--no-pdf]
  verify   --input doc.pdf --workdir wd --outdir out

OCR ingest requires the pii-redactor:ocr image; the rest run in :nlp.
"""
from __future__ import annotations

import argparse
import logging

from . import pipeline


def _parse_pages(spec: str | None):
    if not spec:
        return None
    pages = []
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            pages.extend(range(int(a), int(b) + 1))
        else:
            pages.append(int(part))
    return pages


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    ap = argparse.ArgumentParser(prog="pii_redactor")
    ap.add_argument("--policy", help="policy.yaml path (default: bundled)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("ingest")
    p.add_argument("--input", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--mode", choices=("ocr", "native", "both"),
                   default="native")
    p.add_argument("--pages", help="page subset, e.g. 1-8,128")

    p = sub.add_parser("analyze")
    p.add_argument("--workdir", required=True)

    p = sub.add_parser("apply")
    p.add_argument("--input", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--outdir", required=True)
    p.add_argument("--no-pdf", action="store_true")

    p = sub.add_parser("verify")
    p.add_argument("--input", required=True)
    p.add_argument("--workdir", required=True)
    p.add_argument("--outdir", required=True)

    args = ap.parse_args()
    policy = pipeline.load_policy(args.policy)

    if args.cmd == "ingest":
        pipeline.cmd_ingest(args.input, args.workdir, args.mode, policy,
                            pages=_parse_pages(args.pages))
    elif args.cmd == "analyze":
        pipeline.cmd_analyze(args.workdir, policy)
    elif args.cmd == "apply":
        pipeline.cmd_apply(args.input, args.workdir, args.outdir,
                           make_pdf=not args.no_pdf)
    elif args.cmd == "verify":
        pipeline.cmd_verify(args.input, args.workdir, args.outdir, policy)


if __name__ == "__main__":
    main()
