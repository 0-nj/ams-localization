#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Post-Translation Arabic QA Linter (.srt / .vtt / .ass)
Reads .ass Dialogue lines directly (no ffmpeg conversion). Sign/typeset lines (sign styles,
\\pos \\move \\clip \\k \\p tags, Effect field) get the linguistic checks only: CPS/CPL/
line-count rules are for dialogue.

Structural checks (dialogue only for CPL/CPS/lines)
- CPL / CPS / line count EXCLUDING tags, BiDi marks, tatweel and diacritics
- Trailing period, Persian ی/ک, space before punctuation, Latin ? , ; inside Arabic
- Unanchored final punctuation (! ؟ … — at line end without a following RLM): libass
  then draws it on the wrong side. unpack adds the RLM; this catches hand-edited files.
Linguistic checks
- Line break after a dangling particle/preposition (في / على / لا / لم / أن / يا / هذا ...)
- Colloquial words AND phrases (عشان / اللي / إيه / هيا عاد ...) unless allow_dialect
- Translationese (قام بـ / تم + مصدر / هيا يا رجل ...) + config "banned_phrases"
- Latin words left in the output (untranslated lines)
- The user's saved preferences (diff_learner.py): "UserPref(avoid→prefer)"
Source-aware checks (--source, matched BY TIME OVERLAP)
- Dropped negation (idioms like "Oh no", "no problem", "not bad" are not negations)
- Lost question mark
- Glossary compliance (diacritic/alef-insensitive) + forbidden variants
- Name spelled differently from the glossary: only for names whose SOURCE term is in the
  matched source line, so ordinary words (أدري / أريد) are never compared to names.
Gender / number checks (gender_number_checks.py)
- --oracle es.srt / pt.srt: "OracleSpeakerGender" (estoy segura vs أنا متأكد),
  "OracleAddresseeGender" (estás lista vs أنتَ), "OracleNumber" (sabes vs أتفهمون / hacéis vs تفعل).
  Only explicit oracle evidence fires; each overlapping oracle cue is checked on its own.
- "LostDual" / "DigitDual": source says two/both/twice/you two, Arabic has no dual (or "2 أيام").
Alignment: if the Arabic was re-synced (lapse/ffsubsync) its times no longer match the source.
When both files have the same number of cues and time matching fails, cues are paired by
index automatically (--align time|index|auto).
Outputs a JSON summary and optionally review.csv (id, time, style, source, arabic, reasons).

glossary.json accepted shapes:
  {"Sword of Light": "سيف النور"}
  {"Sakura": ["ساكورا", "سكورا"]}                     # allowed variants
  {"Senpai": {"ar": "سينباي", "forbidden": ["أستاذ"]}}
