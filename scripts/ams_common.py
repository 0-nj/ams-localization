#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS shared helpers: one source of truth for limits, subtitle parsing (.srt / .vtt / .ass),
Arabic normalization and time-overlap matching. Imported by wire_packer.py,
arabic_post_qa.py, dual_source_matcher.py, subtitle_quality_audit.py, diff_learner.py.

Limits are read from (first found):
  1. --config path passed to a script
  2. AMS_CONFIG environment variable
  3. <skill root>/ams_config.json
  4. DEFAULTS below
"""
import json
import os
import re

DEFAULTS = {
    "max_cpl": 40,          # visible chars per line (no tags / BiDi marks / diacritics)
    "max_lines": 2,         # lines per cue
    "target_cps": 17.0,     # budget used by wire_packer when computing [id|max:N]
    "max_cps": 19.0,        # hard ceiling checked by arabic_post_qa
    "scene_gap": 3.5,       # silence (s) that starts a new scene in wire_packer
    "fold_gap": 0.1,        # max gap (s) between frames of one animated .ass sign
    "match_tolerance": 0.4, # time tolerance (s) for source<->target matching
    "allow_dialect": False, # True = do not flag colloquial words
    "latin_allow": [],      # Latin words allowed in Arabic output (e.g. "OK", "CEO")
    # Style names treated as signs/typesetting (CPS/CPL skipped). "Top" alone is NOT here:
    # many fansubs use it for dialogue moved to the top of the screen.
    "sign_styles": ["sign", "signs", "os", "on top", "ontop", "on screen", "onscreen", "title", "note", "typeset", "ts"],
    "ass_dialogue_font": "Dubai",
    "ass_sign_font": "Dubai Bold",
    "ass_font_scale": 1.3,  # applied ONLY to dialogue styles whose Latin font was replaced
    "dialogue_dash_position": "start",  # "start" = Arabic subtitling norm (Netflix AR); "end" = left side
    # External tools: leave "" for auto-detection (skill bin/ folder, then the system PATH)
    "tools": {"ffmpeg": "", "ffprobe": "", "lapse": "", "alass": "", "ffsubsync": "", "autosubsync": ""},
    # API keys (SubDL, SubSource, TMDB). Env vars SUBDL_API_KEY, SUBSOURCE_API_KEY,
    # TMDB_API_KEY, TMDB_BEARER_TOKEN override the file. Keep this file OUT of the skill folder.
    "api_keys_file": "~/.ams/api_keys.json",
    "user_prefs_path": "~/.ams/user_preferences.json",
}

TOOL_NAMES = {  # executable names to look for, per tool
    "ffmpeg": ["ffmpeg"], "ffprobe": ["ffprobe"], "lapse": ["lapse"],
    "alass": ["alass-cli", "alass"], "ffsubsync": ["ffsubsync"], "autosubsync": ["AutoSubSync", "autosubsync"],
}

TIME_RE = re.compile(  # SRT (00:00:01,000) and VTT (00:01.000 or 00:00:01.000)
    r"(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(?:(\d{1,2}):)?(\d{2}):(\d{2})[,.](\d{3})"
)
SRT_TIME_RE = TIME_RE  # backwards-compatible name
ASS_DIALOGUE_RE = re.compile(
    r"^(Dialogue:\s*(?:Marked=)?(\d+),(\d+:\d{2}:\d{2}\.\d{2}),(\d+:\d{2}:\d{2}\.\d{2}),([^,]*),([^,]*),"
    r"(\d+),(\d+),(\d+),([^,]*),)(.*)$"
)
TAG_RE = re.compile(r"<[^>]+>|\{[^}]*\}")
SIGN_TAG_RE = re.compile(r"\\(pos|move|clip|iclip|org|frz?|fr[xy]|fax|fay|kf?|ko|p[1-9])")
DIACRITICS_RE = re.compile(r"[ً-ٰٟ]")
INVISIBLE_RE = re.compile(r"[ـ​-‏‪-‮⁦-⁩﻿]")
ALEF_RE = re.compile(r"[آأإٱ]")  # آ أ إ ٱ -> ا
ARABIC_RE = re.compile(r"[ء-ي]")
MOJIBAKE_RE = re.compile(r"[ØÙÚÛÃÂ][\x80-\xBFŒ-™]")


def skill_root():
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_config(path=None):
    cfg = json.loads(json.dumps(DEFAULTS))  # deep copy
    for p in (path, os.environ.get("AMS_CONFIG"), os.path.join(skill_root(), "ams_config.json")):
        if p and os.path.exists(p):
            with open(p, "r", encoding="utf-8-sig") as f:
                user = json.load(f)
            tools = dict(cfg["tools"], **(user.pop("tools", {}) or {}))
            cfg.update(user)
            cfg["tools"] = tools
            cfg["_config_path"] = p
            break
    return cfg


def find_tool(name, cfg=None):
    """Path of an external tool, or None. Order: ams_config.json "tools" -> the skill's bin/
    folder (searched two levels deep, e.g. bin/alass-windows64/bin/alass-cli.exe) -> PATH."""
    import shutil
    cfg = cfg or load_config()
    configured = os.path.expandvars(os.path.expanduser((cfg.get("tools") or {}).get(name) or ""))
    if configured:
        if os.path.isfile(configured):
            return configured
        found = shutil.which(configured)
        if found:
            return found
    names = TOOL_NAMES.get(name, [name])
    exts = ["", ".exe"] if os.name == "nt" else ["", ".exe"]
    bin_dir = os.path.join(skill_root(), "bin")
    if os.path.isdir(bin_dir):
        for root, dirs, files in os.walk(bin_dir):
            if root[len(bin_dir):].count(os.sep) > 3:
                dirs[:] = []
                continue
            for n in names:
                for e in exts:
                    if n + e in files:
                        return os.path.join(root, n + e)
    for n in names:
        found = shutil.which(n)
        if found:
            return found
    return None


def tool_env(cfg=None):
    """Environment whose PATH includes the folder of the configured ffmpeg, so sync engines
    that call ffmpeg themselves find it."""
    env = os.environ.copy()
    ff = find_tool("ffmpeg", cfg)
    if ff:
        env["PATH"] = os.path.dirname(ff) + os.pathsep + env.get("PATH", "")
    return env


def load_api_keys(cfg=None):
    """{'subdl': {...}, 'subsource': {...}, 'tmdb': {...}} from api_keys_file + env vars.
    File format: {"services": {"subdl": {"api_key": ""}, "subsource": {"api_key": ""},
                               "tmdb": {"api_key": "", "bearer_token": ""}}}"""
    cfg = cfg or load_config()
    services = {}
    path = os.path.expanduser(cfg.get("api_keys_file") or "")
    if path and os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8-sig") as f:
                services = json.load(f).get("services", {}) or {}
        except Exception:
            services = {}
    env = os.environ
    for svc, key, var in (("subdl", "api_key", "SUBDL_API_KEY"), ("subsource", "api_key", "SUBSOURCE_API_KEY"),
                          ("tmdb", "api_key", "TMDB_API_KEY"), ("tmdb", "bearer_token", "TMDB_BEARER_TOKEN")):
        if env.get(var):
            services.setdefault(svc, {})[key] = env[var]
    services["_file"] = path
    return services


def decode_bytes(raw):
    """Returns (text, encoding). UTF-8 first; for legacy 8-bit files, cp1256 (Arabic) and
    cp1252 (Western) both 'succeed', so pick the one that yields real Arabic letters
    when the file is Arabic and the one without Arabic when it is not."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):  # UTF-16 with BOM (Windows Notepad "Unicode")
        try:
            return raw.decode("utf-16"), "utf-16"
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "utf-8"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            pass
    cands = []
    for enc in ("cp1256", "cp1252", "latin-1"):
        try:
            cands.append((raw.decode(enc), enc))
        except UnicodeDecodeError:
            pass
    def score(item):
        text, enc = item
        letters = sum(1 for ch in text if ch.isalpha())
        arabic = len(ARABIC_RE.findall(text))
        ratio = arabic / max(1, letters)
        if enc == "cp1256":       # genuine Arabic text: a large share of letters are Arabic
            return ratio if ratio > 0.3 else -1
        return 0.25 - len(MOJIBAKE_RE.findall(text)) / max(1, letters)
    best = max(cands, key=score)
    return best


