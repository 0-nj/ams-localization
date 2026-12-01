#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Grammar checks that do not depend on who is speaking. Each rule was written for an error
found by hand in the golden set and measured there for false alarms (golden_eval.py).

grammar_issues(arabic, source="") -> [(key, reason)]
The Arabic is compared after normalize_ar (no diacritics, one alef form).

Rules:
  demonstrative   «هذا/هذه» right before «هم/هن/هما»: «أهذا هم» -> «أهؤلاء هم»
  pronoun_number  «هما/هم/هن» right before a singular definite noun in ـة: «هما الفتاة»
  verb_noun       a feminine past verb right before a masculine body part: «تأذت مخلبك»
  dual_predicate  a nominative dual body part with an accusative predicate and no كان:
                  «وعيناه صادقتين» -> «صادقتان»
  fronted_subject «معي/لدي/عندي…» followed by a dual in ـين: «معي دولارين» -> «دولاران»
  imperative_form an imperative in ـين (no such form): «استعدّين» -> «استعدّي / استعددن»
  tag_language    the English tag names one language and the Arabic another: [ENGLISH] -> «[العربية]»
  dual_plural_mix a plural verb with a dual adjective in construct: «خرجوا خاليي الوفاض» -> «خرجا خاليي»
  triple_letter   one letter typed three times: «يا لللعنة» -> «يا للعنة» (not drawn-out sounds: ههههه، ممم، آآآ)
