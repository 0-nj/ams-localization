#!/usr/bin/env python3
"""
character_gender.py — a known character's gender against the Arabic around their name.

The cast file (characters_dossier.json, filled by metadata_fetcher / style_learner / the model)
says Jenzo is a woman. A line that still writes «أرسل دوكوغانريو», «دوكوغانريو الأعور» or
«أنت حقاً مرعب يا دوكوغانريو» is wrong whatever the scene. The same for a man written as a woman.

Only shapes that cannot be anything else are flagged:
  * an elative adjective right after the name: «الأعور» for a woman, «العوراء» for a man;
  * a present-tense verb right before the name when the English makes the name the subject
    («Jenzo leads» -> «يقود دوكوغانريو» for a woman / «تقود راي» for a man);
  * a past verb right before the name, same English condition, for a woman («أرسل دوكوغانريو»);
  * the character addressed by name («يا X», or «X» beside «you» in the English) and a 2nd-person
    form of the other gender in the line (أنتَ / لكَ / مولاي / سيدي / «أنت مرعب» for a woman;
    أنتِ / لكِ / سيدتي / مولاتي for a man).
"""
import json
import os
import re

from ams_common import normalize_ar

AR_WORD = re.compile("[\u0621-\u064A\u064B-\u0652]+")
DIAC = re.compile(r"[ً-ْ]")

# words that look like verbs but are particles / common nouns before a name
NOT_VERB = {"يا", "يوم", "يد", "يدي", "يمين", "يسار", "ينبوع", "تحت", "تلك", "تلقاء", "تجاه", "ثم", "حتى",
            "بقيادة", "قيادة", "جيش", "أسطول", "اسطول", "قوات", "خصم", "عدو", "رجال", "جنود", "فرقة", "كتيبة",
            "قائد", "حاكم", "حاكمة", "ملك", "ملكة", "امبراطور", "امبراطورة", "سيد", "سيدة", "ابن", "ابنة", "بنت",
            "أخ", "اخ", "أخت", "اخت", "زوج", "زوجة", "أم", "ام", "أب", "اب", "عم", "خال", "مع", "عند", "إلى", "الى",
            "على", "عن", "من", "في", "أن", "ان", "إن", "لأن", "لان", "كان", "كانت", "ليس", "لست", "هل", "ما", "ماذا",
            "لماذا", "كيف", "أين", "اين", "متى", "منذ", "بعد", "قبل", "أمام", "امام", "خلف", "وراء", "حول", "بين",
            "اسم", "باسم", "قلت", "قال", "قالت", "أنا", "انا", "أنت", "انت", "هو", "هي", "نحن", "هذا", "هذه", "ذلك",
            "سيدي", "سيدتي", "مولاي", "مولاتي", "جلالة", "سمو", "دولة", "مدينة", "مملكة", "حصن", "قلعة", "معقل"}
EN_IRREGULAR_PAST = {"led", "sent", "took", "came", "went", "made", "said", "told", "gave", "ran", "won", "lost",
                     "fought", "left", "got", "saw", "brought", "began", "broke", "chose", "drove", "fell", "flew",
                     "forgot", "held", "kept", "knew", "met", "paid", "put", "rode", "rose", "sat", "spoke",
                     "stood", "struck", "swore", "taught", "thought", "threw", "wrote", "was", "had", "did"}
EN_SUBJ_NEXT = re.compile(r"(?i)^(?:\w+ed|\w+s|is|was|has|had|will|would|should|shouldn't|can|could|can't|"
                          r"couldn't|did|didn't|does|doesn't|don't|won't|must|may|might|lead|leads|led|" +
                          "|".join(EN_IRREGULAR_PAST) + r")$")
# «X's» is a subject only as «X is / X has» before a participle («Sarah's coming», «Sarah's gone»);
# «Sarah's kids» is a possessive
EN_S_VERB = re.compile(r"(?i)^(?:\w+ing|\w+ed|been|gone|done|got|gotten|not|never|always|" +
                       "|".join(EN_IRREGULAR_PAST) + r")$")
# an English word right before the name that makes it an object («Give Sarah flowers», «to Sarah»)
EN_OBJ_PREV = {"to", "for", "with", "of", "at", "from", "by", "about", "like", "give", "gave", "tell", "told", "ask",
               "asked", "call", "called", "show", "showed", "send", "let", "make", "help", "see", "saw", "meet",
               "met", "love", "loves", "hate", "find", "found", "kill", "killed", "get", "bring", "thank", "thanks",
               "buy", "bought", "pay", "paid", "save", "saved", "take", "took", "leave", "warn", "trust", "follow"}
