#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS gender / number cross-checks (shared by arabic_post_qa.py and scene_review.py).

Single source of truth for Arabic 2nd-person morphology (masculine, feminine, dual, plural)
and Spanish/Portuguese oracle cross-checks:

1. has_ar_2_plur / has_ar_2_dual / has_ar_2_fem_imp
   Shared morphology helpers used by both oracle_mismatch() and scene_review.py.
2. oracle_mismatch(arabic, oracle) -> list of reasons
   The Spanish/Portuguese oracle line states something explicitly; the Arabic contradicts it.
   - Speaker gender : "estoy segura / cansada", "obrigada", "soy tonta"  vs  "أنا متأكد" (no ة)
   - Addressee gender: "estás lista", "eres guapa", "te ves cansado"     vs  أنتَ/ـكَ/ـتَ  or  أنتِ/ـكِ/ـتِ/تـ..ين
   - Addressee number: tú-forms (sabes, te, tu, contigo)  vs  Arabic plural (أنتم/ـكم/تـ..ون/ـوا)
                       vosotros/ustedes/vocês/-áis/-éis   vs  Arabic singular-only (أنتَ/أنتِ/ـكَ/ـكِ)
3. lost_dual(source, arabic) -> reason or None
   Source says two/both/twice/you two; the Arabic has no dual form at all, or writes "2 أيام".
"""
import re

from ams_common import ALEF_RE, INVISIBLE_RE, TAG_RE

# ------------------------------------------------------------------ Arabic side

def _raw_clean(s):
    """Tag-free and BiDi-free text, preserving hamza (أ/إ/آ vs ا) and diacritics."""
    s = TAG_RE.sub("", s or "").replace("\\N", " ").replace("\\h", " ")
    return INVISIBLE_RE.sub("", s)


def _norm_alef(s):
    return ALEF_RE.sub("ا", s)


def _strip_diac(s):
    return re.sub(r"[ً-ْ]", "", s)


def ar_plain(s):
    """Tag-free, BiDi-free, alef-unified, diacritics KEPT (أنتَ / لكِ carry the gender)."""
    return _norm_alef(_raw_clean(s))


W = r"[ء-يً-ْ]"
END = r"(?=$|[\s،؟!.…:؛\"»)\-—])"
# Clause start: line start, after punctuation, or after يا / ثم / الآن / هيا / أرجوك
# (alef class: the same pattern runs on raw text with hamza and on alef-normalised text)
CL_WORDS = r"(?:يا|ثم|و?ال[اآ]ن|هيا|رجاء[ًٌ]?|[اأ]رجوك[َِ]?)"
CL = r"(?:^|[،؟!.…:؛\-—«\"(]\s*|(?:^|\s)" + CL_WORDS + r"\s+)"

NOT_FEM_IN = ("تامين", "تعيين", "تخمين", "تخزين", "تدخين", "تحسين", "تكوين",
              "تلوين", "تزيين", "تسخين", "تمكين", "تضمين", "تموين", "تدوين", "تنين",
              # number words (تسعين، اثنتين...)
              "تسعين", "عشرين", "ثلاثين", "اربعين", "خمسين", "ستين", "سبعين", "ثمانين", "اثنتين")
AR_2_MASC = re.compile(rf"(?:^|\s)انتَ|{W}+[كت]َ(?=$|[\s،؟!.…:؛\"»)\-])")
AR_2_FEM = re.compile(
    rf"(?:^|\s)انتِ|{W}+[كت]ِ(?=$|[\s،؟!.…:؛\"»)\-])"
    rf"|(?:^|\s)[وفا]?(?!(?:{'|'.join(NOT_FEM_IN)}){END})ت{W}{{2,}}ين(?=$|[\s،؟!.…:؛\"»)\-])"
)
AR_2_SING = re.compile(r"(?:^|\s)انت[َِ]?" + END + r"|[ء-ي][كت][َِ]" + END)
AR_1_ADJ = re.compile(r"(?:^|\s)(?:انا(?:\s+(?:لست|كنت|صرت|اصبحت|لم\s+اعد|ما\s+زلت|مازلت)ُ?)?"
                      r"|لستُ|كنتُ|صرتُ|اصبحتُ|اشعر\sبانني|اظنني)\s+([ء-يً-ْ]+)")
# a word after «أنا» starting like a verb (أعرف، سأذهب، تأخرت) or a preposition (بخير، لك) is no adjective
SELF_NOT_ADJ = re.compile(r"^(?:[بلكف][ء-ي]{2,}|س[اينت][ء-ي]+|[اينت][ء-ي]{2,})$")
# gendered self-descriptions that start with one of those letters (أنا كاذب / فخور / بريء / نادم)
SELF_ADJ_WORDS = {
    "اسف", "احمق", "اعمى", "اصم", "ابكم", "اخرس", "اعرج", "كاذب", "كسول", "كبير", "كريم", "كئيب", "كافر",
    "فخور", "فرح", "فرحان", "فاشل", "فقير", "فاسد", "فضولي", "بريء", "بارع", "بطيء", "بخيل", "بائس", "بدين",
    "بطل", "لطيف", "لئيم", "نادم", "نائم", "نظيف", "نزيه", "نحيف", "نشيط", "نذل", "تائه", "تافه", "تعبان",
    "تعيس", "يائس", "يتيم", "ثمل", "ثملان",
}
SELF_PREP_PHRASE = re.compile(r"^(?:بال|لل|كال|فال)|^(?:بخير|بحاجة|بامان|بمفردي|بانتظار|بحال|بصحة|بخطر|بحالة|"
                              r"بجانبك|بجانبه|بجانبها|بداخل|لدي|لست|لن|لم|لك|له|لها|فقط|في|فيه|فيها|كذلك|كما)$")
EN_I_ADJ = re.compile(
    r"\bI(?:'m| am| was|'ve been| feel| felt| became)\s+(?:(?:so|very|really|not|too|just|such|a|an|the|still|"
    r"always|never|quite|pretty|totally|completely|kind of|a bit|a little|being|your|his|her)\s+)*"
    r"(?!(?:going|gonna|about|trying|supposed|here|there|in|on|at|with|from|out|off|back|home|fine|okay|ok|"
    r"alright|well|good|safe|sorry|late|done|sure)\b)[a-z]+(?<!ing)\b", re.I)


def self_adj_ok(w, adj_mode=False):
    """w (alef-normalised, no diacritics) after «أنا» can describe the speaker. adj_mode: the English/oracle
    says «I'm + adjective», so ب/ل/ك/ف/ن/ت words count unless they look like a verb or a preposition."""
    if w in SELF_ADJ_WORDS or (w.endswith("ة") and w[:-1] in SELF_ADJ_WORDS) or w in ("حمقاء", "عمياء", "صماء"):
        return True
    if not SELF_NOT_ADJ.match(w):
        return True
    if not adj_mode or re.match(r"^(?:[اي]|س[اينت])", w) or w.endswith("ت") or SELF_PREP_PHRASE.search(w):
        return False
    return True

