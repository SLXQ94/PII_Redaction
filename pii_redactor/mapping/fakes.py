"""Deterministic, format-preserving fake generators.

Every generator derives its randomness from HMAC(secret, family|key) — the
same original always yields the same fake, across runs, pages, and documents
(no shared state needed; workers stay stateless). Fakes are format-preserving
so the redacted document still parses/reads like the original:

  phone keeps country code + grouping   PAN keeps the holder-type char
  Aadhaar passes Verhoeff               credit cards pass Luhn
  emails land on .example domains       IPs land in TEST-NET ranges
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import random
import re

from ..detect.validators import luhn_check_digit, verhoeff_check_digit

_FIRST = [
    "Aarav", "Vivaan", "Aditya", "Arjun", "Sai", "Reyansh", "Krishna",
    "Ishaan", "Rohan", "Kabir", "Ananya", "Diya", "Saanvi", "Aadhya",
    "Kiara", "Pari", "Anika", "Navya", "Riya", "Myra", "Dev", "Nikhil",
    "Tanvi", "Ishita", "Aryan", "Vihaan", "Meera", "Kavya", "Rahul", "Sneha",
]
_LAST = [
    "Sharma", "Verma", "Gupta", "Mehta", "Agarwal", "Joshi", "Nair",
    "Menon", "Iyer", "Reddy", "Rao", "Chopra", "Kapoor", "Malhotra",
    "Bhatt", "Desai", "Kulkarni", "Deshpande", "Saxena", "Trivedi",
    "Banerjee", "Chatterjee", "Mukherjee", "Sinha", "Pillai", "Naidu",
]
_COMPANY_A = [
    "Zenith", "Apex", "Stellar", "Meridian", "Cascade", "Vertex", "Orion",
    "Pinnacle", "Horizon", "Quantum", "Nexus", "Aurora", "Summit",
    "Crestwood", "Silverline", "Bluepeak", "Northbridge", "Eastgate",
]
_COMPANY_B = [
    "Industries", "Enterprises", "Technologies", "Solutions", "Systems",
    "Manufacturing", "Engineering", "Metals", "Alloys", "Textiles",
    "Infrastructure", "Logistics", "Ventures", "Holdings", "Products",
]
_STREETS = [
    "MG Road", "Station Road", "Nehru Marg", "Gandhi Path", "Lake View Road",
    "Hill Crest Lane", "Park Avenue", "Ring Road", "Temple Street",
    "Market Lane", "Riverdale Road", "Green Field Road",
]
_CITIES = [
    "Sundarpur", "Rajnagar", "Devipuram", "Chandravati", "Amritganj",
    "Shantinagar", "Vijaypura", "Kamalpur", "Suryapet", "Indraprast",
]
_STATES = ["Vindhya Pradesh", "Aravali", "Kaveri Nadu", "Sahyadri"]

_LEGAL_SUFFIX = re.compile(
    r"\b(private limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp|inc\.?|"
    r"corporation|corp\.?|company|co\.?)\s*$", re.IGNORECASE)


def _rng(secret: str, family: str, key: str) -> random.Random:
    digest = hmac.new(secret.encode(), f"{family}|{key}".encode(),
                      hashlib.sha256).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


# ── people / orgs / domains ──────────────────────────────────────────────
def fake_person(rng: random.Random, n_tokens: int = 2) -> str:
    parts = [rng.choice(_FIRST)]
    if n_tokens >= 3:
        parts.append(rng.choice(_FIRST))
    parts.append(rng.choice(_LAST))
    return " ".join(parts[:max(2, n_tokens)])


def fake_company_core(rng: random.Random) -> str:
    return f"{rng.choice(_COMPANY_A)} {rng.choice(_COMPANY_B)}"


def fake_org(rng: random.Random, original: str) -> str:
    """Fake company preserving the original's legal suffix."""
    m = _LEGAL_SUFFIX.search(original.strip())
    suffix = m.group(0).strip() if m else ""
    core = fake_company_core(rng)
    return f"{core} {suffix}".strip()


def fake_domain(rng: random.Random) -> str:
    """Reserved-TLD domain — can never collide with a real one (RFC 2606)."""
    a = rng.choice(_COMPANY_A).lower()
    b = rng.choice(_COMPANY_B).lower()
    return f"{a}{b}.example"


