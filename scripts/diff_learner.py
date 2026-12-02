#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Diff Learner — learn from the user's manual corrections.

Step 1 (learn): compare the AMS output with the user's edited copy (cues matched by time),
extract word-level replacements and classify them:
  - name     : one word -> a close spelling (سكورا -> ساكورا), tied to the English name found
               in the matched source lines -> proposed glossary.json entry (old form forbidden)
  - phrase   : the same replacement/deletion made 2+ times (هيا يا رجل -> بربك)
               -> proposed preference rule {avoid, prefer}
  - diacritic: changes in tashkeel only, summarised (no rule)
  - one_off  : single rewrites -> listed, never saved (a one-time edit is not a rule)
Writes learn_proposals.json. Nothing is saved yet.

Phrase changes that only switch gender/number (متأكد -> متأكدة, تعرف -> تعرفين) are never proposed:
they depend on who speaks in that line, a global rule would flag every correct form.

Step 2 (apply): after the user approves, apply the approved proposals (--ids 1,3, or --all):
  glossary.json is backed up to glossary.json.bak before any change;
  rules go to the preferences file (ams_config.json "user_prefs_path",
  default ~/.ams/user_preferences.json).
arabic_post_qa.py reads that file and flags "UserPref(avoid→prefer)" in future episodes.

Usage:
  diff_learner.py learn ams_output.srt user_edited.srt --source en.srt --out learn_proposals.json
  diff_learner.py apply learn_proposals.json --glossary glossary.json --ids 1,2   (or --all)