# ---- Feminine imperative (keeps همزة القطع أ distinct from همزة الوصل ا)
FEM_IMP = re.compile(CL + r"[وف]?(?!ال)(?:[اأإآ][ء-ي]{2,}|تعال|تفضل)ي" + END)
NOT_FEM_IMP_END = re.compile(r"(?:ني|تي|ائي|اي|وي|ري|كي|بي|دي|يي)$")
NOT_FEM_IMP_WORD = {
    "امعي", "الي", "اعني", "ادري", "اجلي", "انمي", "ابي", "اخي", "امي",
    # possessive nouns with 1st-person ياء المتكلم (my X)
    "اسمي", "ابني", "ابنتي", "اهلي", "ارضي", "امري", "المي", "املي", "اذني", "انفي",
    "اصلي", "احلامي", "ايامي", "اشيائي", "اسراري", "اغراضي", "اعدائي", "اعمالي",
    "افعالي", "اخطائي", "اصواتي", "اقدامي", "اكتافي", "اصابعي", "اسناني", "اعصابي",
    "اموالي", "احوالي", "اوقاتي", "اطفالي", "اخوتي", "انفاسي", "اعماقي", "اجفاني",
    "اضلاعي", "اوهامي", "افكاري", "اوراقي",
    "الهي", "الاهي", "اختي", "اصدقائي", "اخواني", "اولادي", "اصحابي", "احبائي",
}
# 1st-person present of defective verbs (المضارع الناقص المبدوء بهمزة قطع أ):
# their feminine imperative starts with hamzat wasl (ا) or drops alef (غطّي/سمّي), never أ.
NOT_FEM_IMP_QAT = {
    "اقضي", "اغطي", "اسمي", "امشي", "احمي", "ابكي", "احكي", "ارمي", "ابني", "اجري",
    "اصلي", "اغني", "اربي", "اشتري", "ارتدي", "انتهي", "اختفي", "التقي", "اشتكي",
    "انوي", "امضي", "اروي", "اطوي", "اشفي", "افدي", "اجني", "ادري", "اعني", "اخلي",
    "اعدي", "اودي", "اؤدي", "اسوي", "استحي", "استدعي", "استغني", "استلقي", "اعتني",
    "اقتدي", "اهتدي", "اكتفي", "احتسي", "ارتضي", "اقتضي", "اجاري", "اداوي", "اعاني",
    "الاقي", "انادي", "اواسي", "اداري", "اراعي", "اعادي", "اغالي", "اوالي", "احابي",
    "اعفي", "اغلي", "اقلي", "اغشي", "اثني", "ادلي", "احظي", "اهذي", "اتقي",
}
AMBIG_FEM_IMP_QAT = {"اعطي", "انهي", "القي", "اخفي", "ابدي", "اهدي", "ارضي", "اغري", "اوفي", "اؤذي"}
AT_FEM_IMP_KEEP = {"اتمي", "اتقني", "اتبعي"}

