"""MappingTable — the pass-1 'symbol table' of the assembler model.

Responsibilities:
  * normalize every detected surface form to a canonical key
  * cluster variants of the same entity (case, honorifics, org suffixes,
    unambiguous token-subset person matches)
  * generate ONE deterministic fake per entity (HMAC-keyed), with
    referential integrity: a person's email/e-domain reuses their fake name /
    their org's fake domain
  * guarantee within-run fake uniqueness (collision re-roll)
  * persist:  mapping.vault.json  (fake -> real; SENSITIVE, gitignored)
              replacements.json   (real -> fake; consumed by pass 2)
"""
from __future__ import annotations

import json
import logging
import re
from collections import defaultdict
from pathlib import Path

from . import fakes

log = logging.getLogger(__name__)

_HONORIFICS = re.compile(
    r"^(mr|mrs|ms|dr|shri|smt|prof|miss|md)\.?\s+", re.IGNORECASE)
_WS = re.compile(r"\s+")

# entity_type -> (family, fake kind)
FAMILY = {
    "PERSON": ("person", "person"),
    "ORGANIZATION": ("org", "company"),
    "EMAIL_ADDRESS": ("email", "email"),
    "PHONE_NUMBER": ("phone", "phone"),
    "URL": ("url", "url"),
    "ADDRESS": ("address", "address"),
    "LOCATION": ("address", "address"),
    "IN_PAN": ("id", "pan"),
    "IN_AADHAAR": ("id", "aadhaar"),
    "IN_DIN": ("id", "din"),
    "IN_CIN": ("id", "cin"),
    "IN_IFSC": ("id", "ifsc"),
    "IN_PIN_CODE": ("pincode", "pincode"),
    "US_SSN": ("id", "ssn"),
    "CREDIT_CARD": ("id", "credit_card"),
    "IP_ADDRESS": ("id", "ip"),
    "DATE_OF_BIRTH": ("dob", "dob"),
    "MRZ": ("id", "mrz"),
}

_ORG_SUFFIX = re.compile(
    r"\s*\b(private limited|pvt\.?\s*ltd\.?|limited|ltd\.?|llp|inc\.?|"
    r"corporation|corp\.?)\s*$", re.IGNORECASE)


def norm_person(s: str) -> str:
    s = _HONORIFICS.sub("", s.strip())
    return _WS.sub(" ", s).casefold().strip(" .,")


def norm_org(s: str) -> str:
    return _WS.sub(" ", _ORG_SUFFIX.sub("", s.strip())).casefold().strip(" .,")


def norm_id(s: str) -> str:
    return re.sub(r"[\s-]", "", s).upper()


def norm_plain(s: str) -> str:
    return _WS.sub(" ", s.strip()).casefold()


def _edit1(a: str, b: str) -> bool:
    """True iff edit distance(a, b) <= 1 (covers OCR/typo variants)."""
    if a == b:
        return True
    la, lb = len(a), len(b)
    if abs(la - lb) > 1:
        return False
    if la > lb:
        a, b, la, lb = b, a, lb, la
    i = j = diff = 0
    while i < la and j < lb:
        if a[i] != b[j]:
            diff += 1
            if diff > 1:
                return False
            if la == lb:
                i += 1
            j += 1
        else:
            i += 1
            j += 1
    return True


def _domain_of(value: str) -> str | None:
    m = re.search(r"@([a-z0-9.-]+\.[a-z]{2,})", value, re.IGNORECASE)
    if m:
        return m.group(1).lower()
    m = re.search(r"(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z0-9-]+)+)",
                  value, re.IGNORECASE)
    return m.group(1).lower() if m else None


