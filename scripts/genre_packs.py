#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Genre Packs: context-aware slang and jargon by kind of film, so the model knows what a
phrase means before translating it, and arabic_post_qa.py catches literal mistranslations
without false alarms.

references/genres/<pack>.json   one file per kind of film (street_slang, police_crime,
                                military_war, scifi_space, fantasy, horror, romance, western,
                                old_hollywood, modern_slang, sports, anime, legal_medical)
Each entry:
  "phrase": {
    "means": "...",
    "ar": [good renderings],
    "forbidden": [literal renderings that are ALWAYS wrong for this sense],   # optional
    "variants": [inflections / contractions / phrasing variants],             # optional
    "when": [context clues that must appear nearby for ambiguous words],      # optional
    "unless": [local words that mark a literal sense and suppress the rule],  # optional
    "cross_genre": true|false,  # unambiguous idioms useful even in other genres (optional)
    "case_sensitive": true|false                                              # optional
  }

Which packs a work gets:
  - legal_medical always
  - from the genres in metadata.json (metadata_fetcher.py writes them): Crime -> police_crime +
    street_slang, War -> military_war, Science Fiction -> scifi_space, and so on (GENRE_MAP)
  - from the year: before 1965 -> old_hollywood, 2012 and later -> modern_slang
  - AniList (anime) -> anime, plus only the fantasy / sci-fi / romance / horror / sports packs
  - any pack named with --genres (sports has no TMDB genre: pass it by hand)
  - load_for_work() also adds unambiguous "cross_genre" entries (e.g. "goeth", "hail mary",
    "fire in the hole", context-gated baseball "walk") from other packs without diluting
    the primary work packs.

Usage (to see what a work gets):
  genre_packs.py --metadata metadata.json [--genres sports] [--source en.srt]
  (--source lists the phrases of those packs that occur in the English)
