"""Checksum / semantic validators — the precision backbone.

Regex finds candidates; these algorithms decide. Sources verified:
  * Verhoeff tables & steps — Aadhaar's official checksum scheme
  * Luhn — payment card check digit
  * PAN positional semantics — 4th char = holder type (set ABCFGHLJPT)
  * phonenumbers (libphonenumber) — phone validity per region
"""
from __future__ import annotations

import re

# ── Verhoeff (Aadhaar) ───────────────────────────────────────────────────
_D = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 2, 3, 4, 0, 6, 7, 8, 9, 5],
    [2, 3, 4, 0, 1, 7, 8, 9, 5, 6],
    [3, 4, 0, 1, 2, 8, 9, 5, 6, 7],
    [4, 0, 1, 2, 3, 9, 5, 6, 7, 8],
    [5, 9, 8, 7, 6, 0, 4, 3, 2, 1],
    [6, 5, 9, 8, 7, 1, 0, 4, 3, 2],
    [7, 6, 5, 9, 8, 2, 1, 0, 4, 3],
    [8, 7, 6, 5, 9, 3, 2, 1, 0, 4],
    [9, 8, 7, 6, 5, 4, 3, 2, 1, 0],
]
_P = [
    [0, 1, 2, 3, 4, 5, 6, 7, 8, 9],
    [1, 5, 7, 6, 2, 8, 3, 0, 9, 4],
    [5, 8, 0, 3, 7, 9, 6, 1, 4, 2],
    [8, 9, 1, 6, 0, 4, 3, 5, 2, 7],
    [9, 4, 5, 3, 1, 2, 6, 8, 7, 0],
    [4, 2, 8, 6, 5, 7, 3, 9, 0, 1],
    [2, 7, 9, 3, 8, 0, 6, 4, 1, 5],
    [7, 0, 4, 6, 9, 1, 3, 2, 5, 8],
]
_INV = [0, 4, 3, 2, 1, 5, 6, 7, 8, 9]


def verhoeff_valid(digits: str) -> bool:
    """True iff the full number (check digit included) passes Verhoeff."""
    c = 0
    for i, ch in enumerate(reversed(digits)):
        c = _D[c][_P[i % 8][int(ch)]]
    return c == 0


def verhoeff_check_digit(body: str) -> str:
    """Check digit for a digit-string body (excludes the check digit)."""
    c = 0
    for i, ch in enumerate(reversed(body + "0")):
        c = _D[c][_P[i % 8][int(ch)]]
    return str(_INV[c])


def aadhaar_valid(s: str) -> bool:
    digits = re.sub(r"[ -]", "", s)
    return bool(re.fullmatch(r"[2-9][0-9]{11}", digits)) and verhoeff_valid(digits)


# ── Luhn (payment cards) ─────────────────────────────────────────────────
def luhn_valid(s: str) -> bool:
    digits = [int(c) for c in s if c.isdigit()]
    if len(digits) < 13:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:              # every 2nd digit from the right
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def luhn_check_digit(body: str) -> str:
    digits = [int(c) for c in body if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 0:              # positions shift by one vs validation
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return str((10 - total % 10) % 10)


# ── PAN (India) — format + positional semantics (no public checksum) ────
PAN_HOLDER_TYPES = set("ABCFGHLJPT")
_PAN_RE = re.compile(r"[A-Z]{5}[0-9]{4}[A-Z]")


def pan_valid(s: str) -> bool:
    return bool(_PAN_RE.fullmatch(s)) and s[3] in PAN_HOLDER_TYPES


# ── CIN (India) — 21-char segment structure ─────────────────────────────
_CIN_RE = re.compile(r"[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}")


def cin_valid(s: str) -> bool:
    if not _CIN_RE.fullmatch(s):
        return False
    year = int(s[8:12])
    return 1857 <= year <= 2100     # RoC years are bounded by history


# ── IFSC ─────────────────────────────────────────────────────────────────
_IFSC_RE = re.compile(r"[A-Z]{4}0[A-Z0-9]{6}")


def ifsc_valid(s: str) -> bool:
    return bool(_IFSC_RE.fullmatch(s))


# ── Phone (libphonenumber) ───────────────────────────────────────────────
def phone_valid(raw: str, regions: tuple = ("IN", "US", "GB")) -> bool:
    import phonenumbers
    for region in regions:
        try:
            n = phonenumbers.parse(raw, region)
        except phonenumbers.NumberParseException:
            continue
        if phonenumbers.is_valid_number(n):
            return True
    return False