def read_text(path):
    return decode_bytes(open(path, "rb").read())[0]


def to_sec(h, m, s, ms):
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000.0


def ass_time(t):
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def is_sign_style(style, cfg=None):
    names = [s.lower() for s in (cfg or DEFAULTS)["sign_styles"]]
    st = (style or "").strip().lower()
    return any(st == n or st.startswith(n + " ") or st.startswith(n + "-") or st.startswith(n + "_")
               or st.endswith(" " + n) for n in names) or "sign" in st or "typeset" in st


def _cue(idx, start, end, lines, **extra):
    c = {"id": idx, "start": start, "end": end, "dur": max(0.01, end - start), "lines": lines,
         "text": TAG_RE.sub("", " ".join(lines)).replace("\\h", " ").strip()}
    c.update(extra)
    return c


def parse_srt(path):
    """SRT or WebVTT. Cues: {id, time, start, end, dur, lines, text, kind, is_sign}."""
    raw = read_text(path)
    cues = []
    for blk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
        lines = [l.strip() for l in blk.splitlines() if l.strip()]
        for i, l in enumerate(lines):
            m = TIME_RE.search(l)
            if m:
                g = m.groups()
                cues.append(_cue(len(cues) + 1, to_sec(*g[:4]), to_sec(*g[4:]), lines[i + 1:],
                                 time=l, kind="srt", is_sign=False))
                break
    return cues


