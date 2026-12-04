#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Style Learner: learn one human translator's choices from episodes they already
translated, so the episodes they never did come out in their style.

Learns (zero tokens, plain Python):
  - names and terms: how the translator wrote each English name/term, with a confidence
    («confirmed» goes to glossary.json and is checked by arabic_post_qa.py; «probable» is only
    shown to the model inside the batches that contain it). Works when the Arabic was
    translated from a DIFFERENT English/Japanese script (names may differ completely:
    EN «Uzon» -> AR «غوجو»): pairing is by time and by how exclusively the two co-occur,
    with sound-alike spelling only as a bonus, never as a gate.
  - transliteration letters (G->غ, Ch->تش ...) learned from the confirmed sound-alike names,
    so names first met in a new episode are written the same way.
  - the translator's choices for short recurring lines (Hey / Come on / What? / Damn ...).
  - form: MSA or dialect, diacritics, dash side, numerals, ellipsis, legacy fansub
    punctuation, line length; and decisions (vocative «يا», swear words) only when seen
    at least 3 times.
  - 6-8 example lines picked for the decisions they show, not at random.

Reference episodes are HUMAN translations only. Episodes the model translated are never added,
unless the user corrected them by hand.

Usage:
  style_learner.py learn --ref AR01.ass[:EN01.srt] [--ref AR02.ass[:EN02.srt] ...]
                         [--dossier characters_dossier.json] [--out DIR] [--glossary glossary.json]
      writes DIR/style_profile.json (everything), DIR/style_card.txt (a few lines the model
      reads once) and DIR/style_terms.json (names/phrases wire_packer shows per batch);
      adds CONFIRMED names to glossary.json without touching entries already there.
  style_learner.py check --profile DIR/style_profile.json --ref AR05.ass:EN05.srt
      measures, on a human episode the profile was NOT learned from, how many learned names
      and phrases that episode uses the same way (does the learning transfer?).
  style_learner.py compare --profile DIR/style_profile.json --human AR06.ass --model OUT06.ar.srt --source EN06.srt
      after a test translation: name agreement, phrase agreement and form agreement between
      the model's episode and the translator's own.