# أفعل/فعلاء of colours and defects agree with the person (الأعور / العوراء); an elative (الأفضل) does not
AF_AL_DEFECT = {"ال" + w for w in ("اعور", "اعمى", "اعرج", "اصم", "ابكم", "اخرس", "احمق", "احدب", "اشقر", "اسمر",
                                   "ابيض", "اسود", "احمر", "اخضر", "ازرق", "اصفر", "اشهب", "اصلع", "اعسر", "ابله",
                                   "اهوج", "اخرق", "اشل", "اعشى", "احول", "افطس", "امرد", "اجرد", "اشعث", "ابرص",
                                   "ارعن", "اكتع", "اعزب", "اشيب", "اعرج", "ابتر", "اجدع", "اشمط", "اقرع")}
MASC_2ND = re.compile(r"(?<![ء-ي])(?:أنتَ|انتَ|لكَ|بكَ|منكَ|عليكَ|إليكَ|مولاي|سيدي)(?![ء-ي])")
FEM_2ND = re.compile(r"(?<![ء-ي])(?:أنتِ|انتِ|لكِ|بكِ|منكِ|عليكِ|إليكِ|مولاتي|سيدتي)(?![ء-ي])")
ANTA_ADJ = re.compile(r"(?<![ء-ي])(?:أنت|انت)\s+(?:(?:حقاً|حقا|فعلاً|فعلا|جداً|جدا|حقًا)\s+)?"
                      r"([ء-يً-ْ]{3,})")
ANTA_NOT_ADJ = {"لست", "هنا", "هناك", "من", "في", "على", "لا", "ما", "كذلك", "أيضا", "ايضا", "بخير", "تعرف",
                "تعرفين", "تريد", "تريدين", "تقول", "تقولين", "الآن", "الان", "وحدك", "معي", "معه", "معها",
                "حر", "حرة", "مجرد", "أيضاً", "ايضاً", "إذن", "اذن"}


def load_cast(path):
    """[(english names lowercase set, arabic token tuple, 'F'|'M')] from characters_dossier.json."""
    if not path or not os.path.exists(path):
        return []
    try:
        data = json.load(open(path, encoding="utf-8-sig"))
    except Exception:
        return []
    chars = data.get("characters") if isinstance(data, dict) else data
    out = []
    for ch in chars or []:
        g = str(ch.get("gender") or "").upper()
        g = "F" if g.startswith("F") else "M" if g.startswith("M") else None
        ar = ch.get("ar") or ""
        if not g or not ar:
            continue
        toks = tuple(normalize_ar(DIAC.sub("", w)) for w in AR_WORD.findall(ar) if len(w) >= 3)
        en = {w.lower() for x in [ch.get("name") or ""] + list(ch.get("aliases") or [])
              for w in re.findall(r"[A-Za-z][A-Za-z'\-]+", x) if len(w) > 2}
        if toks:
            out.append((en, toks, g))
    # a word shared by characters of both genders («هالر»: Mickey and Hayley Haller) names nobody
    from collections import defaultdict
    ar_g, en_g = defaultdict(set), defaultdict(set)
    for en, toks, g in out:
        for t in toks:
            ar_g[t].add(g)
        for w in en:
            en_g[w].add(g)
    clean = []
    for en, toks, g in out:
        toks2 = tuple(t for t in toks if len(ar_g[t]) == 1)
        en2 = {w for w in en if len(en_g[w]) == 1}
        if toks2:
            clean.append((en2, toks2, g))
    return clean


def _en_subject(en_text, en_names):
    """'past' / 'present' when the character is the subject in the English («Jenzo dispatched»,
    «one-eyed Jenzo lead»), else None."""
    words = re.findall(r"[A-Za-z']+", en_text)
    for i, w in enumerate(words[:-1]):
        lw = w.lower()
        if lw.endswith("'s"):
            if lw[:-2] not in en_names or not EN_S_VERB.match(words[i + 1]):
                continue
        elif lw not in en_names or not EN_SUBJ_NEXT.match(words[i + 1]):
            continue
        if i > 0 and words[i - 1].lower() in EN_OBJ_PREV:
            continue
        nx = words[i + 1].lower()
        return "past" if nx.endswith("ed") or nx in EN_IRREGULAR_PAST or nx in ("gone", "done", "gotten") else "present"
    return None


