#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Wire Packer & Unpacker (SRT, WebVTT & ASS)
- Strips timestamps & converts override/HTML tags into compact tokens ⟪1⟫, ⟪2⟫
- Computes per-cue character budget [id|max:N] based on duration * target_cps
- Extracts .ass Actor & Style metadata for zero-token speaker/context clues
- Folds ONLY frame-by-frame runs of one animated .ass sign (same style, same text,
  same tag shape, contiguous in time). Ordinary repeated dialogue is never folded.
- Splits output into scene-boundary chunks (silence gaps > scene_gap) and writes a
  scene card per scene: speakers (Actor column / SDH labels) and characters mentioned,
  with gender from characters_dossier.json (--dossier).
- Unpack VALIDATES before writing: missing ids, empty lines, lost/duplicated tag
  tokens. On any error it writes unpack_report.json and refuses to write the
  subtitle (use --force to write anyway; failed cues keep the source text).
- WebVTT: header/NOTE/STYLE/REGION blocks, cue identifiers and cue settings
  (line:, position:, align:) are kept verbatim; <v Speaker> voice tags feed the scene card.
- Resume (state.json): pack also splits the wire into batches of whole scenes
  (batches/batch_001.txt ...) and records them in state.json with the source file's
  SHA-256. Translations go to batches/batch_001.ar.txt. `status` checks every batch
  (done / partial with missing ids / pending) and names the next one; `finish` merges
  the batches and unpacks. Re-running pack on the same source resumes instead of
  overwriting; a changed source is refused (--force-new archives the old work first).
  `status <season_folder>` summarises every episode folder that has a state.json.
- Sync gate: before packing, any <name>.sync_gate.json next to the subtitle (written by
  ams_sync.py) is checked. Packing is refused when the source sync failed (wrong cut /
  release) or when the unsynced original is given although a good synced copy exists.
  No gate file (no video available) is allowed and reported as "sync_gate": "none".
- On unpack, Arabic lines are RTL-anchored (RLM), inline italics are removed, and .ass
  dialogue styles with Latin-only fonts get an Arabic font (ams_config.json:
  ass_dialogue_font / ass_sign_font / ass_font_scale). Sign styles keep their size so
  typeset boxes do not overflow. Inline {\fn...} overrides are reported, not rewritten.