"""
import argparse
import functools
import json
import os
import re

PACK_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "references", "genres")
ALWAYS = ["legal_medical"]
GENRE_MAP = {
    "crime": ["police_crime", "street_slang"],
    "action": ["police_crime", "street_slang"],
    "action & adventure": ["police_crime", "street_slang"],
    "thriller": ["police_crime"],
    "mystery": ["police_crime"],
    "mystery & thriller": ["police_crime"],
    "war": ["military_war"],
    "war & politics": ["military_war"],
    "science fiction": ["scifi_space"],
    "sci-fi": ["scifi_space"],
    "sci-fi & fantasy": ["scifi_space", "fantasy"],
    "fantasy": ["fantasy"],
    "dark fantasy": ["fantasy", "horror"],
    "urban fantasy": ["fantasy", "police_crime"],
    "horror": ["horror"],
    "supernatural": ["horror"],
    "romance": ["romance"],
    "rom-com": ["romance", "street_slang"],
    "romantic comedy": ["romance", "street_slang"],
    "western": ["western"],
    "comedy": ["street_slang"],
    "mecha": ["scifi_space", "military_war"],
    "sports": ["sports"],
    "noir": ["police_crime", "old_hollywood"],
    "film noir": ["police_crime", "old_hollywood"],
    "psychological": [],
    "drama": [],
    "family": [],
    "animation": [],
}
ANIME_OK = {"fantasy", "scifi_space", "romance", "horror", "sports", "military_war"}


def available():
    return sorted(f[:-5] for f in os.listdir(PACK_DIR) if f.endswith(".json")) if os.path.isdir(PACK_DIR) else []


def _year(meta):
    y = meta.get("year") or str(meta.get("release_date") or "")[:4]
    try:
        return int(y)
    except (TypeError, ValueError):
        return None


def _is_anime(meta):
    meta = meta or {}
    return meta.get("source") == "anilist" or meta.get("media_type") == "anime"


def packs_for(meta=None, extra=None):
    """Pack names for a work: always + genres + era + anything named by hand."""
    meta = meta or {}
    names = list(ALWAYS)
    anime = _is_anime(meta)
    if anime:
        names.append("anime")
    for g in meta.get("genres") or []:
        for p in GENRE_MAP.get(str(g).strip().lower(), []):
            if not anime or p in ANIME_OK:
                names.append(p)
    y = _year(meta)
    if y and not anime:
        if y < 1965:
            names.append("old_hollywood")
            names = [n for n in names if n != "street_slang"]
        elif y >= 2012:
            names.append("modern_slang")
    for e in extra or []:
        e = str(e).strip().lower()
        if e:
            names.extend(GENRE_MAP.get(e, [e]))
    have = set(available())
    out = []
    for n in names:
        if n in have and n not in out:
            out.append(n)
    return out


def find_metadata(*paths):
    """metadata.json next to (or one folder above) any of the given files or folders."""
    for p in paths:
        if not p:
            continue
        d = p if os.path.isdir(p) else os.path.dirname(os.path.abspath(p))
        for cand in (os.path.join(d, "metadata.json"), os.path.join(os.path.dirname(d), "metadata.json")):
            if os.path.exists(cand):
                try:
                    return json.load(open(cand, encoding="utf-8-sig"))
                except Exception:
                    return None
    return None


def load(names, cross_genre=False, meta=None):
    """{phrase: entry} from the named packs (later packs do not override earlier ones).
    When cross_genre=True, also includes unambiguous entries marked cross_genre=true from
    the remaining packs (tagged _cross=True so work packs keep higher hint priority)."""
    out = {}
    seen = set()
    for n in names:
        seen.add(n)
        p = os.path.join(PACK_DIR, f"{n}.json")
        if not os.path.exists(p):
            continue
        for k, v in json.load(open(p, encoding="utf-8-sig")).items():
            if not k.startswith("_") and isinstance(v, dict) and k not in out:
                out[k] = dict(v, pack=n, _cross=False)
    if cross_genre:
        y = _year(meta or {})
        anime = _is_anime(meta)
        for n in available():
            if n in seen:
                continue
            if n == "anime" and not anime:
                continue
            if n == "modern_slang" and y and y < 1965:
                continue
            p = os.path.join(PACK_DIR, f"{n}.json")
            for k, v in json.load(open(p, encoding="utf-8-sig")).items():
                if not k.startswith("_") and isinstance(v, dict) and v.get("cross_genre") and k not in out:
                    out[k] = dict(v, pack=n, _cross=True)
    return out


def load_for_work(meta=None, extra=None, cross_genre=True):
    """Convenience loader used by wire_packer.py and arabic_post_qa.py."""
    return load(packs_for(meta, extra), cross_genre=cross_genre, meta=meta)


def _norm_en(s):
    if not s:
        return ""
    return (
        s.replace("\\N", " ")
        .replace("\\h", " ")
        .replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


@functools.lru_cache(maxsize=4096)
def _compile_pat(pat, case_sensitive=False):
    if pat.startswith("-"):
        return re.compile(rf"\w{re.escape(pat)}(?!\w)", re.I)
    flags = 0 if (case_sensitive or (pat.isupper() and len(pat) <= 5)) else re.I
    parts = [re.escape(p) for p in pat.split(" ")]
    body = r"\s+".join(parts)
    left = r"(?<!\w)" if (pat[0].isalnum() or pat[0] == "_") else ""
    right = r"(?!\w)"
    return re.compile(left + body + right, flags)


def _any_match(patterns, text, case_sensitive=False):
    for p in patterns:
        if p and _compile_pat(p, case_sensitive).search(text):
            return True
    return False


def term_in(term, text, entry=None, context=None):
    """Context-aware phrase match: word edges, "-san" style suffixes attach to a name,
    short ALL-CAPS abbreviations (GOAT, OR, DOA) match case-sensitively. If `entry` is
    passed, also checks `variants`, suppresses local `unless` hits, and requires `when`
    clues within `context` (or +-5 lines in multi-line batches)."""
    if not term or not text:
        return False
    norm_text = _norm_en(text)
    if not entry:
        return _compile_pat(term).search(norm_text) is not None

    patterns = [term] + list(entry.get("variants") or [])
    case_sens = bool(entry.get("case_sensitive"))
    when_pats = list(entry.get("when") or [])
    unless_pats = list(entry.get("unless") or [])

    if "\n" not in norm_text:
        if not _any_match(patterns, norm_text, case_sens):
            return False
        if unless_pats and _any_match(unless_pats, norm_text):
            return False
        if when_pats:
            win = norm_text + (" " + _norm_en(context) if context else "")
            if not _any_match(when_pats, win):
                return False
        return True

    lines = norm_text.split("\n")
    ext_ctx = (" " + _norm_en(context)) if context else ""
    for i, line in enumerate(lines):
        if not _any_match(patterns, line, case_sens):
            continue
        if unless_pats and _any_match(unless_pats, line):
            continue
        if when_pats:
            win = " ".join(lines[max(0, i - 5):min(len(lines), i + 6)]) + ext_ctx
            if not _any_match(when_pats, win):
                continue
        return True
    return False


@functools.lru_cache(maxsize=4096)
def _compile_forbidden(f_norm):
    """Word-boundary + standard Arabic proclitic matcher so short forbidden words never
    collide with unrelated substrings (e.g. هز vs جاهزون، رمت vs احترمت، سول vs رسول)."""
    raw_words = [w for w in f_norm.strip().split() if w]
    if not raw_words:
        return None
    parts = [re.escape(w) for w in raw_words]
    if len(parts) == 1:
        w = raw_words[0]
        esc = parts[0]
        if w.startswith("ال") and len(w) > 2:
            pref = rf"(?:[وفبكس]?{esc}|[وف]?ل{re.escape(w[1:])})"
        elif len(w) <= 3:
            pref = rf"(?:(?:[وفبكس]?ال|لل|[وف])?{esc})"
        else:
            pref = rf"(?:(?:[وفبكس]?(?:ال)?|لل)?{esc})"
        # «مسدساً» (accusative tanween, normalized «مسدسا») and «مسدسي» are still the word
        suf = r"" if w.endswith("ي") else r"(?:[اهكي]|ها|هم|هما|هن|كم|كما)?"
        return re.compile(rf"(?<![ء-يA-Za-z0-9]){pref}{suf}(?![ء-يA-Za-z0-9])")

    first = raw_words[0]
    p0 = parts[0]
    if first.startswith("ال") and len(first) > 2:
        first_re = rf"(?:[وفبكس]?{p0}|ل{re.escape(first[1:])})"
    else:
        first_re = rf"(?:(?:[وفبكس]?(?:ال)?|لل)?{p0})"
    rest = []
    for p, raw in zip(parts[1:], raw_words[1:]):
        if raw.startswith("ال") and len(raw) > 2:
            rest.append(rf"\s+(?:{p}|ل{re.escape(raw[1:])})")
        else:
            rest.append(rf"\s+(?:[وفبكل]?(?:ال)?)?{p}")
    return re.compile(rf"(?<![ء-يA-Za-z0-9]){first_re}{''.join(rest)}(?![ء-يA-Za-z0-9])")


def forbidden_hits(forbidden, ar_norm):
    """Return all forbidden phrases from `forbidden` that appear cleanly in normalized Arabic."""
    if not forbidden or not ar_norm:
        return []
    hits = []
    for f in forbidden:
        if not f:
            continue
        rx = _compile_forbidden(f)
        if rx and rx.search(ar_norm):
            hits.append(f)
    return hits


def _hint_priority(item):
    k, v = item
    is_cross = 1 if v.get("_cross") else 0
    is_always = 1 if v.get("pack") in ALWAYS else 0
    has_forbidden = 0 if v.get("forbidden") else 1
    is_single = 0 if (" " in k or "-" in k) else 1
    return (is_cross, is_always, has_forbidden, is_single)


def hints(entries, text, limit=25, context=None):
    """Lines for the top of a batch: matched phrases sorted by work relevance & risk."""
    matched = []
    for k, v in entries.items():
        if term_in(k, text, entry=v, context=context):
            ar = " / ".join(v.get("ar") or [])
            bad = "، ".join(v.get("forbidden") or [])
            line = f"{k} = {v.get('means', '')}"
            if ar:
                line += f" ← {ar}"
            if bad:
                line += f" (لا: {bad})"
            matched.append(((k, v), line))
    matched.sort(key=lambda x: _hint_priority(x[0]))
    return [line for _, line in matched[:limit]]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--metadata")
    ap.add_argument("--genres", nargs="*", default=[])
    ap.add_argument("--source")
    ap.add_argument("--no-cross-genre", action="store_true")
    a = ap.parse_args()
    meta = json.load(open(a.metadata, encoding="utf-8-sig")) if a.metadata else None
    names = packs_for(meta, a.genres)
    print("packs:", ", ".join(names))
    if a.source:
        import sys
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from ams_common import parse_subtitle
        text = "\n".join(c["text"] for c in parse_subtitle(a.source))
        entries = load_for_work(meta, a.genres, cross_genre=not a.no_cross_genre)
        for h in hints(entries, text, limit=500):
            print("  " + h)


if __name__ == "__main__":
    main()
