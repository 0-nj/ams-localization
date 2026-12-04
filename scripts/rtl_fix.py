#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS RTL fixer for finished Arabic subtitles (.srt / .vtt / .ass).
Applies the same anchoring wire_packer.py uses on unpack, to files that were made or
hand-edited elsewhere:
- speaker dash moved to the END of the line (drawn on the left, beside ؟ and !) or kept at
  the start: --dash end|start (default: ams_config.json "dialogue_dash_position", else end)
- RLM at the start of each Arabic line and after final punctuation (! ؟ … - —)
- inline italics removed from Arabic lines (--keep-italics to keep them)
Only Arabic lines are touched; timings, tags, numbering, BOM and line endings are kept.
Writes <name>.rtl<ext> unless --out is given; --in-place keeps <name>.bak<ext> first.
"""
import argparse
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import ASS_DIALOGUE_RE, TIME_RE, anchor_rtl, decode_bytes, load_config  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass


def fix_text(raw, ext, dash, keep_italics):
    nl = "\r\n" if "\r\n" in raw else "\n"
    changed = 0
    if ext in (".ass", ".ssa"):
        out = []
        for line in raw.split(nl):
            m = ASS_DIALOGUE_RE.match(line)
            if m:
                new = m.group(1) + anchor_rtl(m.group(11), dash, not keep_italics)
                changed += new != line
                line = new
            out.append(line)
        return nl.join(out), changed
    blocks = re.split(r"(\r?\n[ \t]*\r?\n)", raw)
    for i in range(0, len(blocks), 2):
        lines = blocks[i].split(nl)
        for k, l in enumerate(lines):
            if TIME_RE.search(l):
                body = lines[k + 1:]
                if body:
                    fixed = anchor_rtl("\\N".join(body), dash, not keep_italics).split("\\N")
                    if fixed != body:
                        changed += 1
                    lines = lines[:k + 1] + fixed
                break
        blocks[i] = nl.join(lines)
    return "".join(blocks), changed


def main():
    ap = argparse.ArgumentParser(description="AMS RTL fixer (speaker dash side + RLM anchoring)")
    ap.add_argument("subtitle")
    ap.add_argument("--out")
    ap.add_argument("--in-place", action="store_true", help="Overwrite, keeping <name>.bak<ext>")
    ap.add_argument("--dash", choices=["end", "start"])
    ap.add_argument("--keep-italics", action="store_true")
    ap.add_argument("--config")
    args = ap.parse_args()
    cfg = load_config(args.config)
    dash = args.dash or cfg.get("dialogue_dash_position", "end")

    data = open(args.subtitle, "rb").read()
    raw, enc = decode_bytes(data)  # cp1256 / UTF-16 files too; written back as UTF-8
    bom = data.startswith(b"\xef\xbb\xbf") or not enc.startswith("utf-8")
    ext = os.path.splitext(args.subtitle)[1].lower()
    fixed, changed = fix_text(raw, ext, dash, args.keep_italics)

    base, e = os.path.splitext(args.subtitle)
    if args.in_place:
        shutil.copyfile(args.subtitle, f"{base}.bak{e}")
        out = args.subtitle
    else:
        out = args.out or f"{base}.rtl{e}"
    with open(out, "wb") as f:
        f.write((b"\xef\xbb\xbf" if bom else b"") + fixed.encode("utf-8"))
    print(json.dumps({"output": out, "dash": dash, "cues_changed": changed,
                      **({"backup": f"{base}.bak{e}"} if args.in_place else {})}, ensure_ascii=False))


if __name__ == "__main__":
    main()