"""
import argparse
import json
import math
import os
import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import (  # noqa: E402
    DIACRITICS_RE, TAG_RE, align_to, is_credit_line, load_config, normalize_ar, overlap_match,
    parse_subtitle, strip_invisible, visible_len,
)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# ------------------------------------------------------------------ cleaning

# Styles that are not dialogue in fansub .ass files: songs, karaoke, credits, logos, notes, signs
NON_DIALOGUE_STYLE_RE = re.compile(
    r"(?i)(?:^|[\s_\-/])(?:op|ed|kara\w*|karaoke|lyrics?|songs?|insert|title|logo|cr|credits?|"
    r"staff|note|tl|tl ?note|signs?|typeset|ts|ending|opening|preview|next)(?:$|[\s_\-/\d])")
LEGACY_LEAD_PUNCT = re.compile(r"^([!؟?.…،,:\-]+)\s*(.+?)\s*$")
AR_WORD_RE = re.compile(r"[\u0621-\u064A]+")
EN_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
SENT_START_RE = re.compile(r"(?:^|[.!?…]\s+|^\s*-\s*|\"\s*)$")

DIALECT_MARKERS = {
    # words that are not MSA (the words shared with MSA, like «ممكن» or «خلاص», are left out)
    "عشان", "علشان", "اللي", "ايش", "ليش", "ليه", "ايه", "مو", "مش", "كده", "هسه", "الحين",
    "ابغى", "ابي", "عايز", "عاوز", "وش", "شلون", "وين", "فين", "يلا", "ياخي", "هيك", "شو",
    "بدي", "منيح", "ازاي", "دلوقتي", "اهو", "برضه", "زي", "كمان", "هاد", "هادا", "تبغى", "يبغى",
}
# Arabic words too common to be anyone's name
AR_STOP = set("""
في من على الى إلى عن مع هذا هذه ذلك تلك هنا هناك ما ماذا لماذا كيف متى أين اين لا لم لن نعم كلا
أنا انا أنت انت أنتِ نحن هو هي هم أنتم كان كانت يكون قد لقد إن ان أن لكن لكن أو او ثم حتى كل بعض
يا أيها ايها هل إذا اذا لو كما مثل عند بعد قبل الآن الان فقط جدا جداً حسنا حسناً شيء شيئا أي اي
الذي التي الذين لنا لك لكِ له لها لهم لي بي به بها منك منه منها عليك عليه إليك اليك هيا أجل نعم
""".split())
EN_STOP = set("""
I I'm I'll I've I'd You You're You'll You've We We're We'll They They're He He's She She's It It's
The A An And But Or So Then What Why How Who Where When Which Yes Yeah No Not Hey Oh Ah Okay OK Well
Come Let Let's Don't Do Does Did This That There These Those Here Now Just Please Thank Thanks Sorry
Wait Look Listen Stop Go Get Got Have Has Had Can Could Will Would Should Must May Might Is Are Was Were
Be Been All Some Any One Two Three Mr Mrs Miss Ms Sir Lord Lady Master Your My Our His Her Their Its
Good Right Great Damn Hell God Huh Hmm Uh Um Eh Whoa Wow Hurry Help Run Mister Father Mother Brother Sister
Everyone Nobody Someone Something Nothing Everything Never Always Maybe Because If As At In On Of To For
With From By About Into Out Up Down Over Again Still Even Also Very Too Only
""".split())

# Capitalized English words that are ordinary nouns (fansub/MT English capitalizes them a lot):
# learned as terms for the batch hints, never as fixed names in glossary.json or the style card
COMMON_TITLE_WORDS = set("""
Empire Kingdom King Queen Prince Princess Army Navy Fleet Legend Period Era Age North South East West
Four Three Five Galaxy State States Warring Sacred Heavy General Captain Commander Division Squadron
Lord Emperor Majesty Highness Council Republic Federation Alliance Union City Capital Planet Star
Heroes Hero Battle War Death Heaven Earth Sky Sea Moon Sun Dragon Tiger Wolf Episode Chapter Part
""".split())

NUM_WORD_RE = re.compile(r"(?<![\u0621-\u064A])(?:و)?(?:ال)?(?:واحد|اثن|اثنت|ثلاث|اربع|خمس|ست|سبع|ثمان|تسع|عشر|مائة|مئة|"
                         r"مئت|مائت|الف|الاف|ملايين|مليون)\w{0,3}(?![\u0621-\u064A])")

# Short lines whose translation is a style choice. Matched as the whole English line.
PHRASE_MAX_WORDS = 4

SWEAR_EN_RE = re.compile(r"(?i)\b(damn\w*|shit\w*|fuck\w*|bastard\w*|hell|bitch\w*|crap|ass(?:hole)?|son of a)\b")
VOC_EN_RE = re.compile(r"(?:^|[,!?.]\s*)([A-Z][a-z]+)\s*[,!?.]|,\s*([A-Z][a-z]+)\s*[.!?]?\s*$")
FEM_AR_RE = re.compile(r"(?:كِ|تِ|ينَ?)(?=\s|$|[،.!؟])|\bأنتِ\b")


def clean_ar(text):
    t = TAG_RE.sub("", text).replace("\\N", " ").replace("\\n", " ").replace("\\h", " ")
    t = strip_invisible(t)
    t = re.sub(r"\s+", " ", t).strip()
    legacy = False
    m = LEGACY_LEAD_PUNCT.match(t)
    # old fansub .ass trick: «!لا أستطيع» (punctuation typed first so it shows at the end)
    if m and not re.search(r"[!؟?.…،,:]$", t) and AR_WORD_RE.search(m.group(2)):
        lead = m.group(1)
        if lead.strip("-"):
            t = f"{m.group(2)}{lead[::-1]}"
            legacy = True
    return t, legacy


def clean_en(text):
    t = TAG_RE.sub("", text).replace("\\N", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", t).strip()


def dialogue_cues(path, cfg):
    out = []
    for c in parse_subtitle(path, cfg):
        style = c.get("style", "")
        if c.get("is_sign") or (style and NON_DIALOGUE_STYLE_RE.search(style)):
            continue
        raw = " ".join(c["lines"])
        if not TAG_RE.sub("", raw).strip() or is_credit_line(raw):
            continue
        out.append(c)
    return out


# ------------------------------------------------------------------ transliteration

LAT2AR = [  # longest first; each Latin sound -> the Arabic letters it is commonly written with
    ("tch", "تش"), ("sch", "ش"), ("ch", "تش ش"), ("sh", "ش س"), ("th", "ث ت ذ"), ("kh", "خ"),
    ("gh", "غ"), ("ph", "ف"), ("ts", "تس"), ("ck", "ك"), ("qu", "كو ك"),
    ("a", ""), ("e", ""), ("i", ""), ("o", ""), ("u", ""), ("y", "ي"), ("w", "و"),
    ("b", "ب"), ("c", "ك س"), ("d", "د"), ("f", "ف"), ("g", "غ ج ق"), ("h", "ه ح"), ("j", "ج"),
    ("k", "ك ق"), ("l", "ل"), ("m", "م"), ("n", "ن"), ("p", "ب"), ("q", "ق ك"), ("r", "ر"),
    ("s", "س ص"), ("t", "ت ط"), ("v", "ف ڤ"), ("x", "كس"), ("z", "ز"),
]
AR_LETTERS_KEEP = "بتثجحخدذرزسشصضطظغفقكلمنهويڤ"


def lat_skeleton(word):
    """Consonant units of a Latin name: «Gojo» -> ['g','j'], «Chiba» -> ['ch','b']."""
    w = word.lower()
    units, i = [], 0
    while i < len(w):
        for lat, _ in LAT2AR:
            if w.startswith(lat, i):
                if lat not in "aeiou":
                    units.append(lat)
                i += len(lat)
                break
        else:
            i += 1
    out = []
    for u in units:  # «tt», «kk»: one sound
        if not out or out[-1] != u:
            out.append(u)
    return out


def ar_skeleton(word):
    w = normalize_ar(word)
    w = re.sub(r"^(?:ال|يا)", "", w)
    out = []
    for ch in w:
        if ch in AR_LETTERS_KEEP:
            if not out or out[-1] != ch:
                out.append(ch)
    # long vowels written as و/ي between consonants are vowels in transliteration: keep only
    # when they are the first letter
    core = [c for k, c in enumerate(out) if c not in "وي" or k == 0]
    return core


def sound_score(en, ar):
    """0..1: how well an Arabic word sounds like a Latin name (consonant skeletons)."""
    ls, as_ = lat_skeleton(en), ar_skeleton(ar)
    if not ls or not as_:
        return 0.0
    table = dict(LAT2AR)
    # tokenize the Arabic skeleton greedily into units that can match Latin units
    ar_str = "".join(as_)

    def options(u):
        return [o for o in table.get(u, "").split() if o]

    # edit distance where a Latin unit matches if the Arabic at that point starts with one of its options
    n, m = len(ls), len(ar_str)
    INF = 10 ** 6
    dp = [[INF] * (m + 1) for _ in range(n + 1)]
    dp[0][0] = 0
    for i in range(n + 1):
        for j in range(m + 1):
            if dp[i][j] >= INF:
                continue
            if i < n:
                dp[i + 1][j] = min(dp[i + 1][j], dp[i][j] + 1)  # Latin unit not written
                for o in options(ls[i]):
                    if ar_str.startswith(o, j):
                        dp[i + 1][j + len(o)] = min(dp[i + 1][j + len(o)], dp[i][j])
            if j < m:
                dp[i][j + 1] = min(dp[i][j + 1], dp[i][j] + 1)  # extra Arabic letter
    cost = dp[n][m]
    return max(0.0, 1.0 - cost / max(n, len(as_)))


# ------------------------------------------------------------------ pairing

def ar_tokens(text):
    """Normalized Arabic words with clitics peeled: «ويا غوجو» -> {'غوجو'}; also keeps «ال» forms."""
    out = []
    for w in AR_WORD_RE.findall(normalize_ar(text)):
        base = w
        for p in ("وب", "ول", "وال", "فال", "بال", "و", "ف", "ب", "ل", "ك"):
            if base.startswith(p) and len(base) - len(p) >= 3:
                base = base[len(p):]
                break
        if base in AR_STOP or w in AR_STOP or len(base) < 2:
            continue
        out.append(base)
        if base != w and w[:1] in "وفبلك" and len(w) >= 4:
            out.append(w)  # «فومي» may be a name, not «ف + ومي»: keep both, the pairing decides
    return out


def ar_ngrams(text):
    toks = ar_tokens(text)
    grams = set(toks)
    grams |= {f"{a} {b}" for a, b in zip(toks, toks[1:])}
    grams |= {f"{a} {b} {c}" for a, b, c in zip(toks, toks[1:], toks[2:])}
    return grams


def en_terms(text, dossier_names, lower_seen=frozenset()):
    """Candidate names/terms in an English line: capitalized words that the English never
    writes in lowercase (names stay capitalized, ordinary words do not), words the dossier
    knows, and runs of them («Azen Jukon», «Sacred Galaxy Empire»)."""
    found = set()
    run = []
    for m in re.finditer(r"[A-Za-z][A-Za-z'\-]*|[^A-Za-z\s]+", text):
        w = re.sub(r"'s$", "", m.group(0).strip("'-"))
        is_word = bool(re.match(r"[A-Za-z]", w))
        known = w.lower() in dossier_names
        good = is_word and (known or (
            w[:1].isupper() and w not in EN_STOP and w.lower() not in lower_seen and len(w) > 1
            and not (w.isupper() and len(w) > 5)))
        if good:
            run.append(w)
            found.add(w)
        else:
            if len(run) > 1:
                found.add(" ".join(run))
            run = []
    if len(run) > 1:
        found.add(" ".join(run))
    return found


def pair_episode(ar_path, en_path, cfg):
    """Time-aligned (english, arabic, legacy, cue) units. Cues that overlap each other, on either
    side, are joined into one unit (an English cue that spans three Arabic lines, or the other way
    round), so a name is paired with the Arabic that actually translates it."""
    ar = dialogue_cues(ar_path, cfg)
    en = dialogue_cues(en_path, cfg) if en_path else []
    pairs, info = [], {"aligned": False}
    if en:
        moved, info = align_to(ar, en)
        info = {k: v for k, v in info.items() if k in ("scale", "offset", "quality", "chance", "usable", "applied")}
        if info.get("usable"):
            hits = overlap_match(ar, moved, 0.0)
            # union-find over ar indices and en indices
            parent = {}

            def find(x):
                while parent.setdefault(x, x) != x:
                    parent[x] = parent[parent[x]]
                    x = parent[x]
                return x

            for i, h in enumerate(hits):
                find(("a", i))
                for j, iou in h:
                    if iou >= 0.1:
                        parent[find(("a", i))] = find(("e", j))
            groups = defaultdict(lambda: ([], []))
            for i, h in enumerate(hits):
                if any(iou >= 0.1 for _, iou in h):
                    groups[find(("a", i))][0].append(i)
            for j in range(len(moved)):
                if ("e", j) in parent:
                    groups[find(("e", j))][1].append(j)
            for root, (ai, ej) in groups.items():
                if not ai or not ej or len(ai) > 6 or len(ej) > 6:
                    continue  # a long run of overlaps is a mis-timed block: skip it
                ai.sort(key=lambda k: ar[k]["start"])
                ej.sort(key=lambda k: moved[k]["start"])
                texts = [clean_ar(" ".join(ar[k]["lines"])) for k in ai]
                a_txt = " ".join(t for t, _ in texts)
                legacy = any(l for _, l in texts)
                e_txt = " ".join(clean_en(moved[k]["text"]) for k in ej)
                pairs.append((e_txt, a_txt, legacy, ar[ai[0]]))
    ar_only = []
    for a in ar:
        t, legacy = clean_ar(" ".join(a["lines"]))
        ar_only.append((t, legacy, a))
    return pairs, ar_only, info


# ------------------------------------------------------------------ learning

FEM_TITLES = r"(?:حاكمة|الإمبراطورة|الامبراطورة|الملكة|الأميرة|الاميرة|السيدة|الآنسة|القائدة|سيدتي|جلالتها|ملكة|أميرة)"
MASC_TITLES = r"(?:الإمبراطور|الامبراطور|الملك|الأمير|الامير|السيد|سيدي|جلالته)"  # «القائد» is said of women too
# compared with normalize_ar() tokens, so normalized the same way (رأيت -> رايت)
T_END_STOP = {normalize_ar(w) for w in (
    "بيت", "وقت", "أنت", "انت", "صوت", "موت", "تحت", "ليت", "بنت", "سبت", "زيت", "ثبت", "مت", "كنت",
    "قلت", "فعلت", "رأيت", "أتيت", "ذهبت", "عدت", "كانت")}
OBJ_SUFFIX_RE = re.compile(r"(?:ه|ها|هم|هما|هن|ني|نا|كم)$")
# feminine imperative «انتظري / اذهبي / اسمعيني»; not «الذي / الماضي» (ال...) nor «-ني» = me
# («أنقذني» he saved me / save me, «أعني» I mean)
FEM_IMPER_RE = re.compile(r"(?<!\S)ا(?!ل)[\u0621-\u064A]+(?:[\u0621-\u0645\u0647-\u064A]ي|يني)(?!\S)")


def _vowelled_t(raw, w):
    """«قتلتُ / رأيتَ / فعلتِ» in the raw line: I/you did it, not «she did» (تْ)."""
    letters = "".join(("[اأإآٱ]" if c == "ا" else re.escape(c)) + "[\u064B-\u0652]*" for c in w[:-1])
    return re.search(rf"(?<![\u0621-\u064A]){letters}ت\u0651?[\u064E\u064F\u0650]", raw) is not None


def join_split_names(names, ar_lines):
    """«Loeray» learned as «راي» with the alternative «ريوغا», while the translator always writes
    «ريوغا راي»: when best and alternative stand side by side in most lines, keep the full name."""
    norm_lines = [normalize_ar(t) for t in ar_lines]
    for term, v in names.items():
        if v.get("kind", "name") != "name" or not v.get("alt"):
            continue
        best = normalize_ar(v["ar"])
        for alt in list(v["alt"]):
            a = normalize_ar(alt)
            has = lambda t, w: re.search(rf"(?<!\S){re.escape(w)}(?!\S)", t)  # noqa: E731
            both = [t for t in norm_lines if has(t, best) and has(t, a)]
            ab = sum(1 for t in both if re.search(rf"(?<!\S){re.escape(a)}\s+{re.escape(best)}(?!\S)", t))
            ba = sum(1 for t in both if re.search(rf"(?<!\S){re.escape(best)}\s+{re.escape(a)}(?!\S)", t))
            alone = sum(1 for t in norm_lines if has(t, best))
            if max(ab, ba) >= 2 and max(ab, ba) >= 0.5 * alone:
                v["ar"] = f"{alt} {v['ar']}" if ab >= ba else f"{v['ar']} {alt}"
                v["alt"] = [x for x in v["alt"] if x != alt]
                v["joined"] = True
                break
    return names


def name_gender(names, ar_lines):
    """Gender of a learned name from the translator's own Arabic: «تقود دوكوغانريو»,
    «نجحت ماساموني», «ماساموني حاكمة تشي» -> F; «يقودهم ريوغا راي», «راي القائد» -> M."""
    for term, v in names.items():
        if v.get("kind", "name") != "name":
            continue
        forms = {w for x in [v["ar"]] + list(v.get("alt") or []) for w in normalize_ar(x).split() if len(w) >= 3}
        fem = masc = person_f = 0  # person_f: evidence only a person has (a title, «أنتِ»), so that
        for t in ar_lines:          # a state or city (feminine in Arabic grammar) is not marked F
            nt = normalize_ar(t)
            spans = list(re.finditer(r"[\u0621-\u064A]+", nt))
            toks = [m.group() for m in spans]
            for i, w in enumerate(toks):
                if w not in forms or (i > 0 and toks[i - 1] in forms):
                    continue  # count a multi-word name once, at its first word
                prev = toks[i - 1] if i > 0 else ""
                j = i + 1
                while j < len(toks) and toks[j] in forms:  # skip the rest of a multi-word name
                    j += 1
                # a verb right before the name agrees with it only if the name is its subject:
                # «تقود دوكوغانريو الهجوم», «يقودهم ريوغا» yes; «رأيت جون», «هل تعرف جون؟» (object) no.
                # The name ending its clause is read as an object unless the verb already has one.
                clause_end = not re.match(r"\s*[\u0621-\u064A]", nt[spans[j - 1].end():])
                subject = not clause_end or (len(prev) >= 5 and OBJ_SUFFIX_RE.search(prev))
                question = i >= 2 and toks[i - 2] in ("هل", "الم", "الا")
                if prev and len(prev) >= 3 and prev not in T_END_STOP and prev not in forms and subject:
                    if (prev.endswith("ت") and not _vowelled_t(t, prev)) or \
                            (prev.startswith("ت") and len(prev) >= 4 and not question):
                        fem += 1
                    elif prev.startswith("ي") and len(prev) >= 4:
                        masc += 1
                after = toks[j] if j < len(toks) else ""
                # «الإمبراطورة دوكوغانريو» (title + name) is a person; «حاكمة تشي» (ruler OF Zee) is not
                prev_title = re.fullmatch(FEM_TITLES, prev) and (prev.startswith("ال") or prev == "سيدتي")
                if re.fullmatch(FEM_TITLES, after) or prev_title:
                    fem += 1
                    person_f += 1   # «الإمبراطورة دوكوغانريو», «ماساموني حاكمة تشي»
                elif prev == "يا" and (re.search(r"(?<!\S)(?:انت|أنت)ِ", t) or
                                       FEM_IMPER_RE.search(nt)):
                    person_f += 1   # «انتظري يا ماساموني»
                elif re.fullmatch(MASC_TITLES, after) or (re.fullmatch(MASC_TITLES, prev) and prev.startswith("ال")):
                    masc += 1
        if fem >= 2 and fem >= 2 * masc and person_f >= 1:
            v["gender"] = "F"
        elif masc >= 2 and masc >= 2 * fem:
            v["gender"] = "M"
        if fem or masc:
            v["gender_evidence"] = {"F": fem, "M": masc, "person_F": person_f}
    return names


AR_NEXT_PREFIX = {"في", "الحلقة", "المقبلة", "القادمة", "التالية", "من", ":", "-", "الحلقه"}


def learn_titles(all_pairs):
    """The work's title: a Title-Case English phrase repeated on several lines («Legend Of Galaxy
    Warring States Heroes», «Next Legend Of Galaxy...») and the Arabic words common to its lines."""
    tc = defaultdict(list)
    for ((e, a, _, _), _i) in all_pairs:
        ws = re.findall(r"[A-Za-z']+", e)
        run = []
        for w in ws + ["x"]:
            if w[:1].isupper() or (run and w.lower() in ("of", "the", "and", "in", "on", "a")):
                run.append(w)
                continue
            core = [x for x in run if x.lower() not in ("next", "chapter", "episode", "preview")]
            while core and core[-1].lower() in ("of", "the", "and", "in", "on", "a"):
                core = core[:-1]
            # a title, not narration: the capitalized run is most of the line
            if len(core) >= 3 and a and len(core) >= 0.6 * len([w for w in ws if w.lower() not in
                                                                ("next", "chapter", "episode", "preview")]):
                tc[" ".join(core[:3])].append((core, a, _i))
            run = []
    titles = {}
    for key, rows in tc.items():
        if len(rows) < 2 or len({ep for _, _, ep in rows}) < 2:  # repeated in two episodes at least
            continue
        seqs = [normalize_ar(re.sub(r"[!؟?.،,:]", " ", a)).split() for _, a, _ in rows]
        common = None
        for sq in seqs:  # longest word sequence shared by at least half the lines
            for i in range(len(sq)):
                for j in range(len(sq), i + 1, -1):
                    cand = sq[i:j]
                    hits = sum(1 for o in seqs if " ".join(cand) in " ".join(o))
                    if hits >= max(2, len(seqs) / 2) and (common is None or len(cand) > len(common)):
                        common = cand
        while common and common[0] in AR_NEXT_PREFIX:
            common = common[1:]
        if common and len(common) >= 2:
            # surface form (with hamza etc.) from a line that contains it
            surf = " ".join(common)
            for _, a, _ in rows:
                t = re.sub(r"[!؟?.،,:]", " ", a)
                words = t.split()
                for i in range(len(words)):
                    if normalize_ar(" ".join(words[i:i + len(common)])) == surf:
                        surf = " ".join(words[i:i + len(common)])
                        break
            runs = [c for c, _, _ in rows]  # the words every run starts with: «Legend Of Galaxy Warring...»
            n = 0
            while all(len(r) > n for r in runs) and len({r[n] for r in runs}) == 1:
                n += 1
            full = Counter(" ".join(r) for r in runs).most_common(1)[0]
            full_en = full[0] if full[1] >= 2 else " ".join(runs[0][:max(n, 3)])
            titles[full_en] = {"ar": surf, "count": len(rows)}
    return titles


def learn(refs, dossier_path=None, cfg=None):
    cfg = cfg or load_config()
    dossier = {}
    if dossier_path and os.path.exists(dossier_path):
        d = json.load(open(dossier_path, encoding="utf-8-sig"))
        for ch in (d.get("characters") if isinstance(d, dict) else d) or []:
            nm = ch.get("name") or ""
            for alias in [nm] + list(ch.get("aliases") or []):
                for w in re.findall(r"[A-Za-z][A-Za-z'\-]+", alias):
                    if len(w) > 2:
                        dossier[w.lower()] = ch
    dossier_names = set(dossier)

    all_pairs, all_ar, episodes = [], [], []
    for i, (ar_path, en_path) in enumerate(refs):
        pairs, ar_only, info = pair_episode(ar_path, en_path, cfg)
        all_pairs += [(p, i) for p in pairs]
        all_ar += [(a, i) for a in ar_only]
        episodes.append({"ar": os.path.basename(ar_path), "en": os.path.basename(en_path) if en_path else None,
                         "aligned_pairs": len(pairs), "dialogue_lines": len(ar_only), "alignment": info})

    # ---- form
    form = form_stats([a for (a, _) in all_ar], cfg)
    per_ep = []
    for i in range(len(refs)):
        per_ep.append(form_stats([a for (a, j) in all_ar if j == i], cfg))
    drift = []
    for i, f in enumerate(per_ep[1:], 1):
        diffs = [k for k in ("register", "dash_style", "numerals", "ellipsis") if f.get(k) != per_ep[0].get(k)]
        if abs(f["diacritics_pct"] - per_ep[0]["diacritics_pct"]) > 3:
            diffs.append("diacritics_pct")
        if diffs:
            drift.append({"episode": episodes[i]["ar"], "differs_in": diffs})

    # ---- names and terms
    lower_seen = set()
    mid_caps = set()   # capitalized somewhere other than the start of a sentence, or as «Name,»
    for ((e, a, _, _), ep) in all_pairs:
        lower_seen |= {w for w in re.findall(r"[a-z][a-z'\-]*", e) if w[0].islower()}
        for m in re.finditer(r"[A-Z][A-Za-z'\-]*", e):
            before, after = e[:m.start()], e[m.end():]
            if not re.search(r"(?:^|[.!?…]|^\s*-|\")\s*$", before) or re.match(r"\s*[,!?]", after):
                mid_caps.add(re.sub(r"'s$", "", m.group(0)))
    lower_seen |= {w.lower() for w in set(re.findall(r"[A-Z][a-z'\-]+", " ".join(e for ((e, *_), _) in all_pairs)))
                   if w not in mid_caps and w.lower() not in dossier_names}
    en_line_terms = []
    ar_line_grams = []
    for ((e, a, _, _), ep) in all_pairs:
        ws = re.findall(r"[A-Za-z']+", e)
        title_case = len(ws) >= 3 and all(w[:1].isupper() or w.lower() in ("of", "the", "and", "in", "on", "a")
                                          for w in ws)
        if title_case:  # a title card («Legend Of Galaxy Warring States Heroes»): its Arabic is often
            en_line_terms.append(set())  # something else on screen at that moment
            ar_line_grams.append(set())
            continue
        en_line_terms.append(en_terms(e, dossier_names, lower_seen))
        ar_line_grams.append(ar_ngrams(a))
    n_lines = max(1, len(all_pairs))
    gram_freq = Counter(g for gs in ar_line_grams for g in gs)
    term_freq = Counter(t for ts in en_line_terms for t in ts)
    # terms that appear inside a longer term on most of their lines are covered by it
    names = {}
    for term, tf in term_freq.items():
        if tf < 1:
            continue
        co = Counter()
        wco = Counter()   # the same, with later episodes weighing more (a translator who changed a
        eps = defaultdict(set)  # spelling in episode 3 meant to keep the new one)
        for k, (ts, gs) in enumerate(zip(en_line_terms, ar_line_grams)):
            if term in ts:
                w_ep = 1.0 + 0.5 * all_pairs[k][1] / max(1, len(refs) - 1)
                for g in gs:
                    co[g] += 1
                    wco[g] += w_ep
                    eps[g].add(all_pairs[k][1])
        if not co:
            continue
        best = None
        scored = []
        for g, c in co.items():
            gf = gram_freq[g]
            precision = c / tf             # share of the term's lines that have g
            exclusive = c / gf             # share of g's lines that have the term
            if gf > max(8, 0.04 * n_lines) and exclusive < 0.6:
                continue                   # common word, not a name
            tw, gw = len(term.split()), len(g.split())
            if tw == 1 and gw > 2 or tw > 1 and not (tw - 1 <= gw <= tw + 1):
                continue
            snd = max(sound_score(w, part) for w in term.split() for part in g.split())
            score = precision * exclusive * (1.0 + snd) * (1.15 if gw == tw else 1.0) * (1 + 0.01 * len(g)) \
                * (wco[g] / c)
            cand = (score, g, c, precision, exclusive, snd, len(eps[g]))
            scored.append(cand)
            if best is None or score > best[0]:
                best = cand
        if not best or NUM_WORD_RE.search(best[1]):
            continue
        score, g, c, precision, exclusive, snd, n_eps = best
        if (c >= 3 and precision >= 0.5 and exclusive >= 0.6) or \
                (c >= 2 and precision >= 0.5 and exclusive >= 0.5 and (snd >= 0.6 or n_eps >= 2)):
            conf = "confirmed"
        elif (c >= 2 and precision >= 0.4 and exclusive >= 0.4) or \
                (c == 1 and tf == 1 and exclusive == 1.0 and snd >= 0.75 and " " not in g + term):
            conf = "probable"
        else:
            continue
        alts = []
        used = set(g.split())
        for cand in sorted(scored, reverse=True):
            _, g2, c2, p2, x2, _, _ = cand
            if c2 >= max(2, 0.3 * c) and x2 >= 0.8 and p2 >= 0.3 and len(g2.split()) <= len(term.split()) \
                    and not (set(g2.split()) & used) \
                    and not any(g2 in u or u in g2 for u in used):
                alts.append(surface_form(g2, all_pairs, term))
                used |= set(g2.split())
            if len(alts) == 2:
                break
        best_ar = surface_form(g, all_pairs, term)
        is_name = not normalize_ar(best_ar).startswith("ال") and not (set(term.split()) & COMMON_TITLE_WORDS)
        names[term] = {"ar": best_ar, "alt": alts, "kind": "name" if is_name else "term", "count": c, "en_count": tf,
                       "precision": round(precision, 2), "exclusive": round(exclusive, 2),
                       "sound": round(snd, 2), "episodes": n_eps, "confidence": conf}
    # two English terms with the same Arabic («Uzon» and «State» -> «غوجو»): keep the stronger
    by_ar = defaultdict(list)
    for k, v in names.items():
        by_ar[v["ar"]].append(k)
    for ar_, ks in by_ar.items():
        if len(ks) > 1:
            # «State Zee» -> «تشي»: the name («Zee») wins over the common word («State») it stands beside
            ks.sort(key=lambda k: (bool(set(k.split()) <= COMMON_TITLE_WORDS), -names[k]["count"], -names[k]["exclusive"]))
            for k in ks[1:]:
                if not any(w in ks[0].split() or ks[0] in k for w in k.split()) or names[k]["count"] < names[ks[0]]["count"]:
                    if not (" " in k and ks[0] in k.split()):
                        names.pop(k, None)
    # a single word that is only part of a learned longer name, with the same Arabic, is redundant
    for term in list(names):
        for longer in names:
            if longer != term and term in longer.split() and names[term]["ar"] in names[longer]["ar"] \
                    and names[term]["count"] <= names[longer]["count"]:
                names.pop(term, None)
                break

    ar_texts = [txt for ((txt, _, _), _i) in all_ar]
    join_split_names(names, ar_texts)
    titles = learn_titles(all_pairs)
    title_words = {w.lower() for t in titles for w in t.split()}
    for term in list(names):  # «Legend» -> «الحلقة» came from the title line: drop it
        if title_words and set(term.lower().split()) <= title_words:
            names.pop(term, None)

    # names learned from the Arabic alone (no English, or English from another script):
    # dossier names written in the Arabic, found by sound
    ar_word_freq = Counter(t for ((txt, _, _), _i) in all_ar for t in set(ar_tokens(txt)))
    for key, ch in dossier.items():
        en_name = ch.get("name") or key
        if any(key in t.lower().split() for t in names):
            continue
        cands = [(sound_score(key, w), f, w) for w, f in ar_word_freq.items() if f >= 2]
        cands = [c for c in cands if c[0] >= 0.8]
        if cands:
            s, f, w = max(cands)
            names.setdefault(key.capitalize(), {"ar": w, "count": f, "sound": round(s, 2),
                                                "confidence": "probable", "from": "dossier+sound",
                                                "dossier_name": en_name})

    # ---- ordinary recurring terms (lowercase): «division commander» -> «قائد الكتيبة»
    terms = learn_terms(all_pairs, names, len(refs))
    for k, v in terms.items():
        names.setdefault(k, v)

    name_gender(names, ar_texts)

    # ---- the cast by its original (romaji) names, as this translator writes them
    cast = learn_cast(dossier_path, all_ar)
    # the cast's genders too, from the translator's Arabic around their (sound-matched) names
    pseudo = {c["name"]: {"ar": c["ar"], "alt": [], "kind": "name", "confidence": "confirmed"}
              for c in cast if c.get("seen") and c.get("ar") and c.get("gender") in ("", "U")}
    name_gender(pseudo, ar_texts)
    for c in cast:
        g = pseudo.get(c["name"], {}).get("gender")
        if g:
            c["gender"], c["gender_from"] = g, "translator's Arabic"

    # ---- transliteration letters from confirmed sound-alike names
    translit = learn_translit({k: v for k, v in names.items() if v["confidence"] == "confirmed" and v.get("sound", 0) >= 0.5})

    # ---- phrases: short whole lines
    phrase_map = defaultdict(Counter)
    for ((e, a, _, _), _i) in all_pairs:
        key = phrase_key(e)
        if key and a:
            phrase_map[key][a] += 1
    phrases = {}
    for key, cnt in phrase_map.items():
        total = sum(cnt.values())
        top, n = cnt.most_common(1)[0]
        if total >= 2 and n >= 2 and n / total >= 0.5:
            phrases[key] = {"ar": top, "count": n, "of": total,
                            "others": [t for t, _ in cnt.most_common(3)[1:]]}

    # ---- decisions (only with >= 3 examples)
    decisions = learn_decisions(all_pairs, names)
    samples = pick_samples(all_pairs, names)
    english_parallel = round(len(all_pairs) / max(1, len(all_ar)), 2)
    name_anchor = sum(1 for v in names.values() if v.get("sound", 0) >= 0.5) / max(1, len(names))
    return {
        "version": 2,
        "episodes": episodes,
        "form": form,
        "form_by_episode": per_ep if len(per_ep) > 1 else None,
        "style_drift": drift,
        "source_relation": {
            "aligned_share": english_parallel,
            "sound_alike_name_share": round(name_anchor, 2),
            "note": ("the Arabic was probably translated from another script (names differ from the "
                     "English): phrases are learned only from time-aligned lines, names by co-occurrence")
            if name_anchor < 0.5 and names else "",
        },
        "names": dict(sorted(names.items(), key=lambda kv: -kv[1]["count"])),
        "transliteration": translit,
        "phrases": dict(sorted(phrases.items(), key=lambda kv: -kv[1]["count"])),
        "titles": titles,
        "decisions": decisions,
        "cast": cast,
        "samples": samples,
    }


EN_LOWER_STOP = {w.lower() for w in EN_STOP} | set("""
you're there about would could going gonna wanna want know think come what that this they them their
have just will don't can't it's i'm here right yeah okay well your with from been were when then than
only even very much more some like make take tell said say good really because didn't isn't won't let's
we're they're sir yes sure thing things time way people also still back again over after before into
there's that's what's who's where's how's he's she's let us our out off down need needs got gets going
""".split())


def learn_terms(all_pairs, names, n_refs, max_terms=40):
    """Recurring lowercase phrases (ranks, units, ship types, places) and the Arabic the translator
    kept for them. Strict: at least 3 lines, and the Arabic must be both frequent with the phrase
    and rare without it. Hints only (kind=term): never in glossary.json."""
    # lines repeated word for word in two or more episodes (opening narration, recap, previews)
    # pair with whatever Arabic is on screen: they would teach nonsense terms
    seen_in = defaultdict(set)
    for ((e, a, _, _), ep) in all_pairs:
        seen_in[re.sub(r"\W+", " ", e.lower()).strip()].add(ep)
    ends = defaultdict(float)
    for ((e, a, _, cue), ep) in all_pairs:
        ends[ep] = max(ends[ep], cue["end"])
    line_grams = []
    for ((e, a, _, cue), ep) in all_pairs:
        repeated = len(seen_in[re.sub(r"\W+", " ", e.lower()).strip()]) >= 2 and n_refs >= 2
        # opening narration and the next-episode preview are paraphrased, not translated line by line
        edge = cue["start"] < 150 or cue["start"] > ends[ep] - 100
        if repeated or edge:
            line_grams.append(set())
            continue
        toks = [t for t in re.findall(r"[a-z][a-z\-]+", e.lower())]
        grams = set()
        for n in (1, 2, 3):
            for k in range(len(toks) - n + 1):
                g = toks[k:k + n]
                if g[0] in EN_LOWER_STOP or g[-1] in EN_LOWER_STOP or any(len(w) < 4 and w not in EN_LOWER_STOP for w in g):
                    continue
                if n == 1 and len(g[0]) < 5:
                    continue
                grams.add(" ".join(g))
        line_grams.append(grams)
    freq = Counter(g for gs in line_grams for g in gs)
    ar_grams = [ar_ngrams(a) for ((e, a, _, _), ep) in all_pairs]
    gram_freq = Counter(g for gs in ar_grams for g in gs)
    known = {k.lower() for k in names}
    out = {}
    for term, tf in freq.most_common(300):
        if tf < 3 or term in known:
            continue
        co = Counter()
        for gs, ags in zip(line_grams, ar_grams):
            if term in gs:
                co.update(ags)
        best = None
        for g, c in co.items():
            if c < 3:
                continue
            precision, exclusive = c / tf, c / gram_freq[g]
            if precision < 0.6 or exclusive < 0.7 or len(g.split()) > len(term.split()):
                continue
            score = precision * exclusive * (1 + 0.05 * len(g.split()))
            if best is None or score > best[0]:
                best = (score, g, c, precision, exclusive)
        if best and not NUM_WORD_RE.search(best[1]):
            _, g, c, precision, exclusive = best
            out[term] = {"ar": surface_form(g, all_pairs, term), "alt": [], "kind": "term", "count": c,
                         "en_count": tf, "precision": round(precision, 2), "exclusive": round(exclusive, 2),
                         "sound": 0.0, "episodes": n_refs, "confidence": "probable"}
    # a phrase inside a longer learned phrase with the same Arabic is redundant
    for t in list(out):
        if any(t != u and t in u and out[t]["ar"] in out[u]["ar"] for u in out):
            out.pop(t)
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["count"])[:max_terms])


def learn_cast(dossier_path, all_ar):
    """Characters by their original names (AniList romaji / TMDB), with the Arabic spelling the
    translator used when one sounds alike, else the dossier's own Arabic. Shown in the style card so
    a name first met in a new episode (or spelled differently by a bad English script) is written
    the translator's way."""
    if not dossier_path or not os.path.exists(dossier_path):
        return []
    d = json.load(open(dossier_path, encoding="utf-8-sig"))
    chars = (d.get("characters") if isinstance(d, dict) else d) or []
    words = Counter(t for ((txt, _, _), _i) in all_ar for t in set(ar_tokens(txt)))
    out = []
    for ch in chars[:40]:
        nm = (ch.get("name") or "").strip()
        if not nm:
            continue
        best = None
        for part in re.findall(r"[A-Za-z][A-Za-z'\-]+", nm):
            for w, f in words.items():
                if f < 2 or len(w) < 3:
                    continue
                sc = sound_score(part, w)
                # «Rakou» = «رقة» (from «رقّت», promoted) is a verb, not a name: short words and
                # words ending like a feminine noun/verb need a near-perfect sound match
                if len(w) < max(3, 0.7 * len(part)) or (w.endswith(("ة", "ت", "ه")) and sc < 0.95):
                    continue
                # the name's last sound must end the Arabic word too: «Rakou» -> «…و», not «رايك»
                ends = {"a": "اىهة", "i": "ي", "u": "و", "o": "و", "e": "يه", "n": "ني"}.get(part[-1].lower())
                if ends and len(part) >= 4 and w[-1] not in ends:
                    continue
                if sc >= 0.75 and len(w) >= 0.5 * len(part) and (best is None or (sc, f) > (best[0], best[1])):
                    best = (sc, f, w)
        out.append({"name": nm, "ar": best[2] if best else (ch.get("ar") or ""),
                    "gender": (ch.get("gender") or "")[:1].upper(), "seen": bool(best)})
    return out


