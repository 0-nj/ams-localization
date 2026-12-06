#!/usr/bin/env python3
"""AMS runner: the whole standard workflow in three commands, with short output.

Every command the model runs makes it re-read the whole conversation, so fewer commands and
shorter output cost less of the user's limit. Each step below replaces 2 to 4 separate commands.

  doctor  what the skill needs on this computer (once, at first use): tools and API keys
  prepare <source> [--title T --year Y] [--style-ref AR:EN ...] [--video V] [--fetch-helpers]
         everything before translating in ONE command: metadata + draft cast, helper subtitles
         (from the video, else downloaded; re-timed with alass), translator style, then start
  second <work> <out.ar.srt> --source <src>   thorough mode: pick the sensitive lines and print
         the exact message for the new chat
  merge  <work> <out.ar.srt> --source <src>   thorough mode: compare with the second run and
         prepare the scene review of the disputed lines (then apply as usual)
  learn-fixes <model.ar.srt> <corrected.ar.srt> --source <src> [--apply all|1,3] [--golden NAME]
         learn from the user's corrections: proposals (names, repeated phrases) to approve, then
         --apply saves them; --golden NAME adds the corrected lines to the golden set (if set up)
  start  <source> [--oracle helper.srt ...] [--work DIR] [--style DIR]
         source audit + pack (with ~ES hints where the Spanish shows gender/number)
  check  <work> <out.ar.srt> --source <en> [--oracle helper.srt ...]
         finish (automatic line breaks) + arabic_post_qa + scene_review prepare (linguistic
         flags only). Says exactly which files to answer.
  apply  <work> <out.ar.srt> --source <en> [--oracle helper.srt ...]
         scene_review check + patch every fix file + final arabic_post_qa.

Fix files the model writes (only «id | new Arabic» lines, no editing of batch files):
  <out folder>/shorten.answer.txt   lines from review.shorten.txt, made shorter
  <out folder>/scene_review/batch_NNN.answer.txt   scene review answers (fix in the last field)
  <out folder>/fixes.txt            any other fix (lines check/apply still report)
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
PY = sys.executable

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def run(script, *args):
    """Run a sibling script; return (exit code, parsed JSON of its stdout or None, raw text)."""
    p = subprocess.run([PY, os.path.join(HERE, script), *[str(a) for a in args if a is not None]],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    out = p.stdout.strip()
    data = None
    if out:
        start = out.find("{")
        if start >= 0:
            try:
                data = json.loads(out[start:])
            except json.JSONDecodeError:
                data = None
    if p.returncode not in (0, 1) and data is None:
        data = {"error": (p.stderr or out)[-800:]}
    return p.returncode, data, out


def default_file(folder, name):
    p = os.path.join(folder, name)
    return p if os.path.exists(p) else None


def flat(*parts):
    out = []
    for p in parts:
        if isinstance(p, (list, tuple)):
            out.extend(p)
        elif p is not None:
            out.append(p)
    return out


def cmd_start(a):
    folder = os.path.dirname(os.path.abspath(a.source))
    work = a.work or os.path.join(folder, "work")
    _, audit, _ = run("subtitle_quality_audit.py", a.source)
    dossier = a.dossier or default_file(folder, "characters_dossier.json")
    pack_args = ["pack", a.source, "--out-dir", work, "--batch-size", a.batch_size]
    # dossier / helpers / style changed after packing and nothing translated yet: pack again
    st_path = os.path.join(work, "state.json")
    if os.path.exists(st_path):
        try:
            st = json.load(open(st_path, encoding="utf-8"))
            untouched = not any(os.path.exists(os.path.join(work, b["out"])) for b in st.get("batches", []))
            inputs = [x for x in [dossier, *(a.oracle or [])] if x and os.path.exists(x)]
            if a.style:
                inputs += [os.path.join(a.style, "style_profile.json")]
            newer = any(os.path.exists(x) and os.path.getmtime(x) > os.path.getmtime(st_path) for x in inputs)
            if untouched and newer:
                pack_args.append("--force-new")
        except Exception:
            pass
    if dossier:
        pack_args += ["--dossier", dossier]
    if a.oracle:
        pack_args += ["--oracle", *a.oracle]
    if a.genres:
        pack_args += ["--genres", *a.genres]
    if a.style:
        pack_args += ["--style", a.style]
    code, pack, raw = run("wire_packer.py", *pack_args)
    res = {
        "source_score": (audit or {}).get("score"), "source_verdict": (audit or {}).get("verdict"),
        "source_issues": (audit or {}).get("issues", [])[:5],
    }
    if not pack or pack.get("error") or pack.get("sync_gate", "").startswith("FAIL"):
        res["pack_error"] = pack or raw[-800:]
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 2
    res.update({
        "work": work, "source_lang": pack.get("source_lang"), "batches": pack.get("batches"),
        "lines": pack.get("wire_lines"),
        "genre_packs": pack.get("genre_packs"), "oracle_hints": pack.get("oracle_hints"),
        "translator_style": pack.get("translator_style") or "none",
        "dossier": dossier or "MISSING: write characters_dossier.json next to the source, then run the same command again",
        "next": pack.get("next") or pack.get("next_batch"),
        "then": f"translate every batch, then: ams_run.py check {work} <out.ar.srt> --source {a.source}"
                + (" --oracle " + " ".join(a.oracle) if a.oracle else ""),
    })
    if pack.get("resumed"):
        res["resumed"] = pack.get("note")
        res["pending"] = pack.get("pending")
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


def qa(out_ar, a, review_name):
    folder = os.path.dirname(os.path.abspath(out_ar))
    review = os.path.join(folder, review_name)
    glossary = a.glossary or default_file(folder, "glossary.json")
    args = [out_ar, "--source", a.source, "--review-csv", review]
    try:
        st = json.load(open(os.path.join(a.work, "state.json"), encoding="utf-8"))
        if st.get("style_profile"):
            args += ["--style-profile", st["style_profile"]]
    except Exception:
        pass
    if a.oracle:
        args += ["--oracle", *a.oracle]
    if glossary:
        args += ["--glossary", glossary]
    dossier = getattr(a, "dossier", None) or default_file(folder, "characters_dossier.json") \
        or default_file(os.path.dirname(os.path.abspath(a.source)), "characters_dossier.json")
    if dossier:
        args += ["--dossier", dossier]
    _, res, raw = run("arabic_post_qa.py", *args)
    return review, (res or {"error": raw[-800:]})


def short_stats(res):
    st = res.get("stats", {})
    return {k: v for k, v in st.items() if v and k not in ("total_cues", "dialogue_cues", "sign_cues")}


def ling_rows(review_csv, limit=40):
    rows = []
    if os.path.exists(review_csv):
        from ams_common import reasons_are_mechanical
        with open(review_csv, encoding="utf-8-sig") as fh:
            for r in csv.DictReader(fh):
                if not reasons_are_mechanical(r.get("reasons")):
                    rows.append(f"{r['id']}: {r['reasons'][:90]}")
    return rows[:limit]


def notes_summary(tn):
    """Translator's notes for the report: the file and count, plus the notes.txt ids that match no line
    (a typo in the id: that note is not in the file) and the ids of notes cut to the length limit."""
    out = {"file": tn.get("file"), "count": tn.get("notes")}
    for k in ("unknown_ids", "shortened_ids"):
        if tn.get(k):
            out[k] = tn[k]
    return out


def cmd_check(a):
    folder = os.path.dirname(os.path.abspath(a.out))
    code, fin, raw = run("wire_packer.py", "finish", a.work, a.out)
    if not fin or not fin.get("written"):
        print(json.dumps({"finish_error": fin or raw[-800:],
                          "hint": "fix the ids listed in unpack_report.json in the batch .ar.txt files, "
                                  "or run wire_packer.py status <work> for missing batches"},
                         ensure_ascii=False, indent=1))
        return 2
    review, res = qa(a.out, a, "review.csv")
    out = {"written": a.out, **({"translator_notes": notes_summary(fin["translator_notes"])}
                                 if (fin or {}).get("translator_notes") else {}),
           "auto_line_breaks": fin.get("auto_wrapped"),
           "qa_flags": res.get("flagged_count"), "by_type": short_stats(res)}
    if res.get("oracle_warning"):
        out["oracle_warning"] = res["oracle_warning"]
    todo = []
    if res.get("to_shorten"):
        out["to_shorten"] = res["to_shorten"]
        todo.append(f"shorten: read {res.get('shorten_list')} and write "
                    f"{os.path.join(folder, 'shorten.answer.txt')} («id | shorter Arabic» lines)")
    if res.get("to_scene_review"):
        dossier = a.dossier or default_file(folder, "characters_dossier.json")
        args = ["prepare", a.out, "--source", a.source, "--focus", review,
                "--out", os.path.join(folder, "scene_review")]
        if a.oracle:
            args += ["--oracle", *a.oracle]
        if dossier:
            args += ["--dossier", dossier]
        _, prep, raw = run("scene_review.py", *args)
        out["scene_review_lines"] = (prep or {}).get("lines_to_answer")
        out["scene_review_batches"] = (prep or {}).get("batches")
        if prep and prep.get("next"):
            todo.append(f"scene review: answer the ★ lines of {os.path.join(folder, 'scene_review')}"
                        f"/batch_NNN.txt into batch_NNN.answer.txt (one by one)")
        elif not prep:
            out["scene_review_error"] = raw[-600:]
    todo.append(f"then: ams_run.py apply {a.work} {a.out} --source {a.source}"
                + (" --oracle " + " ".join(a.oracle) if a.oracle else ""))
    out["todo"] = todo if len(todo) > 1 else ["nothing to fix: the translation passed QA"]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


# «لكَ/لكِ، قلتَ/قلتِ، أنتَ/أنتِ»: the short vowel on a word-final ك/ت is the only thing that
# shows who is addressed. A user who prefers to judge that from the scene can drop it (--no-gender-marks):
# «شكراً لك» is right for a man or a woman. Other letters, shadda and tanween are kept.
GENDER_MARK_RE = re.compile(r"(?<=[\u0643\u062a])(\u0651?)[\u064e\u0650\u0652](?![\u0621-\u064a])")


def strip_gender_marks(path):
    with open(path, encoding="utf-8-sig") as fh:
        text = fh.read()
    new, n = GENDER_MARK_RE.subn(r"\1", text)
    if n:
        with open(path, "w", encoding="utf-8-sig") as fh:
            fh.write(new)
    return n


def fix_out_ext(a):
    """The Arabic file is written in the SOURCE's format. «x.ar.srt» for an .ass source gave an ASS file
    named .srt that players cannot read (field test, Kusuriya E09), and a .vtt source gave VTT text
    named .srt: keep the name, fix the extension (.ssa and .ass are one format, written as .ass)."""
    out, src = getattr(a, "out", None), getattr(a, "source", None)
    if not out or not src:
        return
    s_ext, o_base = os.path.splitext(src)[1].lower(), os.path.splitext(out)
    fmt = {".ass": ".ass", ".ssa": ".ass", ".srt": ".srt", ".vtt": ".vtt"}
    if s_ext in fmt and o_base[1].lower() in fmt and fmt[o_base[1].lower()] != fmt[s_ext]:
        a.out = o_base[0] + fmt[s_ext]
        print(f"note: output written as {os.path.basename(a.out)} (same format as the source)", file=sys.stderr)


def cmd_apply(a):
    folder = os.path.dirname(os.path.abspath(a.out))
    sr = os.path.join(folder, "scene_review")
    out = {}
    fix_files = []
    if os.path.isdir(sr) and any(n.endswith(".answer.txt") or n.endswith(".answer.jsonl") for n in os.listdir(sr)):
        args = ["check", sr, "--ar", a.out, "--source", a.source]
        dossier = a.dossier or default_file(folder, "characters_dossier.json")
        if dossier:
            args += ["--dossier", dossier]
        _, chk, raw = run("scene_review.py", *args)
        csv_path = os.path.join(sr, "scene_review.csv")
        if os.path.exists(csv_path):
            fix_files.append(csv_path)
            unfixed = []
            with open(csv_path, encoding="utf-8-sig") as fh:
                for r in csv.DictReader(fh):
                    if not (r.get("fix") or "").strip():
                        unfixed.append(f"{r['id']}{'.' + r['part'] if r.get('part') else ''}: {r['reasons'][:90]}")
            if unfixed:
                out["review_flags_without_fix"] = unfixed[:30]
        av = os.path.join(sr, "av_questions.csv")
        if os.path.exists(av):
            with open(av, encoding="utf-8-sig") as fh:
                out["questions_for_user"] = sum(1 for _ in csv.DictReader(fh))
    for name in ("shorten.answer.txt", "fixes.txt"):
        p = default_file(folder, name)
        if p:
            fix_files.append(p)
    if not fix_files:
        out["patch"] = "no fix files found"
    else:
        _, pat, raw = run("wire_packer.py", "patch", a.work, *fix_files, "--out", a.out)
        if not pat:
            print(json.dumps({"patch_error": raw[-800:]}, ensure_ascii=False, indent=1))
            return 2
        out["patch"] = {k: v for k, v in pat.items() if k != "finish"}
        tn = pat.get("finish", {}).get("translator_notes")
        if tn:
            out["translator_notes"] = notes_summary(tn)
        if not pat.get("finish", {}).get("written"):
            out["finish_error"] = pat.get("finish")
            print(json.dumps(out, ensure_ascii=False, indent=1))
            return 2
    review, res = qa(a.out, a, "review_final.csv")
    if getattr(a, "no_gender_marks", False):  # after the checks, which need the marks
        out["gender_marks_removed"] = strip_gender_marks(a.out)
    if getattr(a, "format", None):  # the user's chosen format; checks and fixes stay in the source's
        from sub_convert import convert
        path, n = convert(a.out, a.format)
        if path != a.out:
            out["final_file"] = path
            out["converted_lines"] = n
    out["final_qa_flags"] = res.get("flagged_count")
    out["final_by_type"] = short_stats(res)
    left = ling_rows(review)
    if left:
        out["final_flags_to_check"] = left
    out["next"] = ("for each line above (and review_flags_without_fix): fix it in fixes.txt "
                   "(«id | Arabic») and run apply again, or say in the report why it is a false alarm"
                   if left or out.get("review_flags_without_fix") else "done: write the short report")
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0

DOWNLOADS = {
    "alass": "https://github.com/kaegi/alass/releases (alass-cli; put it in the skill's bin/ folder)",
    "ffmpeg": "https://ffmpeg.org/download.html (or: winget install ffmpeg); put ffmpeg and ffprobe in bin/ or PATH",
    "ffsubsync": "pip install ffsubsync (all systems): syncs a subtitle to a video by its audio",
    "lapse": "optional, Windows: lapse.exe in the skill's bin/ folder; best with slow drift (frame-rate) when "
             "syncing to a video",
    "subdl": "free key: https://subdl.com/panel/api",
    "subsource": "free key: https://subsource.net (account settings, API)",
    "tmdb": "free key: https://www.themoviedb.org/settings/api (anime needs no key)",
}


def doctor_report():
    from ams_common import find_tool, load_api_keys, load_config
    cfg = load_config()
    tools = {t: bool(find_tool(t, cfg)) for t in ("alass", "ffmpeg", "ffprobe", "ffsubsync", "lapse")}
    try:
        import numpy  # noqa: F401  the built-in aligner re-times helpers without alass
        numpy_ok = True
    except Exception:
        numpy_ok = False
    try:
        keys = load_api_keys(cfg)
    except Exception:
        keys = {}
    have = {k: bool((keys.get(k) or {}).get("api_key") or (keys.get(k) or {}).get("bearer_token"))
            for k in ("subdl", "subsource", "tmdb")}
    ready = {
        "translate_a_subtitle_file": sys.version_info >= (3, 8),
        "download_subtitles": have["subdl"] or have["subsource"],
        "cast_names_movies_tv": have["tmdb"],
        "cast_names_anime": True,
        "retime_helper_subtitles": tools["alass"] or numpy_ok,
        "subtitles_inside_videos": tools["ffmpeg"] and tools["ffprobe"],
        "sync_subtitle_to_video": tools["ffsubsync"] or tools["lapse"] or tools["alass"],
    }
    missing = {}
    for t, ok in tools.items():
        if not ok and t not in ("ffprobe", "lapse") and not (t == "ffsubsync" and tools["lapse"]) \
                and not (t == "alass" and numpy_ok):
            missing[t] = DOWNLOADS[t]
    for k, ok in have.items():
        if not ok:
            missing[k] = DOWNLOADS[k]
    if missing.get("subdl") or missing.get("subsource") or missing.get("tmdb"):
        missing["keys_file"] = (f"{cfg.get('api_keys_file', '~/.ams/api_keys.json')}: "
                                '{"services": {"subdl": {"api_key": "..."}, "subsource": {"api_key": "..."}, '
                                '"tmdb": {"api_key": "..."}}}')
    rep = {"ready": ready, "missing": missing or "nothing: everything is set up",
           "note": "Only translating needs nothing extra. Each missing item only turns off the feature named."}
    return rep


def cmd_doctor(a):
    print(json.dumps(doctor_report(), ensure_ascii=False, indent=1))
    return 0


def parse_episode(name, bare=True):
    """(season, episode) from a file name. A bare number («Show - 05») counts only when
    bare=True (a series/anime, or a known season): «Ocean's 11», «Apollo 13» are films."""
    import re
    m = re.search(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})", name)
    if m:
        return int(m.group(1)), int(m.group(2))
    if not bare:
        return None, None
    m = re.search(r"(?:\s-\s|[Ee][Pp]?\.?\s?|\s)0*(\d{1,3})(?=\s*(?:\[|\(|v\d|$|\.))", os.path.splitext(name)[0])
    return (None, int(m.group(1))) if m else (None, None)