"""
import argparse
import datetime
import difflib
import json
import os
import re
import shutil
import sys
from collections import Counter, defaultdict

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import (  # noqa: E402
    DIACRITICS_RE, TAG_RE, load_config, normalize_ar, overlap_match, parse_subtitle, strip_invisible,
)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

TOKEN_RE = re.compile(r"[ء-ْٰ\w]+|[^\s\w‎‏]")
CAP_WORD_RE = re.compile(r"\b[A-Z][a-zA-Z'\-]{2,}\b")
COMMON_CAPS = {"The", "And", "But", "What", "Why", "How", "Who", "Where", "When", "Yes", "Yeah", "Hey",
               "Okay", "Well", "Oh", "Come", "Let", "Don", "You", "Your", "This", "That", "There",
               "They", "She", "His", "Her", "Mr", "Mrs", "Miss", "Sir", "Please", "Thank", "Thanks",
               "Wait", "Look", "Listen", "Sorry", "Now", "Just", "Then", "Not", "Are", "Was", "Did"}
MAX_PHRASE_TOKENS = 5


def default_prefs_path(cfg):
    return os.path.expanduser(cfg.get("user_prefs_path") or "~/.ams/user_preferences.json")


def tokens(text):
    clean = strip_invisible(TAG_RE.sub("", text).replace("\\N", " ").replace("\\h", " "))
    return TOKEN_RE.findall(clean)


def norm_tok(t):
    return normalize_ar(t)


def lev(a, b):
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def is_arabic_word(t):
    return re.fullmatch(r"[ء-ْٰ]+", t) is not None


# gender/number endings swapped on the same stem (جاهزين -> جاهزون، لك -> لكم)
GN_ENDINGS = {"", "ة", "ي", "ين", "ون", "ان", "ات", "ت", "تم", "تن", "تما", "ا", "وا", "ن",
              "ك", "كم", "كما", "كن", "ه", "ها", "هم", "هن", "هما"}


def inflection_only(o_n, n_n):
    """True if two normalized words differ only by a short gender/number prefix or ending
    (أرسل -> أرسلت، متأكد -> متأكدة، جاهزين -> جاهزون، يعرف -> تعرف)."""
    if not o_n or not n_n or o_n == n_n:
        return False
    if (n_n.startswith(o_n) or o_n.startswith(n_n)) and abs(len(n_n) - len(o_n)) <= 2:
        return True
    if len(o_n) >= 3 and n_n[1:] == o_n[1:]:
        return True
    k = 0
    while k < min(len(o_n), len(n_n)) and o_n[k] == n_n[k]:
        k += 1
    return k >= 3 and o_n[k:] in GN_ENDINGS and n_n[k:] in GN_ENDINGS


def phrase_inflection_only(old, new):
    """Same words, at least one changed only in gender/number (أنت متأكد -> أنتِ متأكدة)."""
    a, b = normalize_ar(old).split(), normalize_ar(new).split()
    return len(a) == len(b) and a != b and all(x == y or inflection_only(x, y) for x, y in zip(a, b))


def learn(ams_path, edited_path, source_path=None, cfg=None):
    cfg = cfg or load_config()
    a_cues = [c for c in parse_subtitle(ams_path, cfg) if c["text"]]
    b_cues = [c for c in parse_subtitle(edited_path, cfg) if c["text"]]
    s_cues = [c for c in parse_subtitle(source_path, cfg) if c["text"]] if source_path else []
    b_match = overlap_match(a_cues, b_cues, cfg["match_tolerance"])
    s_match = overlap_match(a_cues, s_cues, cfg["match_tolerance"]) if s_cues else [[] for _ in a_cues]

    changes = defaultdict(list)     # (old, new) -> [example dicts]
    diacritic_only, changed_cues, rewrites = 0, 0, []

    for a, bh, sh in zip(a_cues, b_match, s_match):
        if not bh:
            continue
        b_text = " ".join(b_cues[i]["text"] for i, _ in bh)
        src = " ".join(s_cues[i]["text"] for i, _ in sh)
        ta, tb = tokens(a["text"]), tokens(b_text)
        if ta == tb:
            continue
        na, nb = [norm_tok(t) for t in ta], [norm_tok(t) for t in tb]
        if na == nb:
            diacritic_only += 1
            continue
        changed_cues += 1
        sm = difflib.SequenceMatcher(a=na, b=nb, autojunk=False)
        for op, i1, i2, j1, j2 in sm.get_opcodes():
            if op == "equal":
                continue
            old, new = " ".join(ta[i1:i2]), " ".join(tb[j1:j2])
            if (i2 - i1) > MAX_PHRASE_TOKENS or (j2 - j1) > MAX_PHRASE_TOKENS:
                rewrites.append({"time": a.get("time", ""), "ams": a["text"], "user": b_text})
                continue
            if op == "insert" and not any(is_arabic_word(t) for t in tb[j1:j2]):
                continue  # added punctuation only
            if op == "delete" and not any(is_arabic_word(t) for t in ta[i1:i2]):
                continue
            changes[(old, new)].append({"time": a.get("time", ""), "ams": a["text"], "user": b_text, "source": src})

    proposals, one_offs, pid = [], [], 0
    for (old, new), ex in sorted(changes.items(), key=lambda kv: -len(kv[1])):
        o_n, n_n = normalize_ar(old), normalize_ar(new)
        single = is_arabic_word(old) and is_arabic_word(new)
        if single and len(n_n) >= 3 and 0 < lev(o_n, n_n) <= 2:
            caps = Counter()
            for e in ex:
                caps.update({w for w in CAP_WORD_RE.findall(e["source"]) if w not in COMMON_CAPS})
            src_term = None
            if caps:
                term, n = caps.most_common(1)[0]
                # in every example, and the Arabic sounds like it (a name, not «Weapons» -> «وسبعين»),
                # and the fix is not a grammar letter (أرسل -> أرسلت is gender, not a spelling)
                from style_learner import sound_score
                grammar = (n_n.startswith(o_n) or o_n.startswith(n_n)) and abs(len(n_n) - len(o_n)) <= 2 \
                    or n_n[1:] == o_n[1:]
                if n == len(ex) and not grammar and max(sound_score(term, o_n), sound_score(term, n_n)) >= 0.5:
                    src_term = term
            if src_term:
                pid += 1
                proposals.append({"id": pid, "kind": "name", "source_term": src_term, "avoid": old,
                                  "prefer": new, "count": len(ex), "examples": ex[:3],
                                  "effect": f'glossary: "{src_term}" -> "{new}" (forbid "{old}")'})
                continue
        if phrase_inflection_only(old, new):
            # gender/number fix: right for that speaker/addressee only, never a global rule
            one_offs.append({"avoid": old, "prefer": new, "example": ex[0], "why": "gender/number form"})
        elif len(ex) >= 2 and len(normalize_ar(old).strip()) >= 2:  # an insertion («» -> «ريوغا») is no rule
            pid += 1
            proposals.append({"id": pid, "kind": "phrase", "avoid": old, "prefer": new, "count": len(ex),
                              "examples": ex[:3],
                              "effect": f'rule: avoid "{old}" -> prefer "{new or "(delete)"}"'})
        else:
            one_offs.append({"avoid": old, "prefer": new, "example": ex[0]})

    return {
        "ams_file": ams_path, "edited_file": edited_path,
        "cues_compared": sum(1 for h in b_match if h), "cues_changed": changed_cues,
        "diacritic_only_changes": diacritic_only,
        "proposals": proposals,
        "one_off_edits": one_offs[:40], "rewrites_not_learned": rewrites[:20],
        "next_step": "Show proposals to the user; apply only the approved ids.",
    }


def apply(proposals_path, glossary_path=None, prefs_path=None, ids=None, cfg=None):
    """ids: the approved proposal ids, or "all". Nothing is applied without an explicit choice."""
    if ids is None:
        raise SystemExit("apply needs the approved proposals: --ids 1,3 (or --all)")
    cfg = cfg or load_config()
    data = json.load(open(proposals_path, "r", encoding="utf-8"))
    chosen = [p for p in data.get("proposals", []) if ids == "all" or p["id"] in ids]
    prefs_path = prefs_path or default_prefs_path(cfg)
    today = datetime.date.today().isoformat()
    done = {"glossary": [], "rules": [], "skipped": []}

    gloss = None
    if any(p["kind"] == "name" for p in chosen):
        if not glossary_path:
            raise SystemExit("name proposals need --glossary glossary.json")
        gloss = json.load(open(glossary_path, "r", encoding="utf-8-sig")) if os.path.exists(glossary_path) else {}
        if os.path.exists(glossary_path):
            shutil.copyfile(glossary_path, glossary_path + ".bak")

    prefs = {"rules": []}
    if os.path.exists(prefs_path):
        prefs = json.load(open(prefs_path, "r", encoding="utf-8-sig"))
        prefs.setdefault("rules", [])
    existing = {(normalize_ar(r["avoid"]), r.get("prefer", "")) for r in prefs["rules"]}

    for p in chosen:
        if p["kind"] == "name":
            cur = gloss.get(p["source_term"])
            forbidden = []
            if isinstance(cur, dict):
                forbidden = list(cur.get("forbidden") or [])
            if p["avoid"] not in forbidden:
                forbidden.append(p["avoid"])
            gloss[p["source_term"]] = {"ar": p["prefer"], "forbidden": forbidden}
            done["glossary"].append(p["effect"])
        else:
            key = (normalize_ar(p["avoid"]), p["prefer"])
            if key in existing:
                done["skipped"].append(p["effect"] + " (already saved)")
                continue
            prefs["rules"].append({"avoid": p["avoid"], "prefer": p["prefer"], "count": p["count"],
                                   "added": today, "from": os.path.basename(data.get("edited_file", ""))})
            existing.add(key)
            done["rules"].append(p["effect"])

    if gloss is not None:
        with open(glossary_path, "w", encoding="utf-8") as f:
            json.dump(gloss, f, ensure_ascii=False, indent=2)
    if done["rules"]:
        os.makedirs(os.path.dirname(prefs_path) or ".", exist_ok=True)
        with open(prefs_path, "w", encoding="utf-8") as f:
            json.dump(prefs, f, ensure_ascii=False, indent=2)
    done["prefs_file"] = prefs_path
    if gloss is not None:
        done["glossary_file"] = glossary_path
        done["glossary_backup"] = glossary_path + ".bak"
    return done


def main():
    ap = argparse.ArgumentParser(description="AMS Diff Learner")
    ap.add_argument("--config", help="ams_config.json")
    sub = ap.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("learn")
    pl.add_argument("ams_output", help="Subtitle produced by AMS (.srt/.vtt/.ass)")
    pl.add_argument("user_edited", help="Same subtitle after the user's corrections")
    pl.add_argument("--source", help="Source-language subtitle (finds the English name for name fixes)")
    pl.add_argument("--out", default="learn_proposals.json")
    pa = sub.add_parser("apply")
    pa.add_argument("proposals", help="learn_proposals.json")
    pa.add_argument("--glossary", help="glossary.json to update for name proposals")
    pa.add_argument("--prefs", help="Preferences file (default from ams_config.json)")
    pa.add_argument("--ids", help="Comma-separated proposal ids the user approved (or 'all')")
    pa.add_argument("--all", action="store_true", help="Apply every proposal (the user approved all)")
    args = ap.parse_args()
    cfg = load_config(args.config)

    if args.cmd == "learn":
        res = learn(args.ams_output, args.user_edited, args.source, cfg)
        with open(args.out, "w", encoding="utf-8") as f:
            json.dump(res, f, ensure_ascii=False, indent=2)
        print(json.dumps({"out": args.out, "cues_changed": res["cues_changed"],
                          "diacritic_only_changes": res["diacritic_only_changes"],
                          "proposals": [{"id": p["id"], "kind": p["kind"], "count": p["count"], "effect": p["effect"]}
                                        for p in res["proposals"]],
                          "one_off_edits": len(res["one_off_edits"])}, ensure_ascii=False, indent=2))
    else:
        if args.all or (args.ids or "").strip().lower() == "all":
            ids = "all"
        else:
            ids = {int(x) for x in args.ids.split(",") if x.strip()} if args.ids else None
        print(json.dumps(apply(args.proposals, args.glossary, args.prefs, ids, cfg), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