"""
import argparse
import datetime
import hashlib
import glob
import json
import os
import re
import shutil
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import ASS_DIALOGUE_RE, TIME_RE, is_sign_style, load_config, read_text, to_sec  # noqa: E402
from ams_common import anchor_rtl as anchor_rtl_common  # noqa: E402
from ams_common import auto_wrap, is_credit_line  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ASS_LINE_RE = re.compile(
    r"^(Dialogue:\s*(?:Marked=)?\d+,(\d+:\d{2}:\d{2}\.\d{2}),(\d+:\d{2}:\d{2}\.\d{2}),([^,]*),([^,]*),\d+,\d+,\d+,[^,]*,)(.*)$"
)
TAG_RE = re.compile(r"(\{[^}]*\}|<[^>]+>)")
TOKEN_RE = re.compile(r"⟪(\d+)⟫")
WIRE_OUT_RE = re.compile(r"^\[(\d+)(?:\|[^\]]*)?\]\s?(.*)$")
DRAWING_RE = re.compile(r"\\p[1-9]")
VTT_VOICE_RE = re.compile(r"<v(?:\.[^ >]+)?\s+([^>]+)>")
INLINE_FN_RE = re.compile(r"\\fn([^\\}]+)")
ARABIC_FONT_RE = re.compile(r"arabic|dubai|cairo|tajawal|plex|kufi|naskh|amiri|noto sans ar|segoe ui|"
                            r"sakkal|traditional arabic|simplified arabic|almarai|changa|lalezar|"
                            r"harmattan|scheherazade|lateef|reem|el messiri|aref", re.I)
SDH_SPEAKER_RE = re.compile(r"^\s*-?\s*(?:\[([^\]]{1,30})\]|\(([^)]{1,30})\)|([A-Z][A-Z0-9 .'\-]{1,24}):)")


def to_sec_ass(t):
    h, m, s = t.split(":")
    return int(h) * 3600 + int(m) * 60 + float(s)


def tokenize_tags(text):
    tags = []

    def _repl(m):
        tags.append(m.group(0))
        return f"⟪{len(tags)}⟫"

    return TAG_RE.sub(_repl, text), tags


def restore_tags(text, tags):
    def _repl(m):
        idx = int(m.group(1)) - 1
        return tags[idx] if 0 <= idx < len(tags) else ""

    return TOKEN_RE.sub(_repl, text)


# ---------------------------------------------------------------- dossier

def _gender_code(v):
    v = str(v or "").strip().upper()
    if v.startswith(("F", "W")) or v in ("أنثى", "مؤنث"):
        return "F"
    if v.startswith("M") or v in ("ذكر", "مذكر"):
        return "M"
    return "N" if v else "?"


def load_dossier(path):
    """Accepts {"Name": {...}} or [{"name": ...}] or {"characters": [...]}.
    Returns {lowercase alias: (display name, gender code)}."""
    if not path or not os.path.exists(path):
        return {}
    data = json.load(open(path, "r", encoding="utf-8-sig"))
    if isinstance(data, dict) and isinstance(data.get("characters"), list):
        data = data["characters"]
    entries = []
    if isinstance(data, dict):
        for name, info in data.items():
            info = info if isinstance(info, dict) else {"gender": info}
            entries.append(dict(info, name=info.get("name", name)))
    elif isinstance(data, list):
        entries = [e for e in data if isinstance(e, dict)]
    index = {}
    for e in entries:
        name = e.get("name") or e.get("original_name") or e.get("id")
        if not name:
            continue
        g = _gender_code(e.get("gender"))
        aliases = {name, e.get("original_name"), e.get("arabic_name"), e.get("ar")}
        aliases.update(e.get("aliases") or [])
        for a in aliases:
            if a and len(str(a)) >= 2:
                index[str(a).lower()] = (name, g)
    return index


def scene_card(scene_id, speakers, mentioned):
    parts = [f"=== SCENE {scene_id}"]
    if speakers:
        parts.append("speakers: " + ", ".join(speakers))
    others = [m for m in mentioned if m not in speakers]
    if others:
        parts.append("mentioned: " + ", ".join(others))
    return " | ".join(parts) + " ==="


# ---------------------------------------------------------------- pack

def read_cues(sub_path):
    ext = os.path.splitext(sub_path)[1].lower()
    raw = read_text(sub_path)
    cues, ass_header = [], []

    if ext in (".ass", ".ssa"):
        in_events = False
        for line in raw.splitlines():
            if line.strip().lower() == "[events]":
                in_events = True
                ass_header.append(line)
                continue
            if not in_events or line.startswith("Format:"):
                ass_header.append(line)
                continue
            m = ASS_LINE_RE.match(line)
            if not m:
                cues.append({"raw_passthrough": line})
                continue
            prefix, t_s, t_e, style, actor, body = m.groups()
            if DRAWING_RE.search(body):
                cues.append({"raw_passthrough": line})
                continue
            tok_body, tags = tokenize_tags(body)
            cues.append({
                "kind": "ass", "prefix": prefix, "style": style.strip(), "actor": actor.strip(),
                "start": to_sec_ass(t_s), "end": to_sec_ass(t_e),
                "tokenized": tok_body, "tags": tags,
                "clean_key": TAG_RE.sub("", body).strip(),
            })
    else:
        is_vtt = ext == ".vtt" or raw.lstrip("\ufeff").startswith("WEBVTT")
        for blk in re.split(r"\r?\n\s*\r?\n", raw.strip()):
            blines = [l.rstrip() for l in blk.splitlines() if l.strip()]
            timed = False
            for i, l in enumerate(blines):
                m = TIME_RE.search(l)
                if m:
                    g = m.groups()
                    body = "\\N".join(x.strip() for x in blines[i + 1:])
                    voice = VTT_VOICE_RE.search(body)
                    tok_body, tags = tokenize_tags(body)
                    cues.append({
                        "kind": "vtt" if is_vtt else "srt", "time_line": l.strip(),
                        "ident": blines[i - 1].strip() if (is_vtt and i > 0) else "",
                        "style": "", "actor": voice.group(1).strip() if voice else "",
                        "start": to_sec(*g[:4]), "end": to_sec(*g[4:]),
                        "tokenized": tok_body, "tags": tags,
                        "clean_key": TAG_RE.sub("", body).strip(),
                    })
                    timed = True
                    break
            if is_vtt and not timed:   # WEBVTT header, NOTE, STYLE, REGION: keep verbatim
                ass_header.append("\n".join(blines))
        if is_vtt:
            ext = ".vtt"
    return ext, cues, ass_header


def numbered_cues(cues):
    """[(line number, cue)] numbered like ams_common.parse_subtitle numbers the same file (the
    numbers post_qa / scene_review show): every Dialogue event counts, also the {\\p1} drawings
    that read_cues keeps as passthrough."""
    out = []
    for c in cues:
        if "raw_passthrough" in c and not ASS_DIALOGUE_RE.match(c["raw_passthrough"].strip()):
            continue
        out.append((len(out) + 1, c))
    return out


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def check_sync_gate(sub_path):
    """Returns (ok, info). Looks for *.sync_gate.json beside the subtitle."""
    folder = os.path.dirname(os.path.abspath(sub_path)) or "."
    my_hash = sha256_file(sub_path)
    for name in sorted(os.listdir(folder)):
        if not name.endswith(".sync_gate.json"):
            continue
        try:
            gate = json.load(open(os.path.join(folder, name), "r", encoding="utf-8"))
        except Exception:
            continue
        if my_hash == gate.get("synced_sha256"):
            return True, {"sync_gate": "ok", "gate": name, "engine": gate["source_detail"].get("engine")}
        if my_hash == gate.get("source_sha256"):
            st = gate.get("status")
            if st == "skipped":
                return True, {"sync_gate": "skipped (embedded)", "gate": name}
            if st == "ok" and gate.get("use_source") and os.path.exists(gate["use_source"]):
                return False, {"error": "unsynced_source",
                               "detail": "A synced copy of this subtitle exists; translate that one so the "
                                         "Arabic inherits the right timings.",
                               "use": gate["use_source"], "gate": name}
            if st == "ok":
                return False, {"error": "synced_copy_missing", "detail": "The gate says this file was synced, "
                               "but the synced copy is gone. Re-run ams_sync.py.", "gate": name}
            return False, {"error": "sync_failed",
                           "detail": "Syncing this subtitle to the video failed the sanity check: it is "
                                     "probably from another cut/release. Fetch a matching release.",
                           "attempts": gate.get("source_detail", {}).get("attempts", []), "gate": name}
    return True, {"sync_gate": "none"}


ORACLE_HINT_WHY = {"oracle_morph", "oracle_pronoun", "oracle_addressee", "addressee_count", "oracle_ja",
                   "oracle_gender_sl", "oracle_imp_pl", "oracle_en_person"}
STRONG_HINT_WHY = {"oracle_gender_sl", "oracle_morph", "oracle_pronoun", "oracle_imp_pl"}  # gender/number shown


def add_oracle_hints(sub_path, oracle_paths, cues, wire_items, source_lang=None):
    """Put the helper line (Spanish, Portuguese, Russian, Ukrainian, Polish, Japanese) under each
    wire line whose helper shows gender or number: «~ES: ...», «~RU: ...». At most one line per
    language, only where it reveals something."""
    from ams_common import ORACLE_TAGS, align_many, oracle_groups, parse_subtitle
    from dual_source_matcher import match_oracle
    cfg = load_config()
    try:
        primary = parse_subtitle(sub_path, cfg)
        groups = oracle_groups(oracle_paths, cfg, primary=sub_path, source_lang=source_lang)
    except Exception as e:  # never block packing because of the oracle
        return {"error": f"oracle not read: {e}"}
    ref = [c for c in primary if c["text"] and not c["is_sign"]]
    # k-th event of the wire map = parse cue id k (drawings count on both sides)
    wid_by_k = {k: c["wire_id"] for k, c in numbered_cues(cues) if c.get("wire_id")}
    hints, info = {}, {}
    for lang, gpaths, lists in groups:
        tag = ORACLE_TAGS.get(lang, lang.upper())
        if any(".alass." in os.path.basename(x) for x in gpaths):
            info[tag + "_resynced"] = "re-timed onto the English with alass"
        oracle, _infos, usable = align_many(ref, lists)
        if not usable:
            info[tag] = "unaligned (different cut?): no hints from this file"
            continue
        matched = match_oracle([c for c in primary if c["text"]], oracle,
                               tolerance=cfg["match_tolerance"], lang=lang)
        n = 0
        for m in matched:
            why = ORACLE_HINT_WHY & set(m.get("why", []))
            if m.get("oracle") and why and m["id"] in wid_by_k:
                strength = 2 if why & STRONG_HINT_WHY else 1
                hints.setdefault(wid_by_k[m["id"]], []).append((strength, tag, m["oracle"]))
                n += 1
        info[tag] = n
    for it in wire_items:  # one helper line per source line (cost): the one that says most
        if it["wire_id"] in hints:
            best = max(hints[it["wire_id"]], key=lambda h: h[0])  # first language wins a tie
            it["hints"] = [(best[1], best[2])]
    if not any(isinstance(v, int) for v in info.values()):
        info["error"] = "no helper subtitle aligned: no hints. post_qa will say the same for es/pt."
    info["lines"] = len(hints)
    return info


def sdh_speakers(sub_path, helper_paths, cues):
    """English SDH subtitles name the speaker on some lines («MAGGIE: You know...», «[Mick] ...»).
    A helper file with such labels gives each matching source line its speaker: shown as
    «|spk:Maggie» in the batch and on the scene card. Returns the number of lines labelled."""
    from ams_common import align_to, load_config, parse_subtitle, resync_helper
    cfg = load_config()
    try:
        ref = [c for c in parse_subtitle(sub_path, cfg) if c["text"] and not c["is_sign"]]
    except Exception:
        return 0
    best = None
    for hp in helper_paths or []:
        try:
            hp, _note = resync_helper(sub_path, hp, cfg, ref)  # another release: re-timed with alass
        except Exception:
            pass
        try:
            hc = [c for c in parse_subtitle(hp, cfg) if c["text"]]
        except Exception:
            continue
        lab = []
        for c in hc:
            who = None
            for ln in c["text"].split("\n"):
                m = SDH_SPEAKER_RE.match(ln.strip())
                if m:
                    w = next(x for x in m.groups() if x).strip()
                    # «[door slams]» / «(laughing)» are sounds, not speakers
                    if not re.search(r"(?i)\b(laugh|sigh|grunt|music|door|phone|ring|scream|cry|chuckl|"
                                     r"gasp|siren|playing|sobbing|groan|whisper|panting|exhale|inhale|"
                                     r"breath|clatter|thud|beep|knock|applause|cheer|in \w+|on (?:tv|radio|phone))",
                                     w) and len(w.split()) <= 3:
                        who = w.title()
                        break
            lab.append(who)
        n = sum(1 for w in lab if w)
        if n >= 10 and n >= 0.03 * len(hc) and (best is None or n > best[0]):
            best = (n, hc, lab)
    if not best:
        return 0
    _, hc, lab = best
    moved, info = align_to(ref, hc)
    if not info.get("usable"):
        return 0
    spans = [(m["start"], m["end"], w) for m, w in zip(moved, lab) if w]
    count = 0
    for c in cues:
        if "raw_passthrough" in c or c.get("actor") or c.get("start") is None:
            continue
        ov = [(min(c["end"], e) - max(c["start"], s), w) for s, e, w in spans
              if min(c["end"], e) - max(c["start"], s) > 0.3 * max(0.3, c["end"] - c["start"])]
        if ov:
            c["sdh_speaker"] = max(ov)[1]
            count += 1
    return count


# a line with no words to translate: music («♪♪～»), a sound or speaker label alone («(足音)»,
# «[door slams]»): it may be left empty
NO_WORDS_RE = re.compile(r"^[\s♪♫～〜~\-–—…・.!?！？]*(?:[\(（\[［][^\)）\]］]{0,30}[\)）\]］][\s♪♫～〜~…!?！？]*)*$")


FEM_CUE_RE = re.compile(r"(?i)\b(she|her|herself|lady|baby|honey|ma'am|miss|mrs|mama)\b")
YOU_RE = re.compile(r"(?i)\b(you|your|yours|yourself|ya)\b")
IMPERATIVE_RE = re.compile(
    r"(?i)^(?:no[,!.]*\s+)*(sit|go|get|come|don't|stay|stop|wait|look|listen|calm|take|give|leave|move|"
    r"shut|tell|hold|keep|let|put|run|open|read|be|do|turn|watch|relax|hurry)\b")


def mark_female_nearby(wire_items, dossier, before=3, after=3):
    fem, male = set(), set()
    for alias, (_name, g) in dossier.items():
        for w in re.findall(r"[a-z']+", alias.lower()):
            if len(w) > 2:
                (fem if g == "F" else male if g == "M" else set()).add(w)
    english = [re.sub(r"^\[[^\]]*\]\s?", "", it["line"]) for it in wire_items]
    words = [set(re.findall(r"[a-z']+", e.lower())) for e in english]
    n = 0
    for i, e in enumerate(english):
        parts = [p.strip() for p in re.split(r"(?:^|\s)-\s|\\N|⟪\d+⟫", e) if p.strip()]
        if not (YOU_RE.search(e) or any(IMPERATIVE_RE.search(p) for p in parts)):
            continue
        if words[i] & male:
            continue
        lo, hi = max(0, i - before), min(len(english), i + after + 1)
        if any(words[j] & fem for j in range(lo, hi)) or any(FEM_CUE_RE.search(english[j]) for j in range(lo, hi)):
            wire_items[i]["fem_near"] = True
            n += 1
    return n


def find_style(style_dir, sub_path, out_dir):
    """style_profile.json / style_terms.json / style_card.txt from --style, else next to the source."""
    for d in [style_dir, os.path.dirname(os.path.abspath(sub_path)), os.path.dirname(os.path.abspath(out_dir))]:
        if not d:
            continue
        prof, terms = os.path.join(d, "style_profile.json"), os.path.join(d, "style_terms.json")
        if os.path.exists(prof) and os.path.exists(terms):
            return {"profile": os.path.abspath(prof), "terms": terms, "card": os.path.join(d, "style_card.txt")}
    return None


def style_overrides(state, cfg):
    """The translator's form (dash side, dialect allowed, numerals) as config overrides."""
    path = state.get("style_profile") if isinstance(state, dict) else None
    if not path or not os.path.exists(path):
        return cfg
    try:
        o = json.load(open(path, encoding="utf-8")).get("qa_overrides") or {}
    except Exception:
        return cfg
    cfg = dict(cfg)
    for k in ("dialogue_dash_position", "allow_dialect", "numerals"):
        if k in o:
            cfg[k] = o[k]
    return cfg


