#!/usr/bin/env bash
# End-to-end redaction of one document, chaining the two containers.
# Usage: scripts/redact.sh <input.pdf|txt> [workdir] [outdir] [ocr_pages]
set -euo pipefail

INPUT="${1:?usage: redact.sh <input> [workdir] [outdir] [pages]}"
WORKDIR="${2:-work/$(basename "${INPUT%.*}" | tr ' ' '_')}"
OUTDIR="${3:-output}"
PAGES="${4:-}"

REPO="$(cd "$(dirname "$0")/.." && pwd)"
INPUT_ABS="$(cd "$(dirname "$INPUT")" && pwd)/$(basename "$INPUT")"
INPUT_DIR="$(dirname "$INPUT_ABS")"
INPUT_NAME="$(basename "$INPUT_ABS")"

mkdir -p "$REPO/$WORKDIR" "$REPO/$OUTDIR"

run_ocr() {
  MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$REPO:/app" -v "$INPUT_DIR:/in:ro" \
    -v paddlex-cache:/root/.paddlex \
    pii-redactor:ocr python -m pii_redactor "$@"
}
run_nlp() {
  MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$REPO:/app" -v "$INPUT_DIR:/in:ro" \
    -v hf-cache:/root/.cache/huggingface \
    pii-redactor:nlp python -m pii_redactor "$@"
}

case "$INPUT_NAME" in
  *.pdf)
    echo "── ingest (native, fast) ──"
    run_nlp ingest --input "/in/$INPUT_NAME" --workdir "$WORKDIR" --mode native
    echo "── ingest (OCR — slow, cached in $WORKDIR) ──"
    if [ -f "$REPO/$WORKDIR/ir_ocr.json" ]; then
      echo "   ir_ocr.json exists — skipping OCR (delete it to re-run)"
    else
      run_ocr ingest --input "/in/$INPUT_NAME" --workdir "$WORKDIR" --mode ocr \
        ${PAGES:+--pages "$PAGES"}
    fi
    ;;
  *)
    run_nlp ingest --input "/in/$INPUT_NAME" --workdir "$WORKDIR" --mode native
    ;;
esac

echo "── analyze (pass 1: detect + mapping table) ──"
run_nlp analyze --workdir "$WORKDIR"

echo "── apply (pass 2: redacted text/markdown/PDF) ──"
run_nlp apply --input "/in/$INPUT_NAME" --workdir "$WORKDIR" --outdir "$OUTDIR"

echo "── verify (leak re-scan) ──"
run_nlp verify --input "/in/$INPUT_NAME" --workdir "$WORKDIR" --outdir "$OUTDIR"

echo "done → $OUTDIR/"
