"""Custom Presidio recognizers — Indian identifiers + contextual DOB.

Design: every structured ID = weak-scored regex candidate + hard validator
(validate_result: True -> score 1.0, False -> dropped, None -> base score)
+ context words that boost borderline scores. Extending to a new PII type
means adding one class here + one policy.yaml entry.
"""
from __future__ import annotations

import datetime
import re
from typing import Optional

from presidio_analyzer import (EntityRecognizer, Pattern, PatternRecognizer,
                               RecognizerResult)

from . import validators


# ── India: PAN ───────────────────────────────────────────────────────────
class InPanRecognizer(PatternRecognizer):
    PATTERNS = [Pattern("pan", r"\b[A-Z]{5}[0-9]{4}[A-Z]\b", 0.4)]
    CONTEXT = ["pan", "permanent account number", "income tax"]

    def __init__(self):
        super().__init__(supported_entity="IN_PAN",
                         patterns=self.PATTERNS, context=self.CONTEXT)

    def validate_result(self, pattern_text: str) -> Optional[bool]:
        # semantic check only (no public checksum): 4th char = holder type
        return True if validators.pan_valid(pattern_text) else False


# ── India: Aadhaar (Verhoeff) ────────────────────────────────────────────
class InAadhaarRecognizer(PatternRecognizer):
    PATTERNS = [
        Pattern("aadhaar", r"\b[2-9][0-9]{3}[ -]?[0-9]{4}[ -]?[0-9]{4}\b", 0.3),
        # boxed-form digits on ID cards/forms OCR with arbitrary spacing and
        # specimen numbers may fail Verhoeff — rely on context boost to pass
        Pattern("aadhaar-loose", r"\b\d(?:\s?\d){11}\b", 0.2),
    ]
    CONTEXT = ["aadhaar", "aadhar", "uid", "uidai", "enrolment"]

    def __init__(self):
        super().__init__(supported_entity="IN_AADHAAR",
                         patterns=self.PATTERNS, context=self.CONTEXT)

    def validate_result(self, pattern_text: str) -> Optional[bool]:
        # checksum pass -> certain; checksum fail -> keep the weak base score
        # (a LABELED but invalid specimen still deserves redaction; context
        # boosting lifts it over the threshold only near 'aadhaar' words)
        return True if validators.aadhaar_valid(pattern_text) else None


# ── India: DIN (8 digits, context-gated: bare 8-digit runs are everywhere) ─
class InDinRecognizer(EntityRecognizer):
    """DIN has no checksum, so an 8-digit run is only a DIN when the word
    'DIN' (or equivalent) appears nearby. Handles OCR-split digits
    ('0013507 0') by allowing single internal spaces."""

    _CANDIDATE = re.compile(r"\b\d{7,8}(?:\s\d{1,2})?\b")
    _TRIGGER = re.compile(r"\bDIN\b|director identification", re.IGNORECASE)

    def __init__(self):
        super().__init__(supported_entities=["IN_DIN"], name="InDinRecognizer")

    def load(self):
        pass

    def analyze(self, text, entities, nlp_artifacts=None):
        results = []
        if not self._TRIGGER.search(text):
            return results
        for m in self._CANDIDATE.finditer(text):
            digits = re.sub(r"\s", "", m.group())
            if len(digits) != 8:
                continue
            # require trigger word within a 200-char window of the match
            lo = max(0, m.start() - 200)
            if not self._TRIGGER.search(text[lo:m.end() + 40]):
                continue
            results.append(RecognizerResult(
                entity_type="IN_DIN", start=m.start(), end=m.end(), score=0.85))
        return results


# ── India: CIN ───────────────────────────────────────────────────────────
class InCinRecognizer(PatternRecognizer):
    PATTERNS = [Pattern(
        "cin", r"\b[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}\b", 0.5)]
    CONTEXT = ["cin", "corporate identity number", "registration"]

    def __init__(self):
        super().__init__(supported_entity="IN_CIN",
                         patterns=self.PATTERNS, context=self.CONTEXT)

    def validate_result(self, pattern_text: str) -> Optional[bool]:
        return True if validators.cin_valid(pattern_text) else False


