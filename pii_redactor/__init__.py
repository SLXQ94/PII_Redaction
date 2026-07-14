"""PII Redaction Tool.

Two-pass ("assembler") pipeline:
  Pass 1  ingest -> detect -> build deterministic mapping table (symbol table)
  Pass 2  validate -> apply replacements globally (text + true-redaction PDF)

Layers (each swappable independently — see README):
  ingest/   readers per source format -> unified DocumentIR (JSON)
  detect/   Presidio engine: pattern recognizers + checksums + GLiNER NER
  mapping/  entity resolution + HMAC-keyed deterministic Faker fakes
  apply/    redacted markdown/text emitter + PyMuPDF true-redaction PDF
"""

__version__ = "0.1.0"