def surface_form(gram, all_pairs, term):
    """The most common written form of a normalized gram (with hamza/alef forms as written)."""
    forms = Counter()
    parts = gram.split()
    for ((e, a, _, _), _i) in all_pairs:
        if term not in e:
            continue
        words = AR_WORD_RE.findall(DIACRITICS_RE.sub("", a))
        for k in range(len(words) - len(parts) + 1):
            chunk = words[k:k + len(parts)]
            norm = [normalize_ar(w) for w in chunk]
            ok = True
            for nw, p in zip(norm, parts):
                if not (nw == p or nw.endswith(p) and len(nw) - len(p) <= 3):
                    ok = False
                    break
            if ok:
                # drop the same clitics ar_tokens dropped
                first = chunk[0]
                nfirst = norm[0]
                cut = len(nfirst) - len(parts[0])
                forms[" ".join([first[cut:]] + chunk[1:])] += 1
    return forms.most_common(1)[0][0] if forms else gram


def learn_translit(confirmed):
    """Which Arabic letters this translator uses for ambiguous Latin sounds (g, ch, v, th, k, s, t)."""
    votes = defaultdict(Counter)
    for en, v in confirmed.items():
        ar = normalize_ar(v["ar"])
        for w in en.split():
            for unit in lat_skeleton(w):
                opts = dict(LAT2AR).get(unit, "").split()
                if len(opts) < 2:
                    continue
                for o in opts:
                    if o in ar:
                        votes[unit][o] += 1
                        break
    return {u: c.most_common(1)[0][0] for u, c in votes.items() if sum(c.values()) >= 2}