"""
import re

AR = r"[ء-ي]"
W = AR + "+"


def _b(rx):
    """Arabic word boundaries."""
    return re.compile(r"(?<![ء-ي])" + rx + r"(?![ء-ي])")


DEMONSTRATIVE = _b(r"[او]?(?:ا)?(?:هذا|هذه)\s+(?:هم|هن|هما)")
PRONOUN_NUMBER = _b(r"(?:هما|هم|هن)\s+(ال" + AR + r"{2,}ة)")
MASC_BODY = ("مخلب", "راس", "قلب", "ظهر", "وجه", "انف", "فم", "صدر", "بطن", "جسد", "جسم", "دم",
             "شعر", "ذيل", "جناح", "عنق", "لسان", "اصبع", "كاحل", "معصم", "مرفق", "حلق", "جرح")
FEM_VERB_NOT = {"وقت", "بيت", "صوت", "موت", "تحت", "ست", "اخت", "بنت", "زيت", "سبت", "انت", "لست",
                "كنت", "ليت", "ثابت", "صامت", "ميت", "حوت", "توت", "قوت", "بات", "مات", "فات", "ذات",
                "سكت", "ثبت", "نبت", "كبريت", "عفريت", "بيروت", "يا_ليت", "حيث", "جئت", "رايت", "قلت",
                "فعلت", "اردت", "عرفت", "سمعت", "وجدت", "شعرت", "ظننت", "حاولت", "قررت", "نسيت"}
VERB_NOUN = _b(r"(" + AR + r"{2,}ت)\s+(?:ال)?(" + "|".join(MASC_BODY) + r")(ك|ه|ها|ي|كم|هم|نا)?")
DUAL_BODY = _b(r"(?:و|ف)?(?:عينا|يدا|قدما|اذنا|رجلا|ساقا|شفتا|كفا)(?:ه|ها|ك|ي|هما|كما|نا)?\s+(" + AR + r"{2,}(?:تين|ين))")
KANA = _b(r"(?:كان|كانت|كانا|كانتا|اصبح|اصبحت|اصبحتا|ظل|ظلت|ظلتا|بات|باتت|صار|صارت|صارتا|ليس|ليست|ليستا|يبدو|تبدو|تبدوان|بدت|بدا|جعل|جعلت|اري|ارى|رايت|وجدت|ان|إن|لكن|كان)")
FRONTED = _b(r"(?:معي|معك|معه|معها|معنا|معكم|لدي|لديك|لديه|لديها|لدينا|لديكم|عندي|عندك|عنده|عندها|عندنا|عندكم)\s+(" + AR + r"{3,}ين)")
FRONTED_OK = {"سنين", "حنين", "يمين", "مسكين", "سكين", "دين", "تين", "طين", "عجين", "كمين", "تخمين", "ثمين", "رهين", "تامين", "تعيين", "تدوين", "تلوين", "تمرين", "تكوين", "يقين", "جنين", "انين", "رنين", "طحين", "معين", "امين", "مبين", "حزين", "متين", "سمين", "كفين"}
IMPERATIVE = _b(r"(ا(?!ل)" + AR + r"{2,6}ين)")  # word-initial alef: the imperative
IMPERATIVE_OK = {"اثنين", "امين", "انين", "اليمين", "ايمين", "اسفين", "ارين"}
LANGS = {"ENGLISH": "الانجليزية", "SPANISH": "الاسبانية", "FRENCH": "الفرنسية", "JAPANESE": "اليابانية",
         "GERMAN": "الالمانية", "ITALIAN": "الايطالية", "RUSSIAN": "الروسية", "CHINESE": "الصينية",
         "MANDARIN": "الصينية", "KOREAN": "الكورية", "ARABIC": "العربية", "PORTUGUESE": "البرتغالية",
         "HINDI": "الهندية", "TURKISH": "التركية", "LATIN": "اللاتينية", "HEBREW": "العبرية", "PERSIAN": "الفارسية"}
AR_LANGS = set(LANGS.values()) | {"الانكليزية", "الإنجليزية"}
SRC_TAG = re.compile(r"^\W*[\[(]\s*(?:SPEAKING\s+|IN\s+)?([A-Z]+)\s*[\])]\W*$", re.I)


TRIPLE = re.compile(r"([بتثجدذصضطظعغفقكلن])\1\1")


# plural past verb (…وا), then within three words an adjective in the dual construct (…يي + ال)
PLURAL_DUAL_MIX = _b(r"(" + AR + r"{2,}وا)((?:\s+" + AR + r"+){0,2})\s+(" + AR + r"{2,}يي)\s+ال" + AR + "+")


def grammar_issues(arabic_n, source="", raw=""):
    """arabic_n: the Arabic line after normalize_ar; raw: the same line with its diacritics
    (optional, tells «حوّلتُ» from «حوّلتْ»). Returns [(key, reason)]."""
    out = []
    t = arabic_n.replace("\\N", " ")
    if DEMONSTRATIVE.search(t):
        out.append(("grammar_demonstrative", "Grammar(«هذا/هذه هم»: اسم الإشارة للجمع «هؤلاء»)"))
    m = PRONOUN_NUMBER.search(t)
    if m and not m.group(1).endswith("ات"):
        out.append(("grammar_pronoun_number", f"Grammar(ضمير مثنى/جمع مع مفرد «{m.group(0)}»: طابق العدد)"))
    for m in VERB_NOUN.finditer(t):
        v = m.group(1)
        base = v[1:] if v[0] in "وف" and len(v) > 4 else v
        # «حوّلتُ جسدي»: my body, so the verb is «I», not «she»
        if m.group(3) in ("ي", "نا") or re.search(re.escape(v[-2:]).replace("ت", "ت[\u064e\u064f\u0650]"), raw or ""):
            continue
        if base not in FEM_VERB_NOT and v not in FEM_VERB_NOT and not base.endswith(("ات", "يت", "وت")):
            out.append(("grammar_verb_noun", f"Grammar(«{m.group(0)}»: «{m.group(2)}» مذكر والفعل مؤنث)"))
            break
    m = DUAL_BODY.search(t)
    if m:
        before = t[:m.start()].split()[-2:]
        if not any(KANA.fullmatch(w) or KANA.fullmatch(w[1:]) for w in before):
            out.append(("grammar_dual_predicate", f"Grammar(«{m.group(0)}»: خبر المثنى مرفوع «ان/تان» ما لم تسبقه كان أو إن)"))
    m = FRONTED.search(t)
    if m and m.group(1) not in FRONTED_OK and not m.group(1).endswith("يين"):
        out.append(("grammar_fronted_subject", f"Grammar(«{m.group(0)}»: المبتدأ المؤخر مرفوع «ان/ون»)"))
    for m in IMPERATIVE.finditer(t):
        w = m.group(1)
        clause_start = re.search(r"(?:^|[-–—،.!؟:])\s*$", t[:m.start()])
        # «أتفهمين / أيعرفون»: a question alef before a present verb, not an imperative
        if clause_start and w[1] not in "تين" and w not in IMPERATIVE_OK and not w.endswith("يين"):
            out.append(("grammar_imperative", f"Grammar(«{w}»: لا يوجد أمر بـ«ين»؛ للمفردة «ي» وللجمع المؤنث «ن»)"))
            break
    m = PLURAL_DUAL_MIX.search(t)
    if m:
        out.append(("grammar_dual_plural", f"Grammar(«{m.group(1)} … {m.group(3)}»: الفعل جمع والصفة مثنى، "
                                         f"طابق العدد: «خرجا خاليي الوفاض»)"))
    m = TRIPLE.search(t)
    if m:
        w = next((x for x in t.split() if m.group(0) in x), m.group(0))
        out.append(("spelling_triple", f"Spelling(«{w}»: حرف مكرر ثلاث مرات)"))
    sm = SRC_TAG.match(source.strip()) if source else None
    if sm and sm.group(1).upper() in LANGS:
        want = LANGS[sm.group(1).upper()]
        got = [l for l in AR_LANGS if l in t]
        if got and want not in got and not (want == "الانجليزية" and "الانكليزية" in got):
            out.append(("tag_language", f"Tag(الأصل [{sm.group(1)}] = «{want}»، لا «{got[0]}»)"))
    return out
