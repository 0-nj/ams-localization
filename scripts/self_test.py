#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS self-test — run after installing the skill, and after any change to its scripts.

    python scripts/self_test.py            # human-readable report
    python scripts/self_test.py --json     # machine-readable (for an AI assistant)

Part A — environment: Python, ams_config.json, external tools (ffmpeg + libass, ffprobe, sync
engines), API keys (only reports set/missing, never prints a key).
Part B — functional tests on small synthetic subtitles written for this test (no third-party
text): packing/unpacking with tags, resume, RTL anchoring and dash position, the QA linter,
gender/number checks against a Spanish oracle, oracle drift alignment, rtl_fix, the sync sanity
check and (if ffmpeg+libass exist) the contact-sheet renderer.

Exit code 0 = everything required works (optional tools may be SKIP), 1 = something FAILED.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

RESULTS = []


def record(status, name, detail="", fix=""):
    RESULTS.append({"status": status, "test": name, "detail": detail, **({"fix": fix} if fix else {})})


def check(name, fn, fix=""):
    try:
        ok, detail = fn()
        record("PASS" if ok else "FAIL", name, detail, "" if ok else fix)
    except Exception as e:
        record("FAIL", name, f"{type(e).__name__}: {e}", fix or traceback.format_exc(limit=2))