def parse_ass(path, cfg=None):
    """Dialogue: lines only (Comment: ignored). `is_sign` = sign style or positioning/
    karaoke/drawing tags, so CPS/CPL rules can skip it. Lines keep \\N splits."""
    cues = []
    in_events = False
    for line in read_text(path).splitlines():
        s = line.strip()
        if s.startswith("["):
            in_events = s.lower() == "[events]"
            continue
        if not in_events:
            continue
        m = ASS_DIALOGUE_RE.match(s)
        if not m:
            continue
        _, layer, t1, t2, style, actor, _, _, _, effect, body = m.groups()
        sign = is_sign_style(style, cfg) or bool(SIGN_TAG_RE.search(body)) or bool(effect.strip())
        lines = [p for p in re.split(r"\\N", body.replace("\\n", "\\N"))]
        start, end = ass_time(t1), ass_time(t2)
        cues.append(_cue(len(cues) + 1, start, end, lines, kind="ass", is_sign=sign,
                         style=style.strip(), actor=actor.strip(), layer=int(layer),
                         time=f"{t1} --> {t2}"))
    return cues


def parse_subtitle(path, cfg=None):
    ext = os.path.splitext(path)[1].lower()
    if ext in (".ass", ".ssa"):
        return parse_ass(path, cfg)
    return parse_srt(path)


def strip_invisible(s):
    return INVISIBLE_RE.sub("", s)


def visible_len(s):
    """Length as the viewer reads it: no tags, no BiDi marks, no tatweel, no diacritics."""
    s = TAG_RE.sub("", s).replace("\\h", " ")
    return len(DIACRITICS_RE.sub("", strip_invisible(s)).strip())


def normalize_ar(s):
    """For comparisons only (never for output): drop tags, marks, diacritics; unify alef forms."""
    s = TAG_RE.sub("", s).replace("\\N", " ").replace("\\h", " ")
    s = DIACRITICS_RE.sub("", strip_invisible(s))
    return ALEF_RE.sub("ا", s)


def overlap_match(a_cues, b_cues, tolerance=0.4):
    """For every cue in a_cues, the list of (index into b_cues, iou) that overlap it in time.
    Robust to merged/split cues (unlike matching by line number)."""
    order = sorted(range(len(b_cues)), key=lambda k: b_cues[k]["start"])
    by_id = {}
    j0 = 0
    for a in sorted(a_cues, key=lambda c: c["start"]):
        lo, hi = a["start"] - tolerance, a["end"] + tolerance
        while j0 < len(order) and b_cues[order[j0]]["end"] < lo:
            j0 += 1
        hits = []
        j = j0
        while j < len(order) and b_cues[order[j]]["start"] <= hi:
            b = b_cues[order[j]]
            inter = max(0.0, min(a["end"], b["end"]) - max(a["start"], b["start"]))
            union = max(a["end"], b["end"]) - min(a["start"], b["start"])
            iou = inter / union if union > 0 else 0.0
            if iou > 0.15 or inter > 0.25:
                hits.append((order[j], iou))
            j += 1
        by_id[a["id"]] = hits
    return [by_id[c["id"]] for c in a_cues]


# ---------------------------------------------------------------- RTL anchoring

# a speaker dash at the start needs a space after it: «-5 درجات» is a minus sign, not a dash
SPEAKER_DASH_START = re.compile(r"^[‎‏\s]*-[‎‏\s]+(?=\S)")
SPEAKER_DASH_END = re.compile(r"[‎‏\s]+-[‎‏\s]*$")
# a trailing dash after the end of a sentence («من هناك؟ -») is a speaker dash in visual order;
# after a word («كنت سأقول -») it is an interrupted line
DASH_AFTER_PUNCT = re.compile(r"[؟?!.…][\"»)]*[‎‏\s]+-[‎‏\s]*$")
END_PUNCT = re.compile(r"[!؟?.,،؛:»\"…\-–—)\]}♪]$")


def is_speaker_line(line):
    """Dialogue line of a second speaker, whichever side the dash is on."""
    plain = TAG_RE.sub("", line)
    return bool(SPEAKER_DASH_START.match(plain) or SPEAKER_DASH_END.search(plain))