def _en_addressed(en_text, en_names):
    t = en_text
    if not re.search(r"(?i)\byou\b|\byour\b", t):
        return False
    for n in en_names:
        if re.search(rf"(?i)(?:^|[,!?.]\s*){re.escape(n)}\b\s*[,!?.]|,\s*{re.escape(n)}\b", t):
            return True
    return False


def check_line(ar_text, en_text, cast):
    """Reasons for one line, e.g. ['CharGender(دوكوغانريو is F: «الأعور»)']."""
    if not cast or not ar_text:
        return []
    raw = ar_text.replace("\\N", " ")
    toks = [normalize_ar(DIAC.sub("", w)) for w in AR_WORD.findall(raw)]
    reasons = []
    for en_names, forms, g in cast:
        idx = [i for i in range(len(toks)) if toks[i:i + len(forms)] == list(forms)
               or (toks[i] in forms and (i == 0 or toks[i - 1] not in forms))]
        if not idx:
            continue
        name = " ".join(forms)
        subj = _en_subject(en_text or "", en_names)
        addressed = (_en_addressed(en_text or "", en_names) or
                     any(i > 0 and toks[i - 1] == "يا" for i in idx))
        for i in idx:
            j = i + 1
            while j < len(toks) and toks[j] in forms:
                j += 1
            after = toks[j] if j < len(toks) else ""
            prev = toks[i - 1] if i > 0 else ""
            if g == "F":
                if after in AF_AL_DEFECT:
                    reasons.append(f"CharGender({name} أنثى: «{after}»)")
                if subj and prev and prev not in NOT_VERB and len(prev) >= 3:
                    if prev.startswith("ي") and len(prev) >= 4:
                        reasons.append(f"CharGender({name} أنثى: «{prev}» بالمذكر)")
                    elif (3 <= len(prev) <= 6 and not prev.startswith(("ال", "ت", "ن")) and
                          not prev.endswith(("ت", "ة", "ا", "ي", "ه", "ها", "ون", "ين", "وا"))):
                        reasons.append(f"CharGender({name} أنثى: «{prev} {name}»؟)")
            else:
                if re.fullmatch(r"ال[ء-ي]{3}اء", after):
                    reasons.append(f"CharGender({name} ذكر: «{after}»)")
                # «تقود راي» (she leads) is wrong for a man; «تحدث تيد» (Ted talked) is a past verb
                if subj == "present" and prev and prev not in NOT_VERB and prev.startswith("ت") and len(prev) >= 4 \
                        and not prev.endswith(("ة", "ات")):
                    reasons.append(f"CharGender({name} ذكر: «{prev}» بالمؤنث)")
        if addressed:
            if g == "F":
                m = MASC_2ND.search(raw)
                if m:
                    reasons.append(f"CharGender({name} أنثى، مخاطَبة بـ«{m.group(0)}»)")
                else:
                    for m in ANTA_ADJ.finditer(raw):
                        adj = normalize_ar(DIAC.sub("", m.group(1)))
                        if adj not in ANTA_NOT_ADJ and not adj.endswith(("ة", "ين", "ي")) \
                                and not adj.startswith(("ت", "ال")) and "ِ" not in raw[m.start():m.start() + 4]:
                            reasons.append(f"CharGender({name} أنثى: «أنت … {adj}»)")
                            break
            else:
                m = FEM_2ND.search(raw)
                if m:
                    reasons.append(f"CharGender({name} ذكر، مخاطَب بـ«{m.group(0)}»)")
    return list(dict.fromkeys(reasons))[:2]


# ---------------------------------------------------------------- addressee switch in a scene
_MP = re.compile("(?<![ء-ي])(?:أنتم|انتم)(?![ء-ي])|[ء-ي]{2,}(?:كم)(?![ء-ي])|"
                 "(?<![ء-ي])[ء-ي]{3,}تم(?![ء-ي])|"
                 "(?<![ء-ي])(?:ست|ت)[ء-ي]{2,}(?:ون|وا)(?![ء-ي])")
_FS = re.compile("(?<![ء-ي])(?:أنتِ|انتِ)|[ء-ي]+كِ(?![ء-يً-ْ])|"
                 "(?<![ء-ي])(?:ست|ت)[ء-ي]{2,}ين(?![ء-ي])")
