#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Final Arabic file in the format the user chose (ams_run.py apply --format srt|ass).

The translation is always made, checked and fixed in the SOURCE's format (line ids, styles and
signs stay exact); this writes a copy in the other format at the end.
  ass -> srt: every text line with its timing; tags dropped; signs and top lines keep their
              place with {\\an8}; drawings and repeated layers (same text, same time) left out.
  srt -> ass: one Arabic dialogue style (font from ams_config.json "ass_dialogue_font"),
              1920x1080, Arabic encoding; <i> kept as {\\i1}, {\\anN} kept.
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import load_config, parse_subtitle  # noqa: E402

TAG_BLOCK = re.compile(r"\{[^}]*\}")
AN_TAG = re.compile(r"\\an([1-9])")
DRAWING = re.compile(r"\\p[1-9]")


def _ts_srt(v):
    ms = int(round(max(0.0, v) * 1000))
    return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)


def _ts_ass(v):
    cs = int(round(max(0.0, v) * 100))
    return "%d:%02d:%02d.%02d" % (cs // 360000, cs // 6000 % 60, cs // 100 % 60, cs % 100)


def ass_to_srt(src, dst, cfg=None):
    cfg = cfg or load_config()
    rows, seen = [], set()
    for c in parse_subtitle(src, cfg):
        raw = "\\N".join(c.get("lines") or [])
        if not c.get("text") or DRAWING.search(raw):
            continue
        an = AN_TAG.search(raw)
        top = (an and an.group(1) in "789") or c.get("is_sign") or "top" in (c.get("style") or "").lower()
        body = TAG_BLOCK.sub("", raw).replace("\\h", " ")
        body = "\n".join(x.strip() for x in re.split(r"\\[Nn]", body) if x.strip())
        if not body:
            continue
        key = (round(c["start"], 1), round(c["end"], 1), body)
        if key in seen:  # the same sign drawn in several layers
            continue
        seen.add(key)
        rows.append((c["start"], c["end"], ("{\\an8}" if top else "") + body))
    rows.sort(key=lambda r: r[0])
    with open(dst, "w", encoding="utf-8-sig", newline="\n") as f:
        for i, (s, e, t) in enumerate(rows, 1):
            f.write(f"{i}\n{_ts_srt(s)} --> {_ts_srt(e)}\n{t}\n\n")
    return len(rows)


def srt_to_ass(src, dst, cfg=None):
    cfg = cfg or load_config()
    font = cfg.get("ass_dialogue_font") or "Arial"
    size = int(round(52 * float(cfg.get("ass_font_scale") or 1.0)))
    head = ("[Script Info]\nScriptType: v4.00+\nPlayResX: 1920\nPlayResY: 1080\nWrapStyle: 0\n"
            "ScaledBorderAndShadow: yes\n\n[V4+ Styles]\n"
            "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
            "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, "
            "Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: Default,{font},{size},&H00FFFFFF,&H000000FF,&H00000000,&H64000000,"
            "0,0,0,0,100,100,0,0,1,3,1,2,60,60,50,178\n\n[Events]\n"
            "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n")
    n = 0
    with open(dst, "w", encoding="utf-8-sig", newline="\n") as f:
        f.write(head)
        for c in parse_subtitle(src, cfg):
            lines = [ln for ln in (c.get("lines") or []) if ln.strip()]
            if not lines:
                continue
            body = "\\N".join(lines)
            body = re.sub(r"<i>", "{\\\\i1}", body, flags=re.I)
            body = re.sub(r"</i>", "{\\\\i0}", body, flags=re.I)
            body = re.sub(r"</?[bu]>|</?font[^>]*>", "", body, flags=re.I)
            f.write(f"Dialogue: 0,{_ts_ass(c['start'])},{_ts_ass(c['end'])},Default,,0,0,0,,{body}\n")
            n += 1
    return n


def convert(src, fmt, cfg=None):
    """Writes <name>.<fmt> next to src when src is in the other format. Returns (path, lines) or (src, 0)."""
    ext = os.path.splitext(src)[1].lower()
    fmt = fmt.lower().lstrip(".")
    is_ass = ext in (".ass", ".ssa")
    if (fmt == "ass") == is_ass:
        return src, 0
    dst = os.path.splitext(src)[0] + "." + fmt
    n = ass_to_srt(src, dst, cfg) if is_ass else srt_to_ass(src, dst, cfg)
    return dst, n


if __name__ == "__main__":
    import json
    if len(sys.argv) != 3 or sys.argv[2].lower() not in ("srt", "ass"):
        print("usage: sub_convert.py <subtitle.ass|.srt> srt|ass")
        sys.exit(2)
    p, n = convert(sys.argv[1], sys.argv[2])
    print(json.dumps({"written": p, "lines": n}, ensure_ascii=False))