def anchor_rtl(text, dash_position="end", strip_italics=True):
    """Make Arabic lines render correctly in libass / players (lines split on \\N).
    - RLM at the start of every Arabic line, and after final punctuation (! ؟ … - —).
    - Speaker dash: "end" -> moved to the end of the line so it is drawn on the LEFT, beside
      ؟ and ! ("قلتِ لي إنه... -"); "start" -> kept at the start, drawn on the right
      ("- قلتِ لي إنه..."). Only a hyphen followed by text counts as a speaker dash; an
      em dash (—) is an interruption and is never moved.
    - Inline italics removed (they split the Arabic shaping run)."""
    if not re.search(r"[؀-ۿ]", text):
        return text
    if strip_italics:
        text = re.sub(r"\{\\i[01]\}|</?i>", "", text, flags=re.IGNORECASE)
    out = []
    # a trailing dash is a speaker dash only on a two-speaker cue (or right after ؟ ! . …)
    dash_lines = sum(1 for p in text.split("\\N") if is_speaker_line(strip_invisible(TAG_RE.sub("", p)).strip()))
    for p in text.split("\\N"):
        if not re.search(r"[؀-ۿ]", p):
            out.append(p)
            continue
        m_tag = re.match(r"^((?:\{[^}]*\})+)(.*)$", p, flags=re.S)
        lead, body = (m_tag.group(1), m_tag.group(2)) if m_tag else ("", p)
        m_tail = re.match(r"^(.*?)((?:\{[^}]*\}|<[^>]+>)*)$", body, flags=re.S)
        body, tail = m_tail.group(1), m_tail.group(2)
        body = body.strip("‎‏").strip()
        if dash_position == "end" and SPEAKER_DASH_START.match(body):
            body = SPEAKER_DASH_START.sub("", body).rstrip() + " -"
        elif dash_position == "start" and SPEAKER_DASH_END.search(body) and not SPEAKER_DASH_START.match(body) \
                and (dash_lines >= 2 or DASH_AFTER_PUNCT.search(body)):
            body = "- " + SPEAKER_DASH_END.sub("", body).strip()
        body = body.replace("‏", "")
        if body:
            body = "‏" + body
            if END_PUNCT.search(body):
                body += "‏"
        out.append(lead + body + tail)
    return "\\N".join(out)


# ---------------------------------------------------------------- linear drift between two subtitles

COMMON_RATIOS = (1.0, 23.976 / 25, 25 / 23.976, 24 / 25, 25 / 24, 23.976 / 24, 24 / 23.976)


def _match_fraction(ref, other, scale, offset, tol=0.4):
    moved = [dict(c, start=c["start"] * scale + offset, end=c["end"] * scale + offset) for c in other]
    hits = overlap_match(ref, moved, tol)
    return sum(1 for h in hits if h) / max(1, len(ref)), moved


def estimate_linear_map(ref, other, max_offset=180.0, bucket=0.2):
    """Find scale/offset so that  t_ref ~= t_other * scale + offset  (frame-rate change,
    different intro length, slow drift). Pure Python: for each candidate scale, start-time
    differences of nearby cue pairs vote for an offset; the best (scale, offset) is then
    verified by how many reference cues get an overlapping partner.
    Returns dict(scale, offset, matched_before, matched_after, applied)."""
    if not ref or not other:
        return {"scale": 1.0, "offset": 0.0, "matched_before": 0.0, "matched_after": 0.0, "applied": False}
    rs = sorted(c["start"] for c in ref)
    os_ = sorted(c["start"] for c in other)
    scales = set(round(1.0 + k * 0.0005, 4) for k in range(-100, 101)) | set(COMMON_RATIOS)
    best = (-1, 1.0, 0.0)
    for s in scales:
        votes = {}
        j0 = 0
        moved = [t * s for t in os_]
        for t in rs:
            while j0 < len(moved) and moved[j0] < t - max_offset:
                j0 += 1
            j = j0
            while j < len(moved) and moved[j] <= t + max_offset:
                b = round((t - moved[j]) / bucket)
                votes[b] = votes.get(b, 0) + 1
                j += 1
        if not votes:
            continue
        b, v = max(((b, votes[b] + 0.5 * (votes.get(b - 1, 0) + votes.get(b + 1, 0))) for b in votes),
                   key=lambda x: x[1])
        if v > best[0]:
            best = (v, s, b * bucket)
    _, s, off = best
    # Fine-tune the offset: the vote bucket is coarse, and ~1 s error is enough for a cue to
    # overlap its neighbour more than its true partner. Maximise total best-IoU nearby.
    def total_iou(o):
        moved = [dict(c, start=c["start"] * s + o, end=c["end"] * s + o) for c in other]
        return sum(max((iou for _, iou in h), default=0.0) for h in overlap_match(ref, moved, 0.0))
    cands = [off + k * 0.05 for k in range(-30, 31)]
    off = max(cands, key=total_iou)
    before, _ = _match_fraction(ref, other, 1.0, 0.0)
    after, _ = _match_fraction(ref, other, s, off)
    applied = after > before + 0.02 and not (abs(s - 1.0) < 1e-9 and abs(off) < bucket)
    return {"scale": round(s, 5), "offset": round(off, 3), "matched_before": round(before, 3),
            "matched_after": round(after if applied else before, 3), "applied": applied}