# ---- 2nd-person plural (unified between oracle_mismatch and scene_review)
NOT_KUM = (
    "كم", "وكم", "فكم", "ابكم",
    "حكم", "يحكم", "تحكم", "نحكم", "احكم", "حاكم", "محكم", "متحكم",
    "تتحكم", "يتحكم", "اتحكم", "نتحكم", "ستتحكم", "سيتحكم",
    "يحاكم", "تحاكم", "نحاكم", "احاكم", "يتحاكم", "تتحاكم",
    "استحكم", "يستحكم", "تستحكم", "نستحكم", "مستحكم",
    "تراكم", "يتراكم", "تتراكم", "متراكم",
)
NOT_KUM_RE = re.compile(
    r"^(?:ال|وال|بال|فال|لل|كال)"
    r"|^(?:[وف]?كم|[وفسبل]?ابكم)$"
    r"|^(?:[وفسبل]?)(?:حكم|حاكم|محكم|احكم|تحكم|يحكم|نحكم|متحكم|تتحكم|يتحكم|اتحكم|نتحكم|"
    r"يحاكم|تحاكم|نحاكم|احاكم|يتحاكم|تتحاكم|استحكم|يستحكم|تستحكم|نستحكم|مستحكم|"
    r"تراكم|يتراكم|تتراكم|متراكم)$"
)
NOT_TUM = {"اهتم", "يهتم", "تهتم", "نهتم", "اتم", "يتم", "تتم", "ختم", "كتم", "حتم", "خاتم", "ماتم", "مأتم", "مهتم"}
NOT_PLUR_UN = {
    "تعاون", "تتعاون", "تهاون", "تتهاون",
    "تليفون", "تلفون", "تلفزيون", "تريليون", "تيفلون",
    "تايكون", "تايسون", "تيرون", "تومسون", "تورنتون", "تشارلتون", "تيمون",
}
EN_T_ON_RE = re.compile(r"\bt[a-z]{2,}(?:on|one|oon|own)\b", re.I)
AR_TO_LAT = {
    "ب": "bp", "ت": "td", "ث": "t", "ج": "jg", "ح": "h", "خ": "hk", "د": "dt", "ذ": "td",
    "ر": "r", "ز": "zs", "س": "scz", "ش": "s", "ص": "s", "ض": "d", "ط": "t", "ظ": "z",
    "ف": "fv", "ق": "qk", "ك": "kc", "ل": "l", "م": "m", "ن": "n", "ه": "h",
}
IMP_WA_RE = re.compile(CL + r"([وف]?(?:[اأإآ][ء-ي]{2,}|تعال|تفضل|اجلس|قف)وا)" + END)
NOT_IMP_WA = {
    "اوقعوا", "ارادوا", "اصبحوا", "اخذوا", "اكلوا", "ادركوا", "اصيبوا", "انهكوا",
    "اخطاوا", "اخطؤوا", "اعلنوا", "اضافوا", "انكروا", "اتفقوا", "انتهوا", "اختفوا",
    "انهاروا", "انفجروا", "اجتمعوا", "انقسموا", "انصدموا", "استقالوا", "استنتجوا",
    "استغرقوا", "استفادوا", "استمروا", "اعتقدوا", "اعتادوا", "اكتشفوا", "التقوا",
    "التقطوا", "انقضوا", "اثاروا", "ادعوا", "اصروا", "امضوا", "انجزوا", "انفقوا",
}
EN_THEY = re.compile(r"\b(?:they|them|their|theirs|themselves|they're|they've|they'd|they'll)\b", re.I)
AMBIG_WA_PREFIX = re.compile(r"^(?:ان|ات|است|ا[ء-ي]ت)")
EN_IMP_HINT = re.compile(
    r"(?:^|[.!?\-—/]\s*)(?:(?:hey|oh|no|well|now|just|so|ok|okay|please|come on|all right|alright|man|guys)[,!.]?\s+)*"
    r"(?:wait|stop|go|come|get|stay|run|look|listen|keep|leave|move|sit|stand|watch|hold|put|let|take|give|tell|"
    r"call|open|close|shut|hurry|relax|calm|check|follow|bring|show|make|do|don't|dont|drop|freeze|turn|push|"
    r"pull|pick|grab|catch|throw|hide|back|duck|step|walk|start|finish|cover|hang|lower|raise|save|rest|behave|"
    r"excuse|forgive|welcome|believe|trust|hear|see|think|remember|forget|try|help|kill|shoot|fire|quit|focus)\b",
    re.I,
)
PLUR_CORE = re.compile(
    r"(?:^|\s)(?:انتم|انتن)" + END
    + r"|(?:^|\s)(?:لم|لن|ان|لا|كي|حتى|ل)\s*ت[ء-ي]{2,}وا" + END
    + r"|" + CL + r"[وف]?ا(?!ت)[ء-ي]{2,}و(?:ني|نا|ه|ها|هم)" + END
    + r"|(?:^|\s)[ء-ي]+تمو(?:ني|نا|ه|ها|هم)" + END
)

# Backwards-compatible compiled regexes (prefer has_ar_2_plur / has_ar_2_dual for full accuracy)
AR_2_PLUR = re.compile(
    r"(?:^|\s)(?:انتم|انتن)" + END
    + r"|(?:^|\s)(?!(?:" + "|".join(NOT_KUM) + r")" + END + r")(?!ال|وال|بال|فال|لل)[ء-ي]+كم" + END
    + r"|(?:^|\s)(?!(?:" + "|".join(NOT_TUM) + r")" + END + r")(?!ال|وال|بال|فال|لل)[^\sتي][ء-ي]{2,}تم" + END
    + r"|(?:^|\s)(?!(?:" + "|".join(NOT_PLUR_UN) + r")" + END + r")[وفا]?ا?ت[ء-ي]{2,}ون" + END
    + r"|" + CL + r"(?!(?:" + "|".join(NOT_IMP_WA) + r")" + END + r")[وف]?(?:ا[ء-ي]{2,}|تعال|تفضل|اجلس|قف)وا" + END
    + r"|(?:^|\s)(?:لم|لن|ان|لا|كي|حتى|ل)\s*ت[ء-ي]{2,}وا" + END
    + r"|" + CL + r"[وف]?ا(?!ت)[ء-ي]{2,}و(?:ني|نا|ه|ها|هم)" + END
    + r"|(?:^|\s)[ء-ي]+تمو(?:ني|نا|ه|ها|هم)" + END
)

