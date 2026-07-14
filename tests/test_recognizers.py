"""Recognizer behavior tests (no NER model needed — pattern paths only)."""
from pii_redactor.detect.recognizers import (DobRecognizer, InCinRecognizer,
                                             InDinRecognizer,
                                             InPanRecognizer,
                                             InPinCodeRecognizer)


def _texts(rec, text, entity):
    results = rec.analyze(text, [entity], nlp_artifacts=None)
    return [(text[r.start:r.end], r.score) for r in results]


# ── DIN: context-gated 8 digits ──────────────────────────────────────────
def test_din_requires_context():
    rec = InDinRecognizer()
    hits = _texts(rec, "Name Designation DIN Address ... 00135070", "IN_DIN")
    assert any("00135070" in h[0] for h in hits)
    # bare 8-digit number with NO 'DIN' nearby must NOT fire
    assert not _texts(rec, "The order number is 00135070 for delivery", "IN_DIN")


def test_din_ocr_split_digits():
    rec = InDinRecognizer()
    hits = _texts(rec, "DIN 0013507 0 resident of Pune", "IN_DIN")
    assert any(h[0].replace(" ", "") == "00135070" for h in hits)


# ── PAN pattern + validation ─────────────────────────────────────────────
def test_pan_recognizer():
    rec = InPanRecognizer()
    hits = _texts(rec, "Permanent Account Number Card NBWPS1951N", "IN_PAN")
    assert [h[0] for h in hits] == ["NBWPS1951N"]
    # invalid holder-type char (4th char X) is dropped by validate_result
    assert not _texts(rec, "code ABCXD1234E here", "IN_PAN")


# ── CIN ──────────────────────────────────────────────────────────────────
def test_cin_recognizer():
    rec = InCinRecognizer()
    hits = _texts(rec, "CIN: U28129PN1979PLC141032 dated 1979", "IN_CIN")
    assert [h[0] for h in hits] == ["U28129PN1979PLC141032"]


# ── PIN code: address idiom only ─────────────────────────────────────────
def test_pincode_dash_idiom_scores_high():
    rec = InPinCodeRecognizer()
    hits = _texts(rec, "Pune - 411 004 Maharashtra, India", "IN_PIN_CODE")
    assert any(h[0].strip() == "411 004" and h[1] >= 0.5 for h in hits)


def test_bare_six_digits_scores_low():
    rec = InPinCodeRecognizer()
    hits = _texts(rec, "invoice total was 411004 rupees", "IN_PIN_CODE")
    assert all(h[1] < 0.5 for h in hits)   # policy threshold 0.6 filters these


# ── DOB: context-gated, corporate dates ignored ──────────────────────────
def test_dob_with_context():
    rec = DobRecognizer()
    hits = _texts(rec, "Date of Birth 06/05/2000 Signature", "DATE_OF_BIRTH")
    assert [h[0] for h in hits] == ["06/05/2000"]


def test_corporate_date_not_dob():
    rec = DobRecognizer()
    text = "certificate of incorporation dated July 30, 1979, issued by RoC"
    assert not _texts(rec, text, "DATE_OF_BIRTH")


# ── MRZ ──────────────────────────────────────────────────────────────────
def test_mrz_lines_detected():
    from pii_redactor.detect.recognizers import MrzRecognizer
    rec = MrzRecognizer()
    line1 = "P<JPNHAMASAKI<<AYUMI<<<<<<<<<<<<<<<<<<<<"
    line2 = "TR12345672JPN8407057F37152361<<<<<<<<<<<<<<08"
    assert _texts(rec, f"MRZ: {line1}", "MRZ")
    assert _texts(rec, f"code {line2} end", "MRZ")
    # prose with uppercase words must not fire
    assert not _texts(rec, "THE COMPANIES ACT 2013 SECTION 32", "MRZ")


def test_mrz_fake_preserves_shape():
    from pii_redactor.mapping.fakes import generate
    original = "TR12345672JPN8407057F37152361<<<<<<<<<<<<<<08"
    fake = generate("s", "id", "k", "mrz", original)
    assert len(fake) == len(original)
    assert fake != original
    assert all((a == "<") == (b == "<") for a, b in zip(original, fake))
    assert all(a.isdigit() == b.isdigit() for a, b in zip(original, fake))