def phrase_key(en):
    t = en.strip().strip("-").strip()
    t = re.sub(r"[\"“”]", "", t)
    words = re.findall(r"[A-Za-z']+", t)
    if not words or len(words) > PHRASE_MAX_WORDS:
        return None
    if any(w[:1].isupper() and w not in EN_STOP for w in words[1:]):
        return None  # contains a name: «Hey, Gojo!» is not a reusable phrase
    end = "?" if t.rstrip().endswith("?") else "!" if t.rstrip().endswith("!") else ""
    return " ".join(w.lower() for w in words) + end


def form_stats(ar_items, cfg):
    total = len(ar_items)
    if not total:
        return {"lines": 0}
    letters = diac = periods = legacy = 0
    dash_start = dash_end = 0
    indic = western = num_words = 0
    ell3 = ell1 = 0
    paren_names = 0
    dialect = Counter()
    cpl = []
    for (txt, leg, cue) in ar_items:
        legacy += leg
        raw = TAG_RE.sub("", " ".join(cue["lines"]))
        raw = strip_invisible(raw)
        letters += len(re.findall(r"[\u0621-\u064A]", raw))
        diac += len(DIACRITICS_RE.findall(raw))
        if re.search(r"[^.]\.$", txt):
            periods += 1
        for ln in cue["lines"]:
            ln = strip_invisible(TAG_RE.sub("", ln)).strip()
            if re.match(r"^-\s*\S", ln):
                dash_start += 1
            elif re.search(r"\S\s*-$", ln):
                dash_end += 1
            if ln:
                cpl.append(visible_len(ln))
        indic += len(re.findall(r"[٠-٩]", raw))
        western += len(re.findall(r"[0-9]", raw))
        num_words += len(NUM_WORD_RE.findall(normalize_ar(raw)))
        ell3 += raw.count("...")
        ell1 += raw.count("…")
        paren_names += len(re.findall(r"\([\u0621-\u064A ]{2,20}\)", raw))
        for w in AR_WORD_RE.findall(normalize_ar(raw)):
            if w in DIALECT_MARKERS:
                dialect[w] += 1
    cpl.sort()
    dial = sum(dialect.values())
    return {
        "lines": total,
        "register": "dialect" if dial >= max(5, 0.03 * total) else "msa",
        "dialect_words": dialect.most_common(8),
        "diacritics_pct": round(100 * diac / max(1, letters), 1),
        "trailing_period_pct": round(100 * periods / total, 1),
        "dash_style": "none" if not (dash_start or dash_end) else ("start" if dash_start >= dash_end else "end"),
        "numerals": "none" if not (indic or western) else ("indic" if indic > western else "western"),
        "numbers_in_words": num_words >= 3 and num_words > 2 * (indic + western),
        "ellipsis": "none" if not (ell3 or ell1) else ("…" if ell1 > ell3 else "..."),
        "names_in_parentheses_per_100_lines": round(100 * paren_names / total, 1),
        "legacy_lead_punct_pct": round(100 * legacy / total, 1),
        "avg_cpl": round(sum(cpl) / max(1, len(cpl)), 1),
        "p90_cpl": cpl[int(0.9 * (len(cpl) - 1))] if cpl else 0,
    }


