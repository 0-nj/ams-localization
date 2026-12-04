#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Scene Review: who is speaking to whom, checked against the Arabic forms.

The sentence-by-sentence checker cannot know that line 282 is Nina speaking to Jack, so
«أنكِ لاحظتِ» passes. A model reading the whole scene can. This tool splits that work in two:

  1. prepare  - writes review packets: whole scenes, English + Arabic (+ Spanish oracle if
                given) + the character list with genders. The model answers ONE JSON line
                per subtitle line (or per dash part): speaker, addressee, their gender and
                the number of people addressed. It does not rewrite anything.
  2. check    - reads the answers and checks the Arabic morphology against them with
                rules (no model): «أخبريني أين تسكنين» addressed to a man, «تصبحان» to one
                person, «أنتم» to two people, «آسف» said by a woman... Flags go to
                scene_review.csv. Lines the model could not decide without audio/video
                ("av": true) go to av_questions.csv with the time and the question, for the
                user to settle by looking at the video.
  3. status   - how many batches are answered and which is next.

  python scene_review.py prepare <ar> --source <en> [--oracle <es>] [--dossier characters_dossier.json] --out review/
  python scene_review.py status review/
  python scene_review.py check review/

Answer format (batch_001.answer.jsonl, one object per line, every id of the batch):
  {"id": 281, "spk": "Jack", "spk_g": "M", "to": "Nina", "to_g": "F", "to_n": 1, "ev": "name"}
  {"id": 27, "part": 1, "spk": "Kim", "spk_g": "F", "to": "Jack", "to_g": "M", "to_n": 1, "av": true,
   "q": "Is Kim saying good night to her father only, or to both parents?"}
  to_n: 0 = nobody addressed (narration, sign, talking about others), 1, 2, 3 (= three or more)
  to_g / spk_g: M, F, X (mixed group), ? (unknown)
  optional "fix": the corrected Arabic line, if the model sees the error.
