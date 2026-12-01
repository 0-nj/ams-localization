#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Time-IoU Dual-Source Matcher & Conditional Gender/Number Oracle
Matches primary subtitles (e.g. English) with a secondary oracle (Spanish / Portuguese /
Japanese ...) by time overlap, not by line number.

The oracle line is injected only when it can actually help. Two kinds of trigger:
  primary side  - "you/they/we", first-person states ("I'm ...", "I was ..."),
                  plural/dual addressees ("you two", "both of you", "you guys")
  oracle side   - the oracle itself carries gender/number: es/pt participles and
                  adjectives (cansada, obrigado, listas), gendered/plural pronouns
                  (ella, nosotras, vosotros, ustedes, vocês), Japanese gendered
                  speech (俺, 僕, あたし, かしら, ぜ) ...
Each injected entry has "why": the triggers that fired, so the translator knows what
to resolve (speaker gender vs addressee gender vs addressee count).
"""
import argparse
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import align_many, load_config, overlap_match, parse_subtitle  # noqa: E402

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

PRIMARY_TRIGGERS = {
    "addressee": re.compile(r"\b(you|your|yours|yourself|yourselves)\b", re.I),
    "third_person_plural": re.compile(r"\b(they|them|their|theirs|themselves)\b", re.I),
    "we": re.compile(r"\b(we|us|our|ours|ourselves)\b", re.I),
    "speaker_state": re.compile(r"\b(I'm|I am|I was|I've been|I feel|I got|I'll be|myself)\b", re.I),
    "addressee_count": re.compile(
        r"\b(you two|you both|both of you|you guys|you all|y'all|all of you|you people|you lot|"
        r"everyone|everybody|guys|ladies|gentlemen)\b", re.I),
    "number_two": re.compile(r"\b(two|both|couple|pair|twice|2)\b", re.I),
    "gendered_noun": re.compile(
        r"\b(friend|friends|doctor|boss|captain|partner|kid|kids|child|teacher|student|"
        r"neighbor|neighbour|cousin|enemy|stranger|idiot|genius|liar|coward)\b", re.I),
}

# Words that end like participles but carry no person gender.
ES_PT_STOP = {
    "nada", "vida", "cada", "comida", "salida", "llegada", "entrada", "mirada", "parada",
    "estrada", "jornada", "temporada", "espada", "morada", "ida", "medida", "partida",
    "lado", "estado", "pasado", "passado", "pecado", "mercado", "cuidado", "sentido",
    "sido", "ido", "pedido", "partido", "ruido", "ruído", "nido", "olvido", "obrigação",
    "todo", "toda", "todos", "todas", "nosso", "nossa", "dado", "dados", "grado", "agrado",
}
ORACLE_TRIGGERS = {
    "oracle_pronoun": re.compile(
        r"\b(ella|ellas|ellos|nosotras|nosotros|vosotras|vosotros|ustedes|"
        r"ela|elas|eles|vocês|vós|elle|elles|nous|vous)\b", re.I),
    # 2nd-person clitics: reveal an addressee even when English has no "you" (imperatives)
    "oracle_addressee": re.compile(r"\b(tú|te|ti|contigo|usted|você|teu|tua|tu|toi)\b", re.I),
    "oracle_morph": re.compile(
        r"\b\w{2,}(?:ada|ado|ida|ido|adas|ados|idas|idos|osa|oso|osas|osos|ita|ito)\b", re.I),
    "oracle_ja": re.compile(r"(俺|僕|あたし|わたくし|あたい|かしら|だぜ|ぜ[。！!？?]|わよ|のよ|ですわ|お前|あんた|君たち|お前ら|二人)"),
}


# Russian / Ukrainian / Polish: the past tense and short adjectives carry the subject's gender
# («ты знала» = you, a woman; «zrobiłeś» = you, a man), pronouns carry the addressee and number.
_SL_PAST_STOP = {"дела", "сила", "тела", "стола", "зла", "числа", "мгла", "скала", "пчела", "игла",
                 "смола", "метла", "кукла", "весла", "масла", "ремесла", "посла", "крыла", "діла",
                 "мала", "если", "или", "коли", "ніколи", "чили", "земли", "мысли", "сили"}
SLAVIC_TRIGGERS = {
    # Polish verb endings name the person themselves: -łaś/-łeś «you», -łam/-łem «I»
    "oracle_gender_sl": re.compile(
        r"(?i)\b(?:\w+(?:łaś|łeś|łam|łem|łabyś|łbyś|łyście|liście|łyśmy|liśmy)|gotowa|gotowy|gotów|pewna|"
        r"pewien|pewny|winna|winny|zmęczona|zmęczony)\b"),
    # plural / polite «you» only: singular «ты» alone tells nothing new and would cost a hint per line
    "oracle_addressee": re.compile(
        r"(?i)\b(?:wy|was|wam|wami|państwo|wasz|wasza|wasi|pan|pani)\b"),  # Polish only: Russian «вы» is
                                                                          # plural OR polite, so no evidence
    "oracle_pronoun": re.compile(
        r"(?i)\b(?:оба|обе|обоих|вдвоём|ребята|девочки|девушки|дамы|господа|обидва|обидві|удвох|"
        r"хлопці|дівчата|панове|obaj|obie|oboje|dziewczyny|chłopaki|panowie|panie)\b"),
    "oracle_imp_pl": re.compile(r"(?i)\b\w{2,}(?:ите|айте|яйте|ьте|іть|ajcie|ujcie|ijcie)\b"),
}
RU_PERSON = re.compile(r"(?i)\b(?:я|ты|вы|ти|ви)\b")
RU_GENDER_WORD = re.compile(
    r"(?i)\b(?:\w+(?:ла|лась|лася|ли|лі)|должна|должен|уверена|уверен|готова|готов|рада|рад|права|прав|"
    r"одна|один|сама|сам|виновата|виноват|нужна|свободна|беременна|повинна|повинен|впевнена|впевнений)\b")
EN_HELPER_TRIGGERS = {
    "oracle_en_person": re.compile(
        r"(?i)\b(?:she|her|hers|herself|he|him|his|himself|they|them|you guys|you two|both of you|"
        r"ladies|girls|boys|gentlemen|ma'am|miss|mrs|sir)\b"),
}
ES_PT_TRIGGERS = {k: v for k, v in ORACLE_TRIGGERS.items() if k != "oracle_ja"}
TRIGGERS_BY_LANG = {"es": ES_PT_TRIGGERS, "pt": ES_PT_TRIGGERS, "ja": {"oracle_ja": ORACLE_TRIGGERS["oracle_ja"]},
                    "en": EN_HELPER_TRIGGERS, "ru": SLAVIC_TRIGGERS, "uk": SLAVIC_TRIGGERS, "pl": SLAVIC_TRIGGERS}


def triggers_for(primary, oracle, lang=None):
    why = [k for k, rx in PRIMARY_TRIGGERS.items() if rx.search(primary)]
    if oracle:
        for k, rx in TRIGGERS_BY_LANG.get(lang, ORACLE_TRIGGERS).items():
            if k == "oracle_morph":
                hits = [m.group(0) for m in rx.finditer(oracle) if m.group(0).lower() not in ES_PT_STOP]
                if hits:
                    why.append(k)
            elif k == "oracle_gender_sl":
                if rx.search(oracle) or (lang in ("ru", "uk") and RU_PERSON.search(oracle) and any(
                        m.group(0).lower() not in _SL_PAST_STOP for m in RU_GENDER_WORD.finditer(oracle))):
                    why.append(k)
            elif rx.search(oracle):
                why.append(k)
    return why


def match_oracle(primary_cues, oracle_cues, tolerance=0.4, conditional=True, lang=None):
    matched = []
    for pc, hits in zip(primary_cues, overlap_match(primary_cues, oracle_cues, tolerance)):
        entry = {"id": pc["id"], "time": pc["time"], "primary": pc["text"]}
        oracle_text = " / ".join(oracle_cues[i]["text"] for i, _ in hits)
        why = triggers_for(pc["text"], oracle_text, lang)
        if oracle_text and ((not conditional) or why):
            entry["oracle"] = oracle_text
            entry["iou"] = round(max(s for _, s in hits), 2)
            entry["why"] = why
        matched.append(entry)
    return matched


def main():
    ap = argparse.ArgumentParser(description="AMS Time-IoU Dual-Source Matcher")
    ap.add_argument("primary", help="Primary subtitle (.srt/.vtt/.ass)")
    ap.add_argument("oracle", nargs="+", help="Oracle subtitle(s) (es/pt/ja). Several = one per episode of a merged primary, in order")
    ap.add_argument("--all", action="store_true", help="Include oracle for all lines")
    ap.add_argument("--tolerance", type=float, help="Time tolerance in seconds (default from config)")
    ap.add_argument("--config", help="ams_config.json")
    ap.add_argument("--out", help="Output JSON path")
    args = ap.parse_args()

    cfg = load_config(args.config)
    primary = [c for c in parse_subtitle(args.primary, cfg) if c["text"]]
    lists = [[c for c in parse_subtitle(x, cfg) if c["text"] and not c["is_sign"]] for x in args.oracle]
    oracle, infos, usable = align_many([c for c in primary if not c["is_sign"]], lists)
    align = infos[0] if len(infos) == 1 else {"usable": usable, "files": infos}
    if not usable:
        print(json.dumps({"error": "oracle_unaligned", "alignment": align,
                          "detail": "Even after drift correction too few lines match: different cut? "
                                    "Sync both files to the video (ams_sync.py --oracle) or skip the oracle."},
                         ensure_ascii=False))
        sys.exit(2)
    merged = match_oracle(primary, oracle,
                          tolerance=args.tolerance or cfg["match_tolerance"], conditional=not args.all)

    out_json = json.dumps(merged, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out_json)
        injected = [x for x in merged if "oracle" in x]
        counts = {}
        for x in injected:
            for w in x["why"]:
                counts[w] = counts.get(w, 0) + 1
        print(json.dumps({"total": len(merged), "oracle_injected": len(injected),
                          "triggers": counts, "alignment": align, "out": args.out}, ensure_ascii=False))
    else:
        print(out_json)


if __name__ == "__main__":
    main()