# ── India: IFSC ──────────────────────────────────────────────────────────
class InIfscRecognizer(PatternRecognizer):
    # base 0.45: the shape (4 letters + '0' + 6 alnum) is specific enough to
    # clear the policy threshold alone; context still boosts borderline hits
    PATTERNS = [Pattern("ifsc", r"\b[A-Z]{4}0[A-Z0-9]{6}\b", 0.45)]
    CONTEXT = ["ifsc", "branch", "bank", "rtgs", "neft", "refund", "account"]

    def __init__(self):
        super().__init__(supported_entity="IN_IFSC",
                         patterns=self.PATTERNS, context=self.CONTEXT)

    def validate_result(self, pattern_text: str) -> Optional[bool]:
        # format-only; context gates precision (regex alone matches words
        # like 'ABCD012345' tokens) — return None to keep base score,
        # letting context boosting decide.
        return None if validators.ifsc_valid(pattern_text) else False


# ── India: PIN code (6 digits, context-gated) ────────────────────────────
class InPinCodeRecognizer(PatternRecognizer):
    """Only meaningful inside an address ('Pune - 411 004'); a bare 6-digit
    number is usually NOT a PIN. Pattern requires the ' - ' address idiom or
    an explicit PIN/pincode trigger via context."""
    PATTERNS = [
        Pattern("pin-after-dash", r"(?<=- )[1-9][0-9]{2} ?[0-9]{3}\b", 0.7),
        # 0.25 + 0.35 context boost = 0.6 -> labeled PINs clear the threshold;
        # bare 6-digit numbers in prose (no context) stay filtered out
        Pattern("pin-labeled", r"\b[1-9][0-9]{2} ?[0-9]{3}\b", 0.25),
    ]
    CONTEXT = ["pin", "pincode", "pin code", "post", "address"]

    def __init__(self):
        super().__init__(supported_entity="IN_PIN_CODE",
                         patterns=self.PATTERNS, context=self.CONTEXT)


# ── DOB: context-gated date (personal dates only, not corporate events) ─
class DobRecognizer(EntityRecognizer):
    _CTX = re.compile(
        r"(?i)\b(d\.?o\.?b\.?|date\s+of\s+birth|born(?:\s+on)?|birth\s*date|"
        r"जन्म)\b")
    _DATE = re.compile(
        r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}"
        r"|\d{4}[/\-.]\d{1,2}[/\-.]\d{1,2}"
        r"|\d{1,2}\s+[A-Za-z]{3,9}\.?,?\s+\d{4}"
        r"|[A-Za-z]{3,9}\.?\s+\d{1,2},?\s+\d{4}"
        r"|\d{2}\s+\d{2}\s+\d{4})")          # boxed form digits: 01 01 1990

    def __init__(self):
        super().__init__(supported_entities=["DATE_OF_BIRTH"],
                         name="DobRecognizer")

    def load(self):
        pass

    def analyze(self, text, entities, nlp_artifacts=None):
        import dateparser
        results = []
        for m in self._CTX.finditer(text):
            window = text[m.end():m.end() + 60]
            dm = self._DATE.search(window)
            if not dm:
                continue
            dt = dateparser.parse(dm.group(1),
                                  settings={"DATE_ORDER": "DMY"})
            if not dt:
                continue
            age = (datetime.date.today() - dt.date()).days / 365.25
            if not (0 <= age <= 120):
                continue
            start = m.end() + dm.start(1)
            results.append(RecognizerResult(
                entity_type="DATE_OF_BIRTH", start=start,
                end=start + len(dm.group(1)), score=0.9))
        return results


# ── Passport MRZ lines (machine-readable zone) ──────────────────────────
class MrzRecognizer(EntityRecognizer):
    """MRZ lines encode passport number, nationality, DOB, sex and name.
    The '<' filler never occurs in prose, making detection near-certain."""

    _LINE = re.compile(r"\b[A-Z0-9<]{18,44}\b")

    def __init__(self):
        super().__init__(supported_entities=["MRZ"], name="MrzRecognizer")

    def load(self):
        pass

    def analyze(self, text, entities, nlp_artifacts=None):
        results = []
        for m in self._LINE.finditer(text):
            s = m.group()
            digits = sum(c.isdigit() for c in s)
            if s.count("<") >= 3 and (digits >= 6 or s[:2].rstrip("<").isalpha()):
                results.append(RecognizerResult(
                    entity_type="MRZ", start=m.start(), end=m.end(),
                    score=0.85))
        return results


ALL_CUSTOM = [InPanRecognizer, InAadhaarRecognizer, InDinRecognizer,
              InCinRecognizer, InIfscRecognizer, InPinCodeRecognizer,
              DobRecognizer, MrzRecognizer]
