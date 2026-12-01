#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Variant Diff: compare two independent Arabic translations of the same subtitle
and list only the lines where they disagree on gender or number.

Why: a model that misidentifies the speaker writes every form in the scene consistently
wrong, so a checker that trusts its speaker labels cannot see the error. Two independent
runs rarely make the same speaker mistake, so where they disagree on «كَ/كِ», «تفعل/تفعلين»,
«انتظر/انتظري/انتظرا/انتظروا» and the like, one of them is usually wrong. Only those lines
go to review.

Usage:
  variant_diff.py RUN_A RUN_B [--source EN] [--out diff.csv]

  RUN_A, RUN_B : two Arabic subtitle files (.srt/.ass) translated independently
  --source     : the English source, shown next to each flagged line
  --out        : CSV with index, id, time, English, A, B and the words that differ.
                 Pass it to `scene_review.py prepare --variants` so the reviewer sees
                 both versions of every disputed line.

Lines are paired by index when both files have the same number of cues, otherwise by the
largest time overlap.
"""
import argparse, csv, os, re, sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import parse_subtitle  # noqa: E402

BIDI = re.compile(r'[‎‏‪-‮⁦-⁩]|\{[^}]*\}')
DIAC = re.compile(r'[ً-ْٰ]')
WORD = re.compile(r'[ء-يً-ْٰ]+')
def clean(t):
    return BIDI.sub('', t).replace('\\N', ' / ').replace('\n', ' / ').strip()


def final_mark(w):
    """The last letter with its vowel: tells «لكَ» from «لكِ»."""
    m = re.search(r'[ء-ي][ً-ْ]*$', w)
    return m.group(0) if m else ''


# endings that mark the gender/number of a person. A pair of words that share the same
# beginning and differ only by endings from the same group is a gender/number variant.
ADDR = {'ك', 'كما', 'كم', 'كن'}                       # لكَ / لكما / لكم
PERS = {'', 'ي', 'ا', 'وا', 'ين', 'ان', 'ون', 'ة', 'ت', 'تما', 'تم', 'تن', 'ن', 'ى'}


def bare(w):
    w = re.sub('\u064b\u0627|\u0627\u064b', '', w)   # accusative tanween «خيراً»
    return DIAC.sub('', w).replace('أ', 'ا').replace('إ', 'ا').replace('آ', 'ا')


# hollow and short imperatives lose their middle letter in the masculine: «كن / كوني»
HOLLOW = {}
for forms in (('كن', 'كوني', 'كونا', 'كونوا'), ('قل', 'قولي', 'قولا', 'قولوا'),
              ('قم', 'قومي', 'قوما', 'قوموا'), ('عد', 'عودي', 'عودا', 'عودوا'),
              ('نم', 'نامي', 'ناما', 'ناموا'), ('خف', 'خافي', 'خافا', 'خافوا'),
              ('سر', 'سيري', 'سيرا', 'سيروا'), ('بع', 'بيعي', 'بيعا', 'بيعوا'),
              ('دع', 'دعي', 'دعا', 'دعوا'), ('ضع', 'ضعي', 'ضعا', 'ضعوا'),
              ('قف', 'قفي', 'قفا', 'قفوا'), ('ابق', 'ابقي', 'ابقيا', 'ابقوا'),
              ('امش', 'امشي', 'امشيا', 'امشوا'), ('تعال', 'تعالي', 'تعاليا', 'تعالوا')):
    for f in forms:
        HOLLOW[f] = forms[0]


def strip_conj(w):
    return w[1:] if len(w) > 3 and w[0] in 'وف' else w


def is_variant(x, y):
    bx, by = bare(x), bare(y)
    if bx != by:
        hx, hy = HOLLOW.get(strip_conj(bx)), HOLLOW.get(strip_conj(by))
        if hx and hx == hy:
            return True
        if strip_conj(bx) != strip_conj(by) and bx[:1] != by[:1]:
            bx, by = strip_conj(bx), strip_conj(by)   # «وستشغلين» / «ستشغل»
    if bx == by:
        # same letters: differ only on a final vowel that marks gender (كَ / كِ, تَ / تِ)
        fx, fy = final_mark(x), final_mark(y)
        return (fx != fy and fx[:1] in 'كت' and fy[:1] in 'كت' and len(fx) > 1 and len(fy) > 1
                and set(fx[1:] + fy[1:]) & {'\u064e', '\u0650'} != set())
    L = 0
    while L < min(len(bx), len(by)) and bx[L] == by[L]:
        L += 1
    base, tx, ty = bx[:L], bx[L:], by[L:]
    if len(base) < 2 or tx == ty:
        return False
    return (tx in ADDR and ty in ADDR) or (tx in PERS and ty in PERS)


def variants(a, b):
    """Word pairs that differ only in a gender/number ending."""
    wa, wb = WORD.findall(a), WORD.findall(b)
    out, used = [], set()
    for x in wa:
        for j, y in enumerate(wb):
            if j not in used and is_variant(x, y):
                out.append((x, y)); used.add(j); break
    # words that are identical in both runs cancel out: drop pairs explained by a word
    # that also appears unchanged («أنتَ آسف» vs «آسف أنتَ»)
    sa, sb = set(wa), set(wb)
    return [(x, y) for x, y in out if not (x in sb and y in sa)]


def pair(A, B):
    if len(A) == len(B):
        return list(range(len(A)))
    idx = []
    for c in A:
        best, bj = 0.0, None
        for j, d in enumerate(B):
            ov = min(c['end'], d['end']) - max(c['start'], d['start'])
            if ov > best:
                best, bj = ov, j
        idx.append(bj)
    return idx


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('run_a'); ap.add_argument('run_b')
    ap.add_argument('--source'); ap.add_argument('--out', default='variant_diff.csv')
    a = ap.parse_args()
    A, B = parse_subtitle(a.run_a), parse_subtitle(a.run_b)
    E = parse_subtitle(a.source) if a.source else None
    idx = pair(A, B)
    rows = []
    for i, j in enumerate(idx):
        if j is None:
            continue
        ta, tb = clean(A[i]['text']), clean(B[j]['text'])
        v = variants(ta, tb)
        if v:
            en = clean(E[i]['text']) if E and len(E) == len(A) else ''
            m, s = int(A[i]['start'] // 60), A[i]['start'] % 60
            rows.append([i + 1, A[i]['id'], f'{m}:{s:04.1f}', en, ta, tb, ' | '.join(f'{x}≠{y}' for x, y in v)])
    with open(a.out, 'w', encoding='utf-8-sig', newline='') as f:
        w = csv.writer(f)
        w.writerow(['index', 'id', 'time', 'english', 'run_a', 'run_b', 'differs'])
        w.writerows(rows)
    print(f'{len(rows)} of {len(A)} lines disagree on gender/number -> {a.out}')


if __name__ == '__main__':
    main()