def cmd_prepare(a):
    folder = os.path.dirname(os.path.abspath(a.source))
    out = {}
    # only what THIS run asked for and cannot do (the full list: ams_run.py doctor)
    miss = doctor_report()["missing"]
    miss = miss if isinstance(miss, dict) else {}
    wanted = (["subdl", "subsource", "keys_file"] if a.fetch_helpers else []) + \
             (["tmdb", "keys_file"] if a.title and a.type != "anime" else []) + \
             (["ffmpeg"] if a.video else []) + (["alass"] if a.oracle or a.video or a.fetch_helpers else [])
    need = {k: miss[k] for k in dict.fromkeys(wanted) if k in miss}
    if a.fetch_helpers and ("subdl" in miss) != ("subsource" in miss):  # one download site is enough
        need.pop("subdl", None), need.pop("subsource", None)
    if need:
        out["setup_missing"] = need
    if a.carry_from:
        out["carried_from_previous_episode"] = carry_over(a.carry_from, folder)
    # 1. metadata + draft cast (skipped when already there)
    if a.title and not os.path.exists(os.path.join(folder, "metadata.json")):
        args = [a.title, "--write-dir", folder] + (["--year", a.year] if a.year else []) + \
               (["--type", a.type] if a.type else []) + (["--imdb", a.imdb] if a.imdb else []) + \
               (["--fandom", a.fandom] if getattr(a, "fandom", None) else []) + \
               (["--no-fandom"] if getattr(a, "no_fandom", False) else [])
        # an episode's own cast and guest stars (TMDB): explicit --season/--episode, else SxxEyy in the file name
        ms, me = (a.season, a.episode) if a.season and a.episode else parse_episode(os.path.basename(a.source), False)
        args += ["--season", ms, "--episode", me] if ms and me else []
        _, md, raw = run("metadata_fetcher.py", *args)
        out["metadata"] = ("ok: fill the empty \"ar\" names in characters_dossier.json"
                           if md and not md.get("error") else f"failed: {((md or {}).get('error') or raw)[-200:]}")
    elif not os.path.exists(os.path.join(folder, "characters_dossier.json")):
        out["metadata"] = "no --title and no characters_dossier.json: write it by hand (references/setup_and_sources.md, section 2)"
    # 2. helper subtitles
    oracles = list(a.oracle or [])
    if a.video:
        _, ex, _ = run("ams_subtitle_fetcher.py", "--extract-video", a.video, "--out", os.path.join(folder, "oracle"))
        got = [c["file"] for c in (ex or {}).get("oracle_candidates", [])]
        oracles += got
        out["helpers_from_video"] = len(got)
    if a.fetch_helpers and not oracles:
        season, episode = a.season, a.episode
        if not episode:
            ps, episode = parse_episode(os.path.basename(a.source), a.type in ("tv", "anime") or bool(season))
            season = season or ps
        args = ["--with-oracle", "--helpers-only", "--primary", a.source, "--out", folder]
        args += ["--query", a.title] if a.title else []
        args += ["--imdb", a.imdb] if a.imdb else []
        args += (["--season", season] if season else []) + (["--episode", episode] if episode else [])
        args += ["--video", a.video] if a.video else []
        _, fo, raw = run("ams_subtitle_fetcher.py", *args)
        o = (fo or {}).get("oracle") or {}
        oracles += o.get("pass_to_oracle", [])
        out["helpers_downloaded"] = [f"{e.get('lang')}:{'aligned' if e.get('aligned') is not False else 'NOT aligned'}"
                                     for e in o.get("files", [])] or o.get("note", raw[-200:])
    # 3. translator style
    style_dir = a.style
    if a.style_ref:
        style_dir = os.path.join(folder, "style")
        args = ["learn", "--out", style_dir]
        for r in a.style_ref:
            args += ["--ref", r]
        # the cast file gets the genders/names the translator's episodes show (only what it lacks)
        args += ["--dossier", a.dossier or os.path.join(folder, "characters_dossier.json")]
        glossary = os.path.join(folder, "glossary.json")
        args += ["--glossary", glossary]
        _, st, raw = run("style_learner.py", *args)
        out["style"] = "ok" if os.path.exists(os.path.join(style_dir, "style_card.txt")) else f"failed: {raw[-200:]}"
        if st and st.get("style_drift"):
            out["style_drift"] = st["style_drift"]
        if st and st.get("dossier_filled"):
            out["dossier_filled_from_style"] = st["dossier_filled"]
    # 4. start
    a.oracle, a.style = oracles or None, style_dir
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        code = cmd_start(a)
    try:
        out.update(json.loads(buf.getvalue()))
    except Exception:
        out["start"] = buf.getvalue()[-800:]
    if oracles:
        out["then"] = out.get("then", "")  # already carries --oracle
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return code