def pack_file(sub_path, out_dir, target_cps, scene_gap, fold_gap, dossier_path=None,
              batch_size=150, force_new=False, ignore_sync_gate=False, context_lines=20, genres=None,
              oracle_paths=None, style_dir=None):
    gate_ok, gate_info = check_sync_gate(sub_path)
    if not gate_ok and not ignore_sync_gate:
        gate_info["hint"] = "Use --ignore-sync-gate only if the user accepts translating this file anyway."
        return gate_info
    os.makedirs(out_dir, exist_ok=True)
    state_path = os.path.join(out_dir, "state.json")
    src_hash = sha256_file(sub_path)
    if os.path.exists(state_path):
        old = json.load(open(state_path, "r", encoding="utf-8"))
        if old.get("source_sha256") == src_hash and not force_new:
            st = refresh_state(out_dir)
            st["resumed"] = True
            st["note"] = "Same source as before: existing batches and translations kept (nothing overwritten)."
            return st
        if not force_new:
            return {"error": "source_changed",
                    "detail": "This work folder belongs to a different version of the source file. "
                              "Existing translations would not match its cues.",
                    "old_source": old.get("source"), "old_sha256": old.get("source_sha256"),
                    "new_sha256": src_hash, "hint": "Use a new --out-dir, or --force-new to archive the old work."}
        archive = os.path.join(out_dir, "_old_" + datetime.datetime.now().strftime("%Y%m%d_%H%M%S"))
        os.makedirs(archive)
        for name in os.listdir(out_dir):
            if not name.startswith("_old_"):
                shutil.move(os.path.join(out_dir, name), os.path.join(archive, name))
    ext, cues, ass_header = read_cues(sub_path)
    sdh_count = sdh_speakers(sub_path, oracle_paths, cues) if oracle_paths else 0
    dossier = load_dossier(dossier_path)
    alias_re = None
    if dossier:
        alts = sorted(dossier, key=len, reverse=True)
        alias_re = re.compile(r"(?<!\w)(" + "|".join(re.escape(a) for a in alts) + r")(?!\w)", re.IGNORECASE)

    def label(raw_name):
        hit = dossier.get(raw_name.strip().lower())
        return f"{hit[0]}({hit[1]})" if hit else f"{raw_name.strip()}(?)"

    wire_items, scenes = [], {}
    open_signs = {}   # fold key -> (wire_id, last_end) for the CURRENT contiguous run only
    prev_end, scene_id = None, 1

    for c in cues:
        if "raw_passthrough" in c:
            continue
        if prev_end is not None and c["start"] - prev_end > scene_gap:
            scene_id += 1
            open_signs.clear()
        prev_end = c["end"] if prev_end is None else max(prev_end, c["end"])
        sc = scenes.setdefault(scene_id, {"speakers": [], "mentioned": []})

        # --- speaker / mention clues for the scene card
        who = c.get("actor") or c.get("sdh_speaker") or ""
        if not who:
            m = SDH_SPEAKER_RE.match(c["clean_key"])
            if m:
                who = next(x for x in m.groups() if x)
        if who:
            lab = label(who)
            if lab not in sc["speakers"]:
                sc["speakers"].append(lab)
        if alias_re:
            for m in alias_re.finditer(c["clean_key"]):
                lab = label(m.group(1))
                if lab not in sc["mentioned"]:
                    sc["mentioned"].append(lab)

        # --- fold only contiguous frames of one animated sign
        fkey = None
        if c["kind"] == "ass" and c["tags"] and c["clean_key"]:
            fkey = (c["style"], c["clean_key"], len(c["tags"]))
            run = open_signs.get(fkey)
            if run and c["start"] <= run[1] + fold_gap:
                c["folded_into"] = run[0]
                open_signs[fkey] = (run[0], max(run[1], c["end"]))
                continue

        wid = len(wire_items) + 1
        c["wire_id"] = wid
        if fkey:
            open_signs[fkey] = (wid, c["end"])

        dur = max(0.5, c["end"] - c["start"])
        meta = f"max:{max(12, min(80, int(round(dur * target_cps))))}"
        if c.get("actor"):
            meta += f"|actor:{c['actor']}"
        elif c.get("sdh_speaker"):
            meta += f"|spk:{c['sdh_speaker']}"
        if c.get("style") and c["style"].lower() not in ("default", "main", "dialogue"):
            meta += f"|style:{c['style']}"
        wire_items.append({"wire_id": wid, "scene": scene_id, "line": f"[{wid}|{meta}] {c['tokenized']}"})

    # Spanish/Portuguese hints, only where they show gender or number (so the model gets it
    # right the first time instead of in a fix round). Shown as read-only «~ES:» lines.
    from ams_common import detect_lang
    src_lang = detect_lang(" ".join(c.get("clean_key", "") for c in cues[:600] if c.get("clean_key")))
    oracle_info = None
    if oracle_paths:
        oracle_info = add_oracle_hints(sub_path, oracle_paths, cues, wire_items, source_lang=src_lang)

    # «~♀?» under lines spoken to someone («you», or a command) with no man named in the line,
    # when a woman is named or referred to nearby: the translator checks who is addressed. Costs a
    # few tokens per line, and catches «تفضّل، اجلس» said to a woman without an extra review pass.
    # (English cues only: a Spanish source shows gender itself; a Japanese one by speech style)
    fem_hint_count = mark_female_nearby(wire_items, dossier) if src_lang == "en" else 0

    map_path = os.path.join(out_dir, "wire_map.json")
    wire_path = os.path.join(out_dir, "wire_input.txt")
    with open(map_path, "w", encoding="utf-8") as f:
        json.dump({"ext": ext, "ass_header": ass_header, "cues": cues}, f, ensure_ascii=False, indent=2)

    # genre packs: the slang and jargon of this kind of film, shown where it occurs
    import genre_packs
    pack_meta = genre_packs.find_metadata(out_dir, sub_path)
    pack_names = genre_packs.packs_for(pack_meta, genres)
    pack_entries = genre_packs.load_for_work(pack_meta, genres, cross_genre=True)

    # translator style (style_learner.py): the names and phrases a human translator used in the
    # episodes they did, shown where they occur, plus a short style card at the top of batch 1
    style = find_style(style_dir, sub_path, out_dir)
    style_card_text = ""
    if style:
        style_entries = {k: v for k, v in json.load(open(style["terms"], encoding="utf-8")).items()
                         if isinstance(v, dict)}
        for k, v in style_entries.items():
            v = dict(v, case_sensitive=v.get("confidence") != "phrase")
            pack_entries[k] = v  # the translator's own choice wins over a generic pack entry
        if style.get("card") and os.path.exists(style["card"]):
            style_card_text = read_text(style["card"]).strip()

    def write_items(path, items, context=None, card=False):
        with open(path, "w", encoding="utf-8") as f:
            if card and style_card_text:
                f.write("~~~ TRANSLATOR STYLE (follow it in every batch; read once). Read only. ~~~\n")
                for ln in style_card_text.splitlines():
                    f.write("~ " + ln + "\n")
                f.write("~~~ END OF STYLE ~~~\n")
            terms = genre_packs.hints(pack_entries, "\n".join(it["line"] for it in items),
                                      limit=40 if style else 25)
            if terms:
                f.write("~~~ TERMS in this batch (what they mean here; never translate them word for word). "
                        "Read only. ~~~\n")
                for t in terms:
                    f.write("~ " + t + "\n")
                f.write("~~~ END OF TERMS ~~~\n")
            if context:
                # the end of the previous batch, so who speaks to whom carries over. These lines
                # have no [id] and are never read back as translations.
                f.write("~~~ CONTEXT: the last lines of the previous batch. Read only: do NOT translate "
                        "or copy them. ~~~\n")
                for it in context:
                    f.write("~ " + re.sub(r"^\[\d+\|?", "[", it["line"]).replace("[]", "").strip() + "\n")
                f.write("~~~ END OF CONTEXT. Translate from here. ~~~\n")
            cur = None
            for item in items:
                if item["scene"] != cur:
                    cur = item["scene"]
                    s = scenes.get(cur, {})
                    f.write("\n" + scene_card(cur, s.get("speakers"), s.get("mentioned")) + "\n")
                f.write(item["line"] + "\n")
                for tag, txt in item.get("hints", ()):
                    f.write(f"~{tag}: {txt}\n")
                if item.get("fem_near"):
                    f.write("~♀?\n")

    write_items(wire_path, wire_items)

    # ---- batches of whole scenes (a scene longer than batch_size is split, never mixed)
    by_scene = {}
    for it in wire_items:
        by_scene.setdefault(it["scene"], []).append(it)
    groups, cur = [], []
    for sid in sorted(by_scene):
        items = by_scene[sid]
        while len(items) > batch_size:          # oversized scene: own chunks
            if cur:
                groups.append(cur)
                cur = []
            groups.append(items[:batch_size])
            items = items[batch_size:]
        if cur and len(cur) + len(items) > batch_size:
            groups.append(cur)
            cur = []
        cur.extend(items)
    if cur:
        groups.append(cur)
    os.makedirs(os.path.join(out_dir, "batches"), exist_ok=True)
    batches = []
    for n, items in enumerate(groups, 1):
        rel = f"batches/batch_{n:03d}.txt"
        prev = groups[n - 2][-context_lines:] if n > 1 and context_lines else None
        write_items(os.path.join(out_dir, rel), items, prev, card=(n == 1))
        batches.append({"id": n, "file": rel, "out": rel.replace(".txt", ".ar.txt"),
                        "scenes": sorted({i["scene"] for i in items}),
                        "wire_ids": [items[0]["wire_id"], items[-1]["wire_id"]],
                        "lines": len(items), "status": "pending"})
    state = {"version": 1, "source": os.path.abspath(sub_path), "source_sha256": src_hash,
             "created": now_iso(), "updated": now_iso(), "wire_map": "wire_map.json",
             "batch_size": batch_size, "batches": batches, "source_lang": src_lang,
             **({"style_profile": style["profile"]} if style else {})}
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)

    return {
        **({"sync_gate": gate_info.get("sync_gate")} if gate_ok else {"sync_gate": "IGNORED: " + gate_info["error"]}),
        "batches": len(batches),
        "source_lang": src_lang,
        "speakers_from_sdh": sdh_count or None,
        "genre_packs": pack_names,
        **({"oracle_hints": oracle_info} if oracle_info else {}),
        "female_nearby_hints": fem_hint_count,
        **({"translator_style": style["profile"]} if style else {}),
        "state": state_path,
        "next": {"translate": os.path.join(out_dir, batches[0]["file"]),
                 "write_to": os.path.join(out_dir, batches[0]["out"])} if batches else None,
        "total_cues": len(cues),
        "wire_lines": len(wire_items),
        "folded_sign_frames": sum(1 for c in cues if "folded_into" in c),
        "scenes": scene_id,
        "scene_cards_with_cast": sum(1 for s in scenes.values() if s["speakers"] or s["mentioned"]),
        "wire_input": wire_path,
        "wire_map": map_path,
    }


