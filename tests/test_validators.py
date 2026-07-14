"""Validator unit tests — positive AND negative fixtures.

The negatives are the precision story: share counts must not be credit
cards, order numbers must not be phones, corporate dates must not be DOBs.
"""
import pytest

from pii_redactor.detect import validators as v


# ── Verhoeff / Aadhaar ───────────────────────────────────────────────────
def test_verhoeff_check_digit_roundtrip():
    body = "23456789012"[:11]
    check = v.verhoeff_check_digit(body)
    assert v.verhoeff_valid(body + check)


def test_verhoeff_rejects_transposition():
    body = "23456789012"[:11]
    good = body + v.verhoeff_check_digit(body)
    # swap two adjacent digits — Verhoeff must catch it
    swapped = good[0] + good[2] + good[1] + good[3:]
    assert not v.verhoeff_valid(swapped)


def test_aadhaar_format_rules():
    body = "29876543210"
    good = body + v.verhoeff_check_digit(body)
    assert v.aadhaar_valid(good)
    assert v.aadhaar_valid(f"{good[:4]} {good[4:8]} {good[8:]}")  # spaced
    assert not v.aadhaar_valid("1" + good[1:])   # first digit must be 2-9
    assert not v.aadhaar_valid("299999999999")   # bad checksum (almost surely)


# ── Luhn / credit cards ──────────────────────────────────────────────────
def test_luhn_known_valid():
    assert v.luhn_valid("4111111111111111")      # canonical Visa test number
    assert v.luhn_valid("5500005555555559")
    assert v.luhn_valid("4095-2609-9393-4932")


def test_luhn_rejects_random_16_digits():
    # a share count / order id that merely LOOKS like a card
    assert not v.luhn_valid("4111111111111112")
    assert not v.luhn_valid("1234567890123456")


def test_luhn_check_digit_generation():
    assert v.luhn_check_digit("411111111111111") == "1"


# ── PAN ──────────────────────────────────────────────────────────────────
def test_pan_valid_holder_types():
    assert v.pan_valid("NBWPS1951N")     # the specimen on RHP page 128
    assert v.pan_valid("ABCPC1234D")     # company
    assert not v.pan_valid("ABCXD1234E")  # X is not a holder type
    assert not v.pan_valid("ABC1234567")
    assert not v.pan_valid("nbwps1951n")  # lowercase not a PAN


# ── CIN ──────────────────────────────────────────────────────────────────
def test_cin_structure():
    assert v.cin_valid("U28129PN1979PLC141032")   # KSH's real CIN
    assert v.cin_valid("L12345DL2018PTC123456")
    assert not v.cin_valid("X28129PN1979PLC141032")  # bad listing char
    assert not v.cin_valid("U28129PN1479PLC141032")  # year 1479 < 1857
    assert not v.cin_valid("U28129PN1979PLC14103")   # 20 chars


# ── IFSC ─────────────────────────────────────────────────────────────────
def test_ifsc():
    assert v.ifsc_valid("SBIN0001234")
    assert v.ifsc_valid("HDFC0MG1234")   # alphanumeric branch
    assert not v.ifsc_valid("SBIN1001234")  # 5th char must be 0
    assert not v.ifsc_valid("SBI00012345")


# ── phones ───────────────────────────────────────────────────────────────
def test_phone_valid_indian():
    assert v.phone_valid("+91 20 4505 3237")     # Pune landline from the RHP
    assert v.phone_valid("+91 81081 14949")      # mobile from the RHP
    assert v.phone_valid("+91 22 4009 4400")


def test_phone_rejects_non_numbers():
    assert not v.phone_valid("1234567")          # too short / invalid
    assert not v.phone_valid("0000000000")