def _iou_quality(ref, other):
    """Mean best IoU per reference cue: ~0.6-0.7 when the files truly line up, ~0.3-0.4 when
    cues only land on whatever dialogue happens to be there (dense films)."""
    hits = overlap_match(ref, other, 0.0)
    return sum(max((i for _, i in h), default=0.0) for h in hits) / max(1, len(ref))


def align_to(ref, other, min_margin=0.12):
    """Return (other_cues_mapped_onto_ref_timeline, info). info["usable"] is False when the
    alignment is not clearly better than chance. "Any overlap" is useless as a test (dense
    dialogue gives ~80% even for a wrong placement), so alignment QUALITY (mean IoU) is
    compared with its chance level (same file deliberately shifted by wrong offsets).
    Measured on Metropolitan: true match +0.25 over chance, other cut +0.007.
    An oracle that matches the wrong lines gives confident wrong verdicts: worse than none."""
    info = estimate_linear_map(ref, other)
    if info["applied"]:
        _, moved = _match_fraction(ref, other, info["scale"], info["offset"])
    else:
        moved = other
    quality = _iou_quality(ref, moved)
    chance = sum(_iou_quality(ref, _match_fraction(ref, moved, 1.0, d)[1]) for d in (-41.0, -23.0, 29.0, 47.0)) / 4
    info.update(quality=round(quality, 3), chance=round(chance, 3),
                usable=(quality - chance) >= min_margin)
    return moved, info


# Lines that belong to the source file's makers, not to the work: "Subtitles by Q8AKIRA",
# "[ENGLISH]", "Synced & corrected by ...", "www.addic7ed.com". They are dropped or replaced
# by the Arabic credit, never left in English.
_CREDIT_KW = r"(?:re)?sync(?:ed|hroni[sz]ed)?|corrected|corrections?|ripped|encoded|translat(?:ed|ion)|subtitle[sd]?|subs|captions?|captioned|transcri(?:pt|bed)"
_CREDIT_NAME = r"(?:@\w+|[A-Z0-9][\w.\-]*)"  # case-sensitive: «by Q8AKIRA», «by Ahmed», not «by my teacher»
# Dialogue is not a credit: «Our watches are synced.», «Get me the transcript.», «He works at
# Amazon.com», «Subs: none left», «HELLO», «12345», «I was corrected by my teacher».
CREDIT_RE = re.compile(
    rf"(?:^[\W_]*(?i:{_CREDIT_KW})\b[^.!?]{{0,40}}?\b(?i:by)\b\s*:?\s*\S"     # «Synced & corrected by elderman»
    rf"|\b(?i:{_CREDIT_KW})\s+(?i:by)\s+{_CREDIT_NAME}"                       # «... subtitles by Q8AKIRA»
    rf"|^[\W_]*(?i:{_CREDIT_KW})\s*:\s*(?:{_CREDIT_NAME}|(?i:https?://|www\.))"  # «Subtitles: Q8AKIRA»
    r"|^[\W_]*(?i:transcript)\s*:"
    r"|(?i:www\.|https?://)|(?i:\b(?:opensubtitles|addic7ed|subscene|podnapisi|yify|yts|rarbg|subdl|subsource)\b)"
    r"|^\s*\[(?i:english|eng|en|sdh|cc)\]\s*$"
    r"|^\s*(?=[A-Za-z0-9_]*[A-Za-z])(?=[A-Za-z0-9_]*[0-9_])[A-Za-z0-9_]{5,}\s*$"  # a bare handle: Q8AKIRA, n17t01
    r"|^\s*@\w{3,}\s*$)",
    re.M)


def is_credit_line(text):
    t = re.sub(r"<[^>]+>|\{[^}]*\}", "", text or "").strip()
    return bool(t) and len(t) <= 80 and bool(CREDIT_RE.search(t))


def _coarse_offset(ref, other, lo, hi, bucket=1.0):
    """Scale-1 offset search over a wide window [lo, hi] seconds (episode 2 of a merged file
    starts ~24 min in: far beyond estimate_linear_map's ±180 s)."""
    votes = {}
    os_ = [c["start"] for c in other]
    for t in (c["start"] for c in ref):
        for u in os_:
            d = t - u
            if lo <= d <= hi:
                b = round(d / bucket)
                votes[b] = votes.get(b, 0) + 1
    if not votes:
        return 0.0
    b = max(votes, key=lambda k: votes[k] + 0.5 * (votes.get(k - 1, 0) + votes.get(k + 1, 0)))
    return b * bucket