def _fix_type(a, b):
    """gender / number / wording for one corrected line (rough: what the golden set needs)."""
    import re as _re
    from ams_common import normalize_ar
    ta = _re.findall("[\u0621-\u064A]+", normalize_ar(a))
    tb = _re.findall("[\u0621-\u064A]+", normalize_ar(b))
    sm = __import__("difflib").SequenceMatcher(None, ta, tb)
    changed = [(ta[i1:i2], tb[j1:j2]) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal"]
    if not changed:
        return None
    kinds = set()
    for xa, xb in changed:
        if len(xa) != len(xb):
            kinds.add("wording")
            continue
        for wa, wb in zip(xa, xb):
            core = lambda w: _re.sub("^(?:ت|ي|ا|أ)|(?:ين|ون|وا|تم|كم|كما|ان|ي|ت|ة|ك|ه|ها|هم|ما)$", "", w)  # noqa: E731
            if core(wa) == core(wb) or wa.startswith(wb) or wb.startswith(wa):
                num = any(_re.search("(?:ون|وا|تم|كم|كما|ان|هم)$", w) for w in (wa, wb))
                kinds.add("number" if num else "gender")
            else:
                kinds.add("wording")
    return "gender" if kinds == {"gender"} else "number" if kinds <= {"number", "gender"} else "wording"


def cmd_learn_fixes(a):
    import shutil
    from ams_common import load_config, parse_subtitle
    folder = os.path.dirname(os.path.abspath(a.model))
    prop = os.path.join(folder, "learn_proposals.json")
    if a.apply:
        args = ["apply", prop]
        glossary = default_file(folder, "glossary.json") or os.path.join(folder, "glossary.json")
        args += ["--glossary", glossary]
        args += ["--ids", a.apply]  # diff_learner apply needs explicit ids or "all"
        _, res, raw = run("diff_learner.py", *args)
        print(json.dumps(res or {"error": raw[-600:]}, ensure_ascii=False, indent=1))
        return 0 if res else 2
    _, res, raw = run("diff_learner.py", "learn", a.model, a.corrected, "--source", a.source, "--out", prop)
    out = {"proposals": (res or {}).get("proposals"), "lines_changed": (res or {}).get("cues_changed"),
           "one_off_edits": (res or {}).get("one_off_edits"),
           "next": "show the proposals to the user; on approval: ams_run.py learn-fixes <same files> --apply all "
                   "(or --apply 1,3). One-off edits are not saved as rules."}
    if not res:
        out["error"] = raw[-600:]
    # the corrected lines as a regression case for the golden set
    cfg = load_config()
    gdir = os.path.expanduser(cfg.get("golden_dir") or "")
    if a.golden and gdir and os.path.isdir(gdir):
        A, B = parse_subtitle(a.model, cfg), parse_subtitle(a.corrected, cfg)
        errors = {}
        for ca in A:
            cb = max(B, key=lambda c: min(c["end"], ca["end"]) - max(c["start"], ca["start"]), default=None)
            if cb and min(cb["end"], ca["end"]) - max(cb["start"], ca["start"]) > 0.3 and cb["text"] != ca["text"]:
                t = _fix_type(ca["text"], cb["text"])
                if t:
                    errors[str(ca["id"])] = t
        wd = os.path.join(gdir, a.golden)
        os.makedirs(wd, exist_ok=True)
        shutil.copy(a.model, os.path.join(wd, "model.ar.srt"))
        shutil.copy(a.source, os.path.join(wd, "en" + os.path.splitext(a.source)[1]))
        man_p = os.path.join(gdir, "manifest.json")
        man = json.load(open(man_p, encoding="utf-8")) if os.path.exists(man_p) else {"works": {}}
        shutil.copy(man_p, man_p + ".bak") if os.path.exists(man_p) else None
        dos = default_file(folder, "characters_dossier.json")
        if dos:
            shutil.copy(dos, os.path.join(wd, "characters_dossier.json"))
        man["works"][a.golden] = {"en": "en" + os.path.splitext(a.source)[1], "runs": {"model": "model.ar.srt"},
                                 "errors": {"model": errors}, "from": "user corrections",
                                 **({"dossier": "characters_dossier.json"} if dos else {})}
        json.dump(man, open(man_p, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        out["golden"] = {"work": a.golden, "errors_added": len(errors),
                         "by_type": {k: list(errors.values()).count(k) for k in set(errors.values())}}
    elif a.golden:
        out["golden"] = "not set up: put the golden folder path in ams_config.json \"golden_dir\""
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def carry_over(prev, folder):
    """Season mode: names and terms settled in the previous episode's folder carry into this one
    (glossary.json, characters_dossier.json): only what this folder lacks; nothing is overwritten."""
    done = []
    pg, cg = os.path.join(prev, "glossary.json"), os.path.join(folder, "glossary.json")
    if os.path.exists(pg):
        old = json.load(open(pg, encoding="utf-8-sig"))
        cur = json.load(open(cg, encoding="utf-8-sig")) if os.path.exists(cg) else {}
        add = {k: v for k, v in old.items() if k not in cur}
        if add:
            cur.update(add)
            json.dump(cur, open(cg, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
            done.append(f"glossary +{len(add)}")
    pd, cd = os.path.join(prev, "characters_dossier.json"), os.path.join(folder, "characters_dossier.json")
    if os.path.exists(pd):
        old = json.load(open(pd, encoding="utf-8-sig"))
        oc = old.get("characters") if isinstance(old, dict) else old
        cur = json.load(open(cd, encoding="utf-8-sig")) if os.path.exists(cd) else {"characters": []}
        cc = cur.get("characters") if isinstance(cur, dict) else cur
        have = {(c.get("name") or "").lower(): c for c in cc}
        n = 0
        for c in oc or []:
            k = (c.get("name") or "").lower()
            if k not in have:
                cc.append(c)
                n += 1
            else:
                for f in ("ar", "gender"):
                    if not have[k].get(f) and c.get(f):
                        have[k][f] = c[f]
                        n += 1
        if n:
            json.dump(cur, open(cd, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
            done.append(f"cast +{n}")
    return done or ["nothing new"]


def new_chat_message(sr_dir):
    return (f"اقرأ SKILL.md من مهارة ams-localization. اقرأ «{os.path.join(sr_dir, 'scene_context.txt')}» أولاً، "
            f"ثم ترجم «{os.path.join(sr_dir, 'second_run.en.srt')}» إلى «{os.path.join(sr_dir, 'second_run.ar.srt')}» "
            f"بالطريقة العادية (ams_run.py start ثم الترجمة ثم check)، ولا تفتح أي ترجمة عربية سابقة لهذا العمل.")


def cmd_second(a):
    folder = os.path.dirname(os.path.abspath(a.out))
    sr = os.path.join(folder, "second_run")
    code, sel, raw = run("second_run_select.py", a.out, a.source, "--out-dir", sr)
    if code not in (0, 1) or not os.path.exists(os.path.join(sr, "second_run.en.srt")):
        print(json.dumps({"error": (sel or {}).get("error") or raw[-600:]}, ensure_ascii=False, indent=1))
        return 2
    res = {"selected_lines": (raw or "").split(" -> ")[0][-80:], "folder": sr,
           "STOP": "give the user this exact message for a NEW chat, then wait until they say it is done",
           "message_for_new_chat": new_chat_message(sr),
           "after": f"ams_run.py merge {a.work} {a.out} --source {a.source}"
                    + (" --oracle " + " ".join(a.oracle) if a.oracle else "")}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    return 0


def cmd_merge(a):
    folder = os.path.dirname(os.path.abspath(a.out))
    sr = os.path.join(folder, "second_run")
    run_b = os.path.join(sr, "second_run.ar.srt")
    if not os.path.exists(run_b):
        print(json.dumps({"error": f"{run_b} not found: the second chat has not finished"}, ensure_ascii=False))
        return 2
    vd = os.path.join(folder, "variant_diff.csv")
    _, diff, raw = run("variant_diff.py", a.out, run_b, "--source", a.source, "--out", vd)
    review, res = qa(a.out, a, "review.csv")
    dossier = a.dossier or default_file(folder, "characters_dossier.json")
    args = ["prepare", a.out, "--source", a.source, "--variants", vd, "--focus", review,
            "--out", os.path.join(folder, "scene_review")]
    args += ["--oracle", *a.oracle] if a.oracle else []
    args += ["--dossier", dossier] if dossier else []
    _, prep, raw2 = run("scene_review.py", *args)
    import re
    m = re.search(r"(\d+) of (\d+) lines disagree", raw or "")
    out = {"disputed_lines": int(m.group(1)) if m else (raw or "")[-200:],
           "qa_flags": res.get("flagged_count"),
           "scene_review_lines": (prep or {}).get("lines_to_answer"),
           "todo": [f"scene review: answer the ★ lines of {os.path.join(folder, 'scene_review')}/batch_NNN.txt "
                    "into batch_NNN.answer.txt; decide B: lines by evidence, not by preference",
                    f"then: ams_run.py apply {a.work} {a.out} --source {a.source}"
                    + (" --oracle " + " ".join(a.oracle) if a.oracle else "")]}
    if not prep:
        out["scene_review_error"] = raw2[-600:]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


def main():
    ap = argparse.ArgumentParser(description="AMS runner: start / check / apply with short output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("start")
    s.add_argument("source")
    s.add_argument("--oracle", nargs="+")
    s.add_argument("--work")
    s.add_argument("--dossier")
    s.add_argument("--batch-size", type=int, default=200)
    s.add_argument("--genres", nargs="*")
    s.add_argument("--style", help="folder with the translator style from style_learner.py learn")
    sub.add_parser("doctor")
    pr = sub.add_parser("prepare")
    pr.add_argument("source")
    pr.add_argument("--title", help="title for metadata + cast (and helper download)")
    pr.add_argument("--year")
    pr.add_argument("--type", choices=["anime", "movie", "tv", "auto"])
    pr.add_argument("--imdb")
    pr.add_argument("--season", type=int)
    pr.add_argument("--episode", type=int)
    pr.add_argument("--video", help="video file: its embedded subtitles are used as helpers")
    pr.add_argument("--fetch-helpers", action="store_true", help="download helper subtitles (needs API keys)")
    pr.add_argument("--style-ref", nargs="+", help="AR.ass:EN.srt of episodes a human already translated")
    pr.add_argument("--oracle", nargs="+")
    pr.add_argument("--work")
    pr.add_argument("--dossier")
    pr.add_argument("--batch-size", type=int, default=200)
    pr.add_argument("--genres", nargs="*")
    pr.add_argument("--style")
    pr.add_argument("--fandom", help="the work's Fandom wiki (marvelcinematicuniverse): unknown cast genders "
                    "come from it; guessed from the title when omitted")
    pr.add_argument("--no-fandom", action="store_true", help="do not ask Fandom for unknown cast genders")
    pr.add_argument("--carry-from", help="season mode: the previous episode's folder (its names and terms)")
    lf = sub.add_parser("learn-fixes")
    lf.add_argument("model")
    lf.add_argument("corrected")
    lf.add_argument("--source", required=True)
    lf.add_argument("--apply", help="all, or proposal ids like 1,3 (after the user approved them)")
    lf.add_argument("--golden", help="name for this work in the golden set (adds the corrected lines)")
    for name in ("check", "apply", "second", "merge"):
        c = sub.add_parser(name)
        c.add_argument("work")
        c.add_argument("out")
        c.add_argument("--source", required=True)
        c.add_argument("--oracle", nargs="+")
        c.add_argument("--glossary")
        c.add_argument("--dossier")
        if name == "apply":
            c.add_argument("--format", choices=["srt", "ass"],
                           help="final file in this format (the work stays in the source's format)")
            c.add_argument("--no-gender-marks", action="store_true",
                           help="final file without the fatha/kasra on a word-final ك/ت (لكَ/لكِ -> لك)")
    a = ap.parse_args()
    sys.path.insert(0, HERE)
    fix_out_ext(a)
    sys.exit({"start": cmd_start, "check": cmd_check, "apply": cmd_apply, "doctor": cmd_doctor,
              "prepare": cmd_prepare, "second": cmd_second, "merge": cmd_merge,
              "learn-fixes": cmd_learn_fixes}[a.cmd](a))


if __name__ == "__main__":
    main()