NOT_DUAL_AN = {"تعبان", "ترجمان", "تومان", "تيتان", "تايوان", "تلفان", "تبان", "تيجان", "اثنتان", "ثمان"}
NOT_DUAL_KMA = {"كما", "حتما", "ختما", "حكما"}  # adverbs / nouns ending in كما or تما
AR_2_DUAL = re.compile(
    r"(?:^|\s)انتما" + END
    + r"|(?:^|\s)(?![وف]?(?:" + "|".join(NOT_DUAL_KMA) + r")" + END + r")[ء-ي]+(?:كما|تما)" + END
    + r"|(?:^|\s)(?!(?:" + "|".join(NOT_DUAL_AN) + r")" + END + r")[وفا]?ا?ت[ء-ي]{2,}ان" + END
    + r"|(?:^|\s)(?:تعاليا|ابقيا|اخرجا|خذا|اذهبا|افعلا)" + END
)


def has_ar_2_fem_imp(text, source="", names=()):
    """Feminine 2nd-person imperative (ابقي، اهدئي، أسرعي), excluding ياء المتكلم & 1st-person أ...ي."""
    raw_nd = _strip_diac(_raw_clean(text))
    for m in FEM_IMP.finditer(raw_nd):
        toks = m.group(0).split()
        w_raw = re.sub(r"^[^ء-ي]+", "", toks[-1]) if toks else ""
        w_raw = re.sub(r"^[وف](?=[اأإآ])", "", w_raw)
        if not w_raw:
            continue
        # vocative «يا إلهي / يا أمي / يا أخي»: ياء المتكلم after يا is never an imperative
        if re.search(r"(?:^|\s)يا\s+$", raw_nd[:m.end() - len(toks[-1])]):
            continue
        w_norm = _norm_alef(w_raw)
        if NOT_FEM_IMP_END.search(w_norm) or w_norm in NOT_FEM_IMP_WORD or w_norm in names:
            continue
        if w_raw.startswith("أ"):
            tail = raw_nd[m.end():]
            cl_end = re.search(r"[،.!؟…؛\n]", tail)
            if cl_end and cl_end.group(0) == "؟":
                continue  # أغطي ظهرك؟ / أتسمي هذا عملاً؟
            if w_raw.startswith("أت") and w_norm not in AT_FEM_IMP_KEEP:
                continue  # interrogative أ + masculine present ت...ي
            # 1st-person present (أقضي / أغطي) only when the English says "I"; «أمشي معي» for
            # "Walk with me" is a feminine imperative with a wrong hamza, and still counts
            if (w_norm in NOT_FEM_IMP_QAT or w_norm in AMBIG_FEM_IMP_QAT) and \
                    (not source or re.search(r"\b(?:I|I'm|I'll|I'd|I've)\b", source)):
                continue
        return True
    return False


def has_plur_kum(plain):
    """2nd-person plural pronoun -كم (لكم، معكم، ظهوركم), excluding حكم/تتحكم/تراكم/كم/أبكم."""
    for w in re.findall(r"[ء-ي]+", plain):
        if not w.endswith("كم") or len(w) < 3:
            continue
        if NOT_KUM_RE.match(w):
            continue
        return True
    return False


def has_past_plur(plain):
    """2nd-person plural past فعلتم / وفعلتم, excluding أهتم / ختم / كتم / المعتم / مهتم."""
    for w in re.findall(r"[ء-ي]+", plain):
        if not w.endswith("تم"):
            continue
        core = w[1:] if w[0] in "وفبل" and len(w) >= 4 else w
        if core in NOT_TUM or w in NOT_TUM or core.startswith("ال") or len(core) < 4 or core[0] in "تي":
            continue
        return True
    return False


def _matches_t_on_loanword(w_core, source):
    if not source:
        return False
    mid = [c for c in w_core[1:-2] if c in AR_TO_LAT]
    if not mid:
        return False
    for m in EN_T_ON_RE.finditer(source):
        en_w = m.group(0).lower()
        pos, ok = 1, True
        for ch in mid:
            found = -1
            for o in AR_TO_LAT[ch]:
                idx = en_w.find(o, pos)
                if idx != -1 and (found == -1 or idx < found):
                    found = idx
            if found == -1:
                ok = False
                break
            pos = found + 1
        if ok:
            return True
    return False


def has_plur_tun(plain, source="", names=()):
    """2nd-person plural imperfect ت...ون, excluding verbal nouns (تعاون) and T...on loanwords (تيفلون)."""
    for m in re.finditer(r"(?:^|\s)([وفا]?ا?ت[ء-ي]{2,}ون)" + END, plain):
        w = m.group(1)
        core = re.sub(r"^[وفا]+(?=ت)", "", w)
        if core in NOT_PLUR_UN or w in NOT_PLUR_UN or core in names or w in names:
            continue
        if _matches_t_on_loanword(core, source):
            continue
        return True
    return False


def has_plur_imp_wa(raw_nodiac, source=""):
    """2nd-person plural imperative ا...وا, filtering out 3rd-person past verbs (أوقعوا، انتهوا)."""
    for m in IMP_WA_RE.finditer(raw_nodiac):
        w_raw = re.sub(r"^[وف](?=[اأإآ])", "", m.group(1))
        w_norm = _norm_alef(w_raw)
        if w_norm in NOT_IMP_WA:
            continue
        # a form shared by the past and the imperative (أنهوا، انصرفوا) is read as past only
        # when the English has a 3rd-person plural subject and no order
        is_ambig = w_raw.startswith("أ") or bool(AMBIG_WA_PREFIX.match(w_norm))
        if is_ambig and source and EN_THEY.search(source):
            if not (EN_IMP_HINT.search(source) or "!" in source
                    or re.search(r"\byou (?:guys|all|people|two|both)\b|\by'all\b", source, re.I)):
                continue
        return True
    return False


