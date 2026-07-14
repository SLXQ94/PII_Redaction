# PII Redactor

Reads a document (a 128-page Red Herring Prospectus, a ticket log,
or any PDF/text source), detects personally identifiable information, and
produces a redacted version in which every PII value is replaced by a
**realistic, format-preserving fake** — consistently: the same real value maps
to the same fake everywhere, across the whole document and across runs.

```
Kushal Subbayya Hegde  ->  Aditya Nikhil Sinha        (every occurrence)
sarthak.malvadkar@kshinternational.com -> kabir.saxena@nexuslogistics.example
+91 20 4505 3237       ->  +91 94 9140 6993           (shape preserved)
NBWPS1951N             ->  JHQPA5520N                 (still a valid PAN shape)
U28129PN1979PLC141032  ->  U59473PN1979PLC152194      (state/year/class kept)
```

## Approach in one paragraph

A **two-pass "assembler" pipeline**. Pass 1 ingests the source into a unified
JSON intermediate representation (IR), runs a layered detector over every
block (checksum-validated regex recognizers + zero-shot GLiNER NER + spaCy,
via Microsoft Presidio), and builds a deterministic **mapping table** (the
"symbol table"): each discovered entity gets one HMAC-keyed fake. Pass 2
applies that table globally — every occurrence of every mapped value is
replaced in the text output, and physically removed from the PDF
(true redaction) with the fake stamped into the original bounding box. A
final **leak re-scan** runs the full detector over the redacted output and
fails the run if any original value survived.

## Why these tools (researched, not defaulted)

| Layer | Tool | Why |
|---|---|---|
| Extraction | **PaddleOCR PP-StructureV3** | Layout analysis + table structure + reading order + line bboxes. Naive text extraction mangles the RHP's tables (director DINs split across lines); and page 128 is a **scanned PAN card image** — invisible to any text-layer reader. We render pages at a known DPI and OCR the images, so pixel→point math is exact. |
| Detection | **Presidio** (Analyzer) | Plain-`str` in, offset spans out — feeds from any IR block and maps results back to bboxes. Recognizer registry = clean extension point. |
| NER | **GLiNER** (`urchade/gliner_multi_pii-v1`) | Zero-shot: we declare labels ("person", "organization", "address"). Best available recall on Indian names in noisy OCR text (benchmarked above spaCy/BERT-NER options), CPU-friendly, Apache-2.0. spaCy NER runs alongside; results union. |
| Validation | **Verhoeff** (Aadhaar), **Luhn** (cards), PAN/CIN/IFSC semantics, **libphonenumber** | Regex finds candidates; checksums decide. This is the precision backbone. |
| Redaction | **PyMuPDF** | The only Python library with *true* redaction: `apply_redactions` deletes text operators AND blanks image pixels (the PAN card). Overlay approaches (reportlab box-on-top) leave text extractable — the classic redaction failure. |
| Fakes | Curated deterministic generators | HMAC(secret, entity) seeds an RNG per entity — same fake across runs *and across documents*, no shared state, no Faker version drift. Fake IDs pass their own validators (Luhn/Verhoeff-valid, PAN holder-type preserved) so the redacted doc still behaves like a real one downstream. |

## Architecture

```
             ┌────────────────────── pii-redactor:ocr ──────────────────────┐
 PDF/image ─▶│ ingest (PaddleOCR PP-StructureV3, PyMuPDF-rendered @ known DPI)│─▶ ir_ocr.json
             └───────────────────────────────────────────────────────────────┘
             ┌────────────────────── pii-redactor:nlp ──────────────────────┐
 PDF/text ──▶│ ingest (native text layer / plain text)                       │─▶ ir_native.json
             │ analyze  = Presidio + GLiNER + validators ─▶ detections       │
             │            └─▶ MappingTable (symbol table, HMAC-keyed fakes)  │─▶ mapping.vault.json
             │ apply    = global replace (text/markdown)                     │─▶ *.redacted.txt/.md
             │            + true-redaction PDF rebuild (search_for/OCR bbox) │─▶ *.redacted.pdf
             │ verify   = leak re-scan of redacted output                    │─▶ leak_report.json
             └───────────────────────────────────────────────────────────────┘
```

