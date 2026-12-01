#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Subtitle Syncer + Pre-Translation Sync Gate
Recommended order: sync the SOURCE (and the es/pt oracle) to the video BEFORE translating,
so the Arabic inherits the right timings and source/Arabic/oracle stay aligned for QA.

  Pre-translation gate (default use):
    ams_sync.py <video> <source.en.srt> --oracle <es.srt> [--oracle <pt.srt>]
    -> writes <name>.synced<ext> for each file and <source>.sync_gate.json.
       Exit 2 if the SOURCE could not be synced sanely: that usually means the subtitle is
       from another cut/release (TV vs BluRay, missing scenes) -> fetch a matching release
       instead of translating it. wire_packer.py pack refuses to start in that case, and
       also refuses the unsynced original when a good synced copy exists.
       A failed ORACLE sync is a warning only (match it to the original source instead).
  Adapting a finished Arabic file to ANOTHER video release (only post-translation use):
    ams_sync.py <other_video> <ar.srt> --out <ar.other.srt>   (then rerun arabic_post_qa.py)

Engine order in auto mode:
  1. lapse (bin/lapse.exe + silero_vad.onnx) — handled linear drift best in field tests
  2. ffsubsync — audio VAD alignment
  3. alass (alass-cli.exe) — good with OP/ED/ad cuts, but broke a linear-drift file
  4. autosubsync (AutoSubSync.exe)

Safety (v3):
- If an engine has to shift parts of the film by different amounts (spread > limit), the
  subtitle is from another cut: the chain STOPS there. Falling back to a global-offset
  engine (ffsubsync) would "succeed" with a uniform shift and hide the problem
  (found in field test 1d: lapse caught a 180 s jump, ffsubsync then passed a 2.6 s shift).
- Never overwrites the input by default: writes <name>.synced<ext> unless --out is given.
- Sanity-checks every result against the input: cue count, order, median shift and
  shift spread. A suspicious result is rejected and, in auto mode, the next engine is
  tried. The report lists every attempt.