# ---------------------------------------------------------------- resume / status

def read_wire_translation(path):
    trans, dups = {}, []
    for line in read_text(path).splitlines():
        m = WIRE_OUT_RE.match(line.strip())
        if m:
            wid = int(m.group(1))
            if wid in trans:
                dups.append(wid)
            trans[wid] = m.group(2).strip()
    return trans, dups


def id_ranges(ids):
    """[3,4,5,9] -> "3-5, 9" (short enough to show and to act on)."""
    ids = sorted(set(ids))
    out, start = [], None
    for i, v in enumerate(ids):
        if start is None:
            start = v
        if i + 1 == len(ids) or ids[i + 1] != v + 1:
            out.append(f"{start}-{v}" if v != start else f"{v}")
            start = None
    return ", ".join(out)


def refresh_state(out_dir):
    """Re-check every batch against its translation file and rewrite state.json."""
    state_path = os.path.join(out_dir, "state.json")
    state = json.load(open(state_path, "r", encoding="utf-8"))
    cues = json.load(open(os.path.join(out_dir, state["wire_map"]), "r", encoding="utf-8"))["cues"]
    warnings = []
    src = state.get("source")
    if src and os.path.exists(src) and sha256_file(src) != state.get("source_sha256"):
        warnings.append("source_changed: the source file was edited after packing; translations may not match.")
    for b in state["batches"]:
        lo, hi = b["wire_ids"]
        sub = [c for c in cues if c.get("wire_id") and lo <= c["wire_id"] <= hi]
        out = os.path.join(out_dir, b["out"])
        if not os.path.exists(out):
            b.update(status="pending", problems=0)
            b.pop("missing_ids", None)
            b.pop("other_problems", None)
            continue
        trans, dups = read_wire_translation(out)
        probs = validate(sub, trans, dups)
        if not probs:
            b.update(status="done", problems=0)
            b.pop("missing_ids", None)
            b.pop("other_problems", None)
        else:
            b.update(status="partial", problems=len(probs))
            b["missing_ids"] = id_ranges([p["id"] for p in probs if p["error"] == "missing_translation"])
            b["other_problems"] = [p for p in probs if p["error"] != "missing_translation"][:10]
    state["updated"] = now_iso()
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    counts = {k: sum(1 for b in state["batches"] if b["status"] == k) for k in ("done", "partial", "pending")}
    nxt = next((b for b in state["batches"] if b["status"] != "done"), None)
    res = {"folder": out_dir, "source": src, "batches": len(state["batches"]), **counts,
           "done_lines": sum(b["lines"] for b in state["batches"] if b["status"] == "done"),
           "total_lines": sum(b["lines"] for b in state["batches"])}
    if nxt:
        res["next"] = {"batch": nxt["id"], "status": nxt["status"],
                       "translate": os.path.join(out_dir, nxt["file"]),
                       "write_to": os.path.join(out_dir, nxt["out"])}
        if nxt["status"] == "partial":
            res["next"]["problems"] = nxt["problems"]
            res["next"]["missing_ids"] = nxt.get("missing_ids", "")
            if nxt.get("other_problems"):
                res["next"]["other_problems"] = nxt["other_problems"]
    else:
        res["ready"] = "All batches done: run `finish`."
    if warnings:
        res["warnings"] = warnings
    return res