"""
import argparse
import csv
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import ORACLE_TAGS, oracle_groups, reasons_are_mechanical, source_lang_of  # noqa: E402
from ams_common import TAG_RE, align_many, align_to, load_config, overlap_match, parse_subtitle, strip_invisible  # noqa: E402
from gender_number_checks import has_ar_2_dual, has_ar_2_fem_imp, has_ar_2_plur  # noqa: E402  (one source of truth)
from gender_number_checks import (AR_1_ADJ, AR_2_DUAL, AR_2_FEM, AR_2_MASC, AR_2_PLUR, AR_2_SING,  # noqa: E402
                                  AMBIG_FEM_IMP_QAT, CL_WORDS, EN_I_ADJ, NOT_FEM_IMP_QAT, ar_plain, self_adj_ok)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

BATCH_LINES = 200
BATCH_STAR = 80
DASH_RE = re.compile(r"^[-\s]*[-–]\s*")

INSTRUCTIONS = """# AMS SCENE REVIEW — {name} — batch {n} of {total} (scenes {s1}–{s2}, ids {i1}–{i2})
#
# Read each WHOLE scene before answering. Write ONE compact line per required line
# (and per part of a two-speaker dash line) into:
#     {short}
# Format (pipe-separated, NO JSON — saves ~65% tokens):
#   id[.part] | speaker > addressee | M > F | to_n | ev | fix or ?question
# Fields:
#   id[.part]: line id (add .1 / .2 for two-speaker dash lines)
#   speaker > addressee: names (or ? / Nobody)
#   M > F: spk_g > to_g where each is M, F, X (mixed group), or ?
#   to_n: 0 nobody / 1 / 2 / 3 (three or more). REQUIRED whenever the line has
#         "you", "your", "yourself" or an order. Count who is addressed, not who is
#         in the room ("you two"/"both of you" = 2; "you guys"/"you all" = 3).
#   ev: name | reply | oracle | sdh | dossier | guess (write "guess" honestly)
#   tail (optional): corrected Arabic line if wrong, OR ?question if audio/video is needed
# Lines marked "B:" were translated twice and disagree on gender/number: decide from
# scene evidence and put the right Arabic in tail if AR is wrong.
# Examples:
#   281 | Jack > Nina | M > F | 1 | name |
#   27.2 | Jack > Kim | M > F | 1 | reply | أحبكِ
#   75 | Trey > ? | M > ? | 1 | guess | ?his girlfriend or his friend?
# (Legacy JSONL in {answer} is also accepted by check.)
# Write the answers yourself, straight into the file. Do NOT write a script to produce them.
{focus_note}#
# CHARACTERS: {chars}
"""



def clean(t):
    t = TAG_RE.sub("", t or "").replace("\\N", " ").replace("\\h", " ")
    return re.sub(r"[‎‏‪-‮]", "", t).strip()


DASH_END_RE = re.compile(r"\s*[-–][\u200e\u200f\u202a-\u202e\s]*$")


def dash_parts(lines):
    """Split a cue's lines into speaker parts when it is a two-speaker dash line.
    The dash may be at the start («- نص») or, with dialogue_dash_position = "end", at the end («نص -»)."""
    plain = [clean(l) for l in lines if clean(l)]
    if len(plain) >= 2 and all(DASH_RE.match(l) for l in plain[:2]):
        return [DASH_RE.sub("", l) for l in plain]
    if len(plain) >= 2 and all(DASH_END_RE.search(l) for l in plain[:2]):
        return [DASH_END_RE.sub("", l) for l in plain]
    if plain and DASH_RE.match(plain[0]) and " - " in plain[0]:
        return [p.strip() for p in DASH_RE.sub("", plain[0]).split(" - ") if p.strip()]
    if plain and DASH_END_RE.search(plain[0]) and " - " in DASH_END_RE.sub("", plain[0]):
        return [p.strip() for p in DASH_END_RE.sub("", plain[0]).split(" - ") if p.strip()]
    return None


def en_parts(text):
    t = clean(text)
    if t.startswith("-") and re.search(r"\s-\s", t):
        return [p.strip(" -") for p in re.split(r"\s-\s", t) if p.strip(" -")]
    return None


def pair_source(ar, en, tol):
    """index pairing when the lists match one-to-one (re-synced/PAL copies), else time."""
    ar_t = [c for c in ar if c["text"]]
    en_t = [c for c in en if c["text"]]
    if len(ar_t) == len(en_t):
        return [[e] for e in en_t], ar_t, "index"
    moved, info = align_to(ar_t, en_t)
    if not info.get("usable", True):
        moved = en_t
    m = overlap_match(ar_t, moved, tol)
    return [[moved[j] for j, _ in hits] for hits in m], ar_t, "time"


def gender_code(v):
    """M / F / ? from «M», «male», «MASCULINE», «ذكر», «مذكر», «F», «female», «أنثى», «مؤنث» (whole words)."""
    v = (re.split(r"[\s/,;()]+", re.sub(r"[ً-ْ]", "", str(v or "")).strip().lower()) + [""])[0]
    if v in ("m", "male", "man", "masculine", "masc", "boy", "ذكر", "مذكر", "رجل"):
        return "M"
    if v in ("f", "female", "woman", "feminine", "fem", "girl", "أنثى", "انثى", "أنثي", "انثي", "مؤنث", "مونث", "امرأة"):
        return "F"
    return "?"


def load_chars(path):
    if not path or not os.path.exists(path):
        return []
    data = json.load(open(path, encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("characters"), list):
        data = data["characters"]
    out = []
    items = data.items() if isinstance(data, dict) else [(e.get("name"), e) for e in data if isinstance(e, dict)]
    for name, info in items:
        info = info if isinstance(info, dict) else {"gender": info}
        g = gender_code(info.get("gender", "?"))
        ar = info.get("arabic_name") or info.get("ar") or ""
        out.append(f"{info.get('name', name)}{' / ' + ar if ar else ''} ({g if g in 'MF' else '?'})")
    return out


def fmt_time(s):
    s = int(s)
    return f"{s // 3600:02d}:{s % 3600 // 60:02d}:{s % 60:02d}"


# ---------------------------------------------------------------- prepare

def _line_needs_review(src, ar_text):
    """True if a cue can plausibly have a speaker/addressee gender or number issue."""
    from second_run_select import needs_second_run
    return needs_second_run(src, ar_text)


def prepare(args):
    cfg = load_config()
    ar = parse_subtitle(args.ar, cfg)
    en = parse_subtitle(args.source, cfg) if args.source else []
    pairs, ar_t, mode = pair_source(ar, en, cfg["match_tolerance"]) if en else ([[]] * len(ar), ar, "none")
    ar_t = ar_t if en else [c for c in ar if c["text"]]
    orc_hits, orc_tag = [[] for _ in ar_t], "ES"
    if args.oracle:
        ref = [c for p in pairs for c in p[:1]] if en else ar_t
        ref = ref if len(ref) == len(ar_t) else ar_t
        usable = False
        for orc_lang, _paths, lists in oracle_groups(args.oracle, cfg, primary=args.source,
                                                     source_lang=source_lang_of(args.source, cfg) if args.source else None):  # strongest gender marking first
            orc, _, usable = align_many([c for c in ref if c], lists)
            if usable:
                break
        if usable:
            orc_tag = ORACLE_TAGS.get(orc_lang, orc_lang.upper())
            m = overlap_match([dict(r, id=k) for k, r in enumerate(ref)], orc, cfg["match_tolerance"])
            orc_hits = [[orc[j]["text"] for j, _ in h] for h in m]

    # scenes by silence gap
    scenes, cur, prev_end = [], [], None
    for k, c in enumerate(ar_t):
        if prev_end is not None and c["start"] - prev_end > cfg["scene_gap"] and cur:
            scenes.append(cur)
            cur = []
        cur.append(k)
        prev_end = c["end"]
    if cur:
        scenes.append(cur)

    os.makedirs(args.out, exist_ok=True)
    variants = load_variants(args.variants)
    explicit_focus = bool(args.focus or args.focus_ids or args.variants)
    smart_mode = False   # reviewing every gendered line costs hundreds of answers for ~4 more catches
    focused = (explicit_focus or smart_mode) and not args.full

    focus = None
    if focused:
        focus = load_focus(args.focus or [], args.focus_ids) | set(variants)
        if smart_mode:
            for k, c in enumerate(ar_t):
                if c["is_sign"]:
                    continue
                src_s = " / ".join(clean(e["text"]) for e in pairs[k]) if en else ""
                ar_s = " ".join(c["lines"])
                if _line_needs_review(src_s, ar_s):
                    focus.add(c["id"])
        # Keep only scenes/lines within --context of a focus line; drop scenes with 0 focus lines
        keep = set()
        for sc in scenes:
            for pos, k in enumerate(sc):
                if ar_t[k]["id"] in focus:
                    keep.update(sc[max(0, pos - args.context):pos + args.context + 1])
        scenes = [[k for k in sc if k in keep] for sc in scenes]
        scenes = [sc for sc in scenes if sc]

    # Batch whole scenes by total lines AND number of ★ lines
    max_star = getattr(args, "batch_star", BATCH_STAR)
    batches, b, n_all, n_star = [], [], 0, 0
    for si, sc in enumerate(scenes):
        sc_star = sum(1 for k in sc if focus is None or ar_t[k]["id"] in focus)
        if b and (n_all + len(sc) > args.batch_lines or (focus is not None and n_star + sc_star > max_star)):
            batches.append(b)
            b, n_all, n_star = [], 0, 0
        b.append(si)
        n_all += len(sc)
        n_star += sc_star
    if b:
        batches.append(b)

    chars = ", ".join(load_chars(args.dossier)) or "(no dossier: infer from names and context)"
    index = []
    for bi, bscenes in enumerate(batches, 1):
        ids = [ar_t[k]["id"] for si in bscenes for k in scenes[si]]
        ans = f"batch_{bi:03d}.answer.jsonl"
        short = f"batch_{bi:03d}.answer.txt"
        note = ("# FOCUS MODE: answer ONLY the lines marked ★. The other lines are EN-only scene\n"
                "# context so you know who speaks to whom; do NOT answer them.\n") if focus is not None else ""
        out = [INSTRUCTIONS.format(name=os.path.basename(args.ar), n=bi, total=len(batches), s1=bscenes[0] + 1,
                                   s2=bscenes[-1] + 1, i1=ids[0], i2=ids[-1], answer=ans, chars=chars,
                                   short=short, focus_note=note)]
        expect = []
        for si in bscenes:
            ks = scenes[si]
            out.append(f"\n=== SCENE {si + 1} [{fmt_time(ar_t[ks[0]]['start'])} – {fmt_time(ar_t[ks[-1]]['end'])}] ===")
            for k in ks:
                c = ar_t[k]
                srcs = " / ".join(clean(e["text"]) for e in pairs[k]) if en else ""
                tag = " (sign)" if c["is_sign"] else ""
                parts = None if c["is_sign"] else dash_parts(c["lines"])
                ctx_only = focus is not None and c["id"] not in focus
                if ctx_only:
                    # Ultra-compact 1-line EN context (saves input/cache tokens)
                    out.append(f"  ~ [{c['id']}] {srcs or clean(' '.join(c['lines']))}")
                    continue
                star = "" if focus is None else " ★"
                out.append(f"[{c['id']}]{star}{tag} {fmt_time(c['start'])}")
                if srcs:
                    out.append(f"   EN: {srcs}")
                if orc_hits[k]:
                    out.append(f"   {orc_tag}: {' / '.join(clean(t) for t in orc_hits[k])}")
                if c["id"] in FOCUS_WHY:
                    out.append(f"   ?: {FOCUS_WHY[c['id']]}")
                if parts:
                    for pi, p in enumerate(parts, 1):
                        out.append(f"   AR({pi}): {p}")
                        expect.append({"id": c["id"], "part": pi})
                else:
                    out.append(f"   AR: {' / '.join(clean(l) for l in c['lines'] if clean(l))}")
                    expect.append({"id": c["id"]})
                if c["id"] in variants:
                    vb, vd = variants[c["id"]]
                    out.append(f"   B:  {vb}   <- the two runs differ: {vd}")
                    for e in expect[-(len(parts) if parts else 1):]:
                        e["variant"] = True
        open(os.path.join(args.out, f"batch_{bi:03d}.txt"), "w", encoding="utf-8").write("\n".join(out) + "\n")
        index.append({"batch": bi, "file": f"batch_{bi:03d}.txt", "answer": ans, "short": short, "expect": expect})

    meta = {"ar": os.path.abspath(args.ar), "dossier": os.path.abspath(args.dossier) if args.dossier else None,
            "source": os.path.abspath(args.source) if args.source else None,
            "oracle": [os.path.abspath(x) for x in args.oracle] if args.oracle else None, "pairing": mode,
            "scenes": len(scenes), "batches": index, "focus": sorted(focus) if focus is not None else None,
            "smart": smart_mode}
    json.dump(meta, open(os.path.join(args.out, "review_state.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps({"status": "ok", "scenes": len(scenes), "batches": len(batches), "pairing": mode,
                      "mode": "smart" if smart_mode else ("focus" if focus is not None else "full"),
                      "lines_to_answer": sum(len(b["expect"]) for b in index),
                      "oracle_lines": sum(1 for h in orc_hits if h),
                      "next": index[0]["file"] if index else None,
                      "answer_to": index[0]["short"] if index else None}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- answers

FOCUS_WHY = {}  # id -> the check's reason, shown under the ★ line (only the gender/number ones)
WHY_SHOWN = re.compile(r"CharGender\([^)]*\)|AddresseeSwitch\([^)]*\)|Oracle\w*\([^)]*\)|LostDual\w*")


def load_focus(paths, ids_text=None):
    """Line ids to review: the 'id' column of any CSV (variant_diff.csv, a review.csv from
    arabic_post_qa.py, av_questions.csv) plus ids given as text («12,40,41»)."""
    out = set()
    for p in paths:
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                v = str(r.get("id") or r.get("index") or "").strip()
                # length / speed / punctuation only: goes to the shorten list, not to scene review
                if "reasons" in r and reasons_are_mechanical(r.get("reasons")):
                    continue
                if v.isdigit():
                    out.add(int(v))
                    why = WHY_SHOWN.findall(r.get("reasons") or "")
                    if why:
                        FOCUS_WHY[int(v)] = "; ".join(dict.fromkeys(why))[:160]
    for v in re.split(r"[,\s]+", ids_text or ""):
        if v.isdigit():
            out.add(int(v))
    return out


def load_variants(path):
    """id -> (run B text, the differing words) from variant_diff.py."""
    out = {}
    if not path:
        return out
    with open(path, encoding="utf-8-sig") as fh:
        for r in csv.DictReader(fh):
            try:
                out[int(r.get("id") or r["index"])] = (r.get("run_b", ""), r.get("differs", ""))
            except (KeyError, ValueError):
                continue
    return out


EN_YOU = re.compile(r"\byou(?:r|rs|rself|rselves)?\b", re.I)
# Ditransitive / resultative verbs where "you" is 1 person and "both" is the 2nd object ("make you both", "give you both")
DITRANS_YOU_BOTH_RE = re.compile(
    r"\b(?:make|makes|made|making|give|gives|gave|giving|get|gets|got|getting|"
    r"buy|buys|bought|buying|show|shows|showed|showing|offer|offers|offered|"
    r"hand|hands|handed|bring|brings|brought|send|sends|sent|owe|owes|owed|"
    r"call|calls|called|cost|costs|leave|leaves|left|grant|grants|granted|"
    r"promise|promises|promised)\s+you\s+both(?=\s*(?:$|[,.!?;:]|of\s+(?:them|those|these)\b))",
    re.I,
)
EN_GROUP = re.compile(r"\byou (?:guys|people|two|both|three|lot)\b|\byou all\b(?! (?:over|right|the))|\bboth of you\b|\ball of you\b|\by'all\b", re.I)
EN_TWO = re.compile(r"\byou two\b|\bboth of you\b|\byou both\b", re.I)
EVIDENCE = {"name", "reply", "oracle", "sdh", "dossier", "guess"}


def _clean_en_for_group(src):
    return DITRANS_YOU_BOTH_RE.sub(" ", src or "")




SHORT_RE = re.compile(r"^\s*(\d+)(?:\.(\d))?\s*\|")


def parse_short(line):
    """One short answer: id[.part] | speaker > addressee | M > F | n | ev | fix or ?question
    e.g. «281 | Jack > Nina | M > F | 1 | name |» or «75 | Trey > ? | M > ? | 1 | guess | ?his girlfriend or a friend?»"""
    f = [x.strip() for x in line.split("|")]
    if len(f) < 4 or not SHORT_RE.match(line):
        return None
    m = SHORT_RE.match(line)
    o = {"id": int(m.group(1))}
    if m.group(2):
        o["part"] = int(m.group(2))
    who = [x.strip() for x in re.split(r">|->|→", f[1])] + [""]
    g = [x.strip().upper()[:1] or "?" for x in re.split(r">|->|→", f[2])] + ["?"]
    o.update(spk=who[0], to=who[1], spk_g=g[0], to_g=g[1])
    try:
        o["to_n"] = int(f[3]) if f[3] not in ("", "?") else None
    except ValueError:
        o["to_n"] = None
    if len(f) > 4 and f[4]:
        o["ev"] = f[4].lower()
    tail = "|".join(f[5:]).strip() if len(f) > 5 else ""
    if tail.startswith("?"):
        o["av"], o["q"] = True, tail[1:].strip() or "?"
    elif tail:
        o["fix"] = tail
    return o


def read_answers(folder, meta):
    got, bad = {}, []
    for b in meta["batches"]:
        p = os.path.join(folder, b["answer"])
        short = os.path.splitext(p)[0].replace(".answer", "") + ".answer.txt"
        if not os.path.exists(p) and os.path.exists(short):
            p = short
        if not os.path.exists(p):
            continue
        txt = open(p, encoding="utf-8-sig").read()
        if p.endswith(".txt"):
            for ln, line in enumerate(txt.splitlines(), 1):
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                o = parse_short(line)
                if o:
                    got[(o["id"], o.get("part", 0))] = o
                else:
                    bad.append(f"{os.path.basename(p)}:{ln}: {line[:60]}")
            continue
        # tolerate a JSON array or fenced blocks
        txt = re.sub(r"```(?:json|jsonl)?", "", txt)
        objs = []
        if txt.strip().startswith("["):
            try:
                objs = json.loads(txt)
            except Exception as e:
                bad.append(f"{b['answer']}: {e}")
        else:
            for ln, line in enumerate(txt.splitlines(), 1):
                line = line.strip().rstrip(",")
                if not line or line.startswith("#"):
                    continue
                try:
                    objs.append(json.loads(line))
                except Exception:
                    bad.append(f"{b['answer']}:{ln}: {line[:60]}")
        for o in objs:
            if isinstance(o, dict) and "id" in o:
                got[(int(o["id"]), int(o.get("part") or 0))] = o
    return got, bad


def status(args):
    meta = json.load(open(os.path.join(args.folder, "review_state.json"), encoding="utf-8"))
    got, bad = read_answers(args.folder, meta)
    rows, nxt = [], None
    for b in meta["batches"]:
        want = [(e["id"], e.get("part", 0)) for e in b["expect"]]
        have = sum(1 for k in want if k in got or (k[0], 0) in got)
        st = "done" if have == len(want) else ("partial" if have else "pending")
        if st != "done" and nxt is None:
            nxt = b["file"]
        rows.append({"batch": b["batch"], "status": st, "answered": have, "lines": len(want)})
    print(json.dumps({"batches": rows, "next": nxt, "parse_errors": bad[:10]}, ensure_ascii=False, indent=2))


# ---------------------------------------------------------------- morphology

W = r"[ء-يً-ْ]"
B = r"(?=$|[\s،؟!.…:؛\-—\"»)])"
# clause start: line start, after punctuation, or after يا / ثم / الآن / هيا
CL = r"(?:^|[،؟!.…:؛\-—«\"(]\s*|(?:^|\s)" + CL_WORDS + r"\s+)"

# feminine imperative, 2nd plural and 2nd dual come from gender_number_checks.py (one source of truth)
# feminine subjunctive/jussive after a particle: لن تستطيعي، أن تثقي — not «أن تشعرني» (ني = me)
FEM_JUSS = re.compile(r"(?:^|\s)(?:لم|لن|ان|كي|حتى|الا)\s+ت[ء-ي]{2,}ي" + B)
# masculine present of defective verbs keeps its ي after أن/لن/كي (أن تأتيَ، لن تبكيَ): only «لم» drops it
MASC_DEFECTIVE = {"ت" + w[1:] for w in NOT_FEM_IMP_QAT | AMBIG_FEM_IMP_QAT} | {
    "تاتي", "تبكي", "تمشي", "تبني", "تقضي", "تنهي", "تلقي", "تعطي", "تبقي", "ترمي", "تحمي", "تجري", "تشتري",
    "ترتدي", "تنتهي", "تختفي", "تلتقي", "تحكي", "تغني", "تسمي", "تغطي", "تصلي", "تؤدي", "تعني", "تدري",
    "تمضي", "تنوي", "تروي", "تكفي", "تكتفي", "تعتني", "تبدي", "تهدي", "ترضي", "تخفي", "تلغي", "تجني", "تحيي",
    "تلبي", "تولي", "تخلي", "تدعي", "تحتمي", "تنتمي", "تعتدي", "ترتقي", "تقتدي", "تنحني", "تحاكي", "تقاضي",
    "تعاني", "تلاقي", "تنادي", "تراعي", "تبالي", "تستدعي", "تستغني", "تستلقي", "تقوي", "تشوي", "تطوي", "تكوي",
    "تلوي", "تحوي", "تهوي", "تغلي", "تقلي", "تشفي", "تستحي", "تهتدي", "تؤذي", "تمحي",
}
MASC_IMP_WEAK = re.compile(r"(?:^|\s)[وف]?(?:(?!ال)ا[ء-ي]{2,}|(?:لا|لم)\s+ت[ء-ي]{2,})(?<=[ء-ي])\u0650" + B)
# dual imperative: انتظرا، اذهبا (not اتفقنا/انتهينا = we, اسمها = her, ايضاً = tanween)
DUAL_IMP = re.compile(CL + r"[وف]?(?!ال)ا[ء-ي\u0651]{3,}(?<![ونه])ا(?!\u064b)" + B)
NOT_DUAL_IMP = {"ايضا", "ابدا", "اولا", "اخيرا", "اذا", "اطلاقا", "امرا", "احدا", "اسفا", "اهلا", "انا"}

def _norm_alef(w):
    return w.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")


MASC_SELF = re.compile(r"(?:^|\s)(?:انه انا|انا اسف|اسف(?=$|[\s،!.…])|انا اسفٌ)")
FEM_SELF = re.compile(r"(?:^|\s)(?:انها انا|انا اسفة|اسفة(?=$|[\s،!.…]))")
# a capitalised name, not any word: «I'm proud» is no name (so no re.I)
EN_NAME_SELF = re.compile(r"\b(?:I'?m|I am|[Ii]t'?s me,?|[Tt]his is|[Mm]y name is|[Nn]ame'?s)\s+[A-Z][a-z]+")

NAMES = set()


def load_names(path):
    """Arabic (and Latin) names from the dossier: «أنا جيمي» is a name, not a masculine adjective."""
    if not path or not os.path.exists(path):
        return
    data = json.load(open(path, encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("characters"), list):
        data = data["characters"]
    items = data.values() if isinstance(data, dict) else data
    for e in items:
        if not isinstance(e, dict):
            continue
        for k in ("arabic_name", "ar", "name_ar"):
            for w in re.split(r"[\s/،,]+", str(e.get(k) or "")):
                w = _norm_alef(re.sub(r"[ً-ْ]", "", w))
                if len(w) >= 2:
                    NAMES.add(w)


def address_forms(text, source=""):
    a = ar_plain(text)
    plain = re.sub(r"[ً-ْ]", "", a)
    raw = strip_invisible(TAG_RE.sub("", text or "")).replace("\\N", " ")
    raw_nodiac = re.sub(r"[ً-ْ]", "", raw)

    fem_imp = has_ar_2_fem_imp(text, source, NAMES)
    # فتحة at the end = masculine subjunctive of a weak verb (أن تُبديَ)
    fem_juss = any(not re.search(re.escape(m.group(0).split()[-1]) + "\u064e",
                                 re.sub(r"[\u064b-\u064d\u064f-\u0652]", "", raw))
                   and not m.group(0).endswith("ني")
                   and (m.group(0).split()[0] == "لم" or m.group(0).split()[-1] not in MASC_DEFECTIVE)
                   for m in FEM_JUSS.finditer(plain))
    dual_hits = [m.group(0).strip() for m in AR_2_DUAL.finditer(a)]
    dual_hits = [h for h in dual_hits if not re.fullmatch(r"[وف]?كما", re.sub(r"[ً-ْ]", "", h))]
    f = {
        "masc": bool(AR_2_MASC.search(a)),
        "fem": bool(AR_2_FEM.search(a)) or fem_imp or fem_juss,
        "dual": has_ar_2_dual(text),
        "plur": has_ar_2_plur(text, source, NAMES),
        "sing": bool(AR_2_SING.search(a)),
    }
    if MASC_IMP_WEAK.search(raw):
        f["masc"] = True
    for m in DUAL_IMP.finditer(raw):
        w = re.sub(r"[\u064b-\u0652]", "", m.group(0).split()[-1])
        w = _norm_alef(re.sub(r"^[وف](?=ا)", "", re.sub(r"^[^ء-ي]+", "", w)))
        if w not in NOT_DUAL_IMP:
            f["dual"] = True
    f["sing"] = f["sing"] or f["masc"] or f["fem"]

    words_after = {}
    for m in AR_1_ADJ.finditer(a):
        w = re.sub(r"[ً-ْ]", "", m.group(1))
        nxt = a[m.end():].split()[:1]
        words_after[w] = nxt[0] if nxt else ""
    self_adj = []
    adj_mode = bool(EN_I_ADJ.search(source or ""))  # «I'm proud»: «أنا فخور» is an adjective, «I know»: «أنا أعرف» is not
    for w, nxt in words_after.items():
        if len(w) < 3 or w in ("هنا", "هناك", "ايضا", "فقط", "لا", "لم", "لن", "من"):
            continue
        if not self_adj_ok(w, adj_mode):
            continue
        if nxt.startswith("ل"):
            continue
        if w in NAMES:
            continue
        self_adj.append(w)
    if EN_NAME_SELF.search(source or ""):
        self_adj = []
    f["self_fem"] = bool(FEM_SELF.search(plain)) or any(w.endswith("ة") for w in self_adj)
    f["self_masc"] = bool(MASC_SELF.search(plain)) or any(not w.endswith(("ة", "ه")) for w in self_adj)
    return f


def judge(ans, text, source=""):
    """Return a list of reasons where the Arabic contradicts the model's table."""
    f = address_forms(text, source)
    r = []
    n = ans.get("to_n")
    try:
        n = int(n) if n not in (None, "", "?") else None
    except (TypeError, ValueError):
        n = None
    g = str(ans.get("to_g") or "?").upper()[:1]
    en_grp = _clean_en_for_group(source)
    if n is None and (f["sing"] or f["dual"] or f["plur"]) and EN_YOU.search(source or ""):
        r.append("عدد المخاطَبين غير محدد (to_n) والسطر فيه خطاب")
    if n == 1 and EN_GROUP.search(en_grp):
        r.append("الإنجليزي يخاطب أكثر من شخص (you guys / you two / everyone) والجدول يقول واحد")
    elif n is not None and n >= 3 and EN_TWO.search(en_grp):
        r.append("الإنجليزي يخاطب اثنين (you two / both of you) والجدول يقول ثلاثة فأكثر")
    if n == 1:
        if f["plur"] and not f["sing"] and not f["dual"]:
            r.append("المخاطَب واحد والترجمة بصيغة الجمع")
        elif f["dual"] and not f["sing"] and not f["plur"]:
            r.append("المخاطَب واحد والترجمة بصيغة المثنى")
        if g == "F" and f["masc"] and not f["fem"]:
            r.append("المخاطَبة أنثى والترجمة بصيغة المذكر")
        elif g == "M" and f["fem"] and not f["masc"]:
            r.append("المخاطَب ذكر والترجمة بصيغة المؤنث")
    elif n == 2:
        if f["plur"] and not f["dual"]:
            r.append("المخاطَبان اثنان والترجمة بصيغة الجمع (المثنى: أنتما، تفعلان، افعلا)")
        elif f["sing"] and not f["dual"] and not f["plur"]:
            r.append("المخاطَبان اثنان والترجمة بصيغة المفرد (المثنى: أنتما، تفعلان، افعلا)")
    elif n is not None and n >= 3:
        if f["dual"] and not f["plur"]:
            r.append("المخاطَبون ثلاثة فأكثر والترجمة بصيغة المثنى")
        elif f["sing"] and not f["dual"] and not f["plur"]:
            r.append("المخاطَبون ثلاثة فأكثر والترجمة بصيغة المفرد")
    sg = str(ans.get("spk_g") or "?").upper()[:1]
    if sg == "F" and f["self_masc"] and not f["self_fem"]:
        r.append("المتكلمة أنثى وتتحدث عن نفسها بالمذكر")
    elif sg == "M" and f["self_fem"] and not f["self_masc"]:
        r.append("المتكلم ذكر ويتحدث عن نفسه بالمؤنث")
    return r