"""
import argparse
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import (  # noqa: E402
    TAG_RE, align_many, align_to, is_credit_line, is_speaker_line, load_config, normalize_ar, overlap_match, parse_subtitle,
    strip_invisible, visible_len, reasons_are_mechanical,
)
from ams_common import QA_ORACLE_LANGS, detect_lang, oracle_groups  # noqa: E402
from gender_number_checks import lost_dual, oracle_mismatch_multi  # noqa: E402
from grammar_checks import grammar_issues  # noqa: E402
import genre_packs  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# English idioms where "no/not/never" is not a negation the Arabic must keep.
# English idioms where "no/not/never" is not a negation the Arabic must keep.
SRC_NEG_IDIOMS_RE = re.compile(
    r"\bno\s*\.\s*\d+|\bno\s+\d+\b|"  # «No.5 fleet», «no 6»: a number, not a negation
    r"\b(oh,?\s*no|oh\s+god,?\s*no|no problem|no problemo|no worries|no wonder|no kidding|no doubt|no shit|"
    r"no matter|never mind|nevermind|not bad|no offen[cs]e|no thanks|no big deal|not really|"
    r"why not|if not|no sweat|no joke|if you don'?t mind|if it (?:weren'?t|wasn'?t) for|if not for|"
    r"can'?t\s+wait|couldn'?t\s+wait|none\s+the\s+less|nonetheless|"
    r"(?:have[- ]nots?|should[- ]not[- ]haves?)|"
    r"(?:can|could)n'?t\s+(?:be|go|get)\s+(?:any\s+)?(?:deeper|better|worse|happier|closer|further|farther|"
    r"higher|lower|clearer|easier|simpler|safer|truer|prouder|gladder|louder|faster|slower|stronger|weaker|"
    r"harder|softer|more\s+[a-z]+)|"
    r"(?:can|could)n'?t\s+(?:agree\s+more|care\s+less|ask\s+for\s+more))\b"
    # tag questions (fixed ca/wo/sha + American closing quote after comma: `"kilo," can't you?`)
    r"|,\s*[\"'”’»]?\s*(?:are|is|do|does|did|was|were|have|has|had|ca|could|wo|would|should|sha|must|ai)n'?t"
    r"\s+(?:you|he|she|it|they|we|i|ya|there)\s*\?",
    re.IGNORECASE,
)
SRC_NEG_RE = re.compile(
    r"n't\b|\b(not|never|no|none|nothing|nobody|nowhere|neither|nor|cannot|without)\b|\bno one\b",
    re.IGNORECASE,
)
# Spanish/Portuguese source: «no» at the end of a question is a tag («¿Vienes, no?»), not a negation.
SRC_NEG_ES_RE = re.compile(r"(?i)(?<![,¿])\b(no|nunca|nada|nadie|ningún|ninguno|ninguna|ni|tampoco|jamás|"
                           r"não|nunca|nada|ninguém|nenhum|nenhuma|sem|sin)\b(?!\s*[?？])")
# not a negation to carry over: «sin embargo» (however), «si no» (otherwise), «ya no» (no longer),
# «no puedo esperar» (can't wait), «prefiero no», «No,» as an interjection, a tag «¿no?»,
# «de nada» (you're welcome, es/pt), «antes que nada» (first of all), «nada mal» (not bad)
SRC_NEG_ES_IDIOMS_RE = re.compile(
    r"(?i)\bde nada\b|\bantes (?:que|de) nada\b|\bnada mal\b|\bsin embargo\b|\bsi no\b|\bya no\b|\bno puedo esperar\b|\bprefiero no\b|\bni idea\b|"
    r"\bno obstante\b|\bpor qu[eé] no\b|\bo no\b|(?:^|[.!?¿¡-]\s*)no\s*[,.!]|\bno\s*\?|"
    r"\bmesmo assim\b|\bse não\b|\bjá não\b|\bnão é\s*\?|(?:^|[.!?-]\s*)não\s*[,.!]")
# Applied to normalize_ar() output: no diacritics, alef unified (أبداً -> ابدا).
AR_NEG_RE = re.compile(
    r"(?:^|[\s\-—\"«(♪.…\[])[وفالب]?(?:لا|لم|لن|ما|لما|ليس|ليست|ليسا|ليستا|ليسوا|لسن|لست|لستم|لستما|لستن|لسنا"
    r"|ابدا|قط|اطلاقا|بلا|دون|بدون|غير|كلا|مستحيل|يستحيل|عدم|لاشيء|لا شيء|اياك|اياكم|اياكما|اياكن|حذار|لولا"
    # negation carried by lexical meaning (ممنوع، فشل، رفض، الإفلاس، تعذر، امتنع)
    r"|ممنوع|يمنع|عجز|عجزت|عجزوا|يعجز|نعجز|اعجز|يعجزون|فشل|فشلنا|فشلت|فشلوا|رفض|رفضت|رفضوا|نرفض|يرفض|ترفض|ارفض"
    r"|سدى|الافلاس|افلاس|محال|استحال|تستحيل|انعدم|انعدمت|تعذر|تعذرت|استعصى|استعصت|ابى|ابت|ابوا"
    r"|امتنع|امتنعت|امتنعوا)(?=$|[\s،؟!.…,:؛\"»)\-—♪])"
)


STUCK_EN_RE = re.compile(r"\b(?:would|could|did|does|do|will|can)(?:n'?t| not)\s+(?:move|budge|stir|work|respond|open)\b", re.I)
STUCK_AR_RE = re.compile(r"(?:تجمد|تسمر|انشل|شلت|تيبس|علق|عالق|تصلب)")


DANGLING = {
    "في", "على", "من", "الى", "عن", "مع", "حتى", "منذ", "عند", "بين", "لدى", "نحو", "ضد",
    "بعد", "قبل", "فوق", "تحت", "امام", "خلف", "دون", "بلا", "حول", "عبر",
    "لا", "لم", "لن", "ان", "قد", "لقد", "سوف", "لكن", "لكي", "كي", "او", "ثم", "و", "ف", "بل",
    "هل", "اذا", "لو", "لان", "كأن", "عندما", "حين", "بينما", "كما", "مثل",
    "يا", "الذي", "التي", "الذين", "اللذان", "اللتان", "اللواتي", "كل", "بعض", "غير", "ليس",
}
DIALECT = {
    "عشان", "علشان", "اللي", "ايش", "شو", "ليش", "وش", "هيك", "هلق", "بدي", "بدك",
    "دلوقتي", "دلوقت", "كده", "كدا", "ازاي", "فين", "ليه", "مش", "اوي", "امبارح", "النهارده",
    "عايز", "عاوز", "شلون", "مو", "ايه", "اكو", "ماكو", "هسه", "برشا",
}
DIALECT_PHRASES = ["هيا عاد", "يلا عاد", "يا عم", "خلاص بقى", "يا جماعة الخير", "ولا يهمك"]
TRANSLATIONESE = [
    (re.compile(r"(?:^|\s)(?:قام|قامت|قاموا|قمت|قمنا|يقوم|تقوم|يقومون|سأقوم|سنقوم)\s+ب"), "قام بـ"),
    (re.compile(r"(?:^|\s)(?:تم|يتم|سيتم|تمت)\s+[ء-ي]"), "تم + مصدر"),
    (re.compile(r"هيا يا رجل"), "هيا يا رجل (Come on, man)"),
    (re.compile(r"(?:^|\s)اوه يا (?:رجل|فتى)"), "اوه يا رجل"),
    (re.compile(r"انه من المستحيل"), "إنه من المستحيل ← يستحيل"),
]
LATIN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]{2,}")
END_NEUTRAL_RE = re.compile(r"[!؟?.,،؛:…\-–—\"»)\]}♪]$")
LATIN_PUNCT_RE = re.compile(r"[ء-ي٠-٩]\s*[?,;]")
AR_PREFIXES = ("وب", "ول", "وال", "فال", "بال", "لل", "ال", "و", "ف", "ب", "ل", "ك")


def words(s):
    return re.findall(r"[ء-ي]+", s)


def lev1(a, b):
    """True if edit distance(a, b) == 1."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    if len(a) > len(b):
        a, b = b, a
    i = 0
    while i < len(a) and a[i] == b[i]:
        i += 1
    return a[i:] == b[i + 1:]