# «أن تقتلوني»: 2nd plural subjunctive with an object. Not a singular weak verb in و (أن تدعوني)
SUBJ_PLUR_OBJ = re.compile(r"(?:^|\s)[وف]?(?:لم|لن|ان|كي|حتى|ل)\s*ت([ء-ي]{2,})و(?:ني|نا|ه|ها|هم)" + END)
WEAK_WAW = {"دع", "رج", "شك", "غز", "تل", "مح", "نج", "عف", "بد", "خط", "له", "حب", "سم", "رن", "هف", "صح", "قس"}


def has_plur_subj_obj(plain):
    return any(m.group(1) not in WEAK_WAW for m in SUBJ_PLUR_OBJ.finditer(plain))


def has_ar_2_plur(text, source="", names=()):
    """Unified 2nd-person plural detector shared by oracle_mismatch and scene_review."""
    raw_nd = _strip_diac(_raw_clean(text))
    plain = _norm_alef(raw_nd)
    plur = (bool(PLUR_CORE.search(plain)) or has_plur_kum(plain)
            or has_plur_tun(plain, source, names)
            or has_plur_imp_wa(raw_nd, source) or has_past_plur(plain) or has_plur_subj_obj(plain))
    # «أتدعوني إلى شراب؟»: question أ + present, not a plural imperative
    if plur and plain.rstrip().endswith("؟") and not re.search(r"(?:^|\s)(?:انتم|[ء-ي]+كم|[ء-ي]+تم)" + END, plain):
        if re.search(r"(?:^|\s)ات[ء-ي]{2,}و(?:ني|نا|ه|ها|هم)" + END, plain) and not has_plur_tun(plain, source, names):
            plur = False
    return plur


def has_ar_2_dual(text):
    """Unified 2nd-person dual detector (excludes وكما/فكما and nouns like تعبان/ترجمان)."""
    a = ar_plain(text)
    for m in AR_2_DUAL.finditer(a):
        w = _strip_diac(m.group(0).strip())
        core = re.sub(r"^[وفا]+(?=ت)", "", w)
        if re.sub(r"^[وف]", "", w) in NOT_DUAL_KMA or core in NOT_DUAL_AN or w in NOT_DUAL_AN:
            continue
        return True
    return False


# ------------------------------------------------------------------ oracle side (es / pt)

ES_STOP = (r"(?!(?:una|unas|uno|unos|la|las|lo|los|mi|tu|su|nada|toda|todas|todo|todos|esta|estas|esto|esa|esas|eso|aquella|otra|otras|otro|otros|para|ahora|casa|cosa|hora|algo|nuevo|nueva|poco|mucho|demasiado|bastante|como|pero|claro|cerca|fuera|dentro|encima|ninguna|ninguno|minha|uma|um|muito|pouco|tudo|medio|media|meio|demasiada|"
           r"conmigo|contigo|consigo|comigo|arriba|abajo|afuera|adentro|debajo|delante|tampoco|luego|nunca|"
           r"testigo|miembro|modelo)\b)")
ES_NEUTRAL = (r"(?![a-záéíóúñç]{2,}(?:ista|istas)\b)(?![a-záéíóúñç]*(?:idiota|idiotas|hipócrita|hipócritas|psicópata|atleta|poeta|cosmopolita|agrícola|belga|indígena|demócrata|burócrata|aristócrata|rata|pirata|gorila|cerda|bestia|persona|víctima|estrella|"
              r"policía|policías|policia|guía|guías|guia|pediatra|pediatras|psiquiatra|psiquiatras|astronauta|"
              r"astronautas|colega|colegas|terapeuta|terapeutas|homicida|suicida|espía|espías|espia|guardia|"
              r"centinela|recluta|camarada|compatriota|patriota)\b)")
FEM_NOUN_AFTER = r"(?!\s+(?:persona|personas|gente|víctima|víctimas|criatura|estrella|figura|pareja|bestia|pessoa|pessoas)\b)"
ES_ADJ_FEM = ES_STOP + ES_NEUTRAL + r"[a-záéíóúñç]{3,}as?\b" + FEM_NOUN_AFTER + r"|obrigada"
ES_GERUND = r"(?![a-záéíóúñç]*(?:ando|iendo|yendo)\b)"
ES_ADJ_MASC = ES_STOP + ES_GERUND + r"[a-záéíóúñç]{3,}os?|obrigado"
ES_1 = r"(?:estoy|estaré|soy|seré|me siento|quedé|estou|sou|fiquei|me sinto)"
ES_2 = r"(?:estás|estabas|estarás|eres|eras|serás|pareces|te ves|te sientes|(?:debes|debías|pareces|puedes)\s+(?:estar|sentirte|ser)|você está|você é|tu estás|tu és|ficaste)"
ORACLE_SPK_FEM = re.compile(rf"\b{ES_1}\s+(?:muy\s+|tan\s+|un poco\s+|bastante\s+|muito\s+)?(?:{ES_ADJ_FEM})\b|\bobrigada\b", re.I)
ORACLE_SPK_MASC = re.compile(rf"\b{ES_1}\s+(?:muy\s+|tan\s+|un poco\s+|bastante\s+|muito\s+)?(?:{ES_ADJ_MASC})\b|\bobrigado\b", re.I)
ORACLE_ADR_FEM = re.compile(rf"\b{ES_2}\s+(?:muy\s+|tan\s+|un poco\s+|bastante\s+|muito\s+)?(?:{ES_ADJ_FEM})\b", re.I)
ORACLE_ADR_MASC = re.compile(rf"\b{ES_2}\s+(?:muy\s+|tan\s+|un poco\s+|bastante\s+|muito\s+)?(?:{ES_ADJ_MASC})\b", re.I)
ORACLE_SING = re.compile(
    r"\b(?:tú|te|ti|contigo|tu|tus|tuyo|tuya|sabes|quieres|puedes|tienes|eres|estás|crees|piensas|dices|haces|"
    r"vas|has|necesitas|conoces|sientes|entiendes|recuerdas|você|teu|tua|queres|sabes)\b"
    # 2nd singular preterite: mataste, dijiste, viste (not contraste, triste, existe, insiste…)
    r"|\b(?!(?:contraste|baste|engaste|desgaste|traste|triste|chiste|existe|insiste|resiste|consiste|asiste|"
    r"desiste|persiste|subsiste)\b)[a-záéíóúñ]{2,}(?:aste|iste)\b"
    # 2nd singular after que + clitic: que me mates, que te vayas, que lo pases
    r"|\bque\s+(?:me|te|nos|lo|la|le|los|las)\s+[a-záéíóúñ]{3,}(?:es|as)\b", re.I)
