#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Visual QA Contact-Sheet Generator
Renders critical subtitle frames through ffmpeg + libass into one qa_contact_sheet.png
for Tier-3 visual verification.

Frame priority:
  1. lines flagged in review.csv (--review-csv), if given
  2. .ass signs/typesetting, dual-speaker lines, longest lines, highest CPS
  3. evenly spaced fill
Each frame is taken at the cue midpoint and labelled with its time.

FIX (v2): the old version put -ss before -i without -copyts. Input seeking resets the
clock to 0, so libass rendered the subtitle for second 0 and every frame came out
WITHOUT subtitles. -copyts keeps the real timestamps so the right line is drawn.
"""
import argparse
import csv
import json
import os
import re
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import find_tool, is_speaker_line, parse_subtitle, visible_len  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


REVIEW_TIME_RE = re.compile(r"(\d+):(\d{2}):(\d{2})[.,](\d{2,3})\s*-->\s*(\d+):(\d{2}):(\d{2})[.,](\d{2,3})")


def find_ffmpeg():
    return find_tool("ffmpeg") or "ffmpeg"


def _sec(h, m, s, frac):
    return int(h) * 3600 + int(m) * 60 + int(s) + int(frac) / (10 ** len(frac))


def review_midpoints(review_csv):
    mids = []
    if review_csv and os.path.exists(review_csv):
        with open(review_csv, "r", encoding="utf-8-sig") as f:
            for row in csv.DictReader(f):
                m = REVIEW_TIME_RE.search(row.get("time", ""))
                if m:
                    g = m.groups()
                    mids.append(((_sec(*g[:4]) + _sec(*g[4:])) / 2.0, "review: " + row.get("reasons", "")[:40]))
    return mids


def pick_critical_timestamps(sub_path, count=9, review_csv=None):
    cues = [c for c in parse_subtitle(sub_path) if c["text"]]
    if not cues:
        return []

    def mid(c):
        return (c["start"] + c["end"]) / 2.0

    dialogue = [c for c in cues if not c["is_sign"]]
    candidates = list(review_midpoints(review_csv))
    candidates += [(mid(c), "sign") for c in cues if c["is_sign"]][:2]
    candidates += [(mid(c), "dual") for c in dialogue
                   if sum(1 for l in c["lines"] if is_speaker_line(l)) >= 2][:2]
    candidates += [(mid(c), "longest") for c in
                   sorted(dialogue, key=lambda c: max(visible_len(l) for l in c["lines"]), reverse=True)[:2]]
    candidates += [(mid(c), "fastest") for c in
                   sorted(dialogue, key=lambda c: sum(visible_len(l) for l in c["lines"]) / c["dur"],
                          reverse=True)[:2]]
    step = max(1, len(cues) // count)
    candidates += [(mid(c), "spread") for c in cues[::step]]

    chosen = []
    for t, why in candidates:
        if all(abs(t - x) > 2.0 for x, _ in chosen):
            chosen.append((round(t, 3), why))
        if len(chosen) >= count:
            break
    return sorted(chosen)


def escape_ffmpeg_sub_path(path):
    """Path for subtitles=filename='...'. ffmpeg unescapes it twice: the filtergraph level
    drops the quotes, then the option level reads \\: and \\'. So every ':' becomes \\: (literal
    inside the quotes), and a quote becomes '\\\\\\'' : close the quotes, \\\\ and \\' (graph level
    -> \\' -> option level -> '), reopen."""
    p = os.path.abspath(path).replace("\\", "/")
    return p.replace(":", "\\:").replace("'", "'\\\\\\''")


def build_contact_sheet(video_path, sub_path, out_png, count=9, review_csv=None, width=640):
    ffmpeg = find_ffmpeg()
    stamps = pick_critical_timestamps(sub_path, count=count, review_csv=review_csv)
    if not stamps:
        raise RuntimeError("No subtitle cues found to render.")

    sub_esc = escape_ffmpeg_sub_path(sub_path)
    with tempfile.TemporaryDirectory() as tmp:
        n = 0
        for ts, _why in stamps:
            frame_path = os.path.join(tmp, f"f_{n:02d}.png")
            label = f"{int(ts // 3600)}\\:{int(ts % 3600 // 60):02d}\\:{ts % 60:05.2f}"
            vf = (f"subtitles=filename='{sub_esc}',scale={width}:-2,"
                  f"drawtext=text='{label}':x=8:y=8:fontsize=18:fontcolor=yellow:box=1:boxcolor=black@0.6")
            cmd = [ffmpeg, "-y", "-v", "error", "-ss", f"{ts:.3f}", "-copyts", "-i", video_path,
                   "-vf", vf, "-frames:v", "1", frame_path]
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                # ffmpeg build without drawtext/fontconfig (e.g. Windows winget build): render without the time label
                cmd[cmd.index("-vf") + 1] = f"subtitles=filename='{sub_esc}',scale={width}:-2"
                proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
            if proc.returncode == 0 and os.path.exists(frame_path):
                n += 1
        if not n:
            raise RuntimeError("Failed to render frames.")

        cols = 3 if n > 4 else 2 if n > 1 else 1
        rows = (n + cols - 1) // cols
        subprocess.run([ffmpeg, "-y", "-v", "error", "-i", os.path.join(tmp, "f_%02d.png"),
                        "-vf", f"tile={cols}x{rows}", "-frames:v", "1", out_png], check=True)
    return {"frames": n, "timestamps": [{"t": t, "why": w} for t, w in stamps], "output": out_png}


def main():
    ap = argparse.ArgumentParser(description="AMS Visual QA Contact-Sheet Generator")
    ap.add_argument("video", help="Path to video file (.mkv/.mp4)")
    ap.add_argument("subtitle", help="Path to Arabic subtitle (.srt/.vtt/.ass)")
    ap.add_argument("--out", default="qa_contact_sheet.png", help="Output PNG path")
    ap.add_argument("--review-csv", help="review.csv from arabic_post_qa.py: flagged lines are shown first")
    ap.add_argument("--count", type=int, default=9)
    args = ap.parse_args()
    res = build_contact_sheet(args.video, args.subtitle, args.out, args.count, args.review_csv)
    print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
