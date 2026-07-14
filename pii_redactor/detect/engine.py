"""Detection engine — assembles the Presidio AnalyzerEngine and runs pass 1.

Recall strategy (layered, union'd):
  * Presidio defaults: email, phone (IN/US/GB via libphonenumber), credit
    card (Luhn), IP, US-SSN, URL, spaCy NER
  * Custom Indian recognizers with checksum/semantic validators
  * GLiNER zero-shot NER (urchade/gliner_multi_pii-v1) — the heavy lifter for
    Indian PERSON/ORG/address names; degrades gracefully if unavailable
Precision strategy: per-type thresholds (policy.yaml), allowlist filtering,
overlap-merge keeping the highest-scoring span.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, asdict

from ..ir import DocumentIR
from .recognizers import ALL_CUSTOM

log = logging.getLogger(__name__)


@dataclass
class Detection:
    page: int
    block_idx: int
    start: int
    end: int
    entity_type: str
    score: float
    text: str


def build_analyzer(policy: dict, use_gliner: bool = True):
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider
    from presidio_analyzer.predefined_recognizers import PhoneRecognizer

    nlp_engine = NlpEngineProvider(nlp_configuration={
        "nlp_engine_name": "spacy",
        "models": [{"lang_code": "en", "model_name": "en_core_web_sm"}],
        "ner_model_configuration": {
            "labels_to_ignore": [
                "CARDINAL", "ORDINAL", "QUANTITY", "MONEY", "PERCENT",
                "LAW", "FAC", "PRODUCT", "EVENT", "LANGUAGE", "TIME",
                "WORK_OF_ART",
            ],
        },
    }).create_engine()

    analyzer = AnalyzerEngine(nlp_engine=nlp_engine,
                              supported_languages=["en"])

    # phone: default recognizer only knows some regions — replace with ours
    try:
        analyzer.registry.remove_recognizer("PhoneRecognizer")
    except Exception:
        pass
    analyzer.registry.add_recognizer(
        PhoneRecognizer(supported_regions=("IN", "US", "GB")))

    for cls in ALL_CUSTOM:
        analyzer.registry.add_recognizer(cls())

    if use_gliner:
        try:
            from presidio_analyzer.predefined_recognizers import GLiNERRecognizer
            gliner = GLiNERRecognizer(
                model_name="urchade/gliner_multi_pii-v1",
                entity_mapping={
                    "person": "PERSON", "name": "PERSON",
                    "organization": "ORGANIZATION", "company": "ORGANIZATION",
                    "address": "ADDRESS", "location": "LOCATION",
                    "email": "EMAIL_ADDRESS", "phone number": "PHONE_NUMBER",
                    "date of birth": "DATE_OF_BIRTH",
                },
                flat_ner=False,
                multi_label=True,
                map_location="cpu",
            )
            analyzer.registry.add_recognizer(gliner)
            log.info("GLiNER recognizer active")
        except Exception as exc:  # pragma: no cover
            log.warning("GLiNER unavailable (%s) — spaCy+patterns only", exc)

    return analyzer


# NER models tag form-label phrases as people ('Checklist for Certifier',
# 'MP/ MLA/ MLC/ Muncipal Councilor'). Real names don't carry punctuation,
# English function words, or 4+ tokens.
_PERSON_FORBIDDEN_CHARS = set("/•;:|()<>[]{}=&%")
_PERSON_STOPWORDS = {"of", "the", "for", "and", "or", "head", "name",
                     "details", "signature", "checklist", "certifier"}


def _plausible_person(value: str, score: float) -> bool:
    tokens = value.split()
    if len(tokens) == 1 and score < 0.7:
        return False                    # lone generic token
    if len(tokens) > 3:
        return False
    if any(c in _PERSON_FORBIDDEN_CHARS for c in value):
        return False
    if any(t.casefold().strip(".,'") in _PERSON_STOPWORDS for t in tokens):
        return False
    return True


def _allowlisted(text: str, policy: dict) -> bool:
    t = text.strip().strip(".,;:/-()").casefold()
    for term in policy.get("allowlist", []):
        if t == term.casefold():
            return True
    for pat in policy.get("allowlist_patterns", []):
        if re.fullmatch(pat, t, re.IGNORECASE):
            return True
    return False


# Validated/structural types outrank NER guesses on overlapping spans —
# 'SBIN0001234' is an IFSC even if a NER model thinks it's a name.
_STRUCTURED = {
    "IN_PAN", "IN_AADHAAR", "IN_DIN", "IN_CIN", "IN_IFSC", "IN_PIN_CODE",
    "US_SSN", "CREDIT_CARD", "IP_ADDRESS", "EMAIL_ADDRESS", "PHONE_NUMBER",
    "URL", "DATE_OF_BIRTH",
}

# Numeric ID types must actually CONTAIN their digits — NER models (GLiNER)
# sometimes label phrases like 'Aadhaar Number' as the ID type itself.
_MIN_DIGITS = {
    "IN_AADHAAR": 12, "CREDIT_CARD": 13, "PHONE_NUMBER": 8, "US_SSN": 9,
    "IN_DIN": 8, "IN_PIN_CODE": 6, "DATE_OF_BIRTH": 4,
}


def _enough_digits(entity_type: str, value: str) -> bool:
    need = _MIN_DIGITS.get(entity_type, 0)
    return sum(c.isdigit() for c in value) >= need


def _rank(d) -> tuple:
    return (1 if d.entity_type in _STRUCTURED else 0, d.score,
            d.end - d.start)


def _merge_overlaps(dets: list) -> list:
    """Among overlapping detections keep: structured type > score > length."""
    dets = sorted(dets, key=lambda d: (d.start, -(d.end - d.start), -d.score))
    out = []
    for d in dets:
        if out and d.start < out[-1].end:            # overlap
            if _rank(d) > _rank(out[-1]):
                out[-1] = d
            continue
        out.append(d)
    return out


def _same_class(a: str, b: str) -> bool:
    """Same character class: letter-letter or digit-digit. Snapping must not
    glue OCR run-ons like '9012FullName' (digit->letter) into one span."""
    return (a.isalpha() and b.isalpha()) or (a.isdigit() and b.isdigit())


def _snap_to_word_boundaries(d, text: str) -> None:
    """Expand a span so it never starts/ends mid-word ('AR OXFORD LIBRARY'
    inside 'NEAR OXFORD LIBRARY' becomes the full landmark) — mid-word spans
    defeat the word-boundary-guarded replacer in pass 2."""
    while d.start > 0 and _same_class(text[d.start - 1], text[d.start]):
        d.start -= 1
    while d.end < len(text) and _same_class(text[d.end - 1], text[d.end]):
        d.end += 1


def _merge_adjacent_addresses(dets: list, max_gap: int = 3) -> list:
    """Chain address/location fragments the NER split ('12 Buena Monte,' +
    'Pashan, Pune - 411 008') into one span so ONE fake replaces the whole."""
    addr = {"ADDRESS", "LOCATION"}
    out: list = []
    for d in sorted(dets, key=lambda x: x.start):
        if (out and d.entity_type in addr and out[-1].entity_type in addr
                and d.start - out[-1].end <= max_gap):
            prev = out[-1]
            prev.end = max(prev.end, d.end)
            prev.score = max(prev.score, d.score)
            continue
        out.append(d)
    return out


def analyze_document(ir: DocumentIR, policy: dict,
                     analyzer=None) -> list:
    """Pass 1 detection over every IR block. Returns list[Detection]."""
    analyzer = analyzer or build_analyzer(policy)
    entities_cfg = policy["entities"]
    wanted = list(entities_cfg.keys())

    detections: list[Detection] = []
    n_blocks = sum(len(p.blocks) for p in ir.pages)
    done = 0
    for page in ir.pages:
        for bi, block in enumerate(page.blocks):
            done += 1
            text = block.text
            if not text or len(text) < 3:
                continue
            try:
                results = analyzer.analyze(text=text, language="en",
                                           entities=wanted)
            except Exception as exc:  # pragma: no cover
                log.error("analyze failed p%s b%s: %s", page.number, bi, exc)
                continue
            block_dets = []
            for r in results:
                cfg = entities_cfg.get(r.entity_type)
                if cfg is None or r.score < cfg["threshold"]:
                    continue
                value = text[r.start:r.end]
                if _allowlisted(value, policy):
                    continue
                if not _enough_digits(r.entity_type, value):
                    continue
                if r.entity_type == "PERSON" and not _plausible_person(
                        value, r.score):
                    continue
                block_dets.append(Detection(
                    page=page.number, block_idx=bi, start=r.start, end=r.end,
                    entity_type=r.entity_type, score=round(r.score, 3),
                    text=value))
            block_dets = _merge_adjacent_addresses(_merge_overlaps(block_dets))
            for d in block_dets:
                _snap_to_word_boundaries(d, text)    # no mid-word spans
                d.text = text[d.start:d.end]
            detections.extend(
                d for d in block_dets if len(d.text.strip()) >= 5
                or d.entity_type in ("PERSON",))     # short names allowed
        if done % 200 == 0:
            log.info("analyzed %d/%d blocks (%d detections)",
                     done, n_blocks, len(detections))

    log.info("pass-1 complete: %d detections across %d blocks",
             len(detections), n_blocks)
    return detections


def detections_to_json(detections: list) -> list:
    return [asdict(d) for d in detections]