ORACLE_PLUR = re.compile(
    r"\b(?:vosotros|vosotras|os|vuestro|vuestra|vuestros|vuestras|ustedes|vocês|vós|sois|estáis|"
    r"[a-záéíóúñ]{2,}(?:áis|éis)|"
    r"(?!\w*(?:dad|tad)\b)(?!(?:usted|pared|red|sed|césped|huésped|merced|madrid|david|alud|salud|laúd)\b)"
    r"[a-záéíóúñ]{2,}(?:ad|ed|id))\b", re.I)

NAME_LIKE = {"fred", "ted", "ed", "ned", "brad", "chad", "david", "reed", "sid", "ahmed", "mohamed", "said",
             "rod", "todd", "ford", "hated", "red", "bed", "need", "madrid", "trinidad"}


# Portuguese-only words (not «no», «da», «dos», «está»: Spanish has them too)
PT_HINT = re.compile(r"[ãõç]|\b(?:você|vocês|não|é|estão|eu|ele|ela|eles|elas|um|uma|uns|umas|do|na|nas|em|com|"
                     r"isso|isto|muito|também|então|agora|meu|minha|seu|sua|foi|tem|vou|vai|sou|estou|viu|pra|"
                     r"obrigad[oa])\b", re.I)


def _os_is_article(oracle, m):
    """«os» is the Spanish 2nd plural clitic (os quiero) only in Spanish; in Portuguese it is the
    article (os meninos), followed by a plural noun in -s."""
    if PT_HINT.search(oracle):
        return True
    nxt = re.match(r"\s+([a-záéíóúñçãõâêô]+)", oracle[m.end():])
    return bool(nxt) and nxt.group(1).lower().endswith("s") and \
        not re.search(r"(?:mos|is|ís)$", nxt.group(1).lower())


def _plural_hits(oracle, source_words):
    """ORACLE_PLUR matches minus words that are names/English (they also appear in the source)."""
    return [m.group(0) for m in ORACLE_PLUR.finditer(oracle)
            if m.group(0).lower() not in source_words and m.group(0).lower() not in NAME_LIKE
            and not (m.group(0).lower() == "os" and _os_is_article(oracle, m))]


def _lower_hit(rx, text):
    """First match whose adjective (last word) starts lowercase: 'Soy Brita' is a name."""
    for m in rx.finditer(text):
        last = m.group(0).split()[-1]
        if last[:1].islower():
            return m
    return None


def _strip_sp(w):
    return re.sub(r"[ً-ْ]", "", w)


VOC_PL = (r"(?:guys|kids|boys|girls|men|women|children|friends|people|folks|gentlemen|ladies|fellas|lads|"
          r"idiots|fools|morons|bastards|assholes|pussies|bitches|motherfuckers|cowards|jerks|freaks|"
          r"losers|clowns|pigs|cops|rats|dogs|thieves|crooks|scumbags|suckers|fuckers|liars|"
          r"amigos|everyone|everybody)")
EN_PLURAL_ADDR = re.compile(
    r"\b(?:you all|y'?all|you guys|you two|you three|you both|you people|you lot|you folks|all of you|"
    r"both of you|each of you|any of you|none of you|the rest of you)\b"
    r"|\byou(?:\s+[a-z]+)?\s+" + VOC_PL + r"\b"
    r"|(?:^|[,!?.\-]\s*|\b(?:hey|come on|okay|ok|listen|look)\s*,?\s+)" + VOC_PL + r"\s*(?:[,!?.]|$)"
    r"|\byou(?:'re| are)\s+(?:all|both|[A-Za-z]+'s\s+(?:men|people|children|[a-z]+s))\b", re.I)

# not we/us/our: they appear near almost every line and would switch the dual check off
EN_DUO_CTX = re.compile(r"\b(?:both|two|pair|couple|together)\b", re.I)
ES_FILLER_SING = {"sabes", "entiendes", "ves", "oye", "mira"}
EN_FILLER_YOU = re.compile(r"\b(?:you know|you see|look|listen)\b", re.I)
TWO_SPEAKER_DASH = re.compile(r"(?:^|\s)-\s+\S.*\s+-\s+\S")


def en_plural_addressee(text):
    if not text:
        return False
    return bool(EN_PLURAL_ADDR.search(text))