_MP_STOP = {"حكم", "يحكم", "تحكم", "بحكم", "الحكم", "كم", "بكم؟", "اهتم", "تم", "يتم", "ختم", "خاتم", "حاكم",
            "تسعون", "تسعين", "ثمانون", "ثلاثون", "ستون", "ستين", "تعاون", "تلفون", "تلفزيون", "التلفزيون",
            "تحكمون", "تين", "تنين", "التنين", "تموين", "تكوين", "تعيين", "تأمين", "تحسين", "تدوين", "تزيين"}
EN_PLURAL = re.compile(r"(?i)\b(?:you guys|y'all|you all|all of you|everyone|everybody|both|you two|ladies|"
                       r"gentlemen|folks|people|boys|girls|men|team|kids|children|fellas)\b")
EN_SING_VOCATIVE = re.compile(r"(?i)\b(?:ma'am|madam|sir|miss|mrs|mister|honey|sweetie|dad|mom|son)\b")
_NOT_NAMES = {"no", "yes", "well", "okay", "ok", "sincerely", "look", "listen", "oh", "so", "now", "hey", "sorry",
              "please", "thanks", "right", "fine", "sure", "then", "and", "but", "honestly", "really", "wait",
              "man", "yeah", "god", "jesus", "anyway", "still", "again", "too", "here", "there", "today"}
_NAME_CALL = re.compile(r",\s*([A-Z][a-z]+)[.!?,]?\s*$|^\W*([A-Z][a-z]+),")


class _NameCall:
    @staticmethod
    def search(en):
        return any(m and (m.group(1) or m.group(2) or "").lower() not in _NOT_NAMES
                   for m in _NAME_CALL.finditer(en))


EN_NAME_CALL = _NameCall()


def addressee_class(ar):
    t = ar.replace("\\N", " ")
    mp = any(m.group(0).strip("؟?!.،,") not in _MP_STOP for m in _MP.finditer(t))
    fs = any(m.group(0) not in _MP_STOP for m in _FS.finditer(t))
    if mp and not fs:
        return "mp"
    if fs and not mp:
        return "fs"
    return None


def addressee_switches(rows, max_gap=1.5):
    """rows: [(index, start, end, arabic, english)]. Consecutive «you» lines with no name, no
    vocative and no plural word in the English, close in time, whose Arabic changes between the
    plural («شكركم») and the feminine singular («يجبركِ»): one of them has the wrong addressee."""
    out = {}
    prev = None
    for idx, st, en_t, ar, en in rows:
        en = en or ""
        two_speakers = len(re.findall(r"(?m)(?:^|\s)-\s", en)) >= 2
        cls = addressee_class(ar) if re.search(r"(?i)\byou\b|\byour\b", en) and not two_speakers else None
        # a name called or a plural word may change who is addressed; «ma'am/sir» does not (it
        # tells: one person)
        plain = bool(en) and not EN_PLURAL.search(en) and not EN_NAME_CALL.search(en)
        if cls == "mp" and EN_SING_VOCATIVE.search(en) and not EN_PLURAL.search(en):
            out.setdefault(idx, "AddresseeSwitch(نداء لشخص واحد في الإنجليزي، والعربي بالجمع)")
        if prev and cls and prev[1] and cls != prev[1] and plain and prev[3] and \
                st - prev[2] <= (max_gap if idx - prev[0] == 1 else 4.0) and idx - prev[0] <= 2:
            why = f"AddresseeSwitch({'جمع' if prev[1] == 'mp' else 'مؤنث'} في السطر السابق، " \
                  f"{'جمع' if cls == 'mp' else 'مؤنث'} هنا: هل تغيّر المخاطَب؟)"
            sing_here = bool(EN_SING_VOCATIVE.search(en))   # «ma'am» here: one person -> the plural
            if sing_here and cls == "fs":                    # line before is the suspect
                out.setdefault(prev[0], why)
            elif prev[4] and prev[1] == "fs":
                out.setdefault(idx, why)
            else:
                out.setdefault(prev[0], why)
                out.setdefault(idx, why)
        if cls or not re.search(r"(?i)\byou\b|\byour\b", en) and not two_speakers:
            prev = (idx, cls, en_t, plain, bool(EN_SING_VOCATIVE.search(en)))  # a two-speaker line in
            # between keeps the last addressee
    return out
