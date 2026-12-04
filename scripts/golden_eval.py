#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Golden Eval: measure the checks of this skill on works whose every error is known.

The golden folder holds works translated twice by the model (r1, r2) and read line by line
by hand. manifest.json lists every wrong line with its type, and lines that look wrong but
are right. This script runs the skill's checks on both runs and reports, per work and per
error type, how many errors each check caught, which it missed, how many lines it sent to
review, and whether it flagged a line that is right.

Checks:
  qa       arabic_post_qa.py against the English (grammar, terms, negation, punctuation...)
  variant  variant_diff.py between r1 and r2 (lines where the two runs disagree)
  scene    scene_review.py check with the model's stored answers, prepared with --variants
           (only where the manifest gives a scene_review folder for that run)

Usage:
  golden_eval.py --golden <folder with manifest.json> [--save result.json] [--compare old.json]
                 [--work 24] [--run r2] [--partial] [--verbose]

  --partial  the second run covers only the lines second_run_select.py picks (as in real use);
             simulated with the other run's translation of those lines
  --full-review  scene review of every line; the default reviews only the lines variant_diff
             and arabic_post_qa flagged (as in real use)

Run it after every change to a check. --compare prints what got better or worse.
"""
import argparse, csv, json, os, shutil, subprocess, sys, tempfile
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from ams_common import parse_subtitle  # noqa: E402
import variant_diff as vd  # noqa: E402
from arabic_post_qa import lint_arabic  # noqa: E402
from ams_common import load_config  # noqa: E402


def ids_from_csv(path, col="id"):
    if not os.path.exists(path):
        return set()
    with open(path, encoding="utf-8-sig") as fh:
        return {str(r[col]).strip() for r in csv.DictReader(fh) if str(r.get(col, "")).strip()}


def run_qa(ar, en, tmp, oracle=None, dossier=None):
    out = os.path.join(tmp, "qa.csv")
    import contextlib, io
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        # a preferences file that does not exist: the user's own ~/.ams rules must not change the score
        lint_arabic(ar, en, review_csv=out, oracle_path=oracle, prefs_path=os.path.join(tmp, "no_prefs.json"),
                    dossier_path=dossier if dossier and os.path.exists(dossier) else None)
    return ids_from_csv(out)


def run_variant(a, b, en, out_csv):
    A, B = parse_subtitle(a), parse_subtitle(b)
    E = parse_subtitle(en) if en else None
    rows = []
    for i, j in enumerate(vd.pair(A, B)):
        if j is None:
            continue
        ta, tb = vd.clean(A[i]["text"]), vd.clean(B[j]["text"])
        v = vd.variants(ta, tb)
        if v:
            src = vd.clean(E[i]["text"]) if E and len(E) == len(A) else ""
            rows.append([i + 1, A[i]["id"], "", src, ta, tb, " | ".join(f"{x}≠{y}" for x, y in v)])
    with open(out_csv, "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["index", "id", "time", "english", "run_a", "run_b", "differs"])
        w.writerows(rows)
    return {str(r[1]) for r in rows}


def run_scene(ar, en, answers, dossier, variants_csv, tmp, focus=None, full=False):
    d = os.path.join(tmp, "sr")
    cmd = [sys.executable, os.path.join(HERE, "scene_review.py"), "prepare", ar, "--source", en, "--out", d]
    if dossier and os.path.exists(dossier):
        cmd += ["--dossier", dossier]
    if variants_csv:
        cmd += ["--variants", variants_csv]
    if focus:
        cmd += ["--focus"] + [f for f in focus if os.path.exists(f)]
    if full:
        cmd += ["--full"]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if r.returncode:
        raise RuntimeError("scene_review prepare failed: " + r.stderr[-300:])
    # The stored answers were written for the batches of the original prepare; this prepare (other
    # --focus lines) numbers its batches differently. Answers are keyed by line id, so every stored
    # file is added as an extra batch with nothing expected: all of them are read, whatever the numbering.
    # Short «id | ...» answers (.answer.txt) count too; a .jsonl wins over the .txt of the same batch.
    state_p = os.path.join(d, "review_state.json")
    meta = json.load(open(state_p, encoding="utf-8"))
    files = sorted(os.listdir(answers))
    for f in files:
        if f.endswith(".answer.txt") and f[:-4] + ".jsonl" in files:
            continue
        if f.endswith((".answer.jsonl", ".answer.txt")):
            shutil.copy(os.path.join(answers, f), os.path.join(d, "golden_" + f))
            meta["batches"].append({"batch": 0, "file": "", "answer": "golden_" + f, "expect": []})
    json.dump(meta, open(state_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    r = subprocess.run([sys.executable, os.path.join(HERE, "scene_review.py"), "check", d],
                       capture_output=True, text=True, encoding="utf-8")
    if r.returncode not in (0, 2):  # 2 = some lines unanswered: reported, not fatal
        raise RuntimeError("scene_review check failed: " + r.stderr[-300:])
    rep = os.path.join(d, "scene_review_report.json")
    unanswered = json.load(open(rep, encoding="utf-8")).get("unanswered_lines", 0) if os.path.exists(rep) else 0
    return ids_from_csv(os.path.join(d, "scene_review.csv")), unanswered


def partial_copy(run_a, other, source, tmp):
    """The other run, cut down to the lines second_run_select.py would send to a second run."""
    sel = os.path.join(tmp, "sel")
    subprocess.run([sys.executable, os.path.join(HERE, "second_run_select.py"), run_a, source, "--out-dir", sel],
                   capture_output=True, text=True, encoding="utf-8")
    ids = {str(x) for x in json.load(open(os.path.join(sel, "selection.json"), encoding="utf-8"))["ids"]}
    A, B, E = parse_subtitle(run_a), parse_subtitle(other), parse_subtitle(source)
    if not (len(A) == len(B) == len(E)):
        return other, len(B)
    out = os.path.join(tmp, "partial.srt")

    def tm(v):
        ms = int(round(v * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    n = 0
    with open(out, "w", encoding="utf-8") as fh:
        for i, e in enumerate(E):
            if str(e["id"]) in ids:
                n += 1
                fh.write(f"{n}\n{tm(A[i]['start'])} --> {tm(A[i]['end'])}\n{B[i]['text'].replace(chr(92) + 'N', chr(10))}\n\n")
    return out, n


def evaluate(golden, only_work=None, only_run=None, partial=False, full=False):
    man = json.load(open(os.path.join(golden, "manifest.json"), encoding="utf-8"))
    res = {}
    for key, w in man["works"].items():
        if only_work and key != only_work:
            continue
        base = os.path.join(golden, key)
        en = os.path.join(base, w["en"])
        runs = {r: os.path.join(base, p) for r, p in w["runs"].items()}
        names = list(runs)
        for run, ar in runs.items():
            if only_run and run != only_run:
                continue
            other = next((runs[o] for o in names if o != run), None)
            with tempfile.TemporaryDirectory() as tmp:
                oracle = os.path.join(base, w["oracle"]) if w.get("oracle") else None
                dossier = os.path.join(base, w["dossier"]) if w.get("dossier") else None
                flags = {"qa": run_qa(ar, en, tmp, oracle, dossier)}
                vcsv = None
                second = None
                if other:
                    vcsv = os.path.join(tmp, "variant.csv")
                    if partial:
                        other, second = partial_copy(ar, other, en, tmp)
                    flags["variant"] = run_variant(ar, other, en, vcsv)
                sr = (w.get("scene_review") or {}).get(run)
                unanswered = 0
                if sr and os.path.isdir(os.path.join(base, sr)):
                    flags["scene"], unanswered = run_scene(ar, en, os.path.join(base, sr),
                                               os.path.join(base, w.get("dossier") or ""), vcsv, tmp,
                                               focus=[os.path.join(tmp, "qa.csv")], full=full)
            errors = {str(k): v for k, v in (w.get("errors") or {}).get(run, {}).items()}
            correct = [str(x) for x in (w.get("correct") or {}).get(run, [])]
            meaning = set().union(*(flags[c] for c in ("variant", "scene") if c in flags))
            anyf = meaning | flags["qa"]
            # a disagreement flags both runs by design, so only verdict checks can raise a false alarm
            verdict = flags["qa"] | flags.get("scene", set())
            res[f"{key}:{run}"] = {
                "lines": len(parse_subtitle(ar)),
                "errors": errors,
                "caught": {c: sorted((e for e in errors if e in f), key=int) for c, f in flags.items()},
                "caught_any": sorted((e for e in errors if e in anyf), key=int),
                "missed": {e: errors[e] for e in sorted(errors, key=int) if e not in anyf},
                "flagged": {c: len(f) for c, f in flags.items()},
                "review_lines": len(meaning),
                "second_run_lines": (second if second is not None else len(parse_subtitle(ar))) if other else 0,
                "false_alarms_on_correct": sorted(x for x in correct if x in verdict),
                "scene_unanswered": unanswered,
            }
    return res


def totals(res):
    t = Counter()
    by_type = defaultdict(lambda: [0, 0])
    for r in res.values():
        t["lines"] += r["lines"]
        t["errors"] += len(r["errors"])
        t["caught"] += len(r["caught_any"])
        t["review_lines"] += r["review_lines"]
        t["qa_flags"] += r["flagged"].get("qa", 0)
        t["false_alarms"] += len(r["false_alarms_on_correct"])
        t["second_run_lines"] += r.get("second_run_lines", r["lines"])
        for e, typ in r["errors"].items():
            by_type[typ][1] += 1
            by_type[typ][0] += e in r["caught_any"]
    return dict(t), {k: tuple(v) for k, v in sorted(by_type.items())}


def report(res, verbose=False):
    print(f"{'work:run':22} {'lines':>6} {'errors':>6} {'caught':>6} {'review':>6} {'qa':>4}  missed")
    for k, r in res.items():
        miss = ", ".join(f"{e}:{t}" for e, t in r["missed"].items())
        fa = f"  FALSE ALARM on correct {r['false_alarms_on_correct']}" if r["false_alarms_on_correct"] else ""
        if r.get("scene_unanswered"):
            fa += f"  (scene review: {r['scene_unanswered']} lines without a stored answer)"
        print(f"{k:22} {r['lines']:>6} {len(r['errors']):>6} {len(r['caught_any']):>6} "
              f"{r['review_lines']:>6} {r['flagged'].get('qa', 0):>4}  {miss}{fa}")
        if verbose:
            for c, ids in r["caught"].items():
                print(f"{'':24}{c:8} caught {ids}  (flagged {r['flagged'][c]})")
    t, bt = totals(res)
    pct = 100 * t["review_lines"] / max(1, t["lines"])
    print(f"\nTOTAL: caught {t['caught']}/{t['errors']} errors; {t['review_lines']} lines to review "
          f"({pct:.1f}% of {t['lines']}); qa flags {t['qa_flags']}; false alarms on correct lines {t['false_alarms']}")
    print(f"second run translated {t['second_run_lines']} of {t['lines']} lines "
          f"({100 * t['second_run_lines'] / max(1, t['lines']):.0f}%)")
    print("by type: " + ", ".join(f"{k} {c}/{n}" for k, (c, n) in bt.items()))
    return t


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--golden", help="folder with manifest.json (default: golden_dir in ams_config.json)")
    ap.add_argument("--work"); ap.add_argument("--run")
    ap.add_argument("--save"); ap.add_argument("--compare")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--partial", action="store_true", help="second run on the selected lines only")
    ap.add_argument("--full-review", action="store_true",
                    help="scene review of every line (old, costly) instead of only the disputed and flagged lines")
    a = ap.parse_args()
    a.golden = a.golden or os.path.expanduser(load_config().get("golden_dir") or "")
    if not a.golden or not os.path.exists(os.path.join(a.golden, "manifest.json")):
        sys.exit("No golden set: pass --golden <folder with manifest.json> or set golden_dir in ams_config.json")
    res = evaluate(a.golden, a.work, a.run, a.partial, a.full_review)
    t = report(res, a.verbose)
    if a.compare and os.path.exists(a.compare):
        old = json.load(open(a.compare, encoding="utf-8"))
        ot, _ = totals(old)
        print("\nCOMPARED WITH", a.compare)
        for k in ("caught", "review_lines", "qa_flags", "false_alarms"):
            print(f"  {k}: {ot.get(k, 0)} -> {t.get(k, 0)} ({t.get(k, 0) - ot.get(k, 0):+d})")
        for k in res:
            if k in old:
                gained = set(res[k]["caught_any"]) - set(old[k]["caught_any"])
                lost = set(old[k]["caught_any"]) - set(res[k]["caught_any"])
                if gained or lost:
                    print(f"  {k}: now caught {sorted(gained, key=int)}, no longer caught {sorted(lost, key=int)}")
    if a.save:
        json.dump(res, open(a.save, "w", encoding="utf-8"), ensure_ascii=False, indent=1)


if __name__ == "__main__":
    main()