def _dual_supported_by_context(source, context, es_sing_word):
    """True when Spanish singular tú/sabes/te is not reliable evidence against an Arabic dual:
    group/duo context in English, a two-speaker dash cue, or a Spanish discourse filler (sabes ≈ you know)."""
    if en_plural_addressee(source) or en_plural_addressee(context):
        return True
    if EN_DUO_CTX.search(source or "") or EN_DUO_CTX.search(context or ""):
        return True
    if TWO_SPEAKER_DASH.search(source or ""):
        return True
    if es_sing_word.lower() in ES_FILLER_SING and EN_FILLER_YOU.search(source or ""):
        return True
    return False


def oracle_mismatch(arabic, oracle, source="", context="", check_singular_vs_dual=True):
    if not oracle:
        return []
    source_words = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ']+", source or "")}
    a = ar_plain(arabic)
    reasons = []

    # speaker gender (first-person adjective after أنا / لستُ / كنتُ ...); a verb or a preposition
    # after أنا (أنا أعرفه، أنا بخير) says nothing, and ـه is a pronoun, not a feminine ending
    adj = [_strip_sp(m.group(1)) for m in AR_1_ADJ.finditer(a)]
    adj = [w for w in adj if len(w) >= 3 and w not in ("هنا", "هناك", "ايضا", "فقط", "لا", "لم", "لن", "من")
           and self_adj_ok(w, adj_mode=True)]
    if adj:
        fem_ar = any(w.endswith("ة") for w in adj)
        sf, sm = _lower_hit(ORACLE_SPK_FEM, oracle), _lower_hit(ORACLE_SPK_MASC, oracle)
        if sf and not sm and not fem_ar:
            reasons.append(f"OracleSpeakerGender(المرجع مؤنث: «{sf.group(0)}»)")
        elif sm and not sf and fem_ar:
            reasons.append(f"OracleSpeakerGender(المرجع مذكر: «{sm.group(0)}»)")

    # addressee gender (needs explicit gendered word on the oracle side)
    m_ar, f_ar = bool(AR_2_MASC.search(a)), bool(AR_2_FEM.search(a))
    af, am = _lower_hit(ORACLE_ADR_FEM, oracle), _lower_hit(ORACLE_ADR_MASC, oracle)
    if af and not am and m_ar and not f_ar:
        reasons.append(f"OracleAddresseeGender(المرجع يخاطب مؤنثاً: «{af.group(0)}»)")
    elif am and not af and f_ar and not m_ar:
        reasons.append(f"OracleAddresseeGender(المرجع يخاطب مذكراً: «{am.group(0)}»)")

    # addressee number (uses unified morphology helpers)
    plur_ar = has_ar_2_plur(arabic, source)
    dual_ar = has_ar_2_dual(arabic)
    sing_ar = bool(AR_2_SING.search(a)) or m_ar or f_ar
    plur_hits = _plural_hits(oracle, source_words)
    o_sing_m = ORACLE_SING.search(oracle)
    o_sing, o_plur = bool(o_sing_m), bool(plur_hits)
    if o_sing and not o_plur and plur_ar and not (sing_ar or dual_ar):
        if not (en_plural_addressee(source) or en_plural_addressee(context)):
            reasons.append(f"OracleNumber(المرجع مفرد «{o_sing_m.group(0)}»، والترجمة جمع)")
    elif check_singular_vs_dual and o_sing and not o_plur and dual_ar and not (sing_ar or plur_ar):
        if not _dual_supported_by_context(source, context, o_sing_m.group(0)):
            reasons.append(f"OracleNumber(المرجع مفرد «{o_sing_m.group(0)}»، والترجمة مثنى)")
    elif o_plur and not o_sing and sing_ar and not (plur_ar or dual_ar):
        reasons.append(f"OracleNumber(المرجع جمع «{plur_hits[0]}»، والترجمة مفرد)")
    return reasons


# ------------------------------------------------------------------ lost dual

SRC_DUAL = re.compile(
    r"\b(?:you two|you both|both of (?:you|us|them)|the two of (?:you|us|them)|both|twice|pair of|"
    r"two(?!\s*(?:hundred|thousand|million|billion|o'clock|-thirty|thirty|fifteen|forty|twenty|percent|%|:|\.\d))|2(?![\d:.,]))\b",
    re.I)
SRC_DUAL_SKIP = re.compile(
    r"\b(?:number two|two or three|two-?faced|one or two|a couple|channel 2|\d+:\d+|chapter two|"
    r"two and two|two cents|two-?way|two-?step|two-?time[rsd]*|two-?bit|two-?piece|two-?thirds|"
    r"both\s+\w+\s+(?:and|or)\s+\w+|it takes two|two peas|two birds|two sides of the same|on two feet|two-?shot|two minds)\b", re.I)
AR_DUAL_STRONG = re.compile(
    r"اثن|هذان|هذين|هاتان|هاتين|ذانك|تانك|اللذان|اللذين|اللتان|اللتين|كلا(?:نا|هما|كما)?\b|كلت(?:ا|انا|اهما|يهما)|كلي(?:هما|كما|نا)|انتما|هما\b|[ء-ي]+(?:كما|تما|تان|تين|يين)\b|"
    r"مرتين|مرتان|معا\b|الاثن|زوج|ثنائي")