def status(path):
    if os.path.exists(os.path.join(path, "state.json")):
        return refresh_state(path)
    # season folder: every sub-folder (any depth <= 2) that has a state.json
    eps = []
    for root, dirs, files in os.walk(path):
        if root[len(path):].count(os.sep) > 2:
            dirs[:] = []
            continue
        if "state.json" in files:
            r = refresh_state(root)
            eps.append({"folder": os.path.relpath(root, path), "done": r["done"], "partial": r["partial"],
                        "pending": r["pending"], "progress": f'{r["done_lines"]}/{r["total_lines"]}',
                        **({"next": r["next"]["translate"]} if "next" in r else {"ready": True}),
                        **({"warnings": r["warnings"]} if "warnings" in r else {})})
            dirs[:] = []
    if not eps:
        return {"error": f"No state.json found in {path} or its sub-folders."}
    return {"season_folder": path, "episodes": sorted(eps, key=lambda e: e["folder"]),
            "complete": sum(1 for e in eps if e.get("ready")), "total": len(eps)}


def finish(out_dir, out_sub_path, force=False, cfg=None):
    st = refresh_state(out_dir)
    if st.get("pending") or st.get("partial"):
        if not force:
            return {"written": False, "error": "Not all batches are done.", "status": st}
    state = json.load(open(os.path.join(out_dir, "state.json"), "r", encoding="utf-8"))
    merged = os.path.join(out_dir, "wire_translated.txt")
    with open(merged, "w", encoding="utf-8") as f:
        for b in state["batches"]:
            out = os.path.join(out_dir, b["out"])
            if os.path.exists(out):
                f.write(read_text(out).rstrip("\n") + "\n")
    cfg = style_overrides(state, cfg or load_config())
    res = unpack_file(merged, os.path.join(out_dir, state["wire_map"]), out_sub_path, force, cfg)
    if res.get("written"):
        notes = write_notes(out_dir, os.path.join(out_dir, state["wire_map"]), out_sub_path, cfg)
        if notes:
            res["translator_notes"] = notes
    return res