def strip_prefix(w):
    for p in AR_PREFIXES:
        if w.startswith(p) and len(w) - len(p) >= 3:
            return w[len(p):]
    return w


def load_glossary(path):
    out = []  # (src_term, [allowed normalized], [forbidden normalized])
    if not path or not os.path.exists(path):
        return out
    data = json.load(open(path, "r", encoding="utf-8-sig"))
    if not isinstance(data, dict):
        return out
    for src, val in data.items():
        if isinstance(val, str):
            allowed, forbidden = [val], []
        elif isinstance(val, list):
            allowed, forbidden = [v for v in val if isinstance(v, str)], []
        elif isinstance(val, dict):
            a = val.get("ar") or val.get("arabic") or []
            allowed = [a] if isinstance(a, str) else list(a)
            forbidden = list(val.get("forbidden") or [])
        else:
            continue
        if allowed:
            out.append((src, [normalize_ar(a) for a in allowed], [normalize_ar(f) for f in forbidden]))
    return out


def term_present(term_n, text_n):
    if term_n in text_n:
        return True
    if term_n.startswith("ال"):  # للسيف / بالسيف / والسيف
        return term_n[2:] in text_n
    return False


def src_has(term, src_txt):
    if term.lower() == "peoples" and not re.search(r"\bPeoples\b", src_txt):
        if re.search(r"\b(?:my|your|our|their|his|her|these|those|all|new york)\s+peoples\b", src_txt, re.I):
            return False
    return re.search(rf"(?<!\w){re.escape(term)}(?!\w)", src_txt, re.IGNORECASE) is not None


def load_terms(path=None):
    """General terms (references/terms_glossary.json): (src, [allowed], [forbidden normalized], entry).
    entry may carry genre-pack style "unless"/"when" patterns (see genre_packs.term_in)."""
    path = path or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                                "references", "terms_glossary.json")
    if not os.path.exists(path):
        return []
    out = []
    for src, val in json.load(open(path, "r", encoding="utf-8-sig")).items():
        if src.startswith("_") or not isinstance(val, dict):
            continue
        a = val.get("ar") or []
        out.append((src, [a] if isinstance(a, str) else list(a),
                    [normalize_ar(f) for f in val.get("forbidden") or []], val))
    return out


def load_prefs(path):
    if not path or not os.path.exists(path):
        return []
    data = json.load(open(path, "r", encoding="utf-8-sig"))
    return [(normalize_ar(r["avoid"]), r["avoid"], r.get("prefer", ""))
            for r in data.get("rules", []) if len(normalize_ar(r.get("avoid", "")).strip()) >= 2]