Two Docker images because the two stacks have **irreconcilable dependency
pins** (paddlex requires `PyYAML==6.0.2`; presidio requires `pyyaml>=6.0.3`).
Isolating them along the pipeline's natural boundary is deliberate
architecture: the IR JSON on disk is the contract, and either side can be
swapped independently.

### Robustness / how it scales to new sources

* **New data source** (ticket-log CSV, email export, DOCX…) = one new reader
  in `pii_redactor/ingest/` producing the same IR. Nothing downstream changes.
* **New PII type** = one recognizer class (regex + optional validator +
  context words) + one line in `config/policy.yaml` (threshold + fake kind)
  + a generator in `mapping/fakes.py` if it needs a new fake shape.
* **New jurisdiction** = a recognizer pack (the Indian pack — PAN, Aadhaar,
  DIN, CIN, IFSC, PIN — is the template).
* **Corpus-scale consistency**: fakes are derived from HMAC(secret, value),
  so document #500 maps the same person to the same fake as document #1
  with zero shared state between workers.
* **Both text layers are read**: native PDF text (ground truth where present)
  AND OCR (catches image-embedded PII) — detections union into one table.
* OCR runs chunked (24 pages/process) to sidestep PaddleOCR's known CPU
  memory growth; per-page IR is cached so detection iteration never re-OCRs.

## The two-pass payoff (recall)

Detection only has to find each value **once, anywhere** in the document.
Pass 2 then replaces **every occurrence globally** (case-insensitive,
whitespace/line-wrap tolerant, word-boundary guarded) — including occurrences
in low-context spots the detector would miss (tables, headers, footers).
Consistency is what makes this possible: one entity, one fake, everywhere.

## ID-document pages (the page-128 PAN card, scanned Aadhaar, passports)

Scanned identity documents are the adversarial case: photos, signatures, QR
codes that *encode* the PII, MRZ lines, boxed handwritten digits OCR can't
always read. Defense in depth, all battle-tested on specimen Aadhaar/passport
scans:

* OCR text PII (PAN number, name, DOB…) → detected → faked in-place.
* **MRZ recognizer**: machine-readable-zone lines (`P<JPNHAMASAKI<<...`)
  are detected by their `<` filler and replaced with shape-preserving fakes.
* **Ink-without-text masking**: on image-dominant pages, any region that
  contains ink but no recognized text is blanked — photos, QR codes, stamps,
  and handwriting OCR failed to read. (Renders the page, grid-scans
  luminance, subtracts recognized-line cells.)
* **Risky-line masking**: lines that are low-confidence (cursive), lone
  tokens of a mapped person's name (signatures), display-sized vs the page's
  median line height (signature geometry), digit-heavy, pure boxed digits,
  or MRZ-shaped get masked outright — padded, because ink exceeds OCR boxes.
* **Mixed pages** (native text + embedded card scan): OCR lines *absent from
  the native text layer* are image-embedded by definition and get the same
  treatment — an ID card pasted into a text page doesn't escape.

## What is / isn't redacted (explicit policy — `config/policy.yaml`)

**Redacted:** person names, emails, phones, organizations (including the
issuer — reversible via the vault), URLs/domains, physical addresses, PIN
codes (in address context), PAN, Aadhaar, DIN, CIN, IFSC, SSN, credit cards,
IPs, dates of birth.

**Kept, by policy:** regulators & public bodies (SEBI, BSE, NSE, RBI, RoC…),
bare city/state names (geography stays readable; full street addresses are
still redacted as spans), ID-type *label* words (the string "PAN" is not a
PAN), order/ticket numbers, monetary amounts, share counts, and corporate
event dates (incorporation, board resolutions) — these aren't personal data,
and redacting them destroys document utility. All of it is config, not code.

## Determinism & reversibility

`HMAC(mapping_secret, entity_key)` seeds every fake. Change the secret
(`PII_REDACTOR_SECRET` env var) and the entire fake universe re-keys.
`mapping.vault.json` (real ↔ fake, **gitignored — never commit it**) enables
authorized reverse lookup and the "re-key one entity" workflow: because
mapping is consistent, changing one entity's fake is a single find-replace.

## Running it