def learn_decisions(all_pairs, names):
    out = {}
    # swear words: what the translator writes for damn/shit/bastard...
    swear = Counter()
    n_sw = 0
    for ((e, a, _, _), _i) in all_pairs:
        if SWEAR_EN_RE.search(e):
            n_sw += 1
            for w in ("تبا", "اللعنة", "سحقا", "اللعين", "الوغد", "اللعينة", "حقير", "تف", "ويحك", "اخرس"):
                if w in normalize_ar(a).replace("ً", ""):
                    swear[w] += 1
    if n_sw >= 3 and swear:
        out["swears"] = {"lines": n_sw, "uses": [w for w, _ in swear.most_common(4)]}
    # vocative: «Gojo!» / «..., Gojo.» -> with or without «يا»
    with_ya = without = 0
    ar_names = {normalize_ar(v["ar"]).split()[0]: k for k, v in names.items() if v.get("confidence") == "confirmed"}
    for ((e, a, _, _), _i) in all_pairs:
        if not VOC_EN_RE.search(e):
            continue
        na = normalize_ar(a)
        for an in ar_names:
            if an in na:
                if re.search(r"(?:^|\s)يا\s+" + re.escape(an), na):
                    with_ya += 1
                else:
                    without += 1
                break
    if with_ya + without >= 3:
        out["vocative_ya"] = round(with_ya / (with_ya + without), 2)
    return out