Skips syncing when --embedded is set (subtitle extracted from this same video).
"""
import argparse
import datetime
import hashlib
import json
import os
import shutil
import statistics
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import find_tool, load_config, parse_subtitle, tool_env  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

# Engine locations come from ams_config.json "tools" (or the skill's bin/ folder, or PATH).
AUTO_ORDER = ("lapse", "ffsubsync", "alass", "autosubsync")

_CFG = load_config()
# A large CONSTANT offset can be legitimate (an intro/recap of different length): warn only.
# What betrays a different cut or a wrong match is offsets that VARY a lot along the film.
WARN_MEDIAN_SHIFT = float(_CFG.get("sync_warn_median_shift", 30.0))
MAX_MEDIAN_SHIFT = float(_CFG.get("sync_max_median_shift", 600.0))
MAX_SHIFT_SPREAD = float(_CFG.get("sync_max_shift_spread", 90.0))


def detect_engines():
    avail = {}
    for eng in AUTO_ORDER:
        path = find_tool(eng, _CFG)
        if path:
            avail[eng] = path
    return avail


def sanity_check(before_path, after_path):
    """Compare cue timings before/after. Returns (ok, stats)."""
    try:
        a = [c for c in parse_subtitle(before_path) if not c["is_sign"]]
        b = [c for c in parse_subtitle(after_path) if not c["is_sign"]]
    except Exception as e:  # unreadable output
        return False, {"error": f"cannot parse output: {e}"}
    st = {"cues_before": len(a), "cues_after": len(b)}
    if not b:
        return False, dict(st, reason="output has no cues")
    if len(a) != len(b):
        return False, dict(st, reason="cue count changed")
    shifts = [y["start"] - x["start"] for x, y in zip(a, b)]
    st.update({
        "median_shift_s": round(statistics.median(shifts), 3),
        "min_shift_s": round(min(shifts), 3),
        "max_shift_s": round(max(shifts), 3),
    })
    order_breaks = sum(1 for p, q in zip(b, b[1:]) if q["start"] + 0.5 < p["start"])
    order_breaks_in = sum(1 for p, q in zip(a, a[1:]) if q["start"] + 0.5 < p["start"])
    st["order_breaks"] = order_breaks
    if order_breaks > order_breaks_in + 2:
        return False, dict(st, reason="cue order scrambled")
    if abs(st["median_shift_s"]) > MAX_MEDIAN_SHIFT:
        return False, dict(st, reason=f"median shift > {MAX_MEDIAN_SHIFT}s (almost certainly a wrong match)")
    spread = st["max_shift_s"] - st["min_shift_s"]
    if spread > MAX_SHIFT_SPREAD:
        return False, dict(st, verdict="different_cut",
                           reason=f"shift spread {spread:.0f}s > {MAX_SHIFT_SPREAD}s: timing differs along the "
                                  "film (different cut / missing scenes)")
    if abs(st["median_shift_s"]) > WARN_MEDIAN_SHIFT:
        st["warning"] = (f"large constant offset ({st['median_shift_s']:.0f}s): fine if this video has a longer/"
                         "shorter intro; check the first lines in the contact sheet")
    return True, st


def engine_cmd(engine, binpath, video, sub, out):
    if engine == "alass":
        return [binpath, video, sub, out]
    if engine == "ffsubsync":
        return [binpath, video, "-i", sub, "-o", out]
    if engine == "autosubsync":
        return [binpath, video, sub, out]
    return [binpath, video, sub, "auto", "--output", out, "--no-backup"]


def run_sync(video_path, sub_path, out_path, engine="auto", embedded=False, force=False, no_check=False):
    if embedded and not force:
        return {"synced": False, "skipped": True, "reason": "Subtitle was extracted from this video (--embedded)."}

    avail = detect_engines()
    if not avail:
        return {"synced": False, "error": "No sync engine found (lapse / ffsubsync / alass / AutoSubSync). "
                                          "Install one, put it in the skill's bin/ folder or on PATH, or set its "
                                          "path in ams_config.json \"tools\". Run scripts/self_test.py to check."}
    if engine == "auto":
        order = [e for e in AUTO_ORDER if e in avail]
    elif engine in avail:
        order = [engine]
    else:
        return {"synced": False, "error": f"Requested engine '{engine}' not available. Available: {list(avail)}"}

    env = tool_env(_CFG)

    ext = os.path.splitext(sub_path)[1]
    attempts = []
    with tempfile.TemporaryDirectory() as tmp:
        for eng in order:
            tmp_out = os.path.join(tmp, f"{eng}{ext}")
            proc = subprocess.run(engine_cmd(eng, avail[eng], video_path, sub_path, tmp_out), env=env,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0 or not os.path.exists(tmp_out):
                attempts.append({"engine": eng, "ok": False, "error": (proc.stderr or proc.stdout)[-400:]})
                continue
            ok, stats = (True, {"check": "skipped"}) if no_check else sanity_check(sub_path, tmp_out)
            attempts.append({"engine": eng, "ok": ok, **stats})
            if ok:
                shutil.copyfile(tmp_out, out_path)
                return {"synced": True, "engine": eng, "output": out_path, "attempts": attempts}
            if stats.get("verdict") == "different_cut":
                # An engine that had to shift parts of the film by different amounts has found a
                # property of the SUBTITLE (another cut), not an engine fault. Do not fall back:
                # a global-offset engine (ffsubsync) would then "succeed" with a uniform shift and
                # leave the rest of the film minutes out of sync.
                return {"synced": False, "verdict": "different_cut",
                        "error": f"{eng} found uneven timing along the film: this subtitle is from another "
                                 "cut/release. Not trying other engines (they would hide it).",
                        "attempts": attempts}
    return {"synced": False, "error": "No engine produced a sane result; input left unchanged.",
            "attempts": attempts}


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def synced_name(path):
    base, ext = os.path.splitext(path)
    return f"{base}.synced{ext}"


def gate_path_for(source):
    base, _ = os.path.splitext(source)
    return base + ".sync_gate.json"


def pre_translation_sync(video, source, oracles=(), engine="auto", embedded=False):
    """Sync source + oracles to the video and write the gate file wire_packer checks."""
    def one(path, role):
        if embedded:
            return {"role": role, "file": os.path.abspath(path), "status": "skipped",
                    "use": os.path.abspath(path), "reason": "extracted from this video (--embedded)"}
        out = synced_name(path)
        r = run_sync(video, path, out, engine)
        entry = {"role": role, "file": os.path.abspath(path), "attempts": r.get("attempts", [])}
        if r.get("synced"):
            entry.update(status="ok", engine=r["engine"], use=os.path.abspath(out),
                         synced_sha256=sha256_file(out))
        else:
            entry.update(status="failed", error=r.get("error"), use=None)
        return entry

    src = one(source, "source")
    orc = [one(o, "oracle") for o in oracles]
    gate = {
        "version": 1, "created": datetime.datetime.now().isoformat(timespec="seconds"),
        "video": os.path.abspath(video), "source": src["file"], "source_sha256": sha256_file(source),
        "status": src["status"], "use_source": src["use"],
        "synced_sha256": src.get("synced_sha256"),
        "source_detail": src, "oracles": orc,
    }
    warnings = []
    if src["status"] == "failed":
        warnings.append("SOURCE could not be synced sanely: probably another cut/release. "
                        "Fetch a release that matches this video (ams_subtitle_fetcher.py --video ...) "
                        "before translating.")
    for o in orc:
        if o["status"] == "failed":
            warnings.append(f"Oracle not synced ({os.path.basename(o['file'])}): match it to the ORIGINAL "
                            "source with dual_source_matcher.py instead of the synced one.")
    gate["use_oracles"] = [o["use"] for o in orc if o.get("use")]
    if warnings:
        gate["warnings"] = warnings
    gp = gate_path_for(source)
    with open(gp, "w", encoding="utf-8") as f:
        json.dump(gate, f, ensure_ascii=False, indent=2)
    gate["gate_file"] = gp
    return gate


def main():
    ap = argparse.ArgumentParser(description="AMS Post-Translation Subtitle Syncer")
    ap.add_argument("video", help="Reference video file (.mkv/.mp4)")
    ap.add_argument("subtitle", help="Subtitle file (.srt/.ass/.vtt)")
    ap.add_argument("--out", help="Output path (default: <name>.synced<ext>; never overwrites input unless given)")
    ap.add_argument("--engine", choices=["auto", *AUTO_ORDER], default="auto")
    ap.add_argument("--embedded", action="store_true", help="Skip sync if subtitle came from the same video")
    ap.add_argument("--force", action="store_true", help="Force sync even if --embedded is set")
    ap.add_argument("--no-check", action="store_true", help="Accept the engine result without the sanity check")
    ap.add_argument("--oracle", action="append", default=[],
                    help="Pre-translation gate: also sync this oracle subtitle (es/pt); repeatable")
    ap.add_argument("--pre", action="store_true",
                    help="Pre-translation gate for the source alone (implied by --oracle)")
    args = ap.parse_args()

    if args.pre or args.oracle:
        gate = pre_translation_sync(args.video, args.subtitle, args.oracle, args.engine, args.embedded)
        print(json.dumps(gate, ensure_ascii=False, indent=2))
        if gate["status"] == "failed":
            sys.exit(2)
        return

    base, ext = os.path.splitext(args.subtitle)
    out_path = args.out or f"{base}.synced{ext}"
    res = run_sync(args.video, args.subtitle, out_path, args.engine, args.embedded, args.force, args.no_check)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if not res.get("synced") and not res.get("skipped"):
        sys.exit(2)


if __name__ == "__main__":
    main()