def align_many(ref, oracle_lists, min_margin=0.12):
    """Several oracle files for one primary (e.g. a merged 'E01-E02' .ass with two Spanish
    episode files). Each file is placed on the part of the reference after the previous one,
    aligned there, and judged there. Returns (merged_cues, [info per file], usable_any)."""
    if len(oracle_lists) == 1:
        moved, info = align_to(ref, oracle_lists[0], min_margin)
        return (moved if info["usable"] else []), [info], info["usable"]
    ref = sorted(ref, key=lambda c: c["start"])
    merged, infos, cursor = [], [], (ref[0]["start"] if ref else 0.0)
    for other in oracle_lists:
        if not other:
            infos.append({"usable": False, "note": "empty"})
            continue
        span = other[-1]["end"] - other[0]["start"]
        seg = [c for c in ref if c["start"] >= cursor - 60 and c["start"] <= cursor + span + 300]
        off0 = _coarse_offset(seg, other, cursor - 60 - other[0]["start"] - 300, cursor + 300 - other[0]["start"] + 60)
        shifted = [dict(c, start=c["start"] + off0, end=c["end"] + off0) for c in other]
        seg = [c for c in ref if shifted[0]["start"] - 30 <= c["start"] <= shifted[-1]["end"] + 30]
        moved, info = align_to(seg, shifted, min_margin)
        info["coarse_offset"] = round(off0, 1)
        infos.append(info)
        if info["usable"]:
            merged.extend(moved)
            cursor = moved[-1]["end"]
        else:
            cursor = shifted[-1]["end"]
    return merged, infos, any(i.get("usable") for i in infos)


# ---------------------------------------------------------------- automatic line breaking
# Words a line must not end on (preposition, particle, conjunction...): the next word belongs to it.
DANGLING_WORDS = {
    "في", "على", "من", "الى", "عن", "مع", "حتى", "منذ", "عند", "بين", "لدى", "نحو", "ضد",
    "بعد", "قبل", "فوق", "تحت", "امام", "خلف", "دون", "بلا", "حول", "عبر",
    "لا", "لم", "لن", "ان", "قد", "لقد", "سوف", "لكن", "لكي", "كي", "او", "ثم", "و", "ف", "بل",
    "هل", "اذا", "لو", "لان", "كأن", "عندما", "حين", "بينما", "كما", "مثل",
    "يا", "الذي", "التي", "الذين", "اللذان", "اللتان", "اللواتي", "كل", "بعض", "غير", "ليس",
}
# Reasons from arabic_post_qa.py that are about form only (length, speed, punctuation): they need
# no scene reading, so scene_review.py skips them and they go to the short fix list instead.
MECHANICAL_REASON_RE = re.compile(
    r"^(?:CPL|CPS|DanglingBreak|TrailingPeriod|UnanchoredPunct|SpaceBeforePunct|LatinPunct|"
    r"PersianChar|Lines=)")


def reasons_are_mechanical(reasons):
    parts = [p.strip() for p in re.split(r",\s*(?=[A-Z])", reasons or "") if p.strip()]
    return bool(parts) and all(MECHANICAL_REASON_RE.match(p) for p in parts)


def _norm_word(w):
    w = DIACRITICS_RE.sub("", strip_invisible(w)).strip("«»\"'()[]،,.!؟?…:؛-—")
    return ALEF_RE.sub("ا", w)