def check(args):
    folder = args.folder
    meta = json.load(open(os.path.join(folder, "review_state.json"), encoding="utf-8"))
    for key in ("ar", "source"):
        given = getattr(args, key, None)
        if given:
            meta[key] = given
        elif meta.get(key) and not os.path.exists(meta[key]):
            base = re.split(r"[\\/]", meta[key])[-1]
            for cand in (os.path.join(folder, "..", base), os.path.join(folder, base)):
                if os.path.exists(cand):
                    meta[key] = cand
                    break
            else:
                sys.exit(f"{key} file not found: {meta[key]} (pass --{key} <path>)")
    cfg = load_config()
    dossier = args.dossier or meta.get("dossier")
    if dossier and not os.path.exists(dossier):
        cand = os.path.join(folder, "..", "characters_dossier.json")
        dossier = cand if os.path.exists(cand) else None
    if not dossier and os.path.exists(os.path.join(folder, "..", "characters_dossier.json")):
        dossier = os.path.join(folder, "..", "characters_dossier.json")
    load_names(dossier)
    ar = {c["id"]: c for c in parse_subtitle(meta["ar"], cfg)}
    en = parse_subtitle(meta["source"], cfg) if meta.get("source") else []
    en_by_ar = {}
    if en:
        pairs, ar_t, _ = pair_source(list(ar.values()), en, cfg["match_tolerance"])
        en_by_ar = {c["id"]: " / ".join(clean(e["text"]) for e in p) for c, p in zip(ar_t, pairs)}
    got, bad = read_answers(folder, meta)
    flags, av, missing, dash_unsplit = [], [], [], []
    unsure, no_ev = [], 0
    for b in meta["batches"]:
        expect = []
        for e in b["expect"]:
            # answers given per part although the packet (older version) listed the line whole
            if not e.get("part") and (e["id"], 1) in got and dash_parts(ar[e["id"]]["lines"]):
                expect += [{"id": e["id"], "part": k} for k in range(1, len(dash_parts(ar[e["id"]]["lines"])) + 1)]
            else:
                expect.append(e)
        for e in expect:
            cid, part = e["id"], e.get("part", 0)
            ans = got.get((cid, part)) or got.get((cid, 0))
            if not ans:
                missing.append(cid)
                continue
            c = ar[cid]
            if not part and not c["is_sign"] and dash_parts(c["lines"]) and (cid, 1) not in got:
                # two speakers, one answer: no way to tell whose words are whose
                dash_unsplit.append(cid)
                if ans.get("av"):
                    av.append({"id": cid, "part": "", "time": fmt_time(c["start"]), "source": en_by_ar.get(cid, ""),
                               "arabic": clean(" ".join(c["lines"])), "who": "", "question": ans.get("q") or ""})
                continue
            parts = dash_parts(c["lines"]) if part else None
            text = parts[part - 1] if parts and part <= len(parts) else " ".join(c["lines"])
            who = f"{ans.get('spk', '?')}({ans.get('spk_g', '?')}) → {ans.get('to', '?')}({ans.get('to_g', '?')}, {ans.get('to_n', '?')})"
            row = {"id": cid, "part": part or "", "time": fmt_time(c["start"]), "source": en_by_ar.get(cid, ""),
                   "arabic": clean(text), "who": who}
            if ans.get("av"):
                av.append(dict(row, question=ans.get("q") or ans.get("question") or ""))
            src = en_by_ar.get(cid, "")
            if part:
                ep = en_parts(src)
                src = ep[part - 1] if ep and part <= len(ep) else src
            reasons = judge(ans, text, src)
            ev = str(ans.get("ev") or "").strip().lower()
            if not ev:
                no_ev += 1
            f = address_forms(text, src)
            to_n_val = ans.get("to_n")
            addr_relevant = (to_n_val != 0) and (f["sing"] or f["dual"] or f["plur"])
            # a guessed speaker who talks about himself/herself always goes to the user, whatever gender was written
            self_relevant = f["self_fem"] or f["self_masc"]
            gendered = addr_relevant or self_relevant
            if e.get("variant") and not ans.get("fix") and ev in ("", "guess"):
                reasons.append("الترجمتان تختلفان هنا والمتكلم/المخاطَب بلا دليل (ev)")
            if ev == "guess" and gendered and not ans.get("av"):
                unsure.append(dict(row, question=ans.get("q") or "المتكلم أو المخاطَب تخمين: من يكلم من؟"))
            if reasons or ans.get("fix"):
                flags.append(dict(row, reasons="؛ ".join(reasons) or "اقتراح من المراجع", fix=ans.get("fix", "")))
    fields = ["id", "part", "time", "source", "arabic", "who", "reasons", "fix"]
    with open(os.path.join(folder, "scene_review.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        w.writeheader()
        w.writerows(flags)
    with open(os.path.join(folder, "av_questions.csv"), "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["id", "part", "time", "source", "arabic", "who", "question"])
        w.writeheader()
        w.writerows(av + unsure)
    rep = {"status": "ok" if not missing else "incomplete", "flags": len(flags),
           "rule_flags": sum(1 for x in flags if x["reasons"] != "اقتراح من المراجع"),
           "model_fixes": sum(1 for x in flags if x["fix"]), "av_questions": len(av),
           "guessed_speaker_lines": len(unsure), "answers_without_evidence": no_ev,
           "unanswered_lines": len(set(missing)),
           "dash_lines_answered_without_part": len(dash_unsplit), "first_unanswered": sorted(set(missing))[:15],
           "parse_errors": bad[:10], "csv": os.path.join(folder, "scene_review.csv"),
           "av_csv": os.path.join(folder, "av_questions.csv")}
    json.dump(rep, open(os.path.join(folder, "scene_review_report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(rep, ensure_ascii=False, indent=2))
    return 0 if not missing else 2


def main():
    ap = argparse.ArgumentParser(description="AMS scene review (speaker → addressee table, checked against Arabic forms)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("prepare")
    p.add_argument("ar")
    p.add_argument("--source")
    p.add_argument("--oracle", nargs="+", help="helper subtitle(s) es/pt/ru/uk/pl (one per episode for a merged source); the strongest aligned language is shown")
    p.add_argument("--dossier")
    p.add_argument("--out", required=True)
    p.add_argument("--batch-lines", type=int, default=BATCH_LINES)
    p.add_argument("--batch-star", type=int, default=BATCH_STAR,
                   help="max ★ lines per batch in --focus/--smart mode")
    p.add_argument("--variants", help="variant_diff.py CSV: show the second run of disputed lines")
    p.add_argument("--focus", nargs="+", help="review only these lines: CSVs with an id column "
                   "(variant_diff.csv, arabic_post_qa review.csv); --variants lines are added")
    p.add_argument("--focus-ids", help="review only these ids: «12,40,41»")
    p.add_argument("--context", type=int, default=6, help="lines of the scene shown before/after each focus line")
    p.add_argument("--full", action="store_true", help="review every line even with --variants/--focus (costly)")
    s = sub.add_parser("status")
    s.add_argument("folder")
    c = sub.add_parser("check")
    c.add_argument("folder")
    c.add_argument("--ar", help="Arabic file, if it moved since prepare")
    c.add_argument("--source", help="English file, if it moved since prepare")
    c.add_argument("--dossier", help="characters_dossier.json (names are not adjectives)")
    a = ap.parse_args()
    if a.cmd == "prepare":
        prepare(a)
    elif a.cmd == "status":
        status(a)
    else:
        sys.exit(check(a))


if __name__ == "__main__":
    main()