def align_source(ar_cues, src_cues, tol, mode="auto"):
    """Per Arabic cue: list of (source_index, iou). 'index' pairs cue i with cue i (re-synced
    files keep the cue count); 'auto' uses time, falling back to index when time fails."""
    same_count = len(ar_cues) == len(src_cues)
    if mode == "index" and same_count:
        return [[(i, 1.0)] for i in range(len(ar_cues))], "index"
    if mode == "auto" and same_count and ar_cues:
        # Re-synced copies keep each cue's duration while shifting/stretching start times.
        # Overlap still "matches" a shifted file one cue off, so test durations instead.
        same_dur = sum(1 for a, b in zip(ar_cues, src_cues) if abs(a["dur"] - b["dur"]) < 0.3) / len(ar_cues)
        same_start = sum(1 for a, b in zip(ar_cues, src_cues) if abs(a["start"] - b["start"]) < 0.3) / len(ar_cues)
        if same_dur >= 0.9 and same_start < 0.9:
            return [[(i, 1.0)] for i in range(len(ar_cues))], "index"
    return overlap_match(ar_cues, src_cues, tol), "time"


def lint_arabic(ar_path, src_path=None, glossary_path=None, cfg=None, review_csv=None, prefs_path=None,
                oracle_path=None, align="auto", genres=None, dossier_path=None):
    cfg = cfg or load_config()
    prefs = load_prefs(prefs_path or os.path.expanduser(
        cfg.get("user_prefs_path") or "~/.ams/user_preferences.json"))
    max_cpl, max_cps, max_lines = cfg["max_cpl"], cfg["max_cps"], cfg["max_lines"]
    latin_allow = {w.lower() for w in cfg.get("latin_allow", [])}
    banned = [normalize_ar(p) for p in cfg.get("banned_phrases", [])]
    dialect_phrases = [normalize_ar(p) for p in DIALECT_PHRASES + cfg.get("dialect_phrases", [])]

    tol = cfg["match_tolerance"]
    ar_all = parse_subtitle(ar_path, cfg)
    src_all = parse_subtitle(src_path, cfg) if src_path and os.path.exists(src_path) else []
    used_align = None
    if src_all and len(src_all) == len(ar_all) and align != "time":
        # re-synced pair with identical cue lists: align on the full lists before filtering
        pairs, used_align = align_source(ar_all, src_all, tol, align)
        keep = [i for i, c in enumerate(ar_all) if c["text"]]
        ar_cues = [ar_all[i] for i in keep]
        matches = [[src_all[j] for j, _ in pairs[i] if src_all[j]["text"]] for i in keep]
        src_for_oracle = [src_all[max(pairs[i], key=lambda h: h[1])[0]] if pairs[i] else None for i in keep]
    else:
        ar_cues = [c for c in ar_all if c["text"]]
        src_cues = [c for c in src_all if c["text"]]
        if src_cues:  # signs in the source must not be matched to dialogue
            used_align = "time"
            src_dialogue = [c for c in src_cues if not c["is_sign"]]
            src_signs = [c for c in src_cues if c["is_sign"]]
            m_dlg = overlap_match(ar_cues, src_dialogue, tol)
            m_sgn = overlap_match(ar_cues, src_signs, tol)
            matches = [[src_signs[i] for i, _ in ms] if c["is_sign"] else [src_dialogue[i] for i, _ in md]
                       for c, md, ms in zip(ar_cues, m_dlg, m_sgn)]
        else:
            matches = [[] for _ in ar_cues]
        src_for_oracle = [(max(m, key=lambda c: c["dur"]) if m else None) for m in matches]

    # oracle (es/pt): matched by time to the SOURCE cue (both keep original timing), else to Arabic
    oracle_hits = [[] for _ in ar_cues]
    oracle_align = None
    oracle_paths = [oracle_path] if isinstance(oracle_path, str) else list(oracle_path or [])
    oracle_paths = [x for x in oracle_paths if x and os.path.exists(x)]
    src_lang = detect_lang(" ".join(c["text"] for c in src_all[:600] if c["text"])) if src_all else "en"
    if src_lang in QA_ORACLE_LANGS:
        # a Spanish/Portuguese SOURCE is itself the gender/number reference: cross-check against it
        oracle_paths = [src_path]
        qa_groups = [(src_lang, [src_path], [[c for c in src_all if c["text"] and not c["is_sign"]]])]
    elif oracle_paths:
        # automatic cross-check reads Spanish/Portuguese only; ru/uk/pl/ja helpers are translator hints
        qa_groups = [g for g in oracle_groups(oracle_paths, cfg, primary=src_path) if g[0] in QA_ORACLE_LANGS]
        oracle_paths = qa_groups[0][1] if qa_groups else []
    if oracle_paths:
        lists = qa_groups[0][2]
        # Same timeline as the source? (EN 142.7 min vs ES 140.0 min = frame-rate/drift):
        # estimate scale+offset first, or the second half matches lines from other scenes.
        # Several files (one Spanish file per episode for a merged E01-E02 source) are placed in turn.
        ref = [c for c in src_all if c["text"] and not c["is_sign"]] or ar_cues
        orc, infos, usable = align_many(ref, lists)
        oracle_align = infos[0] if len(infos) == 1 else {"usable": usable, "files": infos}
        if not usable:
            orc = []  # a misaligned oracle gives confident wrong verdicts: disable it
        if src_all:
            anchors = [c if c is not None else a for c, a in zip(src_for_oracle, ar_cues)]
            anchors = [dict(c, id=k) for k, c in enumerate(anchors)]
            om = overlap_match(anchors, orc, tol)
        else:
            om = overlap_match(ar_cues, orc, tol)
        oracle_hits = [[(orc[j]["text"], iou) for j, iou in h] for h in om]
    glossary = load_glossary(glossary_path)
    terms = load_terms(cfg.get("terms_glossary") if isinstance(cfg, dict) else None)
    # genre packs (references/genres): from metadata.json next to the subtitle, plus --genres
    meta = genre_packs.find_metadata(ar_path, src_path)
    pack_terms = []
    for k, v in genre_packs.load_for_work(meta, genres, cross_genre=True).items():
        if v.get("forbidden"):
            pack_terms.append((k, v, list(v.get("ar") or []), [normalize_ar(f) for f in v["forbidden"]]))
    for src, _, _ in glossary:
        latin_allow.update(w.lower() for w in LATIN_WORD_RE.findall(src))

    keys = ["cpl", "cps", "too_many_lines", "trailing_period", "persian_chars", "space_before_punct",
            "latin_punct", "unanchored_punct", "dangling_break", "dialect", "translationese", "user_pref", "latin_leftover", "source_credit",
            "negation_mismatch", "lost_question", "oracle_gender", "oracle_number", "lost_dual", "glossary_missing", "glossary_forbidden", "term_wrong", "grammar_demonstrative",
            "grammar_pronoun_number", "grammar_verb_noun", "grammar_dual_predicate", "grammar_fronted_subject",
            "grammar_imperative", "grammar_dual_plural", "tag_language", "spelling_triple",
            "name_variant", "char_gender", "addressee_switch", "no_source_match"]
    stats = {"total_cues": len(ar_cues), "dialogue_cues": sum(1 for c in ar_cues if not c["is_sign"]),
             "sign_cues": sum(1 for c in ar_cues if c["is_sign"]), **{k: 0 for k in keys}}
    flagged = []
    ar_cues_index = {c["id"]: i for i, c in enumerate(ar_cues)}
    from character_gender import check_line as char_gender_line, load_cast
    cast = load_cast(dossier_path)

    for ci, (cue, hits, ohits) in enumerate(zip(ar_cues, matches, oracle_hits)):
        reasons = []

        def flag(key, why):
            stats[key] += 1
            reasons.append(why)

        lines = cue["lines"]
        plain_lines = [strip_invisible(TAG_RE.sub("", l)).replace("\\h", " ").strip() for l in lines]
        plain_lines = [l for l in plain_lines if l]
        full = " ".join(plain_lines)
        full_n = normalize_ar(full)
        if not re_arabic(full):
            if not cue["is_sign"] and LATIN_WORD_RE.search(full):
                if is_credit_line(full):
                    flag("source_credit", "SourceCredit(سطر حقوق ملف المصدر: احذفه أو ضع حقوقك العربية)")
                else:
                    flag("latin_leftover", "Untranslated")
                flagged.append(row(cue, hits, lines, reasons))
            continue

        # ---- structural (dialogue only for length/speed)
        if not cue["is_sign"]:
            vis = [visible_len(l) for l in lines]
            if any(v > max_cpl for v in vis):
                flag("cpl", f"CPL>{max_cpl}" + (" (single line: renderer will auto-wrap anywhere; add \\N)"
                                                  if len(plain_lines) == 1 else ""))
            cps = sum(vis) / cue["dur"]
            if cps > max_cps:
                flag("cps", f"CPS={cps:.1f}>{max_cps}")
            if len(plain_lines) > max_lines:
                flag("too_many_lines", f"Lines={len(plain_lines)}>{max_lines}")
        if any(l.endswith(".") and not l.endswith("..") for l in plain_lines):
            flag("trailing_period", "TrailingPeriod")
        if "ی" in full or "ک" in full:
            flag("persian_chars", "PersianChar(ی/ک)")
        if re.search(r"\s+[؟!،؛:]", full):
            flag("space_before_punct", "SpaceBeforePunct")
        if LATIN_PUNCT_RE.search(full):
            flag("latin_punct", "LatinPunct(?,;→؟،؛)")
        for l in lines:
            raw_l = TAG_RE.sub("", l).rstrip()
            core = raw_l.rstrip("\u200e\u200f")
            if re_arabic(core) and END_NEUTRAL_RE.search(core) and not raw_l.endswith("\u200f"):
                flag("unanchored_punct", "UnanchoredPunct(أضف RLM بعد علامة الترقيم)")
                break

        # ---- linguistic
        for k, l in enumerate(plain_lines[:-1]):
            nxt = plain_lines[k + 1]
            if is_speaker_line(nxt) or is_speaker_line(l) or re.search(r"[؟?!.…،,:؛»\"]\W*$", l):
                continue  # next line is another speaker, or this line ends a clause/quote
            w = words(normalize_ar(l))
            if w and w[-1] == "بعد" and re.search(r"بُعد\W*$", strip_invisible(TAG_RE.sub("", l))):
                continue  # بُعد = dimension (noun)
            if w and w[-1] in DANGLING:
                flag("dangling_break", f"DanglingBreak({w[-1]})")
                break
        if not cfg.get("allow_dialect"):
            found = sorted({w for w in words(full_n) if w in DIALECT}
                           | {p for p in dialect_phrases if p and p in full_n})
            if found:
                # "إيه..." used for Um/Uh is a hesitation sound: say what to write instead
                hes = "ايه" in found and re.search(r"(?:^|\s|-)إ?ا?يه\s*(?:\.\.\.|…|،)", full)
                flag("dialect", "Dialect(" + "،".join(found) + ")" + (" — تردد: اكتب «أمم…» أو «إمم…»" if hes else ""))
        tl = [label for rx, label in TRANSLATIONESE if rx.search(full_n)] + [p for p in banned if p and p in full_n]
        if tl:
            flag("translationese", "Translationese(" + "؛ ".join(tl) + ")")
        padded = " " + re.sub(r"[^\u0621-\u064A\s]", " ", full_n) + " "
        for avoid_n, avoid, prefer in prefs:
            if (" " + avoid_n.strip() + " ") in padded:
                flag("user_pref", f"UserPref({avoid}→{prefer or 'حذف'})")
        latin = [w for w in LATIN_WORD_RE.findall(full) if w.lower() not in latin_allow]
        if latin:
            flag("latin_leftover", "Latin(" + ",".join(latin[:4]) + ")")

        # ---- source-aware
        src_txt = " ".join(h["text"] for h in hits)
        if src_all and not hits and not cue["is_sign"]:
            flag("no_source_match", "NoSourceMatch")
        if src_txt and src_lang != "en":
            # Spanish/Portuguese/Japanese source: the English-only checks (idioms, dual, glossary
            # keyed on English) would be blind or noisy; keep negation (es/pt) and the question mark
            if not cue["is_sign"] and src_lang in ("es", "pt") and SRC_NEG_ES_RE.search(SRC_NEG_ES_IDIOMS_RE.sub(" ", src_txt)) \
                    and not AR_NEG_RE.search(" " + full_n + " "):
                flag("negation_mismatch", "PossibleDroppedNegation")
            # Japanese «いいか？», «…かな？» are often not questions: no question-mark check there
            if not cue["is_sign"] and src_lang != "ja" and re.search(r"[?？]", src_txt) and "؟" not in full and "?" not in full:
                flag("lost_question", "LostQuestionMark")
            src_txt = ""  # nothing below applies to a non-English source
        if src_txt:
            neg_src = SRC_NEG_IDIOMS_RE.sub(" ", src_txt)
            # «My legs wouldn't move» -> «قدماي تجمدتا»: the Arabic says the same thing without a
            # negation word. Only when the Arabic really says froze/stuck; «قدماي تحركتا» is still flagged.
            if STUCK_AR_RE.search(full_n):
                neg_src = STUCK_EN_RE.sub(" ", neg_src)
            # a sign's time span overlaps unrelated dialogue: negation/question checks are dialogue-only
            if not cue["is_sign"] and SRC_NEG_RE.search(neg_src) and not AR_NEG_RE.search(" " + full_n + " "):
                flag("negation_mismatch", "PossibleDroppedNegation")
            if not cue["is_sign"] and "?" in src_txt and "؟" not in full and "?" not in full:
                flag("lost_question", "LostQuestionMark")
            if not cue["is_sign"]:
                ld = lost_dual(src_txt, " ".join(lines))
                if ld:
                    flag("lost_dual", ld)
            ar_words = {strip_prefix(w) for w in words(full_n)} | set(words(full_n))
            for src, allowed, forbidden in glossary:
                if not src_has(src, src_txt):
                    continue
                if not any(term_present(a, full_n) for a in allowed):
                    flag("glossary_missing", f"Glossary({src}->{'/'.join(allowed)})")
                    # spelling variant of THIS name (source says the name is in this line)
                    for form in (a for a in allowed if " " not in a and len(a) >= 4):
                        near = [w for w in ar_words if lev1(w, form)]
                        if near:
                            flag("name_variant", f"NameVariant({near[0]}≈{form})")
                            break
        if ohits and not cue["is_sign"]:
            # English of the 3 cues before (who is being addressed is often said just before)
            ctx = " ".join(h["text"] for m in matches[max(0, ci - 3):ci] for h in m)
            en_src = src_lang == "en"  # the English source/context only refines English-based guesses
            for r in oracle_mismatch_multi(" ".join(lines), ohits,
                                           source=" ".join(h["text"] for h in hits) if en_src else "",
                                           context=ctx if en_src else "",
                                           check_singular_vs_dual=cfg.get("oracle_check_singular_vs_dual", True)):
                flag("oracle_number" if r.startswith("OracleNumber") else "oracle_gender", r)
        for gkey, why in grammar_issues(full_n, src_txt or "", full):
            flag(gkey, why)
        if src_txt:
            src_window = " ".join(h["text"] for m in matches[max(0, ci - 3):min(len(matches), ci + 4)] for h in m)
            present = [(src, allowed, forbidden) for src, allowed, forbidden, entry in terms
                       if genre_packs.term_in(src, src_txt, entry=entry, context=src_window)]
            present += [(src, allowed, forbidden) for src, entry, allowed, forbidden in pack_terms
                        if genre_packs.term_in(src, src_txt, entry=entry, context=src_window)]
            for src, allowed, forbidden in present:
                # word edges (مت ≠ المتعجرف); a word another term of this line needs is not wrong
                # («a pistol and a rifle» -> «مسدس وبندقية»: مسدس is right for pistol)
                other = [normalize_ar(a) for s2, al2, _ in present if s2 != src for a in al2]
                bad = [f for f in genre_packs.forbidden_hits(forbidden, full_n)
                       if not any(genre_packs.forbidden_hits([f], a) for a in other)]
                if bad:
                    flag("term_wrong", f"Term({src}: not {bad[0]}; use {' / '.join(allowed)})")
        for src, allowed, forbidden in glossary:
            if src_txt and not src_has(src, src_txt):
                continue  # the term is not in this source line (no English source: checked everywhere)
            bad = [f for f in forbidden if f and f in full_n]
            if bad:
                flag("glossary_forbidden", f"Forbidden({bad[0]}; use {allowed[0]})")

        if cast and not cue["is_sign"]:
            en_for_cast = " ".join(h["text"] for h in hits) if src_lang == "en" else ""
            for r in char_gender_line(full, en_for_cast, cast):
                flag("char_gender", r)

        if reasons:
            flagged.append(dict(row(cue, hits, lines, reasons), _dur=cue["dur"]))

    # the same person addressed in the plural, then in the feminine, in consecutive lines
    if src_lang == "en":
        from character_gender import addressee_switches
        sw_rows = [(ci, c["start"], c["end"], c["text"], " ".join(h["text"] for h in hits))
                   for ci, (c, hits) in enumerate(zip(ar_cues, matches)) if not c["is_sign"]]
        by_id = {r["id"]: r for r in flagged}
        for ci, why in sorted(addressee_switches(sw_rows).items()):
            c, hits = ar_cues[ci], matches[ci]
            stats["addressee_switch"] += 1
            if c["id"] in by_id:
                by_id[c["id"]]["reasons"] += ", " + why
            else:
                flagged.append(dict(row(c, hits, c["lines"], [why]), _dur=c["dur"]))
        flagged.sort(key=lambda r: ar_cues_index.get(r["id"], 0))

    shorten_rows = [r for r in flagged if reasons_are_mechanical(r["reasons"])
                    and re.search(r"(?:^|, )(?:CPS|CPL|Lines=)", r["reasons"])]
    shorten_path = None
    if review_csv:
        with open(review_csv, "w", encoding="utf-8-sig", newline="") as f:
            w = csv.DictWriter(f, fieldnames=["id", "time", "style", "source", "arabic", "reasons"],
                               extrasaction="ignore")
            w.writeheader()
            w.writerows(flagged)
        # Lines that are only too long / too fast: a short list to shorten, no scene reading needed
        shorten_path = os.path.splitext(review_csv)[0] + ".shorten.txt"
        tcps = float(cfg.get("target_cps", 17.0))
        with open(shorten_path, "w", encoding="utf-8") as f:
            f.write("# Shorten each line to at most max visible characters (spaces count, diacritics do not).\n"
                    "# Keep the meaning, names and gender forms. Write ONLY «id | new Arabic» lines into\n"
                    "# shorten.answer.txt (same folder), then: wire_packer.py patch <work> shorten.answer.txt --out <ar>\n")
            f.write("# Two speakers: «- first\\N- second». Count max over the whole line.\n")
            for r in shorten_rows:
                mx = max(10, int(r["_dur"] * tcps))
                parts = []
                for l in r["arabic"].split(" | "):
                    l = strip_invisible(l).strip()
                    if re.search(r"\s-$", l) or (l.endswith("-") and not l.startswith("-")):
                        l = "- " + l[:-1].strip()  # rendered end-dash back to the form the model writes
                    parts.append(l)
                f.write(f"[{r['id']}|max:{mx}] {(chr(92) + 'N').join(parts)}"
                        f"  «EN: {r['source']}»\n")

    return {
        "source_lang": src_lang,
        "stats": stats,
        "limits": {"max_cpl": max_cpl, "max_cps": max_cps, "max_lines": max_lines,
                   "config": cfg.get("_config_path", "defaults")},
        "source_alignment": used_align,
        "oracle_cues_matched": sum(1 for h in oracle_hits if h),
        **({"oracle_alignment": oracle_align} if oracle_align else {}),
        **({"oracle_warning": "Oracle could not be aligned with the source (different cut?): gender/number "
                              "oracle checks were DISABLED. Sync both to the video with ams_sync.py --oracle."}
           if oracle_align and not oracle_align["usable"] else {}),
        "flagged_count": len(flagged),
        "to_shorten": len(shorten_rows),
        "to_scene_review": sum(1 for r in flagged if not reasons_are_mechanical(r["reasons"])),
        **({"shorten_list": shorten_path} if shorten_path else {}),
        "sample_flagged": [{k: v for k, v in r.items() if k != "_dur"} for r in flagged[:15]],
    }