def auto_wrap(text, max_cpl=40):
    """Break one subtitle into at most two balanced lines (\\N), never after a preposition or
    particle, preferring a break after punctuation. Leaves alone: two-speaker dash lines, text
    with tags inside the text, and text whose lines already fit and end cleanly. Override blocks
    at the very start/end ({\\an8}, {\\i1}...{\\i0}) are held aside. Returns (text, changed)."""
    m_tags = re.match(r"^((?:\{[^}]*\}|<[^>]+>)*)(.*?)((?:\{[^}]*\}|<[^>]+>)*)$", text, flags=re.S)
    lead, tail = m_tags.group(1), m_tags.group(3)
    if lead or tail:
        if "{" in m_tags.group(2) or "<" in m_tags.group(2):
            return text, False
        body, changed = auto_wrap(m_tags.group(2), max_cpl)
        return lead + body + tail, changed
    if "{" in text or "<" in text:
        return text, False
    lines = [l for l in text.split("\\N")]
    if len(lines) > 1 and any(is_speaker_line(l) for l in lines):
        return text, False
    # two speakers written on one line («- A - B»): one line per speaker
    if len(lines) == 1:
        m = re.match(r"^([\u200e\u200f\s]*-\s*\S.*?)\s+-\s+(\S.*)$", text)
        if m:
            return f"{m.group(1).strip()}\\N- {m.group(2).strip()}", True

    def ends_clean(l):
        w = l.split()
        return not w or _norm_word(w[-1]) not in DANGLING_WORDS or re.search(r"[؟?!.…،,:؛»\"]\W*$", l)

    if all(visible_len(l) <= max_cpl for l in lines) and all(ends_clean(l) for l in lines[:-1]):
        return text, False
    words = " ".join(l.strip() for l in lines).split()
    if len(words) < 2:
        return text, False
    total = visible_len(" ".join(words))
    if total <= max_cpl:
        return " ".join(words), True
    best = None
    for i in range(1, len(words)):
        a, b = " ".join(words[:i]), " ".join(words[i:])
        la, lb = visible_len(a), visible_len(b)
        if la > max_cpl or lb > max_cpl:
            continue
        if _norm_word(words[i - 1]) in DANGLING_WORDS and not re.search(r"[؟?!.…،,:؛]$", words[i - 1]):
            continue
        cost = abs(la - lb) - (16 if re.search(r"[؟?!.…،,:؛]$", words[i - 1]) else 0)
        if best is None or cost < best[0]:
            best = (cost, a + "\\N" + b)
    if best is None:  # cannot fit two clean lines: keep the most balanced split anyway
        for i in range(1, len(words)):
            a, b = " ".join(words[:i]), " ".join(words[i:])
            cost = max(visible_len(a), visible_len(b))
            if best is None or cost < best[0]:
                best = (cost, a + "\\N" + b)
    return best[1], best[1] != text


# ---------------------------------------------------------------- helper-subtitle language
# Helper («oracle») subtitles may be Spanish/Portuguese (also checked automatically after
# translation) or Russian/Ukrainian/Polish/Japanese (shown to the translator as hints only).
_CYR = re.compile("[Ѐ-ӿ]")
_UK_ONLY = re.compile("[іїєґІЇЄҐ]")
_RU_ONLY = re.compile("[ыэъЫЭЪ]")
_PL_ONLY = re.compile("[ąęłńśźżĄĘŁŃŚŹŻ]")
_PL_WORDS = re.compile(r"(?i)\b(się|że|jest|jestem|dlaczego|dobrze|wszystko|proszę|dziękuję)\b")
_JA = re.compile("[぀-ヿ一-鿿]")
_PT_WORDS = re.compile(r"(?i)\b(você|vocês|não|está|obrigad[oa]|então|também|muito|isso)\b")
_EN_WORDS = re.compile(r"(?i)\b(the|you|and|what|that|it's|don't|i'm|this|with|have|your)\b")
_ES_WORDS = re.compile(r"(?i)\b(usted|ustedes|está|gracias|entonces|también|muy|eso|qué|ñ\w*)\b|[¿¡ñ]")
ORACLE_TAGS = {"en": "EN", "es": "ES", "pt": "PT", "ru": "RU", "uk": "UK", "pl": "PL", "ja": "JA"}
QA_ORACLE_LANGS = ("es", "pt")              # automatic gender/number cross-check after translation
HINT_LANG_ORDER = ("pl", "ru", "uk", "es", "pt", "ja", "en")  # strongest gender marking first
SOURCE_LANGS = ("en", "es", "pt", "ja")  # languages the whole pipeline can translate FROM


def source_lang_of(path, cfg=None):
    cues = [c for c in parse_subtitle(path, cfg) if c["text"] and not c["is_sign"]]
    return detect_lang(" ".join(c["text"] for c in cues[:600]))


def detect_lang(text):
    s = text[:30000]
    if len(_JA.findall(s)) > 40:
        return "ja"
    cyr = len(_CYR.findall(s))
    if cyr > 150:
        return "uk" if len(_UK_ONLY.findall(s)) > len(_RU_ONLY.findall(s)) else "ru"
    letters = max(1, len(re.findall(r"[^\W\d_]", s)))
    if len(_PL_ONLY.findall(s)) > max(5, letters * 0.004) or len(_PL_WORDS.findall(s)) >= 3:
        return "pl"
    en, es, pt = len(_EN_WORDS.findall(s)), len(_ES_WORDS.findall(s)), len(_PT_WORDS.findall(s))
    if en > 2 * max(es, pt):
        return "en"
    return "pt" if pt > es else "es"


ALASS_CMD = None  # tests replace the alass command here