```bash
# build once
docker build --target ocr -t pii-redactor:ocr .
docker build --target nlp -t pii-redactor:nlp .

# end-to-end on any document
scripts/redact.sh "path/to/Red Herring Prospectus.pdf"

# or stage by stage (OCR stage caches to work/<name>/ir_ocr.json)
docker run --rm -v "$PWD:/app" -v "$PWD/..:/in:ro" -v paddlex-cache:/root/.paddlex \
  pii-redactor:ocr python -m pii_redactor ingest --input /in/doc.pdf --workdir work/doc --mode ocr
docker run --rm -v "$PWD:/app" -v "$PWD/..:/in:ro" -v hf-cache:/root/.cache/huggingface \
  pii-redactor:nlp bash -c "
    python -m pii_redactor ingest  --input /in/doc.pdf --workdir work/doc --mode native &&
    python -m pii_redactor analyze --workdir work/doc &&
    python -m pii_redactor apply   --input /in/doc.pdf --workdir work/doc --outdir output &&
    python -m pii_redactor verify  --input /in/doc.pdf --workdir work/doc --outdir output"
```

Outputs land in `output/`: `*.redacted.txt`, `*.redacted.md`,
`*.redacted.pdf`, `leak_report.json`. Intermediate artifacts (IR JSON,
detections, vault) live in `work/<name>/`.

## Evaluation

Four layers, each producing artifacts you can inspect:

1. **Unit tests** (`tests/`, 32 passing): every validator and recognizer has
   positive AND negative fixtures — a share count must not be a credit card,
   an order number must not be a phone, a corporate date must not be a DOB,
   the canonical typo'd email (`rashhi.patil` → Rashi Patil) must
   link, a table-split DIN (`0013507` + `0`) must still be caught.
2. **Leak re-scan** (recall proof): the full detector re-runs over the
   redacted output; any surviving original (word-boundary matched, allowlist-
   aware) ⇒ `FAIL` (exit 1). Detections that are our own fakes are counted
   separately — fake values *should* look like PII; that's realism working.
3. **Visual render inspection** for scanned documents — the text-side scan
   can't see the pixel layer, so ID-document runs are verified by rendering
   original vs redacted pages side by side.
4. **External pressure tests** (documents the tool was never tuned on).

Current results (`output/*/leak_report.json`):

| Document | Type | Verdict | Notes |
|---|---|---|---|
| Synthetic ticket log | text | **PASS** (0 leaks) | all 14 PII types faked correctly |
| Specimen Aadhaar scan (4 pp) | image-only PDF | **PASS** (0 leaks) | names/phones faked; number, boxed DOB/PIN, photo, signatures masked |
| Specimen passport (2 pp) | mixed PDF | **PASS** (0 leaks) | MRZ lines faked shape-preservingly; embedded card content masked |
| Red Herring Prospectus (128 pp) | mixed PDF | *(run in progress)* | |

The specimen iteration was itself the evaluation working: the first passes
FAILED (mid-word spans defeating the replacer, MRZ unrecognized, boxed digits
invisible to OCR, signatures surviving) and each failure became an engine fix
plus, where possible, a regression test.

## Known tradeoffs / false-positive & false-negative notes

* **NER fragments multi-line addresses** — adjacent address spans are merged
  (gap ≤ 3 chars), but a fragment can still be typed as PERSON/ORG and get a
  differently-shaped fake. The PII is still removed; only the fake's *type*
  is off. Recall was prioritized over cosmetic type accuracy.
* **PAN has no public checksum** (the 10th-char algorithm is not published),
  so PAN validation is format + holder-type semantics only.
* **Single-token person names** below score 0.7 are dropped (precision
  guard) — a lone "Indu" in running text may survive unless the full name
  appears somewhere (it then gets caught by the global replace).
* **OCR misreads** can produce variants the mapping misses (e.g. `rn`→`m`).
  Mitigations: native-text union, fuzzy (edit-distance-1) email-to-person
  linking, leak re-scan to surface anything that slipped.
* **Company-name policy is aggressive by design** (user decision): even the
  issuer is redacted. Public bodies are allowlisted so the document stays
  interpretable; the allowlist is config.
* Bare 6-digit numbers are NOT treated as PIN codes (order-number safety);
  only the `City - 411 004` idiom and labeled PINs are.
