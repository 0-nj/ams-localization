#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Pre-Translation Subtitle Quality Audit
Checks .srt / .ass / .vtt source files BEFORE translating to avoid wasting tokens on broken,
OCR-corrupted, badly timed, or machine-translated subtitles.

Parsing is shared with the rest of AMS (ams_common.py):
- legacy 8-bit files: cp1256 vs cp1252 chosen by content (an Arabic file is no longer
  decoded as Western mojibake and scored as "clean")
- WebVTT cues without hours (01:02.500 --> 01:04.000) are read
- .ass sign/typeset lines (sign styles, \\pos \\move \\clip \\k \\p, Effect) are excluded
  from duration / overlap / CPS checks: frame-by-frame signs last ~40 ms and overlap
  dialogue by design, they are not timing errors
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import decode_bytes, parse_subtitle  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BANNED_MTL_PATTERNS = [
    r"opensubtitles", r"osdb\.link", r"google\s*translate", r"machine\s*translated",
    r"ai[\s-]*translated", r"translated\s*by\s*ai", r"chatgpt", r"deepl",
    r"subtitles\s*by\s*www\.", r"advertise\s*your\s*product", r"become\s*vip",
]


# ---- language quality (English source): broken machine translation and raw AI transcription.
# Each pattern is something a native subtitle almost never writes.
BROKEN_EN = [
    # «is prepare», «were get» (not «all you do is get», not «be ready/hurt»)
    r"(?<!\bdo )(?<!\bdid )(?<!\bdoes )\b(?:is|are|was|were|am|be|been)\s+(?:get|go|come|make|take|prepare|"
    r"know|want|need|see|give|tell|attack|strike|shoot|kill|win|fight|destroy|use)\b(?!\s+(?:to|it|him|her|them))",
    r"\bI\s+(?:wait|know|see|want|like|need|think)\s+it\s+for\b",                  # «I wait it for»
    r"\b(?:I|you|we|they|he|she)\s+(?:don't|doesn't|didn't)\s+be\b",                 # «I don't be»
    r"\b(?:were|was|have been|has been)\s+gotten\s+\w+",                              # «were gotten shot»
    r"\b\w+[bcdfghjklmnpqrstvxz]ys\b",                                                 # «Countrys», «citys»
    r"\b(?:it|i|you|he|we|they)(?:just|is|was|will|can|have|are)\b",                     # glued «itjust»
    r"\bmore\s+(?:bigger|better|stronger|faster|easier|harder|worse)\b",                # «more bigger»
    r"\bwhich's\b|\bit\s+heard\s+that\b|\bcan\s+not\s+be\s+use\b",
    r"^To\s+(?!be continued)[a-z]+\b[^?!]*\.$",                                         # «To check our situation.»
]
WHISPER_HALLUCINATIONS = re.compile(
    r"(?i)thanks? for watching|please (?:like|subscribe)|subscribe to|subtitles by the amara|"
    r"transcribed by|transcript by|www\.\w+\.(?:com|org)|♪\s*♪\s*♪")
EN_WORD = re.compile(r"(?i)\b(?:the|you|and|is|to|what|that|it|i)\b")


def language_quality(cues):
    """(score_penalty, issues, stats) for an English dialogue track."""
    texts = [t for _s, _e, t in cues if t.strip()]
    if not texts or len(EN_WORD.findall(" ".join(texts[:300]))) < 0.4 * min(len(texts), 300):
        return 0, [], {"language_checked": False}
    rx = [re.compile(x) for x in BROKEN_EN]
    broken = [t for t in texts if any(r.search(t) for r in rx)]
    long_cues = sum(1 for t in texts if len(t) > 90)
    repeats = sum(1 for a, b in zip(texts, texts[1:]) if a == b and len(a) > 12)
    halluc = sum(1 for t in texts if WHISPER_HALLUCINATIONS.search(t))
    n = len(texts)
    penalty, issues = 0, []
    rate = len(broken) / n
    if rate > 0.05:
        penalty += 50
        issues.append(f"Very broken English in {len(broken)} lines ({rate:.0%}): machine translation from "
                      f"another language? Look for a better English or another source, e.g. «{broken[0][:60]}»")
    elif rate > 0.035:
        penalty += 35
        issues.append(f"Broken English in {len(broken)} lines ({rate:.0%}): machine-translated or very poor "
                      f"translation, e.g. «{broken[0][:60]}»")
    elif rate > 0.015:
        penalty += 15
        issues.append(f"Some broken English ({len(broken)} lines), e.g. «{broken[0][:60]}»")
    if halluc >= 2:
        penalty += 20
        issues.append(f"AI transcription traces ({halluc} lines like «Thanks for watching»)")
    if long_cues > 0.25 * n:
        penalty += 15
        issues.append(f"{long_cues} very long lines (>90 chars): raw AI transcription?")
    if repeats > max(4, 0.02 * n):
        penalty += 15
        issues.append(f"{repeats} lines repeated back to back: raw AI transcription?")
    return penalty, issues, {"language_checked": True, "broken_english_lines": len(broken),
                             "broken_examples": [b[:70] for b in broken[:5]]}


