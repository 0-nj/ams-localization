#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Second Run Select: choose the lines worth translating a second time.

The second, independent translation (see variant_diff.py) only needs the lines where a
gender or number can go wrong: lines that speak to someone ("you", an order, a vocative),
lines where the speaker uses a gendered self-adjective ("I'm sorry", "I'm ready"), and
lines whose first translation already carries a gender/number form. Everything else is skipped.

Usage:
  second_run_select.py RUN_A.ar.srt SOURCE.en.srt --out-dir second_run [--full-context]
"""
import argparse, json, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import load_config, parse_subtitle, strip_invisible, TAG_RE  # noqa: E402

# Direct 2nd-person pronouns / clear speaker-gender adjectives
EN_ADDR_RE = re.compile(r"\b(?:you|your|yours|yourself|yourselves|ya|y'all|sorry)\b", re.I)
# Vocative pet names / group terms (exclude 3rd-person "the/those/these/two/my/a + noun")
EN_VOC_RE = re.compile(
    r"(?<!\bthe\s)(?<!\bthose\s)(?<!\bthese\s)(?<!\btwo\s)(?<!\bthree\s)(?<!\bhis\s)(?<!\bher\s)(?<!\ba\s)"
    r"\b(?:guys|girls|ladies|honey|sweetie|baby|babe|dear)\b",
    re.I,
)
# "I'm / I am" that can yield a gendered Arabic adjective/participle (skip neutral verb progressives/futures)
EN_IM_RE = re.compile(r"\b(?:I'm|I am)\s+(?!(?:not\s+)?(?:(?:gonna|going\s+to)(?!\s+be\b)|trying|talking|telling|saying|asking|"
                      r"calling|looking|working|getting|having|making|taking|giving|doing|waiting|coming|leaving|"
                      r"just\s+(?:saying|trying|asking|looking|kidding|joking))\b)", re.I)

NON_IMP_PHRASE_RE = re.compile(
    r"^(?:never\s+mind|thank\s+(?:god|goodness|heaven|heavens)|thanks\b|"
    r"back\s+(?:in|at|on|to|then|when|there|here|from|home|before)\b|"
    r"fire\s+(?:in|at|on)\b|play\s+time\b|have\s+to\b)",
    re.I,
)
IMP_VERBS = set("""be go come wait stop look listen get take give let put hold stay run help remember
forget tell say keep leave move sit stand watch hop duck try call open close shut hurry relax calm check
follow bring show make do don't dont never see hear think trust eat drink kill shoot drop freeze turn push
pull pick grab catch throw hide find read write play sleep wake enjoy have meet ask answer imagine mind
beware fire back behave pay buy use believe excuse forgive welcome shake knock clean wash kiss hug quit
focus breathe jump climb fly swim drive ride sign send count choose prepare cover lie lay step walk start
finish hang shush hush shh lower raise fetch save rest""".split())
LEAD = re.compile(r"^(?:(?:like|no|oh|hey|well|now|just|so|ok|okay|please|yes|yeah|and|but|then|"
                  r"come on|all right|alright|sir|guys|man)[,!.]?\s+)+", re.I)


def clean(t):
    t = strip_invisible(TAG_RE.sub("", t or ""))
    return re.sub(r"\s+", " ", t.replace("\\N", " / ").replace("\n", " / ")).strip()


def en_imperative(src):
    """An order: a clause that starts with a bare verb («Wait!», «-No, wait.», «Like, hop on!»)."""
    for part in re.split(r"(?:^|\s)[-/]\s*|[.!?]\s+", src):
        p = LEAD.sub("", part.strip().lstrip("-–—/ ").strip("\"'(")).strip()
        if not p or NON_IMP_PHRASE_RE.match(p):
            continue
        w = re.match(r"[A-Za-z']+", p)
        if w and w.group(0).lower() in IMP_VERBS:
            return True
    return False


def needs_second_run(src, ar_text):
    if EN_ADDR_RE.search(src) or EN_VOC_RE.search(src) or EN_IM_RE.search(src) or en_imperative(src):
        return True
    if ar_text:
        from scene_review import address_forms
        f = address_forms(ar_text, src)
        return any(f.get(k) for k in ("masc", "fem", "dual", "plur", "sing", "self_fem", "self_masc"))
    return False


def srt_time(v):
    ms = int(round(v * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def match_by_time(cue, others):
    best, hit = 0.0, None
    for o in others:
        ov = min(cue["end"], o["end"]) - max(cue["start"], o["start"])
        if ov > best:
            best, hit = ov, o
    return hit


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run_a", help="first Arabic translation")
    ap.add_argument("source", help="English source")
    ap.add_argument("--out-dir", default="second_run")
    ap.add_argument("--full-context", action="store_true",
                    help="include scenes with 0 selected lines in scene_context.txt")
    a = ap.parse_args()
    cfg = load_config()
    A, E = parse_subtitle(a.run_a, cfg), parse_subtitle(a.source, cfg)
    same = len(A) == len(E)
    os.makedirs(a.out_dir, exist_ok=True)

    # Group into scenes by silence gap so scenes with 0 selected lines can be pruned from scene_context.txt
    scenes, cur, prev_end = [], [], None
    for i, e in enumerate(E):
        if prev_end is not None and e["start"] - prev_end > cfg["scene_gap"] and cur:
            scenes.append(cur)
            cur = []
        cur.append(i)
        prev_end = e["end"]
    if cur:
        scenes.append(cur)

    picked, ctx, kept_scenes = [], [], 0
    for si, sc in enumerate(scenes, 1):
        sc_lines, sc_has_sel = [], False
        for i in sc:
            e = E[i]
            ar = A[i] if same else match_by_time(e, A)
            src = clean(e["text"])
            sel = needs_second_run(src, ar["text"] if ar else "")
            if sel:
                picked.append(e)
                sc_has_sel = True
            sc_lines.append(f"{'=>' if sel else '  '} {e['id']:>5}  {src}")
        if sc_has_sel or a.full_context:
            kept_scenes += 1
            ctx.append(f"\n=== SCENE {si} ===")
            ctx.extend(sc_lines)

    with open(os.path.join(a.out_dir, "second_run.en.srt"), "w", encoding="utf-8") as fh:
        for n, e in enumerate(picked, 1):
            num = e["id"] if isinstance(e["id"], int) else n
            body = TAG_RE.sub("", e["text"]).replace("\\N", "\n").replace("\\n", "\n")
            fh.write(f"{num}\n{srt_time(e['start'])} --> {srt_time(e['end'])}\n{body}\n\n")
    with open(os.path.join(a.out_dir, "scene_context.txt"), "w", encoding="utf-8") as fh:
        fh.write("Translate only the lines marked =>. Unmarked lines are scene context.\n")
        fh.write("\n".join(ctx) + "\n")

    info = {"lines": len(E), "selected": len(picked), "share": round(len(picked) / max(1, len(E)), 3),
            "scenes_total": len(scenes), "scenes_in_context": kept_scenes,
            "ids": [e["id"] for e in picked]}
    json.dump(info, open(os.path.join(a.out_dir, "selection.json"), "w", encoding="utf-8"), indent=1)
    print(f"{len(picked)} of {len(E)} lines ({100 * info['share']:.0f}%, {kept_scenes}/{len(scenes)} scenes) "
          f"go to the second run -> {a.out_dir}")


if __name__ == "__main__":
    main()

