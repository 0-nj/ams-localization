#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Built-in subtitle-to-subtitle aligner (no alass, no video): re-times a helper subtitle onto the
English one. Ported from the user's TorrentX skill (subtitle_manager.py, builtin engine):
  1. FFT cross-correlation of the two «line present / absent» maps, for FPS ratios
     (23.976 / 24 / 25): finds the global offset and a speed difference;
  2. alass-style dynamic programming per line (10 ms grid): different offsets for different
     parts (cuts, ads, another edit), only when that clearly fits better than one offset.
Needs numpy; without it align_cues() returns None and the caller keeps the file as it is.
Field test (Metropolitan es DivX on en Criterion; Shaft es on en): lines starting within 0.4 s of an
English line 28% -> 68% and 33% -> 71%; synthetic shift, 25/23.976 speed, 45 s cut and linear
drift: 100% within 0.3 s, about 0.6 s per film."""
SYNC_FRAME_SEC = 0.01
FPS_RATIOS = [
    1.0,
    25.0 / (24000 / 1001), (24000 / 1001) / 25.0,
    24.0 / (24000 / 1001), (24000 / 1001) / 24.0,
    25.0 / 24.0, 24.0 / 25.0,
]


def _get_np():
    try:
        import numpy as np
        return np
    except Exception:
        return None


def _cues_to_mask(np, cues, n, ratio=1.0, offset=0.0):
    m = np.zeros(n, np.int8)
    for c in cues:
        a = int(round((c[0] * ratio + offset) / SYNC_FRAME_SEC))
        b = int(round((c[1] * ratio + offset) / SYNC_FRAME_SEC))
        if b <= 0 or a >= n:
            continue
        m[max(0, a):min(n, b)] = 1
    return m


def cues_signal(np, cues, pad_s=120.0):
    end = max(c[1] for c in cues)
    return _cues_to_mask(np, cues, int((end + pad_s) / SYNC_FRAME_SEC))


def _global_align(np, cues, sig01, ratios=None, max_offset_s=900.0, pm=None, point_cues=False):
    """FFT cross-correlation of +-1 maps for each FPS ratio. Returns (ratio, offset_s, details).
    pm: optional ready-made weight signal (+1 speech/cue, negative = known silence, 0 = unknown).
    point_cues: cues are single instants (start times only) -> subtitle map is impulses, not +-1 intervals."""
    ratios = ratios or FPS_RATIOS
    a = pm.astype(np.float32) if pm is not None else sig01.astype(np.float32) * 2.0 - 1.0
    n = len(a)
    max_end = max(c[1] for c in cues)
    m_max = int(max_end * max(ratios) / SYNC_FRAME_SEC) + 10
    nfft = 1 << int(np.ceil(np.log2(n + m_max + 1)))
    A = np.fft.rfft(a, nfft)
    K = min(int(max_offset_s / SYNC_FRAME_SEC), nfft // 2 - 1)
    lags = np.concatenate([np.arange(-K, 0), np.arange(0, K + 1)])
    details = []
    for r in ratios:
        m = int(max_end * r / SYNC_FRAME_SEC) + 10
        b = _cues_to_mask(np, cues, m, ratio=r).astype(np.float32)
        if not point_cues:
            b = b * 2.0 - 1.0
        corr = np.fft.irfft(A * np.conj(np.fft.rfft(b, nfft)), nfft)
        vals = np.concatenate([corr[nfft - K:], corr[:K + 1]])
        i = int(np.argmax(vals))
        details.append({"ratio": r, "offset": float(lags[i] * SYNC_FRAME_SEC), "score": float(vals[i])})
    base = details[0]
    best = max(details, key=lambda d: d["score"])
    margin = (0.02 * len(cues)) if point_cues else (0.004 * n)
    if best["ratio"] != 1.0 and best["score"] - base["score"] < margin:
        best = base
    return best["ratio"], best["offset"], details


def _cue_frames(np, cues, ratio):
    S = np.array([int(round(c[0] * ratio / SYNC_FRAME_SEC)) for c in cues], dtype=np.int64)
    E = np.array([int(round(c[1] * ratio / SYNC_FRAME_SEC)) for c in cues], dtype=np.int64)
    E = np.maximum(E, S + 1)
    return S, E


def _prefix_pm(np, sig01, pm=None):
    if pm is not None:
        P = np.zeros(len(pm) + 1, np.float64)
        np.cumsum(pm.astype(np.float64), out=P[1:])
        return P
    P = np.zeros(len(sig01) + 1, np.int64)
    np.cumsum(sig01.astype(np.int64) * 2 - 1, out=P[1:])
    return P


def _cue_offset_scores(np, P, n, s, e, offs, outside_w=1.0):
    """Speech agreement (+1 per speech frame, -1 otherwise and outside the movie) of one cue at every offset."""
    rs, re_ = s + offs, e + offs
    cs, ce = np.clip(rs, 0, n), np.clip(re_, 0, n)
    outside = (re_ - rs) - (ce - cs)
    return (P[ce] - P[cs] - outside_w * outside).astype(np.float64)


def _dp_refine(np, cues, sig01, ratio, base_off_s, window_s=45.0, penalty=None, pm=None, outside_w=1.0, max_runs=12):
    """alass-style DP: every cue picks an offset (10 ms grid); changing offset costs `penalty`."""
    n = len(pm) if pm is not None else len(sig01)
    P = _prefix_pm(np, sig01, pm)
    S, E = _cue_frames(np, cues, ratio)
    lens = E - S
    W = int(window_s / SYNC_FRAME_SEC)
    base = int(round(base_off_s / SYNC_FRAME_SEC))
    offs = np.arange(base - W, base + W + 1, dtype=np.int64)
    if penalty is None:
        penalty = float(np.clip(3.0 * np.median(lens), 300.0, 900.0)) if pm is None else 3.0
    m = len(cues)
    back_sw = np.zeros((m, len(offs)), dtype=bool)
    back_arg = np.zeros(m, dtype=np.int64)
    sc = _cue_offset_scores(np, P, n, S[0], E[0], offs, outside_w)
    dp = sc.copy()
    const_total = sc.copy()
    for j in range(1, m):
        sc = _cue_offset_scores(np, P, n, S[j], E[j], offs, outside_w)
        const_total += sc
        bi = int(np.argmax(dp))
        bv = dp[bi] - penalty
        sw = bv > dp
        dp = np.where(sw, bv, dp) + sc
        back_sw[j] = sw
        back_arg[j] = bi
    idx = int(np.argmax(dp))
    pw_total = float(dp[idx])
    chosen = np.empty(m, dtype=np.int64)
    for j in range(m - 1, -1, -1):
        chosen[j] = idx
        if j > 0 and back_sw[j, idx]:
            idx = int(back_arg[j])
    ci = int(np.argmax(const_total))
    const_off = float(offs[ci] * SYNC_FRAME_SEC)
    const_score = float(const_total[ci])
    per_cue = offs[chosen] * SYNC_FRAME_SEC

    runs = []
    for j, o in enumerate(per_cue):
        if runs and abs(runs[-1][2] - o) < 1e-9:
            runs[-1][1] = j
        else:
            runs.append([j, j, float(o)])
    gain_needed = penalty if pm is not None else max(2.0 * penalty, 0.01 * float(lens.sum()))  # sparse mode: penalty already paid inside pw_total
    if len(runs) > 1 and len(runs) <= max_runs and (pw_total - const_score) >= gain_needed:
        # Boundary refinement: best split cue between neighbouring runs, never letting a cue jump before its predecessor
        def _one(j, off_s):
            o = np.array([int(round(off_s / SYNC_FRAME_SEC))], dtype=np.int64)
            return float(_cue_offset_scores(np, P, n, S[j], E[j], o, outside_w)[0])
        for r_i in range(len(runs) - 1):
            ra, rb = runs[r_i], runs[r_i + 1]
            oa, ob = ra[2], rb[2]
            lo_j = max(ra[0] + 1, rb[0] - 15)
            hi_j = min(rb[1], rb[0] + 15)
            best_k, best_v = rb[0], None
            for k in range(lo_j, hi_j + 1):
                prev_end = cues[k - 1][1] * ratio + oa
                if cues[k][0] * ratio + ob < prev_end - 0.25:
                    continue
                v = sum(_one(j, oa) for j in range(lo_j - 1, k)) + sum(_one(j, ob) for j in range(k, hi_j + 1))
                if best_v is None or v > best_v:
                    best_v, best_k = v, k
            if best_v is not None and best_k != rb[0]:
                ra[1] = best_k - 1
                rb[0] = best_k
        per_cue = np.empty(m, dtype=np.float64)
        for a_j, b_j, o in runs:
            per_cue[a_j:b_j + 1] = o
        return [float(o) for o in per_cue], runs, pw_total
    return [const_off] * m, [[0, m - 1, const_off]], const_score


def align_cues(ref_cues, cues, allow_fps=True, max_offset_s=900.0):
    """ref_cues / cues: lists of (start, end, text). Returns (new_cues, info) or (None, reason)."""
    np = _get_np()
    if np is None:
        return None, "numpy not installed"
    if len(ref_cues) < 8 or len(cues) < 8:
        return None, "too few lines"
    sig01 = cues_signal(np, ref_cues)
    ratio, g_off, _ = _global_align(np, cues, sig01, FPS_RATIOS if allow_fps else [1.0], max_offset_s)
    per_cue, runs, _ = _dp_refine(np, cues, sig01, ratio, g_off)
    out = []
    for (st, et, txt), o in zip(cues, per_cue):
        ns, ne = st * ratio + o, et * ratio + o
        if ne > 0.05:
            out.append((max(0.0, ns), ne, txt))
    out.sort(key=lambda c: c[0])
    if len(out) < 5:
        return None, "alignment dropped the lines"
    mode = "piecewise" if len(runs) > 1 else ("speed" if abs(ratio - 1.0) > 1e-6 else "offset")
    return out, {"mode": mode, "ratio": round(ratio, 7), "offset": round(runs[0][2], 3), "parts": len(runs)}


def write_srt(cues, path):
    def ts(v):
        ms = int(round(v * 1000))
        return "%02d:%02d:%02d,%03d" % (ms // 3600000, ms // 60000 % 60, ms // 1000 % 60, ms % 1000)
    with open(path, "w", encoding="utf-8-sig", newline="\n") as f:
        for i, (s, e, t) in enumerate(cues, 1):
            f.write(f"{i}\n{ts(s)} --> {ts(e)}\n{t}\n\n")