# ── contact channels ─────────────────────────────────────────────────────
def fake_email(rng: random.Random, original: str,
               person_fake: str | None = None,
               domain_fake: str | None = None) -> str:
    local, _, _dom = original.partition("@")
    if person_fake:
        sep = "." if "." in local else ("_" if "_" in local else ".")
        new_local = sep.join(person_fake.lower().split())
    else:
        w1 = rng.choice(["contact", "info", "office", "desk", "mail",
                         "connect", "team", "corp"])
        new_local = f"{w1}{rng.randint(1, 99)}"
    return f"{new_local}@{domain_fake or 'example.com'}"


def fake_phone(rng: random.Random, original: str) -> str:
    """Digit-template preserving: every digit replaced, punctuation/spacing/
    '+' kept, country code 91 kept if present, mobile first digit kept 6-9."""
    digits = [c for c in original if c.isdigit()]
    n = len(digits)
    keep_cc = original.strip().startswith("+") and digits[:2] == ["9", "1"]
    fake_digits = []
    for i in range(n):
        if keep_cc and i < 2:
            fake_digits.append(digits[i])          # keep '91'
        elif (keep_cc and i == 2) or (not keep_cc and i == 0):
            # leading national digit: keep it plausible (6-9 for IN mobiles)
            fake_digits.append(str(rng.choice([6, 7, 8, 9])))
        else:
            fake_digits.append(str(rng.randint(0, 9)))
    out, di = [], 0
    for ch in original:
        if ch.isdigit():
            out.append(fake_digits[di])
            di += 1
        else:
            out.append(ch)
    return "".join(out)


def fake_url(original: str, domain_fake: str) -> str:
    """Swap the host, keep scheme/path shape."""
    return re.sub(r"(?i)(?<=^)(https?://)?(www\.)?[a-z0-9.-]+\.[a-z]{2,}",
                  lambda m: ((m.group(1) or "") + (m.group(2) or "")
                             + domain_fake),
                  original, count=1)


# ── identifiers ──────────────────────────────────────────────────────────
_LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def fake_pan(rng: random.Random, original: str) -> str:
    holder = original[3] if len(original) == 10 else "P"
    return ("".join(rng.choice(_LETTERS) for _ in range(3)) + holder
            + rng.choice(_LETTERS)
            + f"{rng.randint(1, 9999):04d}"
            + rng.choice(_LETTERS))


def fake_aadhaar(rng: random.Random, original: str) -> str:
    body = str(rng.randint(2, 9)) + "".join(str(rng.randint(0, 9))
                                            for _ in range(10))
    number = body + verhoeff_check_digit(body)
    # preserve original grouping (spaces/hyphens)
    out, di = [], 0
    for ch in original:
        if ch.isdigit():
            out.append(number[di]); di += 1
        else:
            out.append(ch)
    return "".join(out)


def fake_din(rng: random.Random, _original: str) -> str:
    return f"{rng.randint(1, 99999999):08d}"


def fake_cin(rng: random.Random, original: str) -> str:
    """Keep listing status, state code, year, class — fake the rest."""
    if len(original) == 21:
        listing, state = original[0], original[6:8]
        year, cls = original[8:12], original[12:15]
    else:
        listing, state, year, cls = "U", "MH", "1995", "PTC"
    return (listing + f"{rng.randint(1, 99999):05d}" + state + year + cls
            + f"{rng.randint(1, 999999):06d}")


def fake_ifsc(rng: random.Random, _original: str) -> str:
    return ("".join(rng.choice(_LETTERS) for _ in range(4)) + "0"
            + f"{rng.randint(1, 999999):06d}")


def fake_ssn(rng: random.Random, original: str) -> str:
    area = rng.choice([n for n in range(1, 900) if n != 666])
    sep = "-" if "-" in original else ("" if original.isdigit() else "-")
    return f"{area:03d}{sep}{rng.randint(1, 99):02d}{sep}{rng.randint(1, 9999):04d}"


