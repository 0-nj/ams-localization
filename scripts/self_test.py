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

    def t_tmdb_cast():
        import metadata_fetcher as mf
        old_get, old_auth = mf.tmdb_get, mf.load_tmdb_auth
        calls = []
        def fake_get(path, key, bearer):
            calls.append(path.split("?")[0])
            if path.startswith("/find/tt0903747"):
                return {"tv_results": [{"id": 1396}], "movie_results": []}
            if path == "/tv/1396":
                return {"id": 1396, "name": "Breaking Bad", "first_air_date": "2008-01-20",
                        "genres": [{"id": 18, "name": "Drama"}], "original_language": "en"}
            if path == "/tv/1396/season/1/episode/2/credits":
                return {"cast": [], "guest_stars": [{"character": "Emilio Koyama", "name": "A", "gender": 2},
                                                    {"character": "Nurse", "name": "B", "gender": 1}]}
            if path == "/tv/1396/aggregate_credits":
                return {"cast": [
                    {"name": "Bryan Cranston", "gender": 2, "roles": [{"character": "Walter White"}]},
                    {"name": "Twin Actor", "gender": 1, "roles": [{"character": "Ann Lee"}, {"character": "Beth Lee"}]},
                    {"name": "C", "gender": 2, "roles": [{"character": "Guard #2"}]},
                    {"name": "D", "gender": 1, "roles": [{"character": "Chad's Girlfriend"}]},
                    {"name": "E", "gender": 1, "roles": [{"character": "Emilio Koyama"}]}]}
            if path.startswith("/search/multi"):
                return {"results": [{"id": 46260, "media_type": "tv", "name": "Naruto", "genre_ids": [16, 10759],
                                     "original_language": "ja", "first_air_date": "2002-10-03"}]}
            if path == "/tv/46260/aggregate_credits":
                return {"cast": [{"name": "Junko Takeuchi", "gender": 1, "roles": [{"character": "Naruto Uzumaki (voice)"}]}]}
            raise AssertionError(path)
        mf.tmdb_get, mf.load_tmdb_auth = fake_get, lambda: ("k", "")
        try:
            live = mf.fetch_tmdb("", "multi", imdb="tt0903747", season=1, episode=2)
            anim = mf.fetch_tmdb("Naruto")
        finally:
            mf.tmdb_get, mf.load_tmdb_auth = old_get, old_auth
        g = {c["character"]: c["gender"] for c in live["characters"]}
        want = {"Emilio Koyama": "UNKNOWN", "Walter White": "MASCULINE", "Ann Lee": "FEMININE", "Beth Lee": "FEMININE"}
        ga = {c["character"]: c["gender"] for c in anim["characters"]}
        ok = g == want and list(g)[0] == "Emilio Koyama" and ga == {"Naruto Uzumaki": "UNKNOWN"}
        return ok, f"live {g}; animation {ga}"
    check("TMDB cast (episode guests, roles, unnamed, animation)", t_tmdb_cast)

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

    # 6b) review regressions 2026-12: line numbers / speaker parts in patch, SSA Marked=, UTF-16,
    #     wrapping with tags, dash side, legacy rtl_fix input, film names, ffmpeg quotes, credits
    ASS_HEAD = ("[Script Info]\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, "
                "Effect, Text\n")

    def t_patch_numbers():
        import wire_packer as wp
        from ams_common import parse_subtitle
        src = write(p("dr.en.ass"), ASS_HEAD + "Dialogue: 0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n"
                    "Dialogue: 0,0:00:02.00,0:00:03.00,Default,,0,0,0,,{\\p1}m 0 0 l 10 0{\\p0}\n"
                    "Dialogue: 0,0:00:03.00,0:00:04.00,Default,,0,0,0,,Who?\n"
                    "Dialogue: 0,0:00:04.00,0:00:05.00,Default,,0,0,0,,Bye\n")
        out = p("dr")
        wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] مرحباً\n[2] من؟\n[3] وداعاً\n")
        r = wp.patch(out, [write(p("dr_fix.txt"), "3 | من هناك؟\n")], p("dr.ar.ass"), cfg)
        c = parse_subtitle(p("dr.ar.ass"), cfg)
        ok1 = r["applied"] == 1 and "من هناك" in c[2]["text"] and "وداع" in c[3]["text"]
        # speaker parts on a one-line «- A - B» wire line (scene_review numbers them 1.1 / 1.2)
        src2 = write(p("sp.en.srt"), srt([(1, 3, "- Who? - Me!"), (3.5, 6, "Fine.")]))
        out2 = p("sp")
        wp.pack_file(src2, out2, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out2, "batches", "batch_001.ar.txt"), "[1] - من؟ - أنا!\n[2] حسناً\n")
        r2 = wp.patch(out2, [write(p("sp_fix.txt"), "1.1 | من هناك؟\n1.2 | لستُ أنا!\n2.2 | x\n")], p("sp.ar.srt"), cfg)
        txt = open(p("sp.ar.srt"), encoding="utf-8-sig").read()
        ok2 = r2["applied"] == 2 and r2.get("parts_not_found") == ["2.2"] and "من هناك؟" in txt and "لستُ أنا!" in txt
        return ok1 and ok2, f"drawing-shifted numbers ok={ok1}; speaker parts ok={ok2} ({r2})"
    check("patch: line numbers with drawings, speaker parts", t_patch_numbers)

    def t_formats():
        import wire_packer as wp
        from ams_common import parse_subtitle
        ssa = write(p("m.en.ssa"), ASS_HEAD.replace("Layer", "Marked") + "Dialogue: Marked=0,0:00:01.00,0:00:02.00,Default,,0,0,0,,Hello\n")
        out = p("m")
        wp.pack_file(ssa, out, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] مرحباً\n")
        fin = wp.finish(out, p("m.ar.ssa"), False, cfg)
        ok_ssa = len(parse_subtitle(ssa, cfg)) == 1 and fin.get("written") and \
            "Dialogue: Marked=0,0:00:01.00,0:00:02.00,Default,,0,0,0,," in open(p("m.ar.ssa"), encoding="utf-8-sig").read()
        u16 = p("u16.srt")
        with open(u16, "wb") as f:
            f.write(srt(EN).encode("utf-16"))
        ok_u16 = len(parse_subtitle(u16, cfg)) == 6
        return ok_ssa and ok_u16, f"SSA Marked= ok={ok_ssa}; UTF-16 BOM ok={ok_u16}"
    check("SSA Marked= / UTF-16 subtitles", t_formats)

    def t_wrap_dash():
        from ams_common import anchor_rtl, auto_wrap
        rlm = lambda s: s.replace("‏", "")  # noqa: E731
        w, ch = auto_wrap("{\\an8}أخذ واحدةً من هذه المناديل البيضاء وسكيناً حاداً جداً", 40)
        wrap_ok = ch and w.startswith("{\\an8}") and w.count("\\N") == 1
        cases = [(anchor_rtl("كنت سأقول -", "start"), lambda x: not x.startswith("-")),
                 (anchor_rtl("-5 درجات تحت الصفر", "end"), lambda x: x.startswith("-5") and not x.endswith("-")),
                 (anchor_rtl("أنا -\\Nمن؟ -", "start"), lambda x: all(l.startswith("- ") for l in x.split("\\N"))),
                 (anchor_rtl("- أنا\\N- من؟", "end"), lambda x: all(l.endswith("-") for l in x.split("\\N"))),
                 (anchor_rtl("[هدير رعد]", "end"), lambda x: True)]
        bad = [rlm(a) for a, f in cases if not f(rlm(a))]
        if not anchor_rtl("[هدير رعد]", "end").endswith("\u200f"):
            bad.append("missing_trailing_rlm_on_bracket")
        return wrap_ok and not bad, f"tagged wrap ok={wrap_ok}; wrong dash: {bad}"
    check("wrap with tags / dash side", t_wrap_dash)

    def t_misc_fixes():
        import ams_run
        from qa_contact_sheet import escape_ffmpeg_sub_path
        import ams_subtitle_fetcher as fe
        from ams_common import is_credit_line
        bad = []
        cp = p("cp.srt")
        with open(cp, "wb") as f:
            f.write(srt([(1, 2, "- من هناك؟\n- أنا")]).encode("cp1256"))
        r = subprocess.run([sys.executable, os.path.join(HERE, "rtl_fix.py"), cp, "--out", p("cp.rtl.srt")],
                           capture_output=True, text=True, encoding="utf-8")
        if r.returncode or "من هناك" not in open(p("cp.rtl.srt"), encoding="utf-8-sig").read():
            bad.append("rtl_fix cp1256")
        if ams_run.parse_episode("Ocean's 11.srt", False) != (None, None) or \
                ams_run.parse_episode("Apollo 13.srt", False) != (None, None) or \
                ams_run.parse_episode("Show - 05.srt", True) != (None, 5) or ams_run.parse_episode("X.S02E03.srt", False) != (2, 3):
            bad.append("parse_episode")

        def tok(s, stop):  # ffmpeg av_get_token: \x escapes, '...' literal
            out, i = "", 0
            while i < len(s) and s[i] not in stop:
                if s[i] == "\\":
                    out, i = out + s[i + 1], i + 2
                elif s[i] == "'":
                    j = s.index("'", i + 1)
                    out, i = out + s[i + 1:j], j + 1
                else:
                    out, i = out + s[i], i + 1
            return out
        path = "/tmp/it's: a,b.srt"
        graph = tok("filename='" + escape_ffmpeg_sub_path(path) + "'", ",;[]")
        if tok(graph[len("filename="):], ":") != path:
            bad.append(f"ffmpeg escape {graph}")
        calls = []

        def fake(url, headers=None):
            calls.append(url)
            if "search" in url:
                return {"data": [{"movieId": 1, "season": 1}, {"movieId": 2, "season": 2}]}
            return {"data": [{"subtitleId": i, "releaseInfo": [n]} for i, n in
                             enumerate(["Show.S02E06.WEB", "Show.S02E05.WEB", "Show.S02.Complete", "Show.S01E05"], 1)]}
        old, fe.http_get_json = fe.http_get_json, fake
        try:
            rel = [x["release"] for x in fe.search_subsource("k", "Show", None, "english", 2, 5)]
        finally:
            fe.http_get_json = old
        if rel != ["Show.S02E05.WEB", "Show.S02.Complete"] or "movieId=2" not in calls[-1]:
            bad.append(f"subsource {rel}")
        credit = ["Subtitles by Q8AKIRA", "[ENGLISH]", "www.addic7ed.com", "Synced & corrected by elderman",
                  "Synced and corrected by Ahmed", "Subtitles: Q8AKIRA", "Q8AKIRA"]
        talk = ["HELLO", "NOOOO", "Our watches are synced.", "Get me the transcript.", "He works at Amazon.com",
                "Subs: none left", "12345", "I was corrected by my teacher"]
        bad += [f"credit missed: {x}" for x in credit if not is_credit_line(x)]
        bad += [f"dialogue as credit: {x}" for x in talk if is_credit_line(x)]
        return not bad, f"wrong: {bad}" if bad else "rtl_fix cp1256, film names, ffmpeg quotes, SubSource episode, credits ok"
    check("rtl_fix legacy / film names / ffmpeg quotes / SubSource / credits", t_misc_fixes)

    # 6b) review fixes 2026-12: word-edge terms, terms that need each other, glossary only for its term
    def t_terms_context():
        import arabic_post_qa as pq
        en_c = ["Drop dead!", "Drop dead!", "A pistol and a rifle.", "I want a rifle.", "Call for backup!",
                "I made a backup of the files.", "Haunted by nightmares.", "The house is haunted.", "Cover me!",
                "Who is she?", "Thanks, Senpai.", "A kick and a punch."]
        ar_c = ["تباً لك أيها المتعجرف", "مت!", "مسدس وبندقية", "أريد مسدساً", "اطلبوا نسخة احتياطية!",
                "صنعتُ نسخة احتياطية من الملفات", "مطارد بالكوابيس", "المنزل مطارد", "غطني!",
                "من هي يا أستاذ؟", "شكراً يا أستاذ", "ركلة ولكمة"]
        want = {2: "Term(drop dead", 4: "Term(rifle", 5: "Term(backup", 8: "Term(haunted", 11: "Forbidden("}
        tl = [(1 + i * 4.0, 3.5 + i * 4.0) for i in range(len(en_c))]
        en_p = write(p("tc_en.srt"), srt([(a, b, t) for (a, b), t in zip(tl, en_c)]))
        ar_p = write(p("tc_ar.srt"), srt([(a, b, t) for (a, b), t in zip(tl, ar_c)]))
        gl = write(p("tc_glossary.json"), json.dumps({"Senpai": {"ar": "سينباي", "forbidden": ["أستاذ"]}}))
        csv_p = p("tc_review.csv")
        pq.lint_arabic(ar_p, en_p, glossary_path=gl, cfg=qcfg, review_csv=csv_p, prefs_path=none_prefs)
        import csv as _csv
        rows = {int(r["id"]): r["reasons"] for r in _csv.DictReader(open(csv_p, encoding="utf-8-sig"))}
        bad = []
        for i in range(1, len(en_c) + 1):
            got = [x for x in re.findall(r"(?:Term|Forbidden)\([^)]*\)", rows.get(i, ""))]
            if i in want and not any(g.startswith(want[i]) for g in got):
                bad.append(f"{i} missed {want[i]}")
            if i not in want and got:
                bad.append(f"{i} false {got}")
        es = [("De nada.", False), ("¡De nada, amigo!", False), ("No sé nada.", True), ("Nada me importa.", True)]
        for t, neg in es:
            if bool(pq.SRC_NEG_ES_RE.search(pq.SRC_NEG_ES_IDIOMS_RE.sub(" ", t))) != neg:
                bad.append(f"es «{t}» negation should be {neg}")
        return not bad, f"wrong: {bad}" if bad else "word edges, paired terms, backup of files, haunted by, glossary per line, de nada"
    check("terms: context and word edges", t_terms_context)

    def t_learner_inflection():
        import diff_learner as dl
        tl = [(1 + i * 4.0, 3.5 + i * 4.0) for i in range(4)]
        mine = ["أنا متأكد من ذلك", "هل أنت متأكد؟", "هيا يا رجل، تحرك", "هيا يا رجل، اسمعني"]
        fixed = ["أنا متأكدة من ذلك", "هل أنت متأكدة؟", "بربك، تحرك", "بربك، اسمعني"]
        a = write(p("dl_a.srt"), srt([(x, y, t) for (x, y), t in zip(tl, mine)]))
        b = write(p("dl_b.srt"), srt([(x, y, t) for (x, y), t in zip(tl, fixed)]))
        res = dl.learn(a, b, cfg=cfg)
        prop = write(p("dl_prop.json"), json.dumps(res, ensure_ascii=False))
        avoid = [x["avoid"] for x in res["proposals"]]
        try:
            dl.apply(prop, prefs_path=p("dl_prefs.json"), ids=None, cfg=cfg)
            no_ids_refused = False
        except SystemExit:
            no_ids_refused = True
        ok = not any("متأكد" in x for x in avoid) and any("رجل" in x for x in avoid) and no_ids_refused \
            and not os.path.exists(p("dl_prefs.json"))
        return ok, f"proposals {avoid}; apply without ids refused={no_ids_refused}"
    check("diff learner: no gender rules, apply needs ids", t_learner_inflection)

    def t_style_gender_object():
        import style_learner as sl
        names = {"John": {"ar": "جون", "alt": [], "kind": "name", "confidence": "confirmed"},
                 "Mary": {"ar": "ماري", "alt": [], "kind": "name", "confidence": "confirmed"}}
        ar = ["رأيت جون", "هل تعرف جون؟", "قتلت جون", "يا جون، أنت الذي أنقذني",
              "وصلت ماري إلى البيت", "تقود ماري السيارة", "انتظري يا ماري"]
        sl.name_gender(names, ar)
        ok = names["John"].get("gender") != "F" and names["Mary"].get("gender") == "F"
        return ok, f"John={names['John'].get('gender')} {names['John'].get('gender_evidence')}; Mary={names['Mary'].get('gender')}"
    check("style: name as object is no gender evidence", t_style_gender_object)

    def t_golden_answers():
        import golden_eval as ge
        en_c = [(1, 3, "Where are you going?"), (3.5, 6, "Come with me."), (6.5, 9, "Do you love him?")]
        ar_c = [(1, 3, "إلى أين تذهب؟"), (3.5, 6, "تعال معي"), (6.5, 9, "هل تحبه؟")]
        en_p, ar_p = write(p("ge_en.srt"), srt(en_c)), write(p("ge_ar.srt"), srt(ar_c))
        ans = p("ge_answers")
        os.makedirs(ans, exist_ok=True)
        # short answers stored under another batch number than this prepare gives
        write(os.path.join(ans, "batch_007.answer.txt"),
              "".join(f"{i} | Ann > Tom | F > M | 1 | name |\n" for i in (1, 2, 3)))
        work = p("ge_tmp")
        os.makedirs(work, exist_ok=True)
        _, unanswered = ge.run_scene(ar_p, en_p, ans, None, None, work)
        return unanswered == 0, f"unanswered {unanswered} (stored .answer.txt answers must be read)"
    check("golden eval: stored short answers read", t_golden_answers)

    def t_builtin_align():
        import random
        import ams_common as ac
        import sub_align
        if sub_align._get_np() is None:
            return True, "numpy not installed: skipped (alass is still used when installed)"
        rnd = random.Random(7)
        t, en, es = 5.0, [], []
        for i in range(240):
            d = rnd.uniform(1.0, 4.0)
            en.append((t, t + d, f"Line {i} here."))
            es.append((t, t + d, f"Línea {i} aquí."))
            t += d + rnd.uniform(0.3, 6.0)
        offs = [4.0, 34.0, 9.0, 37.0]  # four parts of another edit, each moved differently
        cut = [(s + offs[i * 4 // len(es)], e + offs[i * 4 // len(es)], x) for i, (s, e, x) in enumerate(es)]
        new, info = sub_align.align_cues(en, cut)
        exact = sum(abs(a[0] - b[0]) < 0.3 for a, b in zip(new or [], en))
        # the resync path on a machine without alass: the helper is judged unaligned, then re-timed
        pe, ph = write(p("al.en.srt"), srt(en)), write(p("al.es.srt"), srt(cut))
        saved = (ac.ALASS_CMD, ac.find_tool, ac.align_to)
        calls = []

        def gate(ref, other, *a, **k):
            calls.append(1)
            moved, inf = saved[2](ref, other, *a, **k)
            if len(calls) == 1:
                inf = dict(inf, usable=False)
            return moved, inf
        ac.ALASS_CMD, ac.find_tool, ac.align_to = None, (lambda *a, **k: None), gate
        try:
            path, note = ac.resync_helper(pe, ph)
        finally:
            ac.ALASS_CMD, ac.find_tool, ac.align_to = saved
        ok = exact >= 0.95 * len(en) and path.endswith(".aligned.srt") and "built-in" in (note or "")
        return ok, f"4-part edit: {exact}/{len(en)} lines within 0.3 s ({info}); {os.path.basename(path)}: {note}"
    check("helper re-timed without alass (built-in aligner)", t_builtin_align)

    def t_convert():
        from sub_convert import convert
        ass = write(p("cv.ar.ass"), "[Script Info]\nScriptType: v4.00+\n\n[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
                    "SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, "
                    "BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\nStyle: Default,Arial,50,&H00FFFFFF,"
                    "&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,2,10,10,10,1\nStyle: Sign,Arial,50,&H00FFFFFF,&H000000FF,"
                    "&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,0,8,10,10,10,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, "
                    "MarginL, MarginR, MarginV, Effect, Text\n"
                    "Dialogue: 0,0:00:01.00,0:00:03.00,Default,,0,0,0,,{\\i1}مرحباً{\\i0}\\Nكيف حالك؟\n"
                    "Dialogue: 0,0:00:04.00,0:00:06.00,Sign,,0,0,0,,{\\pos(100,100)}مدرسة\n"
                    "Dialogue: 1,0:00:04.00,0:00:06.00,Sign,,0,0,0,,{\\pos(100,100)\\blur3}مدرسة\n"
                    "Dialogue: 0,0:00:04.00,0:00:06.00,Sign,,0,0,0,,{\\p1}m 0 0 l 10 0 10 10\n")
        sp, n1 = convert(ass, "srt")
        st = open(sp, encoding="utf-8-sig").read()
        ap_, n2 = convert(write(p("cv2.ar.srt"), srt([(1, 3, "<i>أهلاً</i>"), (4, 6, "سطر\nثانٍ")])), "ass")
        at = open(ap_, encoding="utf-8-sig").read()
        same, _ = convert(ass, "ass")
        ok = (sp.endswith("cv.ar.srt") and n1 == 2 and "مرحباً\nكيف حالك؟" in st and "{\\an8}مدرسة" in st and "\\p1" not in st
              and n2 == 2 and "{\\i1}أهلاً{\\i0}" in at and "سطر\\Nثانٍ" in at and ",178" in at and same == ass)
        return ok, f"ass->srt {n1} lines (sign on top, layers and drawing dropped); srt->ass {n2} lines"
    check("final file in the chosen format (srt/ass)", t_convert)

    def t_notes():
        import wire_packer as wp
        src = write(p("nt.en.srt"), srt([(1, 3, "Remember Sokovia?"), (3.5, 5, "Sure.")]))
        out = p("wn")
        wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] أتذكر سوكوفيا؟\n[2] طبعاً\n")
        plain = wp.finish(out, p("nt.ar.srt"), False, cfg)
        write(os.path.join(out, "notes.txt"), "1 | سوكوفيا: الدولة التي دمّرها ألترون في Age of Ultron\n")
        withn = wp.finish(out, p("nt.ar.srt"), False, cfg)
        nf = (withn.get("translator_notes") or {}).get("file", "")
        txt = open(nf, encoding="utf-8-sig").read() if nf and os.path.exists(nf) else ""
        main = open(p("nt.ar.srt"), encoding="utf-8-sig").read()
        ok = ("translator_notes" not in plain and nf.endswith("nt.notes.ar.srt") and "{\\an8}" in txt
              and "ألترون" in txt and "00:00:01,000" in txt and "ألترون" not in main)
        return ok, f"no notes file without notes.txt; notes -> {os.path.basename(nf)}, main file untouched={'ألترون' not in main}"
    check("translator notes: separate top file", t_notes)

    def t_fandom():
        import metadata_fetcher as mf
        pages = {"Natasha Romanoff": {"title": "Natasha Romanoff", "categories": [{"title": "Category:Females"}, {"title": "Category:Avengers"}]},
                 "Tony Stark": {"title": "Tony Stark", "categories": [{"title": "Category:Male characters"}]},
                 "Happy Hogan": {"title": "Happy Hogan", "categories": [{"title": "Category:Drivers"}]}}
        q3 = "'" * 3

        def fake(wiki, params, timeout=12):
            if wiki != "marvelcinematicuniverse":
                return {"query": {"pages": [{"title": t, "missing": True} for t in params.get("titles", "").split("|")]}}
            if params["action"] == "parse":
                return {"parse": {"wikitext": "{{Infobox|gender = Male}} " + q3 + "Harold Hogan" + q3 + " is a driver."}}
            titles = params["titles"].split("|")
            red = [{"from": "Tony", "to": "Tony Stark"}] if "Tony" in titles else []
            got = [pages.get(t, {"title": t, "missing": True}) for t in titles if t != "Tony"]
            return {"query": {"redirects": red, "pages": got}}
        old = mf.fandom_api
        mf.fandom_api = fake
        try:
            res = {"characters": [{"name": "Natasha Romanoff / Black Widow", "gender": "UNKNOWN"},
                                  {"character": "Tony Stark", "actor": "x", "gender": "UNKNOWN"},
                                  {"name": "Happy Hogan", "gender": "UNKNOWN"},
                                  {"name": "Nurse Joy", "gender": "UNKNOWN"},
                                  {"name": "Tony", "gender": "UNKNOWN"},
                                  {"name": "Pepper Potts", "gender": "FEMININE"}]}
            n, wiki = mf.fill_from_fandom(res, "Marvel Cinematic Universe")
            g = {c.get("name") or c.get("character"): c["gender"] for c in res["characters"]}
            ok = (n == 4 and wiki == "marvelcinematicuniverse" and g["Tony Stark"] == "MASCULINE" and g["Tony"] == "MASCULINE"
                  and g["Natasha Romanoff / Black Widow"] == "FEMININE" and g["Happy Hogan"] == "MASCULINE"
                  and g["Nurse Joy"] == "UNKNOWN" and g["Pepper Potts"] == "FEMININE")
            # an unrelated wiki of the same name (no pages for this cast) is not used
            res2 = {"characters": [{"name": "Tom Townsend", "gender": "UNKNOWN"}, {"name": "Audrey Rouget", "gender": "UNKNOWN"}]}
            n2, w2 = mf.fill_from_fandom(res2, "Metropolitan")
            ok = ok and n2 == 0 and w2 is None
        finally:
            mf.fandom_api = old
        return ok, f"filled {n} from {wiki}: {g}; unrelated wiki used={w2}"
    check("cast genders from Fandom (offline fixture)", t_fandom)

    # 6w) review of 2242a00 (2026-12-06)
    def t_config_public():
        from ams_common import DEFAULTS, skill_root
        path = os.path.join(skill_root(), "ams_config.json")
        with open(path, encoding="utf-8-sig") as fh:
            raw = fh.read()
        shipped = json.loads(raw)
        personal = [w for w in (".gemini", ".exe", "Downloads") if w in raw]
        dash = shipped.get("dialogue_dash_position", DEFAULTS["dialogue_dash_position"])
        ok = not personal and dash == DEFAULTS["dialogue_dash_position"]
        return ok, (f"personal paths: {personal}; dash={dash} (default {DEFAULTS['dialogue_dash_position']}); "
                    "own settings belong in a file named by AMS_CONFIG")
    check("shipped ams_config.json is generic", t_config_public,
          "Keep ams_config.json as in ams_config.example.json; put your own paths in a file named by AMS_CONFIG.")

    def t_fandom_review():
        import time as _t
        import metadata_fetcher as mf
        cats = lambda *n: {"title": "X", "categories": [{"title": "Category:" + c} for c in n]}  # noqa: E731
        cases = {("People from Queens", "Avengers"): None, ("The Boys members", "Supes"): None,
                 ("Men in Black agents",): None, ("Heroes", "Avengers"): None,
                 ("Females", "People from Queens"): "FEMININE", ("Male characters", "Heroes"): "MASCULINE"}
        old = mf.fandom_api
        sent = []

        def no_parse(wiki, params, timeout=12):
            sent.append(params)
            if params["action"] == "parse":
                return {"parse": {"wikitext": ""}}
            if "clcontinue" not in params:  # first answer: one page, the rest of its categories later
                return {"query": {"pages": [{"title": "Peter Parker", "categories": [{"title": "Category:Spider-People"}]}]},
                        "continue": {"clcontinue": "1|Males", "continue": "||"}}
            return {"query": {"pages": [{"title": "Peter Parker", "categories": [{"title": "Category:Males"}]},
                                        {"title": "MJ", "categories": [{"title": "Category:Females"}]}]}}
        calls = []

        def slow(wiki, params, timeout=12):
            calls.append(timeout)
            _t.sleep(0.25)
            raise OSError("timed out")
        mf.fandom_api = no_parse
        try:
            got = {k: mf.fandom_gender("w", cats(*k)) for k in cases}
            wrong = {k: g for k, g in got.items() if g != cases[k]}
            sent.clear()
            pages = mf.fandom_pages("w", ["Peter Parker", "MJ"])
            cont = (mf.fandom_gender("w", pages.get("Peter Parker", {})) == "MASCULINE"
                    and mf.fandom_gender("w", pages.get("MJ", {})) == "FEMININE"
                    and "Category:Females" in sent[0].get("clcategories", ""))
            mf.fandom_api = slow
            t0 = _t.monotonic()
            res = {"characters": [{"name": f"Person {i}", "gender": "UNKNOWN"} for i in range(30)]}
            n, w = mf.fill_from_fandom(res, "The Long Show Title", budget=0.6)
            took = _t.monotonic() - t0
        finally:
            mf.fandom_api = old
        ok = not wrong and cont and n == 0 and w is None and took < 0.9 and all(t <= 0.6 for t in calls)
        return ok, (f"word-in-name categories wrong: {wrong}; continue followed + clcategories: {cont}; "
                    f"budget 0.6 s -> {took:.2f} s, {len(calls)} call(s)")
    check("Fandom: whole gender categories, continue, time budget", t_fandom_review)

    def t_out_ext():
        import contextlib
        import io
        import types
        from ams_run import fix_out_ext
        got = {}
        for s, o in (("e.en.vtt", "e.ar.srt"), ("e.en.ass", "e.ar.srt"), ("e.en.srt", "e.ar.vtt"),
                     ("e.en.ssa", "e.ar.ass"), ("e.en.srt", "e.ar.srt"), ("e.en.ass", "e.ar.ssa")):
            a = types.SimpleNamespace(source=s, out=o)
            with contextlib.redirect_stderr(io.StringIO()):
                fix_out_ext(a)
            got[f"{s}>{o}"] = a.out
        want = {"e.en.vtt>e.ar.srt": "e.ar.vtt", "e.en.ass>e.ar.srt": "e.ar.ass", "e.en.srt>e.ar.vtt": "e.ar.srt",
                "e.en.ssa>e.ar.ass": "e.ar.ass", "e.en.srt>e.ar.srt": "e.ar.srt", "e.en.ass>e.ar.ssa": "e.ar.ssa"}
        bad = {k: v for k, v in got.items() if want[k] != v}
        return not bad, f"wrong: {bad}" if bad else f"{len(got)} source/output pairs keep the source's format"
    check("output extension follows the source format (vtt too)", t_out_ext)

    def t_notes_review():
        import wire_packer as wp
        from ams_run import notes_summary
        src = write(p("nr.en.srt"), srt([(1, 3, "Remember Sokovia?"), (3.5, 5, "Sure.")]))
        out = p("wnr")
        wp.pack_file(src, out, 17.0, 3.5, 0.1, None, 150, False, False)
        write(os.path.join(out, "batches", "batch_001.ar.txt"), "[1] أتذكر سوكوفيا؟\n[2] طبعاً\n")
        long_note = "ملاحظة طويلة جداً " * 8
        write(os.path.join(out, "notes.txt"), "1 | سوكوفيا: دمّرها ألترون في Age of Ultron.\n"
              f"2 | {long_note}\n77 | رقم لا يوجد\n")
        res = wp.finish(out, p("nr.ar.srt"), False, cfg)
        tn = res.get("translator_notes") or {}
        txt = open(tn.get("file", ""), encoding="utf-8-sig").read() if tn.get("file") else ""
        summ = notes_summary(tn) if tn else {}
        anchored = "Age of Ultron.‏" in txt and "{\\an8}‏" in txt
        shortened = all(len(ln.replace("‏", "").replace("{\\an8}", "")) <= wp.NOTE_MAX_CHARS
                        for ln in txt.splitlines() if ln.startswith("{")) and "…" in txt
        ok = anchored and shortened and summ.get("unknown_ids") == [77] and summ.get("shortened_ids") == [2] \
            and wp.NOTE_MAX_CHARS == 60
        return ok, f"RLM after the end of a mixed note={anchored}; <=60 chars={shortened}; report={summ}"
    check("translator notes: RTL anchoring, 60-char limit, unknown ids shown", t_notes_review)

    def t_resync_cache():
        import ams_common as ac
        en1 = [(i * 4.0, i * 4.0 + 3, f"Line number {i} here.") for i in range(40)]
        en2 = [(20 + i * 5.7 + (i % 3), 20 + i * 5.7 + (i % 3) + 2, f"Line number {i} here.") for i in range(40)]
        es = [((i * 7.3) % 150 + 500, (i * 7.3) % 150 + 502, f"Línea número {i} aquí, gracias.") for i in range(40)]
        p1, p2, hp = write(p("rc.en1.srt"), srt(en1)), write(p("rc.en2.srt"), srt(en2)), write(p("rc.es.srt"), srt(es))
        count = p("rc_calls.txt")
        tool = write(p("fake_alass_rc.py"), "import sys,re\nR=r'\\d+:\\d+:\\d+,\\d+ --> \\d+:\\d+:\\d+,\\d+'\n"
                     f"open({count!r},'a').write('x')\n"
                     "ref=open(sys.argv[1],encoding='utf-8-sig').read()\noth=open(sys.argv[2],encoding='utf-8-sig').read()\n"
                     "it=iter(re.findall(R,ref))\nopen(sys.argv[3],'w',encoding='utf-8').write(re.sub(R,lambda m: next(it),oth))\n")
        ac.ALASS_CMD = [sys.executable, tool]
        try:
            first, _ = ac.resync_helper(p1, hp, cfg)
            t0 = os.path.getmtime(first)
            os.utime(hp, (t0 - 20, t0 - 20))
            os.utime(first, (t0 - 10, t0 - 10))
            os.utime(p2, (t0, t0))  # another English release chosen after the helper was re-timed
            second, note = ac.resync_helper(p2, hp, cfg)
            fits = ac.align_to([c for c in ac.parse_subtitle(p2, cfg) if c["text"]],
                               [c for c in ac.parse_subtitle(second, cfg) if c["text"]])[1]["usable"]
        finally:
            ac.ALASS_CMD = None
        runs = len(open(count).read()) if os.path.exists(count) else 0
        ok = first.endswith(".alass.srt") and second.endswith(".alass.srt") and runs == 2 and fits
        return ok, f"alass runs={runs} (cache older than the new English is not reused); {note}; fits new English={fits}"
    check("re-timed helper cache follows the English file", t_resync_cache)

    # 6x) gender / number / grammar false alarms and misses found in review (2026-12)
    def t_gender_review_fixes():
        from gender_number_checks import AR_2_FEM, ar_plain, has_ar_2_dual, has_ar_2_fem_imp, lost_dual
        from gender_number_checks import oracle_mismatch as om
        from scene_review import address_forms as af, judge
        silent = {
            "1 أنا لستُ متأكدة": om("أنا لستُ متأكدة", "No estoy segura"),
            "1 أنا أعرف": om("أنا أعرف", "Estoy segura"),
            "1 أعرفه (ه not ة)": om("أنا متأكد، أنا أعرفه", "Estoy seguro"),
            "2 policía": om("أنا شرطي", "Soy policía."),
            "3 pt «os» article": om("هل رأيتَ الأولاد؟", "Viu os meninos?"),
            "4 conmigo": om("هل أنتِ معي؟", "¿Estás conmigo?"),
            "5 حتما": has_ar_2_dual("حتما سيأتي"),
            "5 تسعين": AR_2_FEM.search(ar_plain("عمره تسعين سنة")),
            "6 Part 2": lost_dual("Part 2 of the story.", "الجزء 2 من القصة"),
            "6 2 a.m.": lost_dual("It's 2 a.m.", "الساعة 2 صباحاً"),
            "7 أن تأتي (masc)": af("أريدك أن تأتي معي")["fem"],
            "12 two addressed, dual": judge({"to_n": 2, "to_g": "X"}, "انتظرا!", "Wait, you two!"),
            "12 woman «أنا أعرف»": judge({"to_n": 0, "spk_g": "F"}, "أنا أعرف", "I know."),
            "12 woman «أنا بخير»": judge({"to_n": 0, "spk_g": "F"}, "أنا بخير", "I'm fine."),
        }
        caught = {
            "1 أنا متأكد vs segura": om("أنا متأكد", "Estoy segura"),
            "1 لست متأكداً vs segura": om("أنا لست متأكداً", "No estoy segura"),
            "3 es «os» clitic": om("أحبكَ", "Os quiero."),
            "6 2 أيام": lost_dual("2 days.", "2 أيام"),
            "7 لم تأتي": af("لماذا لم تأتي؟")["fem"],
            "7 أن تكتبي": af("عليك أن تكتبي")["fem"],
            "12 singular to two": judge({"to_n": 2, "to_g": "X"}, "اخرجي من هنا", "Get out of here!"),
            "12 woman «أنا كاذب»": judge({"to_n": 0, "spk_g": "F"}, "أنا كاذب", "I'm a liar."),
            "12 woman «أنا فخور»": judge({"to_n": 0, "spk_g": "F"}, "أنا فخور بك", "I'm proud of you."),
            "13 أرجوك اهدئي": has_ar_2_fem_imp("أرجوك اهدئي"),
        }
        bad = [f"silent:{k}" for k, v in silent.items() if v] + [f"caught:{k}" for k, v in caught.items() if not v]
        return not bad, f"wrong: {bad}" if bad else f"{len(silent)} traps silent, {len(caught)} errors caught"
    check("gender/number review fixes (oracle, dual, scene)", t_gender_review_fixes)

    def t_grammar_char_review_fixes():
        from grammar_checks import grammar_issues
        from ams_common import normalize_ar
        from character_gender import check_line, load_cast
        from scene_review import load_chars
        g = lambda a, s="": grammar_issues(normalize_ar(a), s, a)  # noqa: E731
        silent = {"8 ضربت رأسه": g("ضربت رأسه بحجر"), "8 قبلت وجهه": g("قبلت وجهه"), "8 هم الشرطة": g("هم الشرطة!"),
                  "8 أحضر معك الآخرين": g("أحضر معك الآخرين"), "9 اثنتين": g("اثنتين فقط"),
                  "9 أتفهمين": g("أتفهمين قصدي يا ماريا؟")}
        caught = {"8 تأذت مخلبك": g("هل تأذت مخلبكَ؟"), "8 لكن معي دولارين": g("لكن معي دولارين"),
                  "9 انتظرين": g("انتظرين هنا"), "9 اتركين": g("اتركين وشأني")}
        d = p("rv_cast.json")
        write(d, json.dumps({"characters": [{"name": "Sarah", "ar": "سارة", "gender": "F"},
                                            {"name": "Huda", "gender": "مؤنث"}, {"name": "Ali", "gender": "مذكر"}]},
                            ensure_ascii=False))
        cast = load_cast(d)
        silent.update({"10 Sarah's kids": check_line("أطفال سارة هنا", "Sarah's kids are here.", cast),
                       "10 سارة الأفضل": check_line("سارة الأفضل", "Sarah is the best.", cast)})
        caught["10 سارة الأعور"] = check_line("سارة الأعور", "One-eyed Sarah.", cast)
        chars = load_chars(d)
        bad = [f"silent:{k}" for k, v in silent.items() if v] + [f"caught:{k}" for k, v in caught.items() if not v]
        if chars[1:] != ["Huda (F)", "Ali (M)"]:
            bad.append(f"11 dossier genders {chars[1:]}")
        return not bad, f"wrong: {bad}" if bad else f"{len(silent)} traps silent, {len(caught)} errors caught, مؤنث=F"
    check("grammar + cast gender review fixes", t_grammar_char_review_fixes)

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
