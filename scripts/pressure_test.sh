#!/usr/bin/env bash
# Pressure-test the pipeline against external documents (different layouts,
# different PII mixes, image-only PDFs). Strategy per doc:
#   * text-native DRHPs (300+ pages)  -> native ingest only (OCR of 400 CPU
#     pages is pointless for a detection test; the RHP already proves OCR)
#   * image-only specimens (passport, aadhaar) -> OCR ingest (exercises the
#     scanned-ID path end to end)
#   * resume collection -> both
set -uo pipefail

REPO="$(cd "$(dirname "$0")/.." && pwd)"
CORPUS="$REPO/data/test_corpus"
RESULTS="$REPO/output/pressure"
mkdir -p "$RESULTS"

run_nlp() {
  MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$REPO:/app" -v "$CORPUS:/in:ro" \
    -v hf-cache:/root/.cache/huggingface \
    pii-redactor:nlp python -m pii_redactor "$@"
}
run_ocr() {
  MSYS_NO_PATHCONV=1 docker run --rm \
    -v "$REPO:/app" -v "$CORPUS:/in:ro" \
    -v paddlex-cache:/root/.paddlex \
    pii-redactor:ocr python -m pii_redactor "$@"
}

test_doc() {  # name, mode (native|ocr|both), extra pages arg
  local name="$1" mode="$2" pages="${3:-}"
  local wd="work/pressure_$name" out="output/pressure/$name"
  echo "════════ $name ($mode) ════════"
  if [ "$mode" = "native" ] || [ "$mode" = "both" ]; then
    run_nlp ingest --input "/in/$name.pdf" --workdir "$wd" --mode native || return 1
  fi
  if [ "$mode" = "ocr" ] || [ "$mode" = "both" ]; then
    run_ocr ingest --input "/in/$name.pdf" --workdir "$wd" --mode ocr \
      ${pages:+--pages "$pages"} || return 1
  fi
  run_nlp analyze --workdir "$wd" || return 1
  run_nlp apply --input "/in/$name.pdf" --workdir "$wd" --outdir "$out" || return 1
  run_nlp verify --input "/in/$name.pdf" --workdir "$wd" --outdir "$out"
  echo "→ $out/leak_report.json"
}

test_doc innovatiview_drhp native
test_doc aarvee_drhp       native
test_doc kartikey_drhp     native
test_doc uf_resume_examples both
test_doc passport_specimen ocr
test_doc aadhaar_specimen  ocr

echo "════════ SUMMARY ════════"
MSYS_NO_PATHCONV=1 docker run --rm -v "$RESULTS:/r:ro" pii-redactor:nlp python -c "
import json, pathlib
for f in sorted(pathlib.Path('/r').glob('*/leak_report.json')):
    r = json.loads(f.read_text())
    print(f\"{f.parent.name}: {r['verdict']} leaks={r['direct_leak_count']} \"
          f\"residual={r['residual_count']} fakes_seen={r['expected_fake_hits']}\")"