def resync_helper(primary_path, helper_path, cfg=None, ref=None):
    """A helper whose timing does not match the English (another release/cut) is re-timed onto
    the English subtitle, subtitle to subtitle: no video needed, works across languages (it matches
    the rhythm of the lines, not their words). alass when installed, else (or when alass fails) the
    built-in aligner (sub_align.py, numpy). Returns the path to use (the original, or
    <name>.alass.<ext> / <name>.aligned.srt when that one aligns) and a note."""
    import subprocess
    cfg = cfg or load_config()
    ref = ref if ref is not None else [c for c in parse_subtitle(primary_path, cfg) if c["text"] and not c["is_sign"]]
    cues = [c for c in parse_subtitle(helper_path, cfg) if c["text"] and not c["is_sign"]]
    if not ref or align_to(ref, cues)[1]["usable"]:
        return helper_path, None
    base, ext = os.path.splitext(helper_path)
    if base.endswith((".alass", ".aligned")):
        return helper_path, "unaligned"
    notes = []
    # a cached result counts only when newer than BOTH files: after a switch to another English release
    # the old one was timed to the old English and is made again
    newest = max(os.path.getmtime(helper_path), os.path.getmtime(primary_path))
    fresh = lambda p: os.path.exists(p) and os.path.getmtime(p) >= newest  # noqa: E731
    out = base + ".alass" + (ext if ext.lower() in (".srt", ".ass", ".ssa") else ".srt")
    alass = ALASS_CMD or ([find_tool("alass", cfg)] if find_tool("alass", cfg) else None)
    if alass:
        if not fresh(out):
            try:
                if os.path.exists(out):  # stale: never read it if alass fails this time
                    os.remove(out)
                subprocess.run([*alass, primary_path, helper_path, out], capture_output=True, timeout=300,
                               env=tool_env(cfg))
            except Exception as e:
                notes.append(f"alass failed: {str(e)[:80]}")
        if os.path.exists(out):
            moved = [c for c in parse_subtitle(out, cfg) if c["text"] and not c["is_sign"]]
            if align_to(ref, moved)[1]["usable"]:
                return out, "resynced with alass"
            notes.append("alass result did not fit")
    else:
        notes.append("alass not found")
    # built-in aligner (no external tool)
    out2 = base + ".aligned.srt"
    if not fresh(out2):
        try:
            import sub_align
            tup = lambda cs: [(c["start"], c["end"], "\n".join(c.get("lines") or [c["text"]])) for c in cs]
            new, info = sub_align.align_cues(tup(ref), tup(cues))
            if new is None:
                return helper_path, f"unaligned ({'; '.join(notes + [str(info)])})"
            sub_align.write_srt(new, out2)
        except Exception as e:
            return helper_path, f"unaligned ({'; '.join(notes + ['built-in aligner failed: ' + str(e)[:80]])})"
    moved = [c for c in parse_subtitle(out2, cfg) if c["text"] and not c["is_sign"]]
    if align_to(ref, moved)[1]["usable"]:
        return out2, "resynced with the built-in aligner" + (f" ({'; '.join(notes)})" if notes else "")
    return helper_path, "unaligned even after re-timing (different film/episode?)"


def oracle_groups(paths, cfg=None, primary=None, source_lang=None):
    """Group helper files by language, keeping their order (several files of one language =
    one per episode of a merged source). Returns [(lang, [paths], [cue lists])], strongest
    gender marking first. With primary (the English subtitle), a single helper file whose
    timing does not match is re-timed with alass first."""
    groups = {}
    for p in [p for p in (paths or []) if p and os.path.exists(p)]:
        cues = [c for c in parse_subtitle(p, cfg) if c["text"] and not c["is_sign"]]
        lang = detect_lang(" ".join(c["text"] for c in cues[:600]))
        g = groups.setdefault(lang, ([], []))
        g[0].append(p)
        g[1].append(cues)
    if primary and os.path.exists(primary):
        ref = [c for c in parse_subtitle(primary, cfg) if c["text"] and not c["is_sign"]]
        for lang, (ps, cl) in groups.items():
            if len(ps) == 1:  # several files = episodes of a merged source: placed by align_many
                try:
                    newp, _note = resync_helper(primary, ps[0], cfg, ref)
                except Exception:
                    continue
                if newp != ps[0]:
                    ps[0] = newp
                    cl[0] = [c for c in parse_subtitle(newp, cfg) if c["text"] and not c["is_sign"]]
    if source_lang:
        groups.pop(source_lang, None)  # a «helper» in the source's own language adds nothing
    order = {k: i for i, k in enumerate(HINT_LANG_ORDER)}
    return [(k, v[0], v[1]) for k, v in sorted(groups.items(), key=lambda kv: order.get(kv[0], 99))]
