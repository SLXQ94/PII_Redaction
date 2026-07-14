"""Mapping table tests — determinism, consistency, referential integrity."""
from types import SimpleNamespace

from pii_redactor.mapping.table import MappingTable
from pii_redactor.apply.text_out import build_replacer
from pii_redactor.detect.validators import (aadhaar_valid, luhn_valid,
                                            pan_valid)


def _det(etype, text):
    return SimpleNamespace(entity_type=etype, text=text)


def _table(dets, secret="test-secret"):
    t = MappingTable(secret)
    t.build(dets)
    return t


def test_same_original_same_fake_across_runs():
    dets = [_det("PERSON", "Kushal Subbayya Hegde")]
    f1 = _table(dets).entries[("person", "kushal subbayya hegde")]["fake"]
    f2 = _table(dets).entries[("person", "kushal subbayya hegde")]["fake"]
    assert f1 == f2                      # deterministic across runs


def test_different_secret_different_universe():
    dets = [_det("PERSON", "Kushal Subbayya Hegde")]
    f1 = _table(dets, "secret-a").entries[("person", "kushal subbayya hegde")]["fake"]
    f2 = _table(dets, "secret-b").entries[("person", "kushal subbayya hegde")]["fake"]
    assert f1 != f2


def test_case_variants_share_one_entity():
    t = _table([_det("PERSON", "Kushal Subbayya Hegde"),
                _det("PERSON", "KUSHAL SUBBAYYA HEGDE")])
    persons = [k for k in t.entries if k[0] == "person"]
    assert len(persons) == 1
    entry = t.entries[persons[0]]
    assert entry["variants"]["KUSHAL SUBBAYYA HEGDE"].isupper()


def test_distinct_people_get_distinct_fakes():
    t = _table([_det("PERSON", "Pushpa Kushal Hegde"),
                _det("PERSON", "Rajesh Kushal Hegde"),
                _det("PERSON", "Rohit Kushal Hegde"),
                _det("PERSON", "Rakhi Girija Shetty")])
    fakes = [e["fake"] for e in t.entries.values()]
    assert len(set(fakes)) == len(fakes)


def test_fake_ids_pass_their_own_validators():
    t = _table([_det("IN_PAN", "NBWPS1951N"),
                _det("IN_AADHAAR", "2345 6789 0129"),
                _det("CREDIT_CARD", "4111 1111 1111 1111")])
    pan = t.entries[("id", "NBWPS1951N")]["fake"]
    assert pan_valid(pan) and pan != "NBWPS1951N"
    assert pan[3] == "P"                          # holder type preserved
    aadhaar = t.entries[("id", "234567890129")]["fake"]
    assert aadhaar_valid(aadhaar)
    assert " " in aadhaar                         # grouping preserved
    card = t.entries[("id", "4111111111111111")]["fake"]
    assert luhn_valid(card)
    assert card.startswith("41")                  # brand prefix preserved


def test_email_derives_from_person_and_domain():
    t = _table([_det("PERSON", "Sarthak Malvadkar"),
                _det("EMAIL_ADDRESS", "sarthak.malvadkar@kshinternational.com"),
                _det("EMAIL_ADDRESS", "cs.connect@kshinternational.com")])
    person_fake = t.entries[("person", "sarthak malvadkar")]["fake"]
    email_fake = t.entries[
        ("email", "sarthak.malvadkar@kshinternational.com")]["fake"]
    # localpart follows the person's fake name; domain is a .example fake
    assert email_fake.split("@")[0] == ".".join(person_fake.lower().split())
    assert email_fake.endswith(".example")
    # both emails on the same real domain share the same fake domain
    other = t.entries[("email", "cs.connect@kshinternational.com")]["fake"]
    assert other.split("@")[1] == email_fake.split("@")[1]


def test_typo_email_links_to_person():
    """Canonical typo case: rashhi.patil@gmail.com belongs to
    Rashi Patil despite the double-h typo."""
    t = _table([_det("PERSON", "Rashi Patil"),
                _det("EMAIL_ADDRESS", "rashhi.patil@gmail.com")])
    person_fake = t.entries[("person", "rashi patil")]["fake"]
    email_fake = t.entries[("email", "rashhi.patil@gmail.com")]["fake"]
    assert email_fake.split("@")[0] == ".".join(person_fake.lower().split())


def test_phone_shape_preserved():
    t = _table([_det("PHONE_NUMBER", "+91 20 4505 3237")])
    fake = t.entries[("phone", "912045053237")]["fake"]
    assert fake.startswith("+91 ")
    assert len(fake) == len("+91 20 4505 3237")
    assert fake != "+91 20 4505 3237"


def test_replacer_global_and_case_projecting():
    t = _table([_det("PERSON", "Rashi Patil"),
                _det("EMAIL_ADDRESS", "rashhi.patil@gmail.com")])
    replace, _ = build_replacer(t.replacement_pairs())
    out = replace("Rashi Patil met RASHI PATIL; mail rashhi.patil@gmail.com "
                  "or Rashi  Patil again")
    assert "Rashi" not in out and "rashhi.patil" not in out
    fake = t.entries[("person", "rashi patil")]["fake"]
    assert out.count(fake.upper()) == 1           # caps occurrence projected
    assert out.count(fake) >= 2                   # incl. double-space variant


def test_replacer_word_boundaries():
    t = _table([_det("IN_PIN_CODE", "411004")])
    replace, _ = build_replacer(t.replacement_pairs())
    # must not fire inside a longer number
    assert "9411004123" in replace("call 9411004123 now")


def test_replacer_handles_table_split_digits():
    """The RHP directors table renders DIN 00135070 as '0013507' + '0' on
    separate lines — the replacer must still catch the split form."""
    t = _table([_det("IN_DIN", "00135070")])
    replace, _ = build_replacer(t.replacement_pairs())
    fake = t.entries[("id", "00135070")]["fake"]
    assert fake in replace("DIN 0013507 0 resident of Pune")
    assert fake in replace("DIN 00135070 resident of Pune")
    assert "00135070" not in replace("DIN 00135070 x")