def fake_credit_card(rng: random.Random, original: str) -> str:
    """Keep brand prefix (first 2 digits), fake the middle, fix Luhn digit,
    preserve original separators."""
    digits = [c for c in original if c.isdigit()]
    n = len(digits)
    body = digits[:2] + [str(rng.randint(0, 9)) for _ in range(n - 3)]
    full = "".join(body) + luhn_check_digit("".join(body))
    out, di = [], 0
    for ch in original:
        if ch.isdigit():
            out.append(full[di]); di += 1
        else:
            out.append(ch)
    return "".join(out)


def fake_ip(rng: random.Random, original: str) -> str:
    if ":" in original:                                   # IPv6 doc range
        return "2001:db8:" + ":".join(f"{rng.randint(0, 0xffff):x}"
                                      for _ in range(3)) + "::1"
    net = rng.choice(["192.0.2", "198.51.100", "203.0.113"])  # TEST-NETs
    return f"{net}.{rng.randint(1, 254)}"


# ── dates / addresses / pincode ─────────────────────────────────────────
def fake_dob(rng: random.Random, original: str) -> str:
    """Shift the date deterministically by ±30-550 days, re-render in the
    original's separator style. Unparseable -> shape-preserving digits swap."""
    import dateparser
    dt = dateparser.parse(original, settings={"DATE_ORDER": "DMY"})
    if not dt:
        return re.sub(r"\d", lambda _: str(rng.randint(0, 9)), original)
    shift = rng.choice([-1, 1]) * rng.randint(30, 550)
    nd = dt + datetime.timedelta(days=shift)
    m = re.match(r"(\d{1,2})([/\-.])(\d{1,2})\2(\d{2,4})", original.strip())
    if m:
        sep, ylen = m.group(2), len(m.group(4))
        year = nd.year % 100 if ylen == 2 else nd.year
        return f"{nd.day:02d}{sep}{nd.month:02d}{sep}{year:0{ylen}d}"
    return nd.strftime("%d %B %Y")


def fake_mrz(rng: random.Random, original: str) -> str:
    """Shape-preserving MRZ: letters->letters, digits->digits, '<' kept.
    (Check digits are not recomputed — the fake intentionally scans as
    invalid while remaining structurally realistic.)"""
    out = []
    for ch in original:
        if ch.isdigit():
            out.append(str(rng.randint(0, 9)))
        elif ch.isalpha():
            out.append(rng.choice(_LETTERS))
        else:
            out.append(ch)
    return "".join(out)


def fake_pincode(rng: random.Random, original: str) -> str:
    pin = f"{rng.randint(110000, 899999):06d}"
    if " " in original.strip():
        return pin[:3] + " " + pin[3:]
    return pin


def fake_address(rng: random.Random, _original: str) -> str:
    return (f"{rng.randint(1, 999)}, {rng.choice(_STREETS)}, "
            f"{rng.choice(_CITIES)} - {fake_pincode(rng, '000000')}, "
            f"{rng.choice(_STATES)}, India")


# ── dispatch ─────────────────────────────────────────────────────────────
def generate(secret: str, family: str, key: str, kind: str, original: str,
             person_fake: str | None = None,
             domain_fake: str | None = None) -> str:
    rng = _rng(secret, family, key)
    if kind == "person":
        return fake_person(rng, n_tokens=len(original.split()))
    if kind == "company":
        return fake_org(rng, original)
    if kind == "domain":
        return fake_domain(rng)
    if kind == "email":
        return fake_email(rng, original, person_fake, domain_fake)
    if kind == "phone":
        return fake_phone(rng, original)
    if kind == "url":
        return fake_url(original, domain_fake or fake_domain(rng))
    if kind == "pan":
        return fake_pan(rng, original)
    if kind == "aadhaar":
        return fake_aadhaar(rng, original)
    if kind == "din":
        return fake_din(rng, original)
    if kind == "cin":
        return fake_cin(rng, original)
    if kind == "ifsc":
        return fake_ifsc(rng, original)
    if kind == "ssn":
        return fake_ssn(rng, original)
    if kind == "credit_card":
        return fake_credit_card(rng, original)
    if kind == "ip":
        return fake_ip(rng, original)
    if kind == "dob":
        return fake_dob(rng, original)
    if kind == "mrz":
        return fake_mrz(rng, original)
    if kind == "pincode":
        return fake_pincode(rng, original)
    if kind == "address":
        return fake_address(rng, original)
    return "REDACTED"