def re_arabic(s):
    return re.search(r"[ء-ي]", s) is not None


def row(cue, hits, lines, reasons):
    return {
        "id": cue["id"], "time": cue.get("time", ""),
        "style": cue.get("style", "") + (" [sign]" if cue.get("is_sign") else ""),
        "source": " ".join(h["text"] for h in hits),
        "arabic": " | ".join(lines), "reasons": ", ".join(reasons),
    }


def main():
    ap = argparse.ArgumentParser(description="AMS Post-Translation Arabic QA Linter (.srt/.vtt/.ass)")
    ap.add_argument("arabic_sub", help="Translated Arabic .srt / .vtt / .ass file")
    ap.add_argument("--source", help="Original source subtitle (matched by time overlap)")
    ap.add_argument("--glossary", help="Path to glossary.json")
    ap.add_argument("--dossier", help="characters_dossier.json: a known character's gender is checked "
                                      "against the Arabic around their name")
    ap.add_argument("--config", help="ams_config.json (limits)")
    ap.add_argument("--max-cpl", type=int)
    ap.add_argument("--max-cps", type=float)
    ap.add_argument("--allow-dialect", action="store_true")
    ap.add_argument("--review-csv", help="Write flagged lines to review.csv")
    ap.add_argument("--prefs", help="User preferences from diff_learner.py (default from ams_config.json)")
    ap.add_argument("--style-profile", help="style_profile.json from style_learner.py: the translator's form "
                    "(dialect, dash side) is not reported as an error")
    ap.add_argument("--genres", nargs="*", default=[],
                    help="extra genre packs (references/genres), e.g. sports; metadata.json adds the rest")
    ap.add_argument("--oracle", nargs="+", help="Spanish/Portuguese subtitle(s) for gender/number cross-checks; "
                    "several files = one per episode of a merged source, in order")
    ap.add_argument("--align", choices=["auto", "time", "index"], default="auto",
                    help="How to pair Arabic with --source (auto: index when re-synced with same cue count)")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.max_cpl:
        cfg["max_cpl"] = args.max_cpl
    if args.max_cps:
        cfg["max_cps"] = args.max_cps
    if args.allow_dialect:
        cfg["allow_dialect"] = True
    if args.style_profile and os.path.exists(args.style_profile):
        o = json.load(open(args.style_profile, encoding="utf-8")).get("qa_overrides") or {}
        for k in ("allow_dialect", "dialogue_dash_position"):
            if k in o:
                cfg[k] = o[k]

    res = lint_arabic(args.arabic_sub, args.source, args.glossary, cfg, args.review_csv, args.prefs,
                      args.oracle, args.align, args.genres, dossier_path=args.dossier)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
