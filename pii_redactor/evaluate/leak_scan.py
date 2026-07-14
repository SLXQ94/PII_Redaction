"""Leakage re-scan — the recall proof.

Re-run the full detector over the REDACTED output. Detections whose surface
matches an ORIGINAL value from the vault are leaks (missed replacements).
Detections that are our own fakes are expected — fake names are name-shaped
by design — and counted separately as evidence the fakes are realistic.
"""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

_WS = re.compile(r"\s+")


def _canon(s: str) -> str:
    return _WS.sub(" ", s).strip().casefold()


def scan(redacted_text: str, workdir: str | Path, policy: dict,
         analyzer=None) -> dict:
    from ..detect.engine import build_analyzer

    vault = json.loads((Path(workdir) / "mapping.vault.json")
                       .read_text(encoding="utf-8"))
    originals: set = set()
    fakes: set = set()
    for entry in vault.values():
        fakes.add(_canon(entry["fake"]))
        for surface, fake_render in entry["variants"].items():
            originals.add(_canon(surface))
            fakes.add(_canon(fake_render))

    # 1) direct scan (exact, word-boundary): any original in the output?
    # substring `in` would false-alarm ('house' inside 'housing society')
    from ..detect.engine import _allowlisted
    text_canon = _canon(redacted_text)
    direct_leaks = sorted(
        o for o in originals
        if len(o) >= 5 and not _allowlisted(o, policy)
        and re.search(rf"(?<![\w]){re.escape(o)}(?![\w])", text_canon))

    # 2) full detector re-scan: catches PII the first pass never saw at all
    analyzer = analyzer or build_analyzer(policy)
    entities = list(policy["entities"].keys())
    residual, expected_fakes = [], 0
    chunk = 100_000
    for off in range(0, len(redacted_text), chunk):
        seg = redacted_text[off:off + chunk]
        for r in analyzer.analyze(text=seg, language="en", entities=entities):
            cfg = policy["entities"].get(r.entity_type)
            if cfg is None or r.score < cfg["threshold"]:
                continue
            value = seg[r.start:r.end]
            c = _canon(value)
            if c in fakes:
                expected_fakes += 1
                continue
            if any(f in c or c in f for f in fakes if len(f) > 5):
                expected_fakes += 1
                continue
            from ..detect.engine import _allowlisted
            if _allowlisted(value, policy):
                continue
            residual.append({"entity_type": r.entity_type,
                             "text": value, "score": round(r.score, 3)})

    report = {
        "direct_leaks": direct_leaks,
        "direct_leak_count": len(direct_leaks),
        "residual_detections": residual,
        "residual_count": len(residual),
        "expected_fake_hits": expected_fakes,
        "verdict": "PASS" if not direct_leaks else "FAIL",
    }
    log.info("leak scan: %d direct leaks, %d residual detections, "
             "%d expected fake hits", len(direct_leaks), len(residual),
             expected_fakes)
    return report