AR_DUAL_SUFFIX = re.compile(r"(?:^|\s)([ء-ي]{2,})(?:ان|ين)(?=$|[\s،؟!.…\-—])")
AR_DUAL_VERB = re.compile(r"(?:^|\s)[وف]?([ء-ي]{3,}(?<!ن)(?:ا|تا))(?=$|[\s،؟!.…\-—])")
NOT_DUAL_VERB = {"هكذا", "لماذا", "ماذا", "هذا", "جدا", "ايضا", "حقا", "معا", "ابدا", "دائما", "تماما", "شكرا",
                 "حسنا", "مرحبا", "طبعا", "غدا", "سريعا", "قريبا", "كثيرا", "قليلا", "اخيرا", "مجددا", "اولا",
                 "ثانيا", "دنيا", "امريكا", "اوروبا", "فرنسا", "ايطاليا", "انجلترا", "كندا", "سينثيا", "سيرينا",
                 "بولي", "فلوريدا", "اذا", "كذا", "لدينا", "علينا", "عندها", "منها", "عليها", "لها", "بها"}
AR_DIGIT_2 = re.compile(r"(?<![\d.])2\s+(?!(?:ص|م|صباحا|مساء|فجرا|ظهرا|ليلا)(?![ء-ي]))[ء-ي]")
# «2» as a label (Part 2, room 2, 2 a.m.), not a count
SRC_LABEL_2 = re.compile(
    r"(?:\b(?:part|room|season|episode|ep|chapter|level|number|no\.|floor|apartment|apt|channel|act|scene|stage|"
    r"round|page|line|gate|platform|track|step|phase|unit|team|code|grade|class|block|building|section|vol|"
    r"volume|book|lane|exit|route|plan|car|bay|cell|ward|suite|terminal|zone|day|week|year|version|"
    r"mark|model|game|sector|wing|deck|camera|cam|bed|table|door|window|box|pier|dock|hangar|lab|base)|#)\s*2\b"
    r"|\b2\s*(?:a\.?m\b|p\.?m\b|o'clock|:\d)", re.I)
AR_LABEL_2 = re.compile(r"(?:الجزء|جزء|الغرفة|غرفة|الموسم|الحلقة|الفصل|المستوى|رقم|الطابق|القسم|المرحلة|الصفحة|"
                        r"البوابة|القناة|الجولة|المشهد|الكتاب|المخرج|الشقة|المبنى|الصف|الفريق|الوحدة|الساعة|"
                        r"الزنزانة|الجناح|المنطقة|اليوم|الاسبوع|السنة|الاصدار|النسخة|الطراز|الباب|السرير|المختبر|القاعة)"
                        r"\s+2(?![\d])")
NOT_DUAL = {"ك", "الا", "مك", "زم", "انس", "ب", "ح", "ا", "الذ", "يم", "سن", "عنو", "شيط", "بست", "ميد", "ج", "لس",
            "فنج", "بي", "ع", "ل", "م", "مستشف", "اذ", "سك", "ده", "حر", "ام", "ميز", "اح", "صحيح", "كث"}


def lost_dual(source, arabic):
    if not source or SRC_DUAL_SKIP.search(source):
        return None
    src = SRC_LABEL_2.sub(lambda m: m.group(0).replace("2", "#"), source)
    if not SRC_DUAL.search(src):
        return None
    a = re.sub(r"[ً-ْ]", "", ar_plain(arabic))
    if AR_DIGIT_2.search(AR_LABEL_2.sub(" ", a)):
        return "DigitDual(اكتب المثنى كلمة: يومان لا 2 يوم)"
    if AR_DUAL_STRONG.search(a):
        return None
    for m in AR_DUAL_SUFFIX.finditer(a):
        if m.group(1) not in NOT_DUAL and len(m.group(1)) >= 3:
            return None
    kept = ar_plain(arabic)
    # dual verbs are read WITHOUT hamza normalisation: نبدأ / أبدأ end in أ, not in the dual ـا
    raw = re.sub(r"[\u064B-\u0652]", "", INVISIBLE_RE.sub("", TAG_RE.sub("", arabic).replace("\\N", " ")))
    for m in AR_DUAL_VERB.finditer(raw):
        w = m.group(1)
        if w not in NOT_DUAL_VERB and not w.endswith(("ها", "تها", "وا")) and (w + "ً") not in kept:
            return None
    # construct-state dual (كوبَي ماء / سيارتي أجرة): word ending ي followed by a noun
    if re.search(r"[ء-ي]{3,}ي\s+[ء-ي]{2,}", a):
        return None
    hit = SRC_DUAL.search(src).group(0)
    return f"LostDual(المصدر «{hit}»، ولا صيغة مثنى في الترجمة)"


def oracle_mismatch_multi(arabic, oracle_hits, min_iou=0.3, source="", context="", check_singular_vs_dual=True):
    """oracle_hits: [(text, iou), ...]. Each substantially-overlapping oracle cue is checked on
    its own (never concatenated: joining two speakers' lines creates false contradictions)."""
    if not oracle_hits:
        return []
    best = max(oracle_hits, key=lambda h: h[1])
    texts = [t for t, iou in oracle_hits if iou >= min_iou or (t, iou) == best]
    out = []
    for t in texts:
        for r in oracle_mismatch(arabic, t, source, context, check_singular_vs_dual=check_singular_vs_dual):
            if r not in out:
                out.append(r)
    joined = " ".join(texts)
    if len(texts) > 1:
        src_w = {w.lower() for w in re.findall(r"[A-Za-zÀ-ÿ']+", source or "")}
        if ORACLE_SING.search(joined) and _plural_hits(joined, src_w):
            out = [r for r in out if not r.startswith("OracleNumber")]
        if (ORACLE_ADR_FEM.search(joined) and ORACLE_ADR_MASC.search(joined)) or \
           (ORACLE_SPK_FEM.search(joined) and ORACLE_SPK_MASC.search(joined)):
            out = [r for r in out if "Gender" not in r]
    return out