# Translator's notes (optional, only when the user asked for them): the model writes
# «<line id> | <short note>» lines to notes.txt in the work folder (or batch_NNN.notes.txt).
# They go to a SEPARATE subtitle file shown at the top of the screen ({\an8}) with the line's
# timing, so the viewer can switch them on or off; the translation itself stays clean.
NOTE_LINE_RE = re.compile(r"^\s*\[?(\d+)\]?\s*[|:]\s*(.+?)\s*$")
# 60 visible characters = two lines at max_cpl 40, the limit SKILL.md gives the model. A longer note is cut
# at a word and ends with «…»; its ids come back as «shortened_ids» so the model can rewrite it.
NOTE_MAX_CHARS = 60


def short_note(text, limit=NOTE_MAX_CHARS):
    if len(text) <= limit:
        return text, False
    cut = text[:limit - 1]
    cut = cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut
    return cut.rstrip(" ،,.:؛") + "…", True


def write_notes(out_dir, map_path, out_sub_path, cfg=None):
    files = [os.path.join(out_dir, "notes.txt")] + sorted(
        glob.glob(os.path.join(out_dir, "batches", "*.notes.txt")) + glob.glob(os.path.join(out_dir, "batches", "notes.txt")))
    notes, shortened = {}, set()
    for fp in files:
        if os.path.exists(fp):
            for line in read_text(fp).splitlines():
                m = NOTE_LINE_RE.match(line)
                if m:
                    wid = int(m.group(1))
                    notes[wid], cut = short_note(m.group(2))
                    shortened.discard(wid)
                    if cut:
                        shortened.add(wid)
    if not notes:
        return None
    cues = json.load(open(map_path, "r", encoding="utf-8"))["cues"]
    at = {}
    for c in cues:
        wid = c.get("wire_id")
        if wid in notes and wid not in at and c.get("start") is not None:
            at[wid] = (c["start"], max(c["end"], c["start"] + 4.0))

    def ts(v):
        ms = int(round(v * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    base = re.sub(r"\.(srt|ass|ssa|vtt)$", "", out_sub_path, flags=re.I)
    base = re.sub(r"\.ar$", "", base)
    path = base + ".notes.ar.srt"
    rows = sorted((t, wid) for wid, t in at.items())
    dash_pos = (cfg or load_config()).get("dialogue_dash_position", "end")
    with open(path, "w", encoding="utf-8-sig") as f:
        for i, ((s, e), wid) in enumerate(rows, 1):
            # the same RTL anchoring as the translation: mixed Arabic/English notes («… في Age of Ultron.»)
            # keep their end punctuation on the left
            note = anchor_rtl_common(notes[wid], dash_pos)
            f.write(f"{i}\n{ts(s)} --> {ts(e)}\n{{\\an8}}{note if note.startswith(chr(0x200F)) else chr(0x200F) + note}\n\n")
    res = {"file": path, "notes": len(rows), "unknown_ids": sorted(set(notes) - set(at))[:10]}
    if shortened:
        res["shortened_ids"] = sorted(shortened)[:10]
    return res


# ---------------------------------------------------------------- unpack

def validate(cues, trans_by_id, dup_ids):
    problems = []
    seen = set()
    for c in cues:
        wid = c.get("wire_id")
        if not wid or wid in seen:
            continue
        seen.add(wid)
        expected = sorted(int(x) for x in TOKEN_RE.findall(c["tokenized"]))
        if wid not in trans_by_id:
            problems.append({"id": wid, "error": "missing_translation", "source": c["clean_key"]})
            continue
        tr = trans_by_id[wid]
        if not TOKEN_RE.sub("", tr).strip() and c["clean_key"] and not is_credit_line(c["clean_key"]) \
                and not NO_WORDS_RE.match(c["clean_key"]):
            problems.append({"id": wid, "error": "empty_translation", "source": c["clean_key"]})
            continue
        got = sorted(int(x) for x in TOKEN_RE.findall(tr))
        if got != expected:
            problems.append({"id": wid, "error": "tag_tokens_mismatch",
                             "expected": expected, "got": got, "source": c["tokenized"], "translation": tr})
    for wid in dup_ids:
        problems.append({"id": wid, "error": "duplicate_id_in_translation"})
    unknown = sorted(set(trans_by_id) - seen)
    for wid in unknown:
        problems.append({"id": wid, "error": "unknown_id_in_translation"})
    return problems


def unpack_file(wire_translated_path, wire_map_path, out_sub_path, force=False, cfg=None):
    cfg = cfg or load_config()
    map_data = json.load(open(wire_map_path, "r", encoding="utf-8"))
    ext, cues = map_data["ext"], map_data["cues"]

    trans_by_id, dup_ids = {}, []
    for line in read_text(wire_translated_path).splitlines():
        m = WIRE_OUT_RE.match(line.strip())
        if m:
            wid = int(m.group(1))
            if wid in trans_by_id:
                dup_ids.append(wid)
            trans_by_id[wid] = m.group(2).strip()

    problems = validate(cues, trans_by_id, dup_ids)
    bad_ids = {p["id"] for p in problems}
    report_path = os.path.join(os.path.dirname(os.path.abspath(out_sub_path)), "unpack_report.json")
    if problems:
        with open(report_path, "w", encoding="utf-8") as f:
            json.dump(problems, f, ensure_ascii=False, indent=2)
        if not force:
            return {"written": False, "problems": len(problems), "report": report_path,
                    "hint": "Fix these ids in the translated wire file (or rerun with --force)."}

    dash_pos = cfg.get("dialogue_dash_position", "end")

    numerals = cfg.get("numerals")
    INDIC = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")
    WESTERN = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

    def anchor_rtl(text):
        if numerals in ("indic", "western"):  # the translator's numerals; tags stay as they are
            tr = INDIC if numerals == "indic" else WESTERN
            text = "".join(p if p.startswith("{") or p.startswith("<") else p.translate(tr)
                           for p in re.split(r"(\{[^}]*\}|<[^>]*>)", text))
        return anchor_rtl_common(text, dash_pos)

    wrapped = [0]
    max_cpl = int(cfg.get("max_cpl", 40))
    style_sign = {}

    def text_for(c):
        wid = c.get("wire_id") or c.get("folded_into")
        tr = c["tokenized"] if (wid in bad_ids or wid not in trans_by_id) else trans_by_id[wid]
        body = restore_tags(tr, c["tags"])
        # Break long lines automatically (two balanced lines, never after a preposition):
        # the model no longer spends a fix round on CPL / DanglingBreak. Signs keep their layout.
        sign = False
        if ext in (".ass", ".ssa"):
            sname = c.get("style", "")
            if sname not in style_sign:
                style_sign[sname] = is_sign_style(sname, cfg)
            sign = style_sign[sname]
        if not sign and wid in trans_by_id and wid not in bad_ids:
            if ext not in (".ass", ".ssa"):
                body = re.sub(r"</?i>|\{\\i[01]\}", "", body)  # anchor_rtl drops italics anyway
            body, changed = auto_wrap(body, max_cpl)
            wrapped[0] += changed
        return anchor_rtl(body)

    font_report = {"styles_font_replaced": [], "styles_scaled": [], "inline_latin_fn_lines": 0}
    if ext in (".ass", ".ssa"):
        out = []
        style_cols = []
        in_styles = False
        for hline in map_data["ass_header"]:
            hs = hline.strip()
            if hs.startswith("["):
                in_styles = "styles" in hs.lower()
            if in_styles and hline.startswith("Format:") and "Fontname" in hline:
                style_cols = [x.strip() for x in hline.split(":", 1)[1].split(",")]
            elif hline.startswith("Style:") and style_cols:
                vals = [x.strip() for x in hline.split(":", 1)[1].split(",")]
                if len(vals) == len(style_cols):
                    row = dict(zip(style_cols, vals))
                    sname = row.get("Name", "")
                    sign = is_sign_style(sname, cfg)
                    if not ARABIC_FONT_RE.search(row.get("Fontname", "")):
                        row["Fontname"] = cfg["ass_sign_font"] if sign else cfg["ass_dialogue_font"]
                        font_report["styles_font_replaced"].append(sname)
                        # Scale only dialogue whose font we replaced: sign sizes are tied
                        # to their on-screen boxes; already-Arabic fonts are left alone.
                        if not sign:
                            try:
                                fs = float(row.get("Fontsize", "20"))
                                row["Fontsize"] = str(int(round(fs * float(cfg["ass_font_scale"]))))
                                font_report["styles_scaled"].append(sname)
                            except ValueError:
                                pass
                    try:
                        if float(row.get("ScaleX", "100")) < 90:
                            row["ScaleX"] = "100"
                    except ValueError:
                        pass
                    if "Encoding" in row:
                        row["Encoding"] = "1"
                    hline = "Style: " + ",".join(row[c] for c in style_cols)
            out.append(hline)
        for c in cues:
            if "raw_passthrough" in c:
                out.append(c["raw_passthrough"])
                continue
            body = text_for(c)
            if re.search(r"[\u0600-\u06FF]", body) and any(
                    not ARABIC_FONT_RE.search(f) for f in INLINE_FN_RE.findall(body)):
                font_report["inline_latin_fn_lines"] += 1
            out.append(c["prefix"] + body)
        content = "\n".join(out) + "\n"
    elif ext == ".vtt":
        head = map_data["ass_header"] or ["WEBVTT"]
        blocks = list(head)
        for c in cues:
            body = text_for(c).replace("\\N", "\n")
            blocks.append((c["ident"] + "\n" if c.get("ident") else "") + c["time_line"] + "\n" + body)
        content = "\n\n".join(blocks) + "\n"
    else:
        blocks = [f"{i}\n{c['time_line']}\n{text_for(c).replace(chr(92) + 'N', chr(10))}"
                  for i, c in enumerate(cues, 1)]
        content = "\n\n".join(blocks) + "\n"

    with open(out_sub_path, "w", encoding="utf-8" if ext == ".vtt" else "utf-8-sig") as f:
        f.write(content)
    res = {"written": True, "output": out_sub_path, "translated_mapped": len(trans_by_id),
           "auto_wrapped": wrapped[0]}
    if ext in (".ass", ".ssa"):
        res["fonts"] = font_report
        if font_report["inline_latin_fn_lines"]:
            res["fonts"]["note"] = ("Some Arabic lines force a Latin font with inline {\\fn...}; "
                                    "check them in the contact sheet (those signs may show boxes).")
    if problems:
        res.update({"problems": len(problems), "report": report_path,
                    "warning": "Written with --force: problem cues keep their SOURCE text."})
    return res


# ---------------------------------------------------------------- patch (apply fixes by line number)

def _read_fixes(paths):
    """{(cue_no, part or 0): arabic}. Accepts scene_review.csv / any CSV with id[,part],fix columns,
    and text files of «id | arabic» or «id.part | arabic» lines (shorten.answer.txt, fixes.txt).
    A fix that starts with ? is a question, not a fix, and is skipped."""
    import csv as _csv
    out = {}
    for path in paths:
        if not os.path.exists(path):
            continue
        if path.lower().endswith(".csv"):
            with open(path, encoding="utf-8-sig") as fh:
                for r in _csv.DictReader(fh):
                    fx = (r.get("fix") or "").strip()
                    idv = str(r.get("id") or "").strip()
                    if not fx or fx.startswith("?") or not idv.isdigit():
                        continue
                    part = str(r.get("part") or "").strip()
                    out[(int(idv), int(part) if part.isdigit() else 0)] = fx
            continue
        for line in read_text(path).splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "|" not in line:
                continue
            head, tail = line.split("|", 1)
            tail = tail.split("|")[-1].strip()
            m = re.match(r"^\[?(\d+)(?:\.(\d+))?", head.strip())
            if not m or not tail or tail.startswith("?"):
                continue
            out[(int(m.group(1)), int(m.group(2) or 0))] = tail
    return out


def _speaker_segments(cur):
    """Speaker parts of a wire line, numbered as scene_review.dash_parts numbers them on the
    final line: «- A\\N- B», or one line «- A - B» (auto_wrap splits that one later).
    Returns (segments, joiner) so the line can be put back in the same shape."""
    segs = cur.split("\\N")
    if len(segs) == 1:
        m = re.match(r"^((?:⟪\d+⟫)*[\u200e\u200f\s]*-\s*\S.*?)\s+-\s+(\S.*)$", cur)
        if m:
            parts = [m.group(1)] + ["- " + p.strip() for p in re.split(r"\s+-\s+", m.group(2)) if p.strip()]
            return parts, " "
    return segs, "\\N"


def patch(out_dir, fix_paths, out_sub_path=None, cfg=None):
    """Write fixed lines (by subtitle line number) back into the batch files, then finish.
    The model writes only «id | new Arabic» lines; it never edits batch files by hand."""
    state = json.load(open(os.path.join(out_dir, "state.json"), "r", encoding="utf-8"))
    map_data = json.load(open(os.path.join(out_dir, state["wire_map"]), "r", encoding="utf-8"))
    cue_to_wid = {n: c.get("wire_id") or c.get("folded_into")
                  for n, c in numbered_cues(map_data["cues"]) if "raw_passthrough" not in c}
    fixes = _read_fixes(fix_paths)
    by_wid, unknown, not_applied = {}, [], []
    cue_of_wid = {}
    for n, w in cue_to_wid.items():
        cue_of_wid.setdefault(w, n)
    for (cue_no, part), text in sorted(fixes.items()):
        wid = cue_to_wid.get(cue_no)
        if wid is None:
            unknown.append(cue_no)
            continue
        by_wid.setdefault(wid, []).append((part, text.replace("\n", "\\N")))
    applied, files_changed = 0, 0
    tags_restored, unchanged = 0, 0
    for b in state["batches"]:
        path = os.path.join(out_dir, b["out"])
        if not os.path.exists(path):
            continue
        lines = read_text(path).splitlines()
        changed = False
        for i, line in enumerate(lines):
            m = WIRE_OUT_RE.match(line.strip())
            if not m or int(m.group(1)) not in by_wid:
                continue
            wid = int(m.group(1))
            prefix = line.strip()[:line.strip().index("]") + 1]
            cur = m.group(2).strip()
            for part, text in by_wid.pop(wid):
                if part and "\\N" not in text:  # a fix with \N is the whole line
                    segs, joiner = _speaker_segments(cur)
                    if part > len(segs) or (part > 1 and len(segs) == 1):
                        not_applied.append(f"{cue_of_wid.get(wid, wid)}.{part}")
                        continue
                    dash = re.match(r"^[\u200e\u200f\s]*-\s*", segs[part - 1])
                    if dash and not text.lstrip("\u200e\u200f ").startswith("-"):
                        text = "- " + text
                    segs[part - 1] = text
                    new = joiner.join(segs)
                else:
                    new = text
                if new == cur:
                    unchanged += 1
                    continue
                cur = new
                applied += 1
            if cur == m.group(2).strip():
                continue
            # A shortened or fixed line often drops the ⟪n⟫ tag marks: put them back (leading
            # marks at the start, the rest at the end) instead of failing the whole finish.
            want = TOKEN_RE.findall(m.group(2))
            if want and not TOKEN_RE.findall(cur):
                lead = re.match(r"^\s*((?:⟪\d+⟫)*)", m.group(2)).group(1)
                rest = "".join(f"⟪{t}⟫" for t in want if f"⟪{t}⟫" not in lead)
                cur = lead + cur.strip() + rest
                tags_restored += 1
            lines[i] = f"{prefix} {cur}"
            changed = True
        if changed:
            shutil.copyfile(path, path + ".bak")
            with open(path, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")
            files_changed += 1
    res = {"fixes_read": len(fixes), "applied": applied, "batch_files_changed": files_changed}
    if tags_restored:
        res["tag_marks_restored"] = tags_restored
    if unknown:
        res["unknown_line_numbers"] = unknown
    if by_wid:
        res["not_found_in_batches"] = sorted(by_wid)
    if unchanged:
        res["unchanged"] = unchanged  # the fix was the line's current text
    if not_applied:
        res["parts_not_found"] = not_applied  # «id.2» on a line without a second speaker
    if out_sub_path:
        res["finish"] = finish(out_dir, out_sub_path, False, cfg)
    return res


def main():
    ap = argparse.ArgumentParser(description="AMS Wire Packer & Unpacker")
    ap.add_argument("--config", help="ams_config.json (limits)")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_pack = sub.add_parser("pack")
    p_pack.add_argument("subtitle", help="Input .srt / .vtt / .ass")
    p_pack.add_argument("--out-dir", default="./wire_work")
    p_pack.add_argument("--cps", type=float, help="Target CPS for [max:N] budget (default from config)")
    p_pack.add_argument("--scene-gap", type=float)
    p_pack.add_argument("--dossier", help="characters_dossier.json for scene cards")
    p_pack.add_argument("--batch-size", type=int, default=150, help="Max wire lines per batch (whole scenes)")
    p_pack.add_argument("--genres", nargs="*", default=[],
                        help="extra genre packs (references/genres), e.g. sports; metadata.json adds the rest")
    p_pack.add_argument("--style", help="folder with style_profile.json/style_terms.json from style_learner.py "
                        "(default: the source's folder, if they are there)")
    p_pack.add_argument("--oracle", nargs="+", help="helper subtitle(s) in es/pt/ru/uk/pl/ja (language detected): shown "
                        "under lines where they reveal gender/number, as read-only ~ES:/~RU:/~PL: lines")
    p_pack.add_argument("--context-lines", type=int, default=20,
                        help="Lines of the previous batch repeated read-only at the top of each batch (0 = none)")
    p_pack.add_argument("--ignore-sync-gate", action="store_true",
                        help="Pack even if the sync gate failed or a synced copy exists (user's decision)")
    p_pack.add_argument("--force-new", action="store_true",
                        help="Source changed: archive old work into _old_<time>/ and start over")

    p_status = sub.add_parser("status", help="Progress of one work folder, or of every episode in a season folder")
    p_status.add_argument("folder")

    p_finish = sub.add_parser("finish", help="Merge all translated batches and unpack")
    p_finish.add_argument("folder")
    p_finish.add_argument("out_subtitle")
    p_finish.add_argument("--force", action="store_true", help="Write even with missing batches/lines")

    p_patch = sub.add_parser("patch", help="Apply «id | Arabic» fixes (or scene_review.csv) by line number, then finish")
    p_patch.add_argument("folder")
    p_patch.add_argument("fixes", nargs="+", help="fix files: scene_review.csv, shorten.answer.txt, fixes.txt")
    p_patch.add_argument("--out", help="Arabic subtitle to write after patching (runs finish)")

    p_unpack = sub.add_parser("unpack")
    p_unpack.add_argument("wire_translated", help="Translated wire text file")
    p_unpack.add_argument("wire_map", help="Path to wire_map.json")
    p_unpack.add_argument("out_subtitle", help="Output Arabic .srt or .ass")
    p_unpack.add_argument("--force", action="store_true", help="Write even if validation fails")

    args = ap.parse_args()
    cfg = load_config(args.config)
    if args.cmd == "pack":
        res = pack_file(args.subtitle, args.out_dir,
                        args.cps or cfg["target_cps"], args.scene_gap or cfg["scene_gap"],
                        cfg["fold_gap"], args.dossier, args.batch_size, args.force_new, args.ignore_sync_gate,
                        args.context_lines, args.genres, args.oracle, args.style)
    elif args.cmd == "status":
        res = status(args.folder)
    elif args.cmd == "finish":
        res = finish(args.folder, args.out_subtitle, args.force, cfg)
    elif args.cmd == "patch":
        res = patch(args.folder, args.fixes, args.out, cfg)
    else:
        res = unpack_file(args.wire_translated, args.wire_map, args.out_subtitle, args.force, cfg)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    if args.cmd == "patch" and args.out and not res["finish"].get("written"):
        sys.exit(2)
    if (args.cmd in ("unpack", "finish") and not res.get("written")) or res.get("error"):
        sys.exit(2)


if __name__ == "__main__":
    main()