def write(path, text):
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def srt(cues):
    """cues: [(start_s, end_s, text_with_\\n)]"""
    def t(v):
        return "%02d:%02d:%02d,%03d" % (v // 3600, v % 3600 // 60, int(v % 60), round((v % 1) * 1000))
    return "\n\n".join(f"{i}\n{t(a)} --> {t(b)}\n{x}" for i, (a, b, x) in enumerate(cues, 1)) + "\n"


# ------------------------------------------------------------------ Part A

def part_a():
    from ams_common import find_tool, load_api_keys, load_config
    v = sys.version_info
    record("PASS" if v >= (3, 8) else "FAIL", "python", f"{v.major}.{v.minor}.{v.micro}",
           "" if v >= (3, 8) else "Install Python 3.8 or newer.")
    cfg = load_config()
    record("PASS", "config", f"{cfg.get('_config_path', 'built-in defaults')} | dash={cfg['dialogue_dash_position']} "
           f"| max_cpl={cfg['max_cpl']} | max_cps={cfg['max_cps']}")

    ff = find_tool("ffmpeg", cfg)
    if ff:
        out = subprocess.run([ff, "-hide_banner", "-filters"], capture_output=True, text=True,
                             encoding="utf-8", errors="replace").stdout
        has_ass = " subtitles " in out
        record("PASS" if has_ass else "FAIL", "ffmpeg + libass", ff if has_ass else f"{ff} (no 'subtitles' filter)",
               "" if has_ass else "Use an ffmpeg build with libass (e.g. gyan.dev 'full' build on Windows).")
    else:
        record("FAIL", "ffmpeg + libass", "not found",
               "Install ffmpeg (with libass), put it on PATH or in the skill's bin/ folder, "
               "or set ams_config.json tools.ffmpeg. Needed for the contact sheet and track extraction.")
    fp = find_tool("ffprobe", cfg)
    record("PASS" if fp else "FAIL", "ffprobe", fp or "not found",
           "" if fp else "Comes with ffmpeg; set ams_config.json tools.ffprobe if it is elsewhere.")

    engines = {e: find_tool(e, cfg) for e in ("lapse", "ffsubsync", "alass", "autosubsync")}
    found = {e: p for e, p in engines.items() if p}
    record("PASS" if found else "SKIP", "sync engines",
           ", ".join(f"{e}={p}" for e, p in found.items()) or "none found",
           "" if found else "Optional but recommended: install lapse (best in tests) or `pip install ffsubsync`, "
                            "then rerun. Without an engine the pre-translation sync gate cannot run.")

    keys = load_api_keys(cfg)
    have = {s: bool(any(v for v in (keys.get(s) or {}).values())) for s in ("subdl", "subsource", "tmdb")}
    record("PASS" if any(have.values()) else "SKIP", "API keys",
           " | ".join(f"{s}: {'set' if h else 'missing'}" for s, h in have.items()) + f" (file: {keys.get('_file')})",
           "" if all(have.values()) else "Optional: create the file named by ams_config.json api_keys_file "
                                         "(see api_keys.example.json) or set SUBDL_API_KEY / SUBSOURCE_API_KEY / "
                                         "TMDB_API_KEY. Without them, fetching subtitles/metadata is manual.")
    return cfg, ff


# ------------------------------------------------------------------ Part B fixtures

EN = [
    (1.0, 3.0, "Are you ready, Sara?"),
    (3.5, 5.5, "I'm so tired."),
    (6.0, 8.0, "You two, come here."),
    (8.5, 10.5, "I don't think we have a choice."),
    (11.0, 13.0, "- Who is it?\n- Just a friend."),
    (13.5, 16.0, "Oh no! I forgot the keys."),
]
ES = [
    (1.0, 3.0, "¿Estás lista, Sara?"),
    (3.5, 5.5, "Estoy muy cansada."),
    (6.0, 8.0, "Vosotros dos, venid aquí."),
    (8.5, 10.5, "No creo que tengamos opción."),
    (11.0, 13.0, "- ¿Quién es?\n- Un amigo."),
    (13.5, 16.0, "¡Ay, no! Olvidé las llaves."),
]
AR_GOOD = [
    (1.0, 3.0, "هل أنتِ مستعدة يا سارة؟"),
    (3.5, 5.5, "أنا متعبة جداً"),
    (6.0, 8.0, "تعاليا أنتما إلى هنا"),
    (8.5, 10.5, "لا أظن أن أمامنا خياراً"),
    (11.0, 13.0, "- من هناك؟\n- مجرد صديق"),
    (13.5, 16.0, "يا إلهي! نسيتُ المفاتيح"),
]
AR_BAD = [  # one planted error per line
    (1.0, 3.0, "هل أنتَ مستعد يا سارة؟"),          # addressee gender (estás lista)
    (3.5, 5.5, "أنا متعب جداً"),                    # speaker gender (estoy cansada)
    (6.0, 8.0, "تعالوا كلكم إلى هنا عشان نبدأ"),     # dual lost + dialect
    (8.5, 10.5, "أظن أن أمامنا خياراً."),            # negation dropped + trailing period
    (11.0, 13.0, "- من هناك?\n- مجرد صديق"),          # Latin ?
    (13.5, 16.0, "يا إلهي! نسيتُ المفاتيح في\nالسيارة"),  # dangling break after في
]


def part_b(cfg, ffmpeg):
    tmp = tempfile.mkdtemp(prefix="ams_selftest_")
    p = lambda n: os.path.join(tmp, n)  # noqa: E731
    from ams_common import anchor_rtl
    anchored = lambda cues: [(a, b, anchor_rtl(x.replace("\n", "\\N"), "start").replace("\\N", "\n"))  # noqa: E731
                             for a, b, x in cues]
    en, es = write(p("en.srt"), srt(EN)), write(p("es.srt"), srt(ES))
    ar_good, ar_bad = write(p("ar_good.srt"), srt(anchored(AR_GOOD))), write(p("ar_bad.srt"), srt(anchored(AR_BAD)))
    none_prefs = p("no_prefs.json")
    qcfg = dict(cfg, allow_dialect=False)

    # 1) parsing
    def t_parse():
        from ams_common import parse_subtitle
        vtt = write(p("x.vtt"), "WEBVTT\n\n00:01.000 --> 00:02.000\n<v Sara>Hi</v>\n")
        ass = write(p("x.ass"), "[Script Info]\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
                                "MarginV, Effect, Text\nDialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,{\\i1}Hi{\\i0}\n"
                                "Dialogue: 0,0:00:02.00,0:00:02.04,Sign,,0,0,0,,{\\pos(10,10)}EXIT\n")
        a, b, c = parse_subtitle(en), parse_subtitle(vtt), parse_subtitle(ass)
        ok = len(a) == 6 and len(b) == 1 and len(c) == 2 and c[1]["is_sign"] and not c[0]["is_sign"]
        return ok, f"srt={len(a)} vtt={len(b)} ass={len(c)} (sign detected={c[1]['is_sign']})"
    check("parse .srt/.vtt/.ass", t_parse)

    # 2) pack -> translate -> finish (tags kept, RLM, dash position), resume status
    def t_roundtrip():
        import wire_packer as wp
        from ams_common import TAG_RE
        src = write(p("tags.en.srt"), srt([(1, 3, "<i>Hello</i> there"), (3.5, 5, "- Who?\n- Me!")]))
        out = p("w")
        r = wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False)
        st0 = wp.refresh_state(out)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] ⟪1⟫مرحباً⟪2⟫ هناك\n")
        st1 = wp.refresh_state(out)
        bad = wp.finish(out, p("tags.ar.srt"), False, cfg)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] ⟪1⟫مرحباً⟪2⟫ هناك\n[2] - من؟\\N- أنا!\n")
        good = wp.finish(out, p("tags.ar.srt"), False, cfg)
        txt = open(p("tags.ar.srt"), encoding="utf-8-sig").read()
        dash_end = cfg["dialogue_dash_position"] == "end"
        dash_ok = ("أنا! -" in txt) if dash_end else ("- أنا!" in txt)
        ok = (r.get("batches") == 1 and st0["pending"] == 1 and st1["partial"] == 1 and not bad.get("written")
              and good.get("written") and "‏" in txt and dash_ok and "<i>" not in TAG_RE.sub("", txt))
        return ok, (f"pending->partial->refuse->finish ok, RLM={'yes' if chr(0x200f) in txt else 'no'}, "
                    f"dash at {'end' if dash_end else 'start'}={'yes' if dash_ok else 'NO'}")
    check("pack / resume / finish", t_roundtrip, "wire_packer.py is broken; reinstall the skill files.")

    # 2b) automatic line breaks, one-line two-speaker split, patch by line number, and the
    #     form-only flags kept out of scene review (cost savers)
    def t_wrap_patch():
        import wire_packer as wp
        from ams_common import auto_wrap, reasons_are_mechanical
        long_ok = auto_wrap("أخذ واحدةً من هذه المناديل البيضاء وسكيناً...", 40)[0].count("\\N") == 1
        no_dangle = not re.search(r"(?:منذ|في|من)\\N", auto_wrap("وظل يضايق صديقي العزيز تري منذ لحظة دخولنا من الباب الأمامي", 40)[0])
        two = auto_wrap("- رمية موفقة - بيبولز، انزل!", 40)[0] == "- رمية موفقة\\N- بيبولز، انزل!"
        short_kept = auto_wrap("حسناً", 40) == ("حسناً", False)
        mech = reasons_are_mechanical("CPL>40, CPS=19.4>19.0") and not reasons_are_mechanical(
            "CPS=20>19, OracleNumber(x)") and not reasons_are_mechanical("LostQuestionMark")
        src = write(p("pt.en.srt"), srt([(1, 3, "<i>Hello there.</i>"), (3.5, 6, "- Who?\n- Me!")]))
        out = p("pw")
        wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] ⟪1⟫مرحباً هناك⟪2⟫\n[2] - من؟\\N- أنا!\n")
        fx = write(p("fixes.txt"), "# comment\n1 | أهلاً بك\n2.2 | لستُ أنا!\n77 | x\n")
        r = wp.patch(out, [fx], p("pt.ar.srt"), cfg)
        txt = open(p("pt.ar.srt"), encoding="utf-8-sig").read()
        patched = r["applied"] == 2 and r.get("tag_marks_restored") == 1 and r["finish"].get("written") and r.get("unknown_line_numbers") == [77] and "أهلاً بك" in txt \
            and "لستُ أنا!" in txt and "من؟" in txt
        ok = long_ok and no_dangle and two and short_kept and mech and patched
        return ok, (f"wrap={long_ok} no_dangling={no_dangle} two_speakers={two} short_kept={short_kept} "
                    f"form_only={mech} patch={patched}")
    check("auto line breaks / patch / form-only flags", t_wrap_patch)

    # 2c) translator style: names learned from a human episode whose English uses OTHER names
    #     (EN «Uzon» -> AR «غوجو»), ordinary capitalized words kept out of glossary.json
    def t_style():
        import style_learner as sl
        en_lines, ar_lines, t = [], [], 0.0
        script = [
            ("Uzon soldiers are coming, Jeemon.", "جنود غوجو قادمون يا سيموني"),
            ("Shut up. Go away.", "اخرس، ارحل"),
            ("The Empire will fall to Uzon.", "ستسقط الإمبراطورية بيد غوجو"),
            ("Jeemon, take care of yourself.", "اعتني بنفسكِ يا سيموني"),
            ("What?", "ماذا؟"),
            ("Uzon is too strong, Jeemon.", "غوجو قوية جداً يا سيموني"),
            ("What?", "ماذا؟"),
            ("We fight for the Empire.", "نقاتل من أجل الإمبراطورية"),
        ]
        for en, ar in script:
            en_lines.append((t, t + 2.0, en))
            ar_lines.append((t, t + 2.0, ar))
            t += 3.0
        e = write(p("st.en.srt"), srt(en_lines))
        a = write(p("st.ar.srt"), srt(ar_lines))
        prof = sl.learn([(a, e)], None, cfg)
        names = prof["names"]
        ok_names = names.get("Uzon", {}).get("ar") == "غوجو" and names.get("Jeemon", {}).get("ar") == "سيموني"
        g = p("st_glossary.json")
        added = sl.merge_glossary(g, prof)
        no_common = "Empire" not in added and "Shut" not in names
        phr = prof["phrases"].get("what?", {}).get("ar") == "ماذا؟"
        terms = sl.style_terms(prof)
        ok = ok_names and no_common and phr and "Uzon" in terms
        return ok, f"names={ok_names} common_words_kept_out={no_common} phrase={phr} added={added}"
    check("translator style learner", t_style)

    # 2d) helper subtitles in other languages: Russian/Polish show «you» gender as ~RU:/~PL: hints,
    #     only on lines where they reveal it; only es/pt feed the automatic cross-check
    def t_helpers():
        import wire_packer as wp
        from ams_common import QA_ORACLE_LANGS, oracle_groups
        rows = [("I bet you didn't know that.", "Спорим, ты не знала об этом, правда?", "Założę się, że nie wiedziałaś o tym."),
                ("Good morning to everyone here.", "Доброе утро всем, кто здесь сегодня.", "Dzień dobry wszystkim tutaj obecnym."),
                ("Where is the car right now?", "Где сейчас находится машина, скажи?", "Gdzie jest teraz samochód, powiedz?"),
                ("Sit down, both of you.", "Садитесь оба, прямо сейчас, пожалуйста.", "Siadajcie obaj, natychmiast, proszę."),
                ("The weather is nice today.", "Сегодня хорошая погода на улице.", "Dzisiaj jest ładna pogoda na dworze."),
                ("Did you do it yourself?", "Ты сделал это сам, без помощи?", "Zrobiłeś to sam, bez pomocy?")] * 2
        en, ru, pl = [], [], []
        for i, (e, r, q) in enumerate(rows):
            t = i * 4.0
            en.append((t, t + 3, e)); ru.append((t + 0.1, t + 3.1, r)); pl.append((t, t + 3, q))
        src = write(p("hl.en.srt"), srt(en))
        fr, fp = write(p("hl.ru.srt"), srt(ru)), write(p("hl.pl.srt"), srt(pl))
        langs = [g[0] for g in oracle_groups([fr, fp], cfg)]
        out = p("hl_work")
        r = wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False, oracle_paths=[fr, fp])
        b = open(os.path.join(out, "batches", "batch_001.txt"), encoding="utf-8").read()
        first = b.split("[2|")[0]
        neutral = b.split("[5|")[1].split("[6|")[0] if "[5|" in b else ""
        ok_langs = langs == ["pl", "ru"] and not set(langs) & set(QA_ORACLE_LANGS)
        ok_hint = "~PL: Założę" in first and "~RU" not in first and "~" not in neutral  # one helper per line
        ok = ok_langs and ok_hint
        return ok, f"langs={langs} hints_on_gendered={ok_hint} info={r.get('oracle_hints')}"
    check("helper subtitles ru/pl as hints", t_helpers)

    # 2e) a helper from another release (timing does not match) is re-timed onto the English with
    #     alass, subtitle to subtitle (no video). A stand-in «alass» is used so the test runs anywhere.
    def t_resync():
        import ams_common as ac
        en = [(i * 4.0, i * 4.0 + 3, f"Line number {i} here.") for i in range(40)]
        es = [((i * 7.3) % 150 + 500, (i * 7.3) % 150 + 502, f"Línea número {i} aquí, gracias.") for i in range(40)]
        src, hp = write(p("rs.en.srt"), srt(en)), write(p("rs.es.srt"), srt(es))
        tool = write(p("fake_alass.py"), "import sys,re\nR=r'\\d+:\\d+:\\d+,\\d+ --> \\d+:\\d+:\\d+,\\d+'\n"
                     "ref=open(sys.argv[1],encoding='utf-8-sig').read()\noth=open(sys.argv[2],encoding='utf-8-sig').read()\n"
                     "it=iter(re.findall(R,ref))\nopen(sys.argv[3],'w',encoding='utf-8').write(re.sub(R,lambda m: next(it),oth))\n")
        ac.ALASS_CMD = [sys.executable, tool]
        try:
            before = ac.align_to([c for c in ac.parse_subtitle(src, cfg) if c["text"]],
                                 [c for c in ac.parse_subtitle(hp, cfg) if c["text"]])[1]["usable"]
            groups = ac.oracle_groups([hp], cfg, primary=src)
        finally:
            ac.ALASS_CMD = None
        used = groups[0][1][0] if groups else ""
        ok = (not before) and used.endswith(".alass.srt")
        return ok, f"unaligned_before={not before} used={os.path.basename(used)}"
    check("helper re-timed with alass (no video)", t_resync)

    # 2f) source language quality: broken machine-translated English is caught before translating,
    #     ordinary native lines are not
    def t_broken_en():
        from subtitle_quality_audit import language_quality
        good = ["Where were you last night?", "I'm not going back there.", "All you have to do is get in the car.",
                "Be ready at six.", "Okay, let's go.", "She said she'd call.", "To your health!"] * 10
        bad = ["They will fight finally, I wait it for long time.", "Head cannon is prepare.",
               "Union Fleet of South Five Countrys get together.", "Radar itjust can differentiate.",
               "Starboard were gotten shot.", "To check our situation."] + good[:30]
        cue = lambda xs: [(i, i + 1, t) for i, t in enumerate(xs)]
        pg, ig, _ = language_quality(cue(good))
        pb, ib, sb = language_quality(cue(bad))
        ok = pg == 0 and pb >= 35 and sb["broken_english_lines"] == 6
        return ok, f"good_penalty={pg} bad_penalty={pb} bad_lines={sb['broken_english_lines']}"
    check("broken English source detected", t_broken_en)

    # 2g) translating FROM Spanish: the source itself is the gender reference, negation/question
    #     are checked in Spanish, English-only checks stay quiet
    def t_spanish_source():
        import arabic_post_qa as pq
        es_rows = ["¿Estás lista para salir?", "No quiero ir contigo.", "Gracias por todo, amigo.",
                   "¿Dónde está el coche?", "Ella dijo que vendría mañana.", "Vamos, que es tarde."] * 3
        ar_ok = ["هل أنتِ جاهزة للخروج؟", "لا أريد الذهاب معك.", "شكراً على كل شيء يا صديقي.",
                 "أين السيارة؟", "قالت إنها ستأتي غداً.", "هيا، فقد تأخر الوقت."] * 3
        ar_bad = list(ar_ok)
        ar_bad[0] = "هل أنتَ جاهز للخروج؟"   # gender: Spanish «lista» = a woman
        ar_bad[1] = "أريد الذهاب معك."         # negation dropped
        ar_bad[3] = "أين السيارة."              # question lost
        tl = [(i * 3.0, i * 3.0 + 2.5) for i in range(len(es_rows))]
        src = write(p("sp.es.srt"), srt([(a, b, t) for (a, b), t in zip(tl, es_rows)]))
        good = write(p("sp_ok.ar.srt"), srt([(a, b, t) for (a, b), t in zip(tl, ar_ok)]))
        bad = write(p("sp_bad.ar.srt"), srt([(a, b, t) for (a, b), t in zip(tl, ar_bad)]))
        rg = pq.lint_arabic(good, src, cfg=cfg)
        rb = pq.lint_arabic(bad, src, cfg=cfg)
        sg, sb = rg["stats"], rb["stats"]
        keys = ("negation_mismatch", "lost_question", "oracle_gender")
        quiet = not any(sg.get(k) for k in keys)
        caught = all(sb.get(k) for k in keys)
        ok = rb.get("source_lang") == "es" and quiet and caught
        return ok, f"lang={rb.get('source_lang')} good={[sg.get(k) for k in keys]} bad={[sb.get(k) for k in keys]}"
    check("Spanish source: checks in Spanish", t_spanish_source)

    # 2h) translating FROM Japanese: English helper shown only where it names who is spoken about/to
    def t_japanese_source():
        import wire_packer as wp
        ja = ["（ライ）行くぞ！", "彼女はどこにいるの？", "わかった、すぐ戻る。", "二人とも、座って。"] * 4
        en = ["Let's go!", "Where is she?", "Got it, I'll be right back.", "Sit down, both of you."] * 4
        tl = [(i * 3.0, i * 3.0 + 2.5) for i in range(len(ja))]
        src = write(p("jp.ja.srt"), srt([(a, b, t) for (a, b), t in zip(tl, ja)]))
        hel = write(p("jp.en.srt"), srt([(a, b, t) for (a, b), t in zip(tl, en)]))
        out = p("jp_work")
        r = wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False, oracle_paths=[hel])
        b = open(os.path.join(out, "batches", "batch_001.txt"), encoding="utf-8").read()
        first = b.split("[2|")[0]
        ok = r.get("source_lang") == "ja" and "~EN: Where is she?" in b and "~EN" not in first
        return ok, f"lang={r.get('source_lang')} hints={r.get('oracle_hints')}"
    check("Japanese source: English helper hints", t_japanese_source)

    # 2i) one-command setup: doctor names what is missing; prepare runs everything before translating
    def t_prepare():
        rows = [(i * 3.0, i * 3.0 + 2.5, f"Line {i}, where are you going?") for i in range(30)]
        os.makedirs(p("prep"), exist_ok=True)
        src = write(os.path.join(p("prep"), "ep.en.srt"), srt(rows))
        r = subprocess.run([sys.executable, os.path.join(HERE, "ams_run.py"), "prepare", src],
                           capture_output=True, text=True, encoding="utf-8")
        d = subprocess.run([sys.executable, os.path.join(HERE, "ams_run.py"), "doctor"],
                           capture_output=True, text=True, encoding="utf-8")
        try:
            out, doc = json.loads(r.stdout), json.loads(d.stdout)
        except Exception:
            return False, (r.stdout + r.stderr + d.stderr)[-300:]
        ok = out.get("batches") == 1 and out.get("source_lang") == "en" and "ready" in doc
        return ok, f"batches={out.get('batches')} lang={out.get('source_lang')} doctor_keys={list(doc)[:2]}"
    check("prepare + doctor", t_prepare)

    # 2j) translator style: a full name written as two words is kept whole, a woman is marked as
    #     such from the translator's Arabic, and the work's title line is learned as a whole
    def t_style_names():
        import style_learner as sl
        names = {"Loeray": {"ar": "راي", "alt": ["ريوغا"], "kind": "name", "confidence": "confirmed"},
                 "Jenzo": {"ar": "دوكوغانريو", "alt": [], "kind": "name", "confidence": "confirmed"},
                 "Uzon": {"ar": "غوجو", "alt": [], "kind": "name", "confidence": "confirmed"}}
        ar = ["أنا ريوغا راي", "قلتَ ريوغا راي، صحيح؟", "يقودهم ريوغا راي", "تقود دوكوغانريو الهجوم على غوجو",
              "أنا الإمبراطورة دوكوغانريو، حاكمة تشي", "حدقت دوكوغانريو بي", "أرضنا التي هاجمتها غوجو",
              "تحركت غوجو"]
        sl.join_split_names(names, ar)
        sl.name_gender(names, ar)
        pairs = [(("Legend Of Galaxy Warring States Heroes", "في الحلقة المقبلة من دول المجرة المتحاربة - هزيم الرعد", 0, 1), 0),
                 (("Next Legend Of Galaxy Warring States Heroes", "في الحلقة المقبلة من دول المجرة المتحاربة - هزيم الرعد:", 0, 1), 1)]
        titles = sl.learn_titles(pairs)
        ok = (names["Loeray"]["ar"] == "ريوغا راي" and names["Jenzo"].get("gender") == "F"
              and not names["Uzon"].get("gender") and list(titles.values())[0]["ar"] == "دول المجرة المتحاربة - هزيم الرعد")
        return ok, f"loeray={names['Loeray']['ar']} jenzo={names['Jenzo'].get('gender')} uzon={names['Uzon'].get('gender')} titles={titles}"
    check("style: full names, gender, title", t_style_names)

    # 2k) after translating: a known woman written as a man next to her name, and the same person
    #     addressed in the plural then the feminine, are flagged; correct lines are not
    def t_char_gender():
        import arabic_post_qa as pq
        os.makedirs(p("cg"), exist_ok=True)
        dos = write(os.path.join(p("cg"), "characters_dossier.json"), json.dumps({"characters": [
            {"name": "Jenzo", "ar": "دوكوغانريو", "gender": "FEMININE", "aliases": []},
            {"name": "Loeray", "ar": "ريوغا راي", "gender": "MASCULINE", "aliases": []}]}, ensure_ascii=False))
        en = ["Jenzo dispatched battleship this time.", "which one-eyed Jenzo lead.", "You are really grisly, Jenzo.",
              "Loeray leads the division.", "I can't thank you enough for being here.", "No, ma'am. The DA could make you testify."]
        bad = ["أرسل دوكوغانريو بوارج حربية هذه المرة", "التي يقودها دوكوغانريو الأعور", "أنت حقاً مرعب يا دوكوغانريو",
               "يقود ريوغا راي الكتيبة", "لا أستطيع شكركم بما يكفي على وجودكم هنا", "كلا سيدتي، قد يجبركِ المدعي العام على الشهادة"]
        good = ["أرسلت دوكوغانريو بوارج حربية هذه المرة", "التي تقودها دوكوغانريو العوراء", "أنتِ مرعبة حقاً يا دوكوغانريو",
                "يقود ريوغا راي الكتيبة", "لا أستطيع شكركِ بما يكفي على وجودكِ هنا", "كلا سيدتي، قد يجبركِ المدعي العام على الشهادة"]
        tl = [(i * 3.0, i * 3.0 + 2.5) for i in range(len(en))]
        src = write(os.path.join(p("cg"), "en.srt"), srt([(a, b, t) for (a, b), t in zip(tl, en)]))
        fb = write(os.path.join(p("cg"), "bad.ar.srt"), srt([(a, b, t) for (a, b), t in zip(tl, bad)]))
        fg = write(os.path.join(p("cg"), "good.ar.srt"), srt([(a, b, t) for (a, b), t in zip(tl, good)]))
        rb = pq.lint_arabic(fb, src, cfg=cfg, dossier_path=dos)["stats"]
        rg = pq.lint_arabic(fg, src, cfg=cfg, dossier_path=dos)["stats"]
        ok = rb["char_gender"] == 4 and rb["addressee_switch"] == 1 and rg["char_gender"] == 0 and rg["addressee_switch"] == 0
        return ok, f"bad: char={rb['char_gender']} switch={rb['addressee_switch']}; good: char={rg['char_gender']} switch={rg['addressee_switch']}"
    check("character gender + addressee switch", t_char_gender)

    # 2l) an English SDH helper names the speakers of the source lines («MAGGIE: ...» -> |spk:Maggie)
    def t_sdh():
        import wire_packer as wp
        os.makedirs(p("sdh"), exist_ok=True)
        rows = [f"Line {i}, I bet you didn't know that one." for i in range(24)]
        tl = [(i * 3.0, i * 3.0 + 2.5) for i in range(len(rows))]
        src = write(os.path.join(p("sdh"), "src.en.srt"), srt([(a, b, t) for (a, b), t in zip(tl, rows)]))
        lab = [("MAGGIE: " if i % 2 == 0 else "[door slams] ") + t for i, t in enumerate(rows)]
        hel = write(os.path.join(p("sdh"), "sdh.en.srt"), srt([(a + 0.05, b + 0.05, t) for (a, b), t in zip(tl, lab)]))
        out = os.path.join(p("sdh"), "work")
        r = wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False, oracle_paths=[hel])
        b = open(os.path.join(out, "batches", "batch_001.txt"), encoding="utf-8").read()
        ok = r.get("speakers_from_sdh") == 12 and "|spk:Maggie]" in b and "Door" not in b
        return ok, f"speakers={r.get('speakers_from_sdh')}"
    check("SDH speaker labels", t_sdh)

    # 2m) season mode: names settled in the previous episode carry into the next (nothing overwritten)
    def t_carry():
        import ams_run as ar
        a, b = p("ep1"), p("ep2")
        os.makedirs(a, exist_ok=True), os.makedirs(b, exist_ok=True)
        write(os.path.join(a, "glossary.json"), json.dumps({"Zee": ["تشي"], "Loe": ["هزيم"]}, ensure_ascii=False))
        write(os.path.join(b, "glossary.json"), json.dumps({"Loe": ["هزيم الرعد"]}, ensure_ascii=False))
        write(os.path.join(a, "characters_dossier.json"), json.dumps({"characters": [
            {"name": "Jenzo", "ar": "دوكوغانريو", "gender": "FEMININE"}]}, ensure_ascii=False))
        done = ar.carry_over(a, b)
        g = json.load(open(os.path.join(b, "glossary.json"), encoding="utf-8"))
        d = json.load(open(os.path.join(b, "characters_dossier.json"), encoding="utf-8"))
        ok = g == {"Loe": ["هزيم الرعد"], "Zee": ["تشي"]} and d["characters"][0]["gender"] == "FEMININE"
        return ok, f"{done}"
    check("season carry-over", t_carry)

    # 2n) cast genders: AniList's own field, else its description, else MAL's (a voice actor is no
    #     evidence: men voice girls in VR / disguise stories)
    #     character page (offline: the two sites are replaced by canned answers)
    def t_meta_gender():
        import metadata_fetcher as mf
        old_q, old_j = mf.anilist_query, mf.jikan_get
        def fake_q(query, variables):
            if "Page(" in query:
                return {"Page": {"media": [{"id": 1, "title": {"romaji": "Rai"}, "format": "OVA",
                                            "seasonYear": 1994, "episodes": 26}]}}
            return {"Media": {"id": 1, "title": {"romaji": "Rai"}, "genres": [], "characters": {
                "pageInfo": {"hasNextPage": False}, "edges": [
                    {"role": "MAIN", "node": {"name": {"full": "Rai Ryuga"}, "gender": "Male"}, "voiceActors": []},
                    {"role": "MAIN", "node": {"name": {"full": "Date Masamune"}, "gender": None,
                                              "description": "The one-eyed empress of Zee. She leads her fleet."},
                     "voiceActors": [{"gender": "Female"}]},
                    {"role": "SUPPORTING", "node": {"name": {"full": "Hiki Danjo"}, "gender": None, "description": ""},
                     "voiceActors": [{"gender": "Male"}]},
                    {"role": "SUPPORTING", "node": {"name": {"full": "Rouha"}, "gender": None, "description": ""},
                     "voiceActors": [{"gender": "Female"}]}]}}}
        def fake_j(path):
            if path.startswith("/anime?"):
                return {"data": [{"mal_id": 9, "title": "Rai", "year": 1994}]}
            if path == "/anime/9":
                return {"data": {"mal_id": 9, "title": "Rai", "genres": []}}
            if path == "/anime/9/characters":
                return {"data": [{"role": "Supporting", "character": {"mal_id": 5, "name": "Rouha"}}]}
            if path == "/characters/5":
                return {"data": {"about": "A commander of Uzon. She promoted Rai; her fleet guards the capital."}}
            return {"data": None}
        mf.anilist_query, mf.jikan_get = fake_q, fake_j
        try:
            res = mf.fetch_anilist("Rai")
            res, n = mf.fill_from_mal(res, "Rai")
        finally:
            mf.anilist_query, mf.jikan_get = old_q, old_j
        g = {c["name"]: c["gender"] for c in res["characters"]}
        ok = g == {"Rai Ryuga": "MASCULINE", "Date Masamune": "FEMININE", "Hiki Danjo": "UNKNOWN",
                   "Rouha": "FEMININE"} and n == 1
        return ok, f"{g} from_mal={n}"
    check("cast genders (AniList + MAL)", t_meta_gender)

    # 3) QA linter: clean file = no structural/linguistic flags; bad file = each planted error
    def t_lint():
        from arabic_post_qa import lint_arabic
        g = lint_arabic(ar_good, en, None, qcfg, None, none_prefs, es, "auto")
        b = lint_arabic(ar_bad, en, None, qcfg, None, none_prefs, es, "auto")
        s = b["stats"]
        want = {"negation_mismatch": 1, "trailing_period": 1, "latin_punct": 1, "dialect": 1, "dangling_break": 1}
        missing = [k for k, v in want.items() if s.get(k, 0) < v]
        clean = g["flagged_count"]
        return (not missing and clean == 0,
                f"good file flags={clean}; bad file caught: "
                + ", ".join(f"{k}={s.get(k, 0)}" for k in want) + (f"; MISSED {missing}" if missing else ""))
    check("QA linter", t_lint)

    def t_gender():
        from arabic_post_qa import lint_arabic
        b = lint_arabic(ar_bad, en, None, qcfg, None, none_prefs, es, "auto")["stats"]
        ok = b["oracle_gender"] >= 2 and b["lost_dual"] >= 1
        return ok, f"oracle_gender={b['oracle_gender']} (want 2), oracle_number={b['oracle_number']}, lost_dual={b['lost_dual']} (want 1)"
    check("gender/number vs oracle", t_gender)

    def t_no_false_alarms():
        from gender_number_checks import lost_dual, oracle_mismatch
        cases = [oracle_mismatch("ماذا فعلتِ بيدكِ؟", "¿Qué estabas silbando?"),     # gerund
                 oracle_mismatch("أنا بريتا", "Soy Brita."),                            # name
                 oracle_mismatch("أحسنتم! سارة، هل تحضرين الحلقات؟", "¡Bien! Sara, ¿puedes traer los anillos?"),
                 [lost_dual("So you put two and two together.", "إذاً ربطتَ الخيوط ببعضها")],
                 [lost_dual("easier for these two to get away", "لسهُل على هذين الهرب بعيداً")],      # هذين
                 oracle_mismatch("أنتِ هجينةٌ بين شماليٍ ومكسيكية!", "¡Eres medio yanqui y mexicana!"),  # medio
                 oracle_mismatch("تبدو شخصاً لطيفاً حقاً", "Pareces ser buena persona."),            # persona
                 oracle_mismatch("أنتم رجال هوغو، أليس كذلك؟", "Eres de los hombres de Hugo, ¿no?",
                                 "You're Hugo's men, aren't you?"),                                   # English plural
                 oracle_mismatch("وكلبكم الغبي!", "¡Y tu perro tonto!", "and your dumb dog!",
                                 context="If it weren't for you meddling kids")]                     # plural just before
        fired = [c for c in cases if any(c)]
        return not fired, f"{len(cases) - len(fired)}/{len(cases)} known traps stay silent"
    check("no false alarms on known traps", t_no_false_alarms)

    # 3c) scene review: speaker/addressee table checked against Arabic forms
    def t_scene():
        import json as _j
        here = os.path.dirname(os.path.abspath(__file__))
        en_c = [(1, 3, "Ask Tony to do it."), (3.5, 6, "He'll do it for me, not for you."),
                (6.5, 9, "- Good night. - I love you."), (9.5, 12, "Tell me where you live."),
                (12.5, 15, "Wait, you two!")]
        ar_c = [(1, 3, "اطلبي من توني فعله"), (3.5, 6, "سيفعله لأجلي، لا لأجلكِ"),
                (6.5, 9, "- تصبحان على خير\n- أحبكِ"), (9.5, 12, "أخبرني أين تسكن"), (12.5, 15, "انتظرا!")]
        en_p, ar_p, d = write(p("sr_en.srt"), srt(en_c)), write(p("sr_ar.srt"), srt(ar_c)), p("sr")
        r = subprocess.run([sys.executable, os.path.join(here, "scene_review.py"), "prepare", ar_p, "--source", en_p,
                            "--out", d], capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            return False, r.stderr[-200:]
        rows = [{"id": 1, "spk_g": "M", "to_g": "F", "to_n": 1}, {"id": 2, "spk_g": "F", "to_g": "M", "to_n": 1},
                {"id": 3, "part": 1, "spk_g": "F", "to_g": "M", "to_n": 1, "av": True, "q": "one parent or both?"},
                {"id": 3, "part": 2, "spk_g": "M", "to_g": "F", "to_n": 1},
                {"id": 4, "spk_g": "F", "to_g": "M", "to_n": 1}, {"id": 5, "spk_g": "M", "to_g": "X", "to_n": 2}]
        write(os.path.join(d, "batch_001.answer.jsonl"), "\n".join(_j.dumps(x) for x in rows))
        subprocess.run([sys.executable, os.path.join(here, "scene_review.py"), "check", d], capture_output=True)
        rep = _j.load(open(os.path.join(d, "scene_review_report.json"), encoding="utf-8"))
        import csv as _c
        ids = sorted({(int(x["id"]), x["part"]) for x in _c.DictReader(open(os.path.join(d, "scene_review.csv"), encoding="utf-8-sig"))})
        want = [(2, ""), (3, "1")]  # «لأجلكِ» to a man; «تصبحان» to one person. 1, 4, 5 are correct
        return ids == want and rep["av_questions"] == 1, f"flagged {ids} (want {want}), av questions={rep['av_questions']}"
    check("scene review (who speaks to whom)", t_scene)

    def t_focus():
        import json as _j
        here = os.path.dirname(os.path.abspath(__file__))
        en_p, ar_p, d = p("sr_en.srt"), p("sr_ar.srt"), p("sr_focus")
        r = subprocess.run([sys.executable, os.path.join(here, "scene_review.py"), "prepare", ar_p, "--source", en_p,
                            "--focus-ids", "2,4", "--context", "1", "--out", d],
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            return False, r.stderr[-200:]
        st = _j.load(open(os.path.join(d, "review_state.json"), encoding="utf-8"))
        want_ids = sorted({e["id"] for b in st["batches"] for e in b["expect"]})
        write(os.path.join(d, "batch_001.answer.txt"),
              "# short answers\n2 | Nina > Jack | F > M | 1 | name |\n4 | Alan > Teri | M > F | 1 | reply |\n")
        subprocess.run([sys.executable, os.path.join(here, "scene_review.py"), "check", d], capture_output=True)
        import csv as _c
        ids = sorted({int(x["id"]) for x in _c.DictReader(open(os.path.join(d, "scene_review.csv"), encoding="utf-8-sig"))})
        rep = _j.load(open(os.path.join(d, "scene_review_report.json"), encoding="utf-8"))
        ok = want_ids == [2, 4] and ids == [2] and rep.get("unanswered_lines") == 0
        return ok, (f"asked {want_ids} (want [2, 4]); flagged {ids} (want [2]: «لأجلكِ» to a man); "
                    f"unanswered {rep.get('unanswered_lines')} (want 0)")
    check("focused review + short answers", t_focus)

    def t_variant():
        here = os.path.dirname(os.path.abspath(__file__))
        a_c = [(1, 3, "شكراً لكَ يا ملاكي"), (3.5, 6, "كن كذلك"), (6.5, 9, "وستشغّلين الحزام"),
               (9.5, 12, "أنا آسف"), (12.5, 15, "أعرفه جيداً"), (15.5, 18, "خيراً لكم")]
        b_c = [(1, 3, "شكراً لكِ يا ملاكي"), (3.5, 6, "كوني كذلك"), (6.5, 9, "ستشغّل الحزام"),
               (9.5, 12, "أنا آسفة"), (12.5, 15, "أعرف جيداً"), (15.5, 18, "خيرٌ لكم")]
        a_p, b_p, o = write(p("va.srt"), srt(a_c)), write(p("vb.srt"), srt(b_c)), p("variant.csv")
        r = subprocess.run([sys.executable, os.path.join(here, "variant_diff.py"), a_p, b_p, "--out", o],
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            return False, r.stderr[-200:]
        import csv as _c
        got = [int(x["index"]) for x in _c.DictReader(open(o, encoding="utf-8-sig"))]
        want = [1, 2, 3, 4]  # gender variants; 5 (object pronoun) and 6 (case ending) are not
        return got == want, f"flagged {got} (want {want})"
    check("two-run gender/number diff", t_variant)

    def t_terms():
        here = os.path.dirname(os.path.abspath(__file__))
        en_p = write(p("t_en.srt"), srt([(1, 3, "Wait! That's a jab."), (3.5, 6, "Nice hook!")]))
        ar_p = write(p("t_ar.srt"), srt([(1, 3, "انتظري! هذه لكمة خطافية"), (3.5, 6, "لكمة خطافية رائعة!")]))
        csv_p = p("t_review.csv")
        subprocess.run([sys.executable, os.path.join(here, "arabic_post_qa.py"), ar_p, "--source", en_p,
                        "--review-csv", csv_p], capture_output=True)
        txt = open(csv_p, encoding="utf-8-sig").read() if os.path.exists(csv_p) else ""
        return txt.count("Term(") == 1 and "Term(jab" in txt, "jab→خطافية must be flagged, hook→خطافية must not"
    check("general terms glossary", t_terms)

    def t_grammar():
        from grammar_checks import grammar_issues
        from ams_common import normalize_ar
        bad = [("ما هذا يا لللعنة", ""), ("أهذا هم الذين يلاحقوننا؟", ""), ("هما الفتاة العاجزة", ""), ("هل تأذت مخلبكَ؟", ""),
               ("وعيناه صادقتين", ""), ("لكن معي دولارين", ""), ("استعدّين يا فتيات", "Get ready, girls."),
               ("[العربية]", "[ENGLISH]")]
        good = [("هههههه، ممممم، آآآه", ""), ("أتفهمين قصدي يا ماريا؟", ""), ("وكانت عيناه صادقتين", ""), ("حوّلتُ جسدي إلى سلاح", ""),
                ("ما الأمر يا أرتين؟", ""), ("أهؤلاء هم؟", ""), ("هم الفتيات", ""), ("[الإنجليزية]", "[ENGLISH]")]
        miss = [a for a, s in bad if not grammar_issues(normalize_ar(a), s, a)]
        fa = [a for a, s in good if grammar_issues(normalize_ar(a), s, a)]
        return not miss and not fa, f"missed {miss}, false alarms {fa}"
    check("grammar checks", t_grammar)

    def t_morph_regress():
        # real lines from Shaft (2000) and the golden set: false alarms that must stay silent,
        # and real errors that must still be caught
        from scene_review import address_forms as af
        from gender_number_checks import oracle_mismatch_multi as om
        silent = [
            ("plur", "أوقعوا بأحدهم في السجن تباً، ما خطبك؟", "Got a fucking nigga locked up! What's wrong with you?"),
            ("fem", "وأقضي على تلك العاهرة لأجلك", "I do that bitch for you."),
            ("fem", "أغطي ظهرك؟", "- Wanna back me up? - Back you up?"),
            ("fem", "أتسمي هذا عملاً؟", "You call this work?"),
            ("fem", "اسمي جون", "My name's John."),
            ("fem", "يا إلهي! -‏ ‏مهلاً! -", "- Oh, shit! - Hey!"),
            ("fem", "يا أصدقائي، لننطلق", "Come on, my friends."),
            ("plur", "لا أستطيع أن أتحكم بها", "I can't control it."),
            ("plur", "مقلاة تيفلون", "A Teflon pan."),
            ("dual", "وكما قلت", "And like I said"),
        ]
        caught = [
            ("plur", "انصرفوا", "Off you go."),
            ("fem", "أمشي معي", "Walk with me."),
            ("fem", "أسرعي!", "Hurry!"),
            ("fem", "لا بأس، اهدئي", "It's okay. Calm down."),
            ("plur", "اجلسوا", "Sit down."),
        ]
        bad = [f"silent:{a}" for k, a, s in silent if af(a, s)[k]] + [f"caught:{a}" for k, a, s in caught if not af(a, s)[k]]
        # Spanish 2nd singular verbs against an Arabic plural (Shaft 858, 862), and a singular weak verb
        if not om("لا، لقد قتلتُم أخي الصغير", [("¡Mataste a mi hermano pequeño!", 1.0)]):
            bad.append("ES «mataste» vs AR «قتلتم» not caught")
        if not om("الأفضل أن تقتلوني", [("¡Será mejor que me mates!", 1.0)]):
            bad.append("ES «que me mates» vs AR «أن تقتلوني» not caught")
        if om("أريد أن تدعوني للعشاء", [("Quiero que me invites a cenar.", 1.0)]):
            bad.append("«أن تدعوني» (singular weak verb) flagged as plural")
        # Spanish singular vs Arabic dual: «we» nearby must not switch the check off
        if not om("تصبحان على خير", [("Buenas noches, cariño. Te quiero.", 1.0)], source="Good night.",
                  context="We should go to bed."):
            bad.append("dual check switched off by 'we'")
        return not bad, f"wrong: {bad}" if bad else "Shaft false alarms silent, real errors caught"
    check("morphology regressions (Shaft + golden)", t_morph_regress)

    def t_negation_regress():
        import arabic_post_qa as pq
        from ams_common import normalize_ar

        def dropped(en, ar):
            s, fn = pq.SRC_NEG_IDIOMS_RE.sub(" ", en), normalize_ar(ar)
            if pq.STUCK_AR_RE.search(fn):
                s = pq.STUCK_EN_RE.sub(" ", s)
            return bool(pq.SRC_NEG_RE.search(s)) and not pq.AR_NEG_RE.search(" " + fn + " ")
        cases = [("My legs wouldn't move.", "قدماي تجمدتا", False), ("My legs wouldn't move.", "قدماي تحركتا", True),
                 ("I didn't freeze.", "تجمدتُ", True), ("It could take a year, maybe never.", "قد يستغرق عاماً، وربما للأبد", True)]
        bad = [f"{ar} (want {'flag' if w else 'silent'})" for en, ar, w in cases if dropped(en, ar) != w]
        return not bad, f"wrong: {bad}" if bad else "negation kept where the meaning flips"
    check("negation regressions", t_negation_regress)

    def t_genre():
        import genre_packs as gp
        names = gp.packs_for({"source": "tmdb", "year": 2000, "genres": ["Crime", "Action"]})
        old = gp.packs_for({"source": "tmdb", "year": 1950, "genres": ["Crime"]})
        anime = gp.packs_for({"source": "anilist", "year": 2006, "genres": ["Action", "Sci-Fi"]})
        hint = gp.hints(gp.load(names), "- They shot a blank. - Nothing, right?")
        work_entries = gp.load_for_work({"source": "tmdb", "year": 2000, "genres": ["Crime", "Action"]}, cross_genre=True)
        h_cross = gp.hints(work_entries, "The iceman goeth.\nJeter hit one home run and walk once.")
        ok = ("street_slang" in names and "police_crime" in names and "legal_medical" in names
              and "old_hollywood" in old and "street_slang" not in old
              and anime[:2] == ["legal_medical", "anime"] and "street_slang" not in anime
              and len(hint) == 1 and "طلقة فارغة" in hint[0]
              and gp.term_in("GOAT", "He's the GOAT.") and not gp.term_in("GOAT", "the goat ate it")
              and gp.term_in("-san", "Gin-san!") and not gp.term_in("-san", "San Diego")
              and gp.term_in("freak out", "She freaked out!", entry=gp.load(["horror"])["freak out"])
              and not gp.term_in("copper", "Bought copper wire.", entry=gp.load(["old_hollywood"])["copper"])
              and gp.term_in("copper", "Run, he's a copper!", entry=gp.load(["old_hollywood"])["copper"])
              and not gp.term_in("walk", "Let's walk home.", entry=work_entries["walk"])
              and gp.term_in("walk", "He walk once.", entry=work_entries["walk"], context="Jeter hit a home run.")
              and any("goeth" in x for x in h_cross) and any("walk =" in x for x in h_cross)
              and gp.forbidden_hits(["هز", "رمت", "سول"], "هذا جاهز ثم احترمت رسولي") == []
              and gp.forbidden_hits(["سول", "مجانين"], "يا سول خذ هؤلاء المجانين") == ["سول", "مجانين"])
        return ok, f"crime 2000 -> {names}; 1950 -> {old}; anime -> {anime}; hint -> {hint}"
    check("genre packs (slang by kind of film)", t_genre)

    def t_select():
        here = os.path.dirname(os.path.abspath(__file__))
        en_c = [(1, 3, "Wait!"), (3.5, 6, "-Maybe I'd better move. -No, wait."), (6.5, 9, "Thank you."),
                (9.5, 12, "The bus left at noon."), (12.5, 15, "It is cold here.")]
        ar_c = [(1, 3, "انتظر!"), (3.5, 6, "- ربما عليّ الابتعاد\n- لا، انتظري"), (6.5, 9, "شكراً"),
                (9.5, 12, "غادرت الحافلة ظهراً"), (12.5, 15, "الجو بارد هنا")]
        en_p, ar_p, d = write(p("s_en.srt"), srt(en_c)), write(p("s_ar.srt"), srt(ar_c)), p("sel")
        r = subprocess.run([sys.executable, os.path.join(here, "second_run_select.py"), ar_p, en_p, "--out-dir", d],
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode:
            return False, r.stderr[-200:]
        import json as _j
        ids = _j.load(open(os.path.join(d, "selection.json"), encoding="utf-8"))["ids"]
        return ids == [1, 2, 3], f"selected {ids} (want [1, 2, 3])"
    check("second-run line selection", t_select)

    # 4) oracle drift alignment
    def t_drift():
        from ams_common import align_to, parse_srt
        # irregular gaps like real dialogue (evenly spaced cues would make wrong offsets look good)
        base, t = [], 5.0
        for i in range(150):
            dur = 1.2 + (i * 7 % 5) * 0.6
            base.append((t, t + dur, f"Line {i}."))
            t += dur + 0.3 + (i * 13 % 9) * 0.9
        drift = [(a * 0.981 + 1.5, b * 0.981 + 1.5, f"Línea {i}.") for i, (a, b, _) in enumerate(base)]
        rnd = [(a + (i * 37 % 11) * 13.0, b + (i * 37 % 11) * 13.0, x) for i, (a, b, x) in enumerate(base)]
        A = parse_srt(write(p("d_en.srt"), srt(base)))
        _, i1 = align_to(A, parse_srt(write(p("d_es.srt"), srt(drift))))
        _, i2 = align_to(A, parse_srt(write(p("d_rnd.srt"), srt(rnd))))
        ok = i1["usable"] and abs(i1["scale"] - 1 / 0.981) < 0.003 and not i2["usable"]
        return ok, f"drift: scale={i1['scale']} (true {1 / 0.981:.4f}) usable={i1['usable']}; other cut usable={i2['usable']}"
    check("oracle drift alignment", t_drift)

    # 5) rtl_fix idempotent + dash both ways
    def t_rtl():
        from ams_common import anchor_rtl
        from rtl_fix import fix_text
        raw = srt([(1, 2, "- من هناك؟\n- أنا")])
        once, n1 = fix_text(raw, ".srt", "end", False)
        twice, n2 = fix_text(once, ".srt", "end", False)
        back = anchor_rtl("‏من هناك؟ -‏", "start")
        return n1 == 1 and n2 == 0 and once == twice and back.replace("‏", "").startswith("- "), \
            f"first run changed {n1}, second run changed {n2}; end->start ok={back.replace(chr(0x200f), '').startswith('- ')}"
    check("rtl_fix / dash position", t_rtl)

    # 6) sync sanity check (no engine needed)
    def t_sync_logic():
        from ams_sync import sanity_check
        base = [(5 + i * 5.0, 7 + i * 5.0, f"L{i}") for i in range(80)]
        orig = write(p("s0.srt"), srt(base))
        const = write(p("s1.srt"), srt([(a + 95, b + 95, x) for a, b, x in base]))
        cut = write(p("s2.srt"), srt([(a + (180 if a > 200 else 2), b + (180 if a > 200 else 2), x) for a, b, x in base]))
        ok1, st1 = sanity_check(orig, const)
        ok2, st2 = sanity_check(orig, cut)
        return ok1 and "warning" in st1 and not ok2 and st2.get("verdict") == "different_cut", \
            f"constant offset accepted with warning={ok1}; different cut rejected={not ok2}"
    check("sync sanity check", t_sync_logic)

    # 7) contact sheet (needs ffmpeg + libass)
    if ffmpeg:
        def t_sheet():
            from qa_contact_sheet import build_contact_sheet
            vid = p("v.mp4")
            subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=640x360:d=18",
                            "-r", "10", vid], check=True)
            r = build_contact_sheet(vid, ar_good, p("sheet.png"), count=3)
            empty = p("empty.srt")
            write(empty, srt([(100, 101, "x")]))
            subprocess.run([ffmpeg, "-v", "error", "-y", "-ss", "2", "-copyts", "-i", vid, "-vf",
                            f"subtitles='{empty.replace(chr(92), '/').replace(':', chr(92) + ':')}'",
                            "-frames:v", "1", p("blank.png")], check=False)
            ok = os.path.exists(p("sheet.png")) and r["frames"] >= 1
            return ok, f"{r['frames']} frame(s) rendered with subtitles -> {p('sheet.png')}"
        check("contact sheet render", t_sheet, "ffmpeg/libass could not render subtitles; check fonts and the ffmpeg build.")
    else:
        record("SKIP", "contact sheet render", "ffmpeg not found")
    return tmp


def main():
    ap = argparse.ArgumentParser(description="AMS self-test")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--keep", action="store_true", help="Keep the temporary test folder")
    args = ap.parse_args()
    try:
        cfg, ff = part_a()
        tmp = part_b(cfg, ff)
    except Exception as e:
        record("FAIL", "self-test crashed", f"{type(e).__name__}: {e}", traceback.format_exc(limit=3))
        tmp = None
    failed = [r for r in RESULTS if r["status"] == "FAIL"]
    if tmp and not args.keep:
        shutil.rmtree(tmp, ignore_errors=True)
    if args.json:
        print(json.dumps({"ok": not failed, "results": RESULTS}, ensure_ascii=False, indent=2))
    else:
        for r in RESULTS:
            print(f"[{r['status']:4}] {r['test']}: {r['detail']}")
            if r.get("fix"):
                print(f"        -> {r['fix']}")
        print()
        print("RESULT:", "OK — required parts work" if not failed else f"{len(failed)} FAILED")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