class MappingTable:
    def __init__(self, secret: str):
        self.secret = secret
        # (family, key) -> {"fake": str, "kind": str, "type": str,
        #                   "variants": {surface: fake_render}}
        self.entries: dict = {}
        self._used_fakes: dict = defaultdict(set)     # family -> set of fakes
        self._person_fakes: dict = {}                 # person key -> fake name
        self._domain_fakes: dict = {}                 # real domain -> fake domain

    # ── key normalization ────────────────────────────────────────────────
    @staticmethod
    def key_for(entity_type: str, text: str) -> tuple:
        family, _ = FAMILY[entity_type]
        if entity_type == "PERSON":
            return family, norm_person(text)
        if entity_type == "ORGANIZATION":
            return family, norm_org(text)
        if family in ("id",):
            return family, norm_id(text)
        if entity_type == "EMAIL_ADDRESS":
            return family, text.strip().casefold()
        if entity_type == "PHONE_NUMBER":
            return family, re.sub(r"\D", "", text)
        return family, norm_plain(text)

    # ── registration (pass 1) ────────────────────────────────────────────
    def build(self, detections: list) -> None:
        """Register all detections. Order matters for referential integrity:
        persons & orgs first (emails/URLs derive from them)."""
        priority = {"PERSON": 0, "ORGANIZATION": 1, "URL": 2,
                    "EMAIL_ADDRESS": 3}
        for det in sorted(detections,
                          key=lambda d: priority.get(d.entity_type, 9)):
            if det.entity_type not in FAMILY:
                continue
            self.register(det.entity_type, det.text)
        self._link_person_subsets()
        log.info("mapping table: %d entities, %d surface variants",
                 len(self.entries),
                 sum(len(e["variants"]) for e in self.entries.values()))

    def register(self, entity_type: str, surface: str) -> str:
        surface = surface.strip()
        if not surface:
            return ""
        family, kind = FAMILY[entity_type]
        _, key = self.key_for(entity_type, surface)
        if not key:
            return ""
        entry = self.entries.get((family, key))
        if entry is None:
            fake = self._generate_unique(family, key, kind, surface)
            entry = {"fake": fake, "kind": kind, "type": entity_type,
                     "variants": {}}
            self.entries[(family, key)] = entry
            if kind == "person":
                self._person_fakes[key] = fake
        if surface not in entry["variants"]:
            entry["variants"][surface] = self._render(entry, surface)
        return entry["variants"][surface]

    # ── fake generation with referential integrity + uniqueness ─────────
    def _generate_unique(self, family: str, key: str, kind: str,
                         surface: str) -> str:
        person_fake, domain_fake = None, None
        if kind in ("email", "url"):
            dom = _domain_of(surface)
            if dom:
                domain_fake = self._fake_domain_for(dom)
        if kind == "email":
            person_fake = self._person_fake_for_local(
                surface.partition("@")[0])
        for attempt in range(8):
            k = key if attempt == 0 else f"{key}#retry{attempt}"
            fake = fakes.generate(self.secret, family, k, kind, surface,
                                  person_fake=person_fake,
                                  domain_fake=domain_fake)
            if fake not in self._used_fakes[family]:
                self._used_fakes[family].add(fake)
                return fake
        return fake  # pragma: no cover — 8 collisions in a row

    def _fake_domain_for(self, domain: str) -> str:
        if domain not in self._domain_fakes:
            self._domain_fakes[domain] = fakes.generate(
                self.secret, "domain", domain, "domain", domain)
        return self._domain_fakes[domain]

    def _person_fake_for_local(self, localpart: str) -> str | None:
        """sarthak.malvadkar@x -> the fake already assigned to that person.
        Fuzzy (edit distance <= 1 per token) so typo'd localparts still link:
        rashhi.patil -> Rashi Patil (typo'd emails still link)."""
        tokens = [t for t in re.split(r"[._-]+", localpart.casefold()) if t]
        if len(tokens) < 2:
            return None
        for key, fake in self._person_fakes.items():
            name_toks = key.split()
            matched = sum(
                1 for t in tokens
                if any(_edit1(t, n) for n in name_toks))
            if matched >= 2 and matched == len(tokens):
                return fake
        return None

    def _link_person_subsets(self) -> None:
        """'Kushal Hegde' -> 'Kushal Subbayya Hegde' when the token subset is
        unambiguous (exactly one superset cluster)."""
        person_keys = [k for (f, k) in self.entries if f == "person"]
        for key in person_keys:
            toks = set(key.split())
            if len(toks) < 2:
                continue
            supersets = [k2 for k2 in person_keys
                         if k2 != key and toks < set(k2.split())]
            if len(supersets) == 1:
                src = self.entries[("person", key)]
                dst = self.entries[("person", supersets[0])]
                # re-point the shorter variant at the longer entity's fake
                fake_tokens = dst["fake"].split()
                short_fake = " ".join(
                    fake_tokens[:1] + fake_tokens[-1:]
                    if len(toks) == 2 else fake_tokens)
                src["fake"] = short_fake
                for surface in src["variants"]:
                    src["variants"][surface] = self._render(src, surface)

    # ── surface rendering (case projection) ──────────────────────────────
    @staticmethod
    def _render(entry: dict, surface: str) -> str:
        fake = entry["fake"]
        s = surface.strip()
        if s.isupper() and any(c.isalpha() for c in s):
            return fake.upper()
        if s.islower() and entry["kind"] in ("person", "company"):
            return fake.lower()
        return fake

    # ── pass-2 exports ───────────────────────────────────────────────────
    def replacement_pairs(self) -> list:
        """[(surface, fake_render, entity_type)] longest-surface-first."""
        pairs = []
        for entry in self.entries.values():
            for surface, fake in entry["variants"].items():
                pairs.append((surface, fake, entry["type"]))
        pairs.sort(key=lambda p: len(p[0]), reverse=True)
        return pairs

    # ── persistence ──────────────────────────────────────────────────────
    def save(self, workdir: str | Path) -> None:
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        vault = {
            f"{family}|{key}": {
                "fake": e["fake"], "kind": e["kind"], "type": e["type"],
                "variants": e["variants"],
            }
            for (family, key), e in sorted(self.entries.items())
        }
        (workdir / "mapping.vault.json").write_text(
            json.dumps(vault, indent=1, ensure_ascii=False), encoding="utf-8")
        (workdir / "replacements.json").write_text(
            json.dumps(self.replacement_pairs(), ensure_ascii=False),
            encoding="utf-8")

    @classmethod
    def load(cls, workdir: str | Path, secret: str) -> "MappingTable":
        table = cls(secret)
        vault = json.loads(
            (Path(workdir) / "mapping.vault.json").read_text(encoding="utf-8"))
        for compound, e in vault.items():
            family, _, key = compound.partition("|")
            table.entries[(family, key)] = {
                "fake": e["fake"], "kind": e["kind"], "type": e["type"],
                "variants": dict(e["variants"]),
            }
            table._used_fakes[family].add(e["fake"])
            if e["kind"] == "person":
                table._person_fakes[key] = e["fake"]
        return table