def pick_samples(all_pairs, names, n=8):
    """Examples chosen for the decisions they show: a woman addressed, a group addressed, a
    swear word, a learned name, a long sentence, a question."""
    buckets = {
        "woman_addressed": lambda e, a: bool(FEM_AR_RE.search(a)) and re.search(r"(?i)\byou", e),
        "group_addressed": lambda e, a: re.search(r"(?:وا|ون|كم|تم)(?=\s|$|[،.!؟])", a) and re.search(r"(?i)\byou|let's|everyone|men\b", e),
        "swear": lambda e, a: bool(SWEAR_EN_RE.search(e)),
        "name": lambda e, a: any(n_ in e for n_ in names),
        "question": lambda e, a: e.rstrip().endswith("?") and len(e.split()) >= 5,
        "long": lambda e, a: len(e.split()) >= 10,
    }
    picked, used = [], set()
    for kind, test in buckets.items():
        for ((e, a, _, _), _i) in all_pairs:
            if a in used or not a or len(e.split()) < 3:
                continue
            if test(e, a):
                picked.append({"kind": kind, "en": e, "ar": a})
                used.add(a)
                break
    for ((e, a, _, _), _i) in all_pairs[::max(1, len(all_pairs) // 4)]:
        if len(picked) >= n:
            break
        if a not in used and len(e.split()) >= 5:
            picked.append({"kind": "typical", "en": e, "ar": a})
            used.add(a)
    return picked[:n]


# ------------------------------------------------------------------ outputs

def style_card(p):
    f = p["form"]
    lines = []
    reg = "فصحى" if f.get("register") == "msa" else "عامية (" + "، ".join(w for w, _ in f.get("dialect_words", [])[:4]) + ")"
    lines.append(f"المستوى: {reg}. التشكيل: {f.get('diacritics_pct', 0)}% "
                 f"({'لا تشكّل إلا للالتباس' if f.get('diacritics_pct', 0) < 4 else 'يشكّل أكثر من المعتاد'}).")
    form_bits = []
    if f.get("numerals") == "indic":
        form_bits.append("الأرقام هندية (٣٠٠)")
    elif f.get("numerals") == "western":
        form_bits.append("الأرقام عربية (300)")
    if f.get("names_in_parentheses_per_100_lines", 0) >= 5:
        form_bits.append("يضع الأسماء بين قوسين: (غوجو)")
    if f.get("numbers_in_words"):
        form_bits.append("يكتب الأعداد بالكلمات لا بالأرقام (أربعة آلاف وسبعة وسبعون)")
    if form_bits:
        lines.append("الشكل: " + "، ".join(form_bits) + ".")
    d = p.get("decisions", {})
    if "swears" in d:
        lines.append("الشتائم: " + " / ".join(d["swears"]["uses"]) + ".")
    if "vocative_ya" in d:
        lines.append("النداء: " + ("«يا» قبل الاسم غالباً" if d["vocative_ya"] >= 0.6 else
                                  "الاسم بلا «يا» غالباً" if d["vocative_ya"] <= 0.4 else "مرة بـ«يا» ومرة بدونها") + ".")
    if p.get("transliteration"):
        lines.append("كتابة الحروف في الأسماء الجديدة: " + "، ".join(f"{u.upper()}={a}" for u, a in sorted(p["transliteration"].items())) + ".")
    for en, t in (p.get("titles") or {}).items():
        lines.append(f"عنوان العمل: «{en}» = «{t['ar']}» (هكذا في العنوان وفي «الحلقة المقبلة من ...»).")
    conf = [(k, v["ar"], v.get("alt") or [], v.get("gender")) for k, v in p["names"].items()
            if v["confidence"] == "confirmed" and v.get("kind", "name") == "name"][:14]
    if conf:
        lines.append("أسماء ثابتة: " + "، ".join(
            f"{k}={a}" + (" ♀أنثى" if g == "F" else "") + (f" (أو {alt[0]})" if alt else "")
            for k, a, alt, g in conf) + ".")
    fem = [k for k, v in p["names"].items() if v.get("gender") == "F" and v.get("kind", "name") == "name"]
    if fem:
        lines.append("إناث (المترجم يعاملهن مؤنثات: أفعال وصفات ونداء «سيدتي/مولاتي» لا «مولاي»): "
                     + "، ".join(fem) + ".")
    cast = [c for c in p.get("cast") or [] if c.get("ar")][:16]
    if cast:
        lines.append("الشخصيات بأسمائها الأصلية: " + "، ".join(
            f"{c['name']}={c['ar']}" + ("♀" if c.get("gender") == "F" else "") for c in cast) +
            ". اسم في الإنجليزي لا تعرفه قد يكون أحد هؤلاء مكتوباً بنطق آخر: إن انطبق الدور والجنس فاكتبه كما هنا.")
    if p["source_relation"].get("note"):
        lines.append("تنبيه: ترجمة المترجم من نص مختلف عن الإنجليزي، فأسماؤه لا تشبه الإنجليزية: التزم بها كما هي.")
    lines.append("أمثلة من ترجمته:")
    for s in p["samples"][:6]:
        lines.append(f"  {s['en']}  =>  {s['ar']}")
    return "\n".join(lines) + "\n"


def style_terms(p):
    """genre_packs-shaped entries: shown in a batch only where the English term occurs."""
    out = {"_about": "Learned from the translator's own episodes (style_learner.py). Read only."}
    for k, v in p["names"].items():
        out[k] = {"means": "اسم/مصطلح كما كتبه المترجم" + ("" if v["confidence"] == "confirmed" else " (محتمل)")
                  + (" — أنثى" if v.get("gender") == "F" else ""),
                  "ar": [v["ar"]] + v.get("alt", []), "style": True, "confidence": v["confidence"]}
    for k, v in (p.get("titles") or {}).items():
        out[k] = {"means": "عنوان العمل كما كتبه المترجم", "ar": [v["ar"]], "style": True, "confidence": "confirmed"}
    for k, v in p["phrases"].items():
        if len(k.split()) <= 1 and k.rstrip("?!") in {"yes", "no", "what", "huh", "eh", "oh", "ah"}:
            continue
        out[k] = {"means": "اختيار المترجم لهذه العبارة", "ar": [v["ar"]] + v.get("others", [])[:1],
                  "style": True, "phrase": True, "confidence": "phrase"}
    return out


def merge_glossary(path, p):
    existing = {}
    if os.path.exists(path):
        try:
            existing = json.load(open(path, encoding="utf-8-sig"))
        except Exception:
            existing = {}
    added = []
    for k, v in p["names"].items():
        if v["confidence"] != "confirmed" or v.get("kind") == "term" or k in existing:
            continue
        existing[k] = [v["ar"]]
        added.append(k)
    if added:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(existing, f, ensure_ascii=False, indent=2)
    return added


def fill_dossier(path, p):
    """Fill what the cast file lacks from the translator's episodes: gender (and Arabic name) of
    learned names. Never overwrites a value; adds a character only if it is missing."""
    learned = {k: v for k, v in p["names"].items() if v.get("gender") and v.get("kind", "name") == "name"
               and v["confidence"] == "confirmed"}
    for c in p.get("cast") or []:  # cast members whose gender the translator's Arabic showed
        if c.get("gender_from") and c["name"] not in learned:
            learned[c["name"]] = {"ar": c["ar"], "gender": c["gender"], "kind": "name", "confidence": "confirmed"}
    if not path or not learned:
        return []
    data = {"characters": []}
    if os.path.exists(path):
        try:
            data = json.load(open(path, encoding="utf-8-sig"))
        except Exception:
            return []
    chars = data.get("characters") if isinstance(data, dict) else data
    if chars is None:
        return []
    changed = []
    for term, v in learned.items():
        g = "FEMININE" if v["gender"] == "F" else "MASCULINE"
        hit = None
        for ch in chars:
            words = {w.lower() for x in [ch.get("name") or ""] + list(ch.get("aliases") or []) for w in x.split()}
            if set(term.lower().split()) <= words:
                hit = ch
                break
        if hit is None:
            chars.append({"name": term, "ar": v["ar"], "gender": g, "aliases": [], "from": "style_learner"})
            changed.append(f"{term}: added ({g})")
            continue
        if not hit.get("gender") or str(hit.get("gender")).upper() in ("UNKNOWN", "NONE", "?", ""):
            hit["gender"] = g
            changed.append(f"{term}: gender {g}")
        if not hit.get("ar"):
            hit["ar"] = v["ar"]
            changed.append(f"{term}: ar {v['ar']}")
    if changed:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
    return changed


def qa_overrides(p):
    """Settings the QA must follow so the translator's style is not reported as an error."""
    f = p["form"]
    o = {}
    if f.get("dash_style") in ("start", "end"):
        o["dialogue_dash_position"] = f["dash_style"]
    if f.get("register") == "dialect":
        o["allow_dialect"] = True
    if f.get("numerals") in ("indic", "western"):
        o["numerals"] = f["numerals"]
    return o


# ------------------------------------------------------------------ check / compare

def check_transfer(profile, ref, cfg):
    """On a human episode NOT used for learning: of the learned names/phrases met there,
    how many did the translator write the same way?"""
    ar_path, en_path = ref
    pairs, ar_only, info = pair_episode(ar_path, en_path, cfg)
    res = {"episode": os.path.basename(ar_path), "alignment": info, "names": {}, "phrases": {}}
    hit = miss = 0
    for k, v in profile["names"].items():
        lines = [(e, a) for (e, a, _, _) in pairs if re.search(rf"(?<![A-Za-z]){re.escape(k)}(?![A-Za-z])", e)]
        if not lines:
            continue
        wants = [normalize_ar(x).split()[0] for x in [v["ar"]] + v.get("alt", [])]
        ok = sum(1 for _, a in lines if any(w in normalize_ar(a) for w in wants))
        res["names"][k] = {"ar": v["ar"], "confidence": v["confidence"], "lines": len(lines), "same": ok}
        hit += ok
        miss += len(lines) - ok
    ph = pm = 0
    for (e, a, _, _) in pairs:
        key = phrase_key(e)
        if key and key in profile["phrases"]:
            want = profile["phrases"][key]
            opts = [want["ar"]] + want.get("others", [])
            if normalize_ar(a) in [normalize_ar(o) for o in opts]:
                ph += 1
            else:
                pm += 1
                res["phrases"].setdefault(key, []).append(a)
    res["name_lines_same"] = f"{hit}/{hit + miss}"
    res["phrase_lines_same"] = f"{ph}/{ph + pm}"
    res["form"] = {k: form_stats(ar_only, cfg).get(k) for k in ("register", "dash_style", "numerals", "diacritics_pct")}
    return res


def compare(profile, human, model, source, cfg):
    """After a test translation of an episode the translator also did."""
    h_pairs, h_only, _ = pair_episode(human, source, cfg)
    m_pairs, m_only, _ = pair_episode(model, source, cfg)
    by_en_h = {e: a for (e, a, _, _) in h_pairs}
    name_same = name_total = 0
    detail = []
    for (e, a, _, _) in m_pairs:
        ha = by_en_h.get(e)
        if ha is None:
            continue
        for k, v in profile["names"].items():
            if re.search(rf"(?<![A-Za-z]){re.escape(k)}(?![A-Za-z])", e):
                want = normalize_ar(v["ar"]).split()[0]
                if want in normalize_ar(ha):
                    name_total += 1
                    if want in normalize_ar(a):
                        name_same += 1
                    else:
                        detail.append({"en": e, "human": ha, "model": a, "name": k})
    fh, fm = form_stats(h_only, cfg), form_stats(m_only, cfg)
    form_same = {k: fh.get(k) == fm.get(k) for k in ("register", "dash_style", "numerals", "ellipsis")}
    form_same["diacritics_close"] = abs(fh.get("diacritics_pct", 0) - fm.get("diacritics_pct", 0)) <= 2
    return {"names_same_as_translator": f"{name_same}/{name_total}", "name_misses": detail[:20],
            "form_same": form_same, "human_form": fh, "model_form": fm}


# ------------------------------------------------------------------ CLI

def parse_ref(s):
    """«AR.ass:EN.srt» or «AR.ass»; Windows paths («C:\\x\\E01.ass:C:\\y\\E01.srt») work."""
    m = re.match(r"^(.*?\.(?:ass|ssa|srt|vtt)):(.+)$", s, re.I)
    if m:
        return m.group(1), m.group(2)
    return s, None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("learn")
    a.add_argument("--ref", action="append", required=True, help="AR.ass[:EN.srt]; repeat for more episodes")
    a.add_argument("--dossier")
    a.add_argument("--glossary", help="add CONFIRMED names here (never overwrites)")
    a.add_argument("--out", help="folder for style_profile.json, style_card.txt, style_terms.json")
    c = sub.add_parser("check")
    c.add_argument("--profile", required=True)
    c.add_argument("--ref", required=True, help="AR.ass:EN.srt of a human episode NOT used for learning")
    m = sub.add_parser("compare")
    m.add_argument("--profile", required=True)
    m.add_argument("--human", required=True)
    m.add_argument("--model", required=True)
    m.add_argument("--source", required=True)
    args = ap.parse_args()
    cfg = load_config()

    if args.cmd == "learn":
        refs = [parse_ref(r) for r in args.ref]
        p = learn(refs, args.dossier, cfg)
        p["qa_overrides"] = qa_overrides(p)
        out = args.out or os.path.dirname(os.path.abspath(refs[0][0]))
        os.makedirs(out, exist_ok=True)
        with open(os.path.join(out, "style_profile.json"), "w", encoding="utf-8") as f:
            json.dump(p, f, ensure_ascii=False, indent=1)
        with open(os.path.join(out, "style_card.txt"), "w", encoding="utf-8") as f:
            f.write(style_card(p))
        with open(os.path.join(out, "style_terms.json"), "w", encoding="utf-8") as f:
            json.dump(style_terms(p), f, ensure_ascii=False, indent=1)
        added = merge_glossary(args.glossary, p) if args.glossary else []
        dossier_filled = fill_dossier(args.dossier, p) if args.dossier else []
        conf = sum(1 for v in p["names"].values() if v["confidence"] == "confirmed")
        print(json.dumps({
            "out": out, "episodes": [{k: e[k] for k in ("ar", "aligned_pairs", "dialogue_lines")} for e in p["episodes"]],
            "register": p["form"].get("register"), "dash_style": p["form"].get("dash_style"),
            "names_confirmed": conf, "names_probable": len(p["names"]) - conf, "phrases": len(p["phrases"]),
            "transliteration": p["transliteration"], "qa_overrides": p["qa_overrides"],
            "glossary_added": added, "dossier_filled": dossier_filled, "style_drift": p["style_drift"],
            "titles": list(p.get("titles") or {}),
            "source_note": p["source_relation"]["note"],
            "next": "read style_card.txt once; wire_packer shows the learned names/phrases inside each batch",
        }, ensure_ascii=False, indent=1))
    elif args.cmd == "check":
        p = json.load(open(args.profile, encoding="utf-8"))
        print(json.dumps(check_transfer(p, parse_ref(args.ref), cfg), ensure_ascii=False, indent=1))
    else:
        p = json.load(open(args.profile, encoding="utf-8"))
        print(json.dumps(compare(p, args.human, args.model, args.source, cfg), ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