def audit_file(path):
    raw = open(path, "rb").read()
    text, encoding_used = decode_bytes(raw)
    parsed = parse_subtitle(path)
    signs = [c for c in parsed if c["is_sign"]]
    parsed = sorted((c for c in parsed if not c["is_sign"]), key=lambda c: c["start"])
    cues = [(c["start"], c["end"], c["text"]) for c in parsed if c["text"]]

    score = 100
    issues = []

    if "\ufffd" in text:
        score -= 35
        issues.append("Encoding corruption / replacement characters () detected")

    total_cues = len(cues)
    if total_cues == 0:
        return {
            "file": path,
            "encoding": encoding_used,
            "total_cues": 0,
            "score": 0,
            "verdict": "REJECT",
            "issues": ["No valid subtitle cues found"],
        }

    bad_durations = 0
    overlaps = 0
    high_cps = 0
    ocr_suspect = 0
    mtl_hits = 0
    sdh_lines = 0
    prev_end = -1.0

    mtl_re = re.compile("|".join(BANNED_MTL_PATTERNS), re.IGNORECASE)
    ocr_re = re.compile(r"[|]{2,}|[_]{3,}|[^\w\s.,!?'\"():;\-؟،؛%$€£¥&/+@#\u0600-\u06FF\u00C0-\u024F\u3040-\u30FF\u4E00-\u9FFF♪♫…—–«»“”‘’\[\]*~]{3,}")
    sdh_re = re.compile(r"^[\[\(].*[\]\)]$")

    for start, end, clean in cues:
        dur = end - start
        if dur <= 0.05:
            bad_durations += 1
        if start < prev_end - 0.05:
            overlaps += 1
        prev_end = max(prev_end, end)

        if dur > 0.2 and len(clean) / dur > 28:
            high_cps += 1
        if ocr_re.search(clean):
            ocr_suspect += 1
        if mtl_re.search(clean):
            mtl_hits += 1
        if sdh_re.match(clean):
            sdh_lines += 1

    duration_span_min = (cues[-1][1] - cues[0][0]) / 60.0 if total_cues > 1 else 0.0

    if bad_durations > max(3, total_cues * 0.03):
        score -= 20
        issues.append(f"Bad/zero-duration cues: {bad_durations}")
    if overlaps > max(5, total_cues * 0.08):
        score -= 15
        issues.append(f"Overlapping timestamps: {overlaps}")
    if high_cps > max(10, total_cues * 0.12):
        score -= 15
        issues.append(f"Very high CPS (>28) cues: {high_cps}")
    if ocr_suspect > max(5, total_cues * 0.05):
        score -= 25
        issues.append(f"Suspected OCR/garbage symbols in {ocr_suspect} cues")
    if mtl_hits > 0:
        score -= 30
        issues.append(f"Watermark/Machine-Translation markers found ({mtl_hits} cues)")
    if duration_span_min > 20 and total_cues < 120:
        score -= 25
        issues.append(f"Suspiciously few cues ({total_cues}) for {duration_span_min:.1f} min span")

    lang_penalty, lang_issues, lang_stats = language_quality(cues)
    score -= lang_penalty
    issues.extend(lang_issues)
    score = max(0, score)
    verdict = "EXCELLENT" if score >= 80 else ("ACCEPTABLE" if score >= 55 else "REJECT")

    return {
        "file": path,
        "encoding": encoding_used,
        "total_cues": total_cues,
        "sign_lines_excluded": len(signs),
        "span_minutes": round(duration_span_min, 1),
        "sdh_lines": sdh_lines,
        "bad_durations": bad_durations,
        "overlaps": overlaps,
        "high_cps_cues": high_cps,
        "ocr_suspect_cues": ocr_suspect,
        "mtl_or_ad_hits": mtl_hits,
        **lang_stats,
        "score": score,
        "verdict": verdict,
        "issues": issues,
    }


def main():
    ap = argparse.ArgumentParser(description="AMS Pre-Translation Subtitle Quality Audit")
    ap.add_argument("files", nargs="+", help="Subtitle file(s) to audit (.srt/.ass/.vtt)")
    args = ap.parse_args()
    results = [audit_file(f) for f in args.files]
    print(json.dumps(results if len(results) > 1 else results[0], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
