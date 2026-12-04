#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Subtitle Fetcher & Video Track Extractor
- Searches & downloads subtitles from SubDL and SubSource (API keys: ams_config.json "api_keys_file"
  or env vars SUBDL_API_KEY / SUBSOURCE_API_KEY).
- Extracts embedded text subtitle tracks (.srt/.ass) from MKV/MP4 using ffprobe/ffmpeg.

v2:
- Season packs: with --episode, only files of that episode are kept from a zip
  (S01E05, 1x05, E05, " - 05 ", [05], 第05話 ...); the rest are listed, not saved.
- RAR/7z archives are detected and reported instead of being saved as a fake .srt.
- A single downloaded file is saved as .ass/.vtt/.srt according to its content.
- --video <file>: results are ranked by how well the release name matches the video
  (source BluRay/WEB, group, resolution) — matching releases share timing.
- Image-based embedded tracks (PGS/VobSub) are reported as skipped (they need OCR).
"""
import argparse
import io
import json
import os
import re
import subprocess
import sys
import urllib.parse
import urllib.request
import zipfile

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import find_tool, load_api_keys, load_config  # noqa: E402


def load_keys():
    keys = load_api_keys(load_config())
    return keys.get("subdl", {}).get("api_key", ""), keys.get("subsource", {}).get("api_key", "")


def http_get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "AMS-Localization/1.0"})
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def http_get_bytes(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "AMS-Localization/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


def episode_matches(name, episode, season=None):
    """True if a file name refers to this episode number."""
    base = os.path.basename(name)
    e = int(episode)
    pats = [rf"[Ss](\d{{1,2}})[ ._-]?[Ee]0*{e}(?!\d)", rf"(\d{{1,2}})x0*{e}(?!\d)",
            rf"(?<![A-Za-z\d])[Ee][Pp]?\.?\s?0*{e}(?!\d)", rf"\s-\s0*{e}(?!\d)",
            rf"\[0*{e}\]", rf"第0*{e}[話话]", rf"(?<!\d)0*{e}(?=\s*(?:v\d)?[\s._\]\)-]*(?:\[|\(|$|\.\w+$))"]
    for i, pt in enumerate(pats):
        m = re.search(pt, base)
        if m:
            if season is not None and i < 2 and m.group(1) and int(m.group(1)) != int(season):
                return False  # explicit SxxEyy of another season
            return True
    return False


def sniff_ext(data):
    head = data[:2048].decode("utf-8", errors="ignore").lstrip("\ufeff").lstrip()
    if head.startswith("[Script Info]") or "\n[V4+ Styles]" in head or "Dialogue:" in head:
        return ".ass"
    if head.startswith("WEBVTT"):
        return ".vtt"
    return ".srt"


def save_zip_or_sub(data, out_dir, prefix, episode=None, season=None):
    os.makedirs(out_dir, exist_ok=True)
    saved, skipped = [], []
    if data[:4] == b"Rar!" or data[:6] == b"7z\xbc\xaf\x27\x1c":
        return {"saved": [], "error": "Archive is RAR/7z: extract it manually (only .zip is supported)."}
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            subs = [n for n in zf.namelist() if n.lower().endswith((".srt", ".ass", ".ssa", ".vtt"))]
            keep = [n for n in subs if episode_matches(n, episode, season)] if episode is not None else subs
            if episode is not None and not keep and len(subs) == 1:
                keep = subs  # single file without a number in its name
            for name in subs:
                if name not in keep:
                    skipped.append(os.path.basename(name))
                    continue
                dest = os.path.join(out_dir, f"{prefix}_{os.path.basename(name)}")
                with open(dest, "wb") as f:
                    f.write(zf.read(name))
                saved.append(dest)
    else:
        dest = os.path.join(out_dir, f"{prefix}{sniff_ext(data)}")
        with open(dest, "wb") as f:
            f.write(data)
        saved.append(dest)
    res = {"saved": saved}
    if skipped:
        res["skipped_other_episodes"] = skipped[:20]
    if episode is not None and not saved and skipped:
        res["error"] = f"Season pack has no file matching episode {episode}."
    return res


RELEASE_TOKENS = re.compile(r"(bluray|blu-ray|bdrip|brrip|bd|web-?dl|webrip|web|hdtv|dvdrip|dvd|remux|"
                            r"2160p|1080p|720p|480p|x264|x265|hevc|h\.?264|h\.?265|\[[^\]]+\]|-[A-Za-z0-9]+$)", re.I)


def release_score(release, video_name):
    """Rough similarity between a subtitle release name and the video file name."""
    if not video_name or not release:
        return 0
    vid = os.path.splitext(os.path.basename(video_name))[0].lower()
    rel = release.lower()
    norm = lambda t: t.replace("blu-ray", "bluray").replace("brrip", "bdrip").replace("webdl", "web-dl")
    vt = {norm(t) for t in RELEASE_TOKENS.findall(vid)}
    rt = {norm(t) for t in RELEASE_TOKENS.findall(rel)}
    score = 3 * len(vt & rt)
    src = lambda ts: ("bluray" if ts & {"bluray", "bdrip", "bd", "remux"} else
                      "web" if ts & {"web", "web-dl", "webrip"} else "tv" if "hdtv" in ts else None)
    if src(vt) and src(vt) == src(rt):
        score += 5
    elif src(vt) and src(rt):
        score -= 5  # different source = different cut/timing
    return score


SE_RE = re.compile(r"\bS(\d{1,2})[ ._-]?E(\d{1,3})\b|\b(\d{1,2})x(\d{2,3})\b", re.I)
SEASON_RE = re.compile(r"\b(?:season|temporada|saison|staffel)[ ._-]?(\d{1,2})\b|\bS(\d{1,2})\b(?![ ._-]?E\d)", re.I)


def release_episode(release):
    """(season, episode) stated in a release name; episode None for a season pack; (None, None) if silent."""
    m = SE_RE.search(release or "")
    if m:
        a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        return int(a), int(b)
    m = SEASON_RE.search(release or "")
    if m:
        return int(m.group(1) or m.group(2)), None
    return None, None


def wrong_episode(release, season, episode):
    """True when the release name says another season or another episode.
    SubDL may ignore season_number/episode_number and return e.g. 24.S08E22 for S01E01."""
    s, e = release_episode(release)
    if season is not None and s is not None and s != season:
        return True
    if episode is not None and e is not None and e != episode:
        return True
    return False


def search_subdl(api_key, query=None, imdb=None, lang="en", season=None, episode=None):
    if not api_key:
        return []
    params = {"api_key": api_key, "languages": lang, "subs_per_page": 15}
    if imdb:
        params["imdb_id"] = imdb
    elif query:
        params["film_name"] = query
    if season is not None:
        params["season_number"] = season
    if episode is not None:
        params["episode_number"] = episode
    url = f"https://api.subdl.com/api/v1/subtitles?{urllib.parse.urlencode(params)}"
    data = http_get_json(url)
    results = []
    for item in data.get("subtitles", []):
        dl = item.get("url")
        if dl:
            results.append({
                "source": "subdl",
                "lang": item.get("lang", lang),
                "release": item.get("release_name", ""),
                "author": item.get("author", ""),
                "hi": bool(item.get("hi", False)),
                "download_url": f"https://dl.subdl.com{dl}",
            })
    return results


def _subsource_season(entry):
    """Season of a SubSource search entry («season» field or «... Season 2» title), else None."""
    v = entry.get("season")
    if isinstance(v, int) or (isinstance(v, str) and v.isdigit()):
        return int(v)
    m = re.search(r"(?i)\b(?:season|S)\s?0*(\d{1,2})\b", str(entry.get("title") or ""))
    return int(m.group(1)) if m else None


def search_subsource(api_key, query=None, imdb=None, lang="english", season=None, episode=None):
    if not api_key:
        return []
    headers = {"X-API-Key": api_key, "User-Agent": "AMS-Localization/1.0"}
    if imdb:
        s_url = f"https://api.subsource.net/api/v1/movies/search?searchType=imdb&imdb={urllib.parse.quote(imdb)}"
    else:
        s_url = f"https://api.subsource.net/api/v1/movies/search?searchType=text&q={urllib.parse.quote(query or '')}"
    movies = http_get_json(s_url, headers=headers).get("data", [])
    if not movies:
        return []
    # a series has one entry per season: take the asked season's entry when it is listed
    movie = next((m for m in movies if season is not None and _subsource_season(m) == int(season)), movies[0])
    movie_id = movie.get("movieId")
    subs_url = f"https://api.subsource.net/api/v1/subtitles?movieId={movie_id}&language={urllib.parse.quote(lang)}"
    subs = http_get_json(subs_url, headers=headers).get("data", [])
    rel = lambda it: " ".join(it.get("releaseInfo", [])) if isinstance(it.get("releaseInfo"), list) else str(it.get("releaseInfo", ""))
    # no season/episode parameter is used here: filter by the release names instead (another
    # episode dropped, the asked SxxEyy first, then season packs / names that say nothing)
    if season is not None or episode is not None:
        s_, e_ = (int(season) if season is not None else None), (int(episode) if episode is not None else None)
        subs = [it for it in subs if not wrong_episode(rel(it), s_, e_)]
        subs.sort(key=lambda it: release_episode(rel(it))[1] is None)
    results = []
    for item in subs[:15]:
        sid = item.get("subtitleId")
        if sid:
            results.append({
                "source": "subsource",
                "lang": lang,
                "release": rel(item),
                "author": item.get("author", {}).get("name", "") if isinstance(item.get("author"), dict) else "",
                "hi": bool(item.get("hearingImpaired", False)),
                "download_url": f"https://api.subsource.net/api/v1/subtitles/{sid}/download",
                "headers": headers,
            })
    return results


def extract_from_video(video_path, out_dir):
    ffprobe = find_tool("ffprobe") or "ffprobe"
    ffmpeg = find_tool("ffmpeg") or "ffmpeg"
    cmd = [ffprobe, "-v", "quiet", "-print_format", "json", "-show_streams", "-select_streams", "s", video_path]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise RuntimeError(f"ffprobe failed: {proc.stderr}")
    streams = json.loads(proc.stdout or "{}").get("streams", [])
    os.makedirs(out_dir, exist_ok=True)
    extracted = []
    for idx, st in enumerate(streams):
        codec = st.get("codec_name", "")
        if codec in ("hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"):
            extracted.append({"track": idx, "codec": codec, "skipped": "image-based (needs OCR)",
                              "lang": st.get("tags", {}).get("language", "")})
            continue
        if codec not in ("subrip", "srt", "ass", "ssa", "webvtt", "mov_text"):
            continue
        ext = "ass" if codec in ("ass", "ssa") else "srt"
        tags = st.get("tags", {})
        lang = tags.get("language", f"track{idx}")
        # Arabic is the target language: an existing Arabic track is never extracted, so the
        # translator cannot read (or copy) someone else's translation.
        if lang.lower() in ("ar", "ara", "arabic") or "arab" in tags.get("title", "").lower():
            extracted.append({"track": idx, "lang": lang, "codec": codec, "skipped": "Arabic (target language)"})
            continue
        title = re.sub(r"[^a-zA-Z0-9_-]+", "_", tags.get("title", ""))[:30]
        out_file = os.path.join(out_dir, f"embedded_{idx}_{lang}_{title}.{ext}".strip("_"))
        sub_cmd = [ffmpeg, "-y", "-v", "error", "-i", video_path, "-map", f"0:s:{idx}", out_file]
        subprocess.run(sub_cmd, check=True)
        try:  # untagged track that is really Arabic: delete it unread by the translator
            txt = open(out_file, encoding="utf-8", errors="replace").read()
            ar = len(re.findall(r"[\u0600-\u06FF]", txt)); lat = len(re.findall(r"[A-Za-z]", txt))
            if ar > 200 and ar > lat:
                os.remove(out_file)
                extracted.append({"track": idx, "lang": lang, "codec": codec, "skipped": "Arabic (target language)"})
                continue
        except OSError:
            pass
        extracted.append({"track": idx, "lang": lang, "codec": codec, "file": out_file})
    return extracted


# Helper («oracle») subtitles. Spanish/Portuguese: also cross-checked automatically after the
# translation. Russian/Polish/Ukrainian: their verbs show the gender of «I» and «you»
# («ты знала», «zrobiłeś»), shown to the translator as hints. One of each group is kept.
QA_LANGS = [("es", "spanish"), ("pt", "portuguese"), ("pt", "brazillian portuguese")]
HINT_LANGS = [("ru", "russian"), ("pl", "polish"), ("uk", "ukrainian")]
EMBEDDED_HELPER = {"spa": "es", "es": "es", "por": "pt", "pt": "pt", "rus": "ru", "ru": "ru",
                   "ukr": "uk", "uk": "uk", "pol": "pl", "pl": "pl"}


def _aligned(path, primary):
    """True/False when a primary subtitle is known, None otherwise."""
    if not primary:
        return None
    try:
        from ams_common import resync_helper
        _p, note = resync_helper(primary, path)  # re-timed with alass if needed (no video required)
        return not (note or "").startswith("unaligned")
    except Exception:
        return None


def _has_speaker_labels(path):
    """The subtitle already names its speakers (SDH): no need to fetch another for that."""
    try:
        from ams_common import parse_subtitle
        cues = [c for c in parse_subtitle(path) if c["text"]]
        lab = sum(1 for c in cues if re.match(r"^\s*-?\s*(?:\[[^\]]{1,30}\]|[A-Z][A-Z .'\-]{1,24}:)", c["text"]))
        return lab >= 10 and lab >= 0.03 * len(cues)
    except Exception:
        return False


def _fetch_group(langs, subdl_key, subsource_key, args, tried, want_hi=False):
    fallback = None
    for code, name in langs:
        res = []
        for fn, a in ((search_subdl, (subdl_key, args.query, args.imdb, code, args.season, args.episode)),
                      (search_subsource, (subsource_key, args.query, args.imdb, name, args.season, args.episode))):
            try:
                res.extend(r for r in fn(*a) if "download_url" in r)
            except Exception as e:
                tried.append({"lang": code, "error": str(e)[:120]})
        res = [r for r in res if not wrong_episode(r.get("release", ""), args.season, args.episode)]
        if want_hi:  # SDH: the hearing-impaired version names speakers («MAGGIE: ...»)
            res = [r for r in res if r.get("hi") and not re.search(
                r"(?i)(?:sdh|hi|cc)[\s._-]*(?:removed|stripped|free|less)|no[\s._-]*(?:sdh|hi\b|cc\b)|non[\s._-]*sdh",
                r.get("release") or "")]
        if not res:
            tried.append({"lang": code, "found": 0})
            continue
        if args.video:
            for r in res:
                r["match_score"] = release_score(r.get("release", ""), args.video)
        res.sort(key=lambda r: (-r.get("match_score", 0), bool(r.get("hi"))))
        for i, best in enumerate(res[:3]):  # a season pack may lack this episode / another cut
            try:
                raw = http_get_bytes(best["download_url"], headers=best.get("headers"))
                saved = save_zip_or_sub(raw, os.path.join(args.out, "oracle"),
                                        f"oracle_{code}{'_sdh' if want_hi else ''}_{i + 1}",
                                        args.episode, args.season)
            except Exception as e:
                tried.append({"lang": code, "release": best.get("release"), "error": str(e)[:120]})
                continue
            if not saved.get("saved"):
                tried.append({"lang": code, "release": best.get("release"), "error": saved.get("error", "nothing saved")})
                continue
            files = saved["saved"] if isinstance(saved["saved"], list) else [saved["saved"]]
            if want_hi and not _has_speaker_labels(files[0]):  # labelled HI but names no speakers
                tried.append({"lang": code, "release": best.get("release"), "error": "no speaker names inside"})
                continue
            ok = _aligned(files[0], args.primary)
            entry = {"lang": code, "release": best.get("release"), "match_score": best.get("match_score", 0),
                     "aligned": ok, **saved}
            if ok is not False:
                return entry
            tried.append({"lang": code, "release": best.get("release"), "aligned": False})
            fallback = fallback or entry
    return None if fallback is None else dict(fallback, note="not aligned with --primary: different cut")


def fetch_oracle(subdl_key, subsource_key, args):
    """Up to two helpers: one Spanish/Portuguese (automatic check) and one Russian/Polish/
    Ukrainian (hints). With --primary, a file whose timing does not match is skipped for the next."""
    tried, found = [], []
    for group in (QA_LANGS, HINT_LANGS):
        got = _fetch_group(group, subdl_key, subsource_key, args, tried)
        if got:
            found.append(got)
    if args.primary and not _has_speaker_labels(args.primary):
        got = _fetch_group([("en", "english")], subdl_key, subsource_key, args, tried, want_hi=True)
        if got:
            found.append(dict(got, lang="en-sdh"))
    if not found:
        return {"lang": None, "note": "no helper subtitle found: translate without oracle", "tried": tried}
    return {"files": found, "pass_to_oracle": [f for e in found if e.get("aligned") is not False
                                               for f in (e["saved"] if isinstance(e["saved"], list) else [e["saved"]])],
            "tried": tried}


OFFICIAL_RE = re.compile(r"(?i)\b(?:netflix|nf|amzn|amazon|dsnp|disney|hmax|max|atvp|hulu|cr|crunchyroll|"
                         r"funimation|hidive|bluray|blu-ray|bdrip|brrip|remux|web-?dl|retail)\b")


def pick_best(downloaded):
    """Audit every downloaded file (timing, OCR, broken English, raw AI transcription) and pick
    the best: audit score first, then same release as the video, then an official source."""
    try:
        from subtitle_quality_audit import audit_file
    except Exception as e:
        return {"error": f"audit not available: {e}"}
    cands = []
    for d in downloaded:
        saved = d.get("saved")
        for f in (saved if isinstance(saved, list) else [saved] if saved else []):
            try:
                a = audit_file(f)
            except Exception as e:
                a = {"score": 0, "verdict": "REJECT", "issues": [f"unreadable: {e}"]}
            d.setdefault("audit", []).append({"file": f, "score": a["score"], "verdict": a["verdict"],
                                              "issues": a.get("issues", [])[:3]})
            official = bool(OFFICIAL_RE.search(d.get("release") or ""))
            english = a.get("language_checked", True)  # a file in another language is never «best»
            cands.append((english, a["score"], d.get("match_score", 0), official, f, a))
    if not cands:
        return None
    cands.sort(key=lambda c: (not c[0], -c[1], -c[2], not c[3]))
    _en, score, _m, official, f, a = cands[0]
    res = {"file": f, "score": score, "verdict": a["verdict"], "official_release": official,
           "compared": len(cands)}
    if a["verdict"] == "REJECT" or score < 55:
        res["warning"] = ("all downloaded English files are poor (" + "; ".join(a.get("issues", [])[:2]) +
                          "). Tell the user before translating: other sources, another release, or "
                          "translating from another language if an official one exists.")
    return res


def main():
    ap = argparse.ArgumentParser(description="AMS Subtitle Fetcher (SubDL / SubSource / Video Extract)")
    ap.add_argument("--query", help="Movie/Series/Anime title")
    ap.add_argument("--imdb", help="IMDb ID (e.g. tt1234567)")
    ap.add_argument("--lang", default="en", help="Language code for SubDL (en, es, pt, ar)")
    ap.add_argument("--subsource-lang", default="english", help="Language name for SubSource (english, spanish, portuguese)")
    ap.add_argument("--season", type=int)
    ap.add_argument("--episode", type=int)
    ap.add_argument("--download-top", type=int, default=0,
                    help="Download top N results (default 3) and pick the best by quality audit: see «best»")
    ap.add_argument("--extract-video", help="Extract embedded text subtitles from MKV/MP4")
    ap.add_argument("--video", help="Video file name: rank releases by name match (same source = same timing)")
    ap.add_argument("--out", default="./subs_downloaded", help="Output directory")
    ap.add_argument("--with-oracle", action="store_true",
                    help="Also download helper subtitles into <out>/oracle/: Spanish (else Portuguese) and "
                         "Russian (else Polish, else Ukrainian)")
    ap.add_argument("--helpers-only", action="store_true", help="with --with-oracle: fetch the helpers only")
    ap.add_argument("--primary", help="English subtitle: helpers whose timing does not match it are skipped")
    args = ap.parse_args()

    if args.extract_video:
        res = extract_from_video(args.extract_video, args.out)
        oracle = [dict(r, helper=EMBEDDED_HELPER[str(r.get("lang", "")).lower()]) for r in res
                  if isinstance(r, dict) and r.get("file") and str(r.get("lang", "")).lower() in EMBEDDED_HELPER]
        print(json.dumps({"extracted": res, "oracle_candidates": oracle}, ensure_ascii=False, indent=2))
        return

    subdl_key, subsource_key = load_keys()
    if args.helpers_only:
        print(json.dumps({"oracle": fetch_oracle(subdl_key, subsource_key, args)}, ensure_ascii=False, indent=2))
        return
    all_res = []
    try:
        all_res.extend(search_subdl(subdl_key, args.query, args.imdb, args.lang, args.season, args.episode))
    except Exception as e:
        all_res.append({"source": "subdl", "error": str(e)})
    try:
        all_res.extend(search_subsource(subsource_key, args.query, args.imdb, args.subsource_lang, args.season, args.episode))
    except Exception as e:
        all_res.append({"source": "subsource", "error": str(e)})

    if args.season is not None or args.episode is not None:
        dropped = [r.get("release") for r in all_res if "download_url" in r
                   and wrong_episode(r.get("release", ""), args.season, args.episode)]
        all_res = [r for r in all_res if not ("download_url" in r
                   and wrong_episode(r.get("release", ""), args.season, args.episode))]
        if dropped:
            all_res.append({"note": f"dropped {len(dropped)} results for another season/episode", "examples": dropped[:5]})

    if args.video:
        for r in all_res:
            if "download_url" in r:
                r["match_score"] = release_score(r.get("release", ""), args.video)
        all_res.sort(key=lambda r: -r.get("match_score", 0))

    downloaded = []
    if args.download_top <= 0 and not args.helpers_only and any("download_url" in r for r in all_res):
        args.download_top = 3  # always compare a few: the first hit may be a machine translation
    if args.download_top > 0:
        valid = [r for r in all_res if "download_url" in r and not r.get("hi", False)] or [r for r in all_res if "download_url" in r]
        valid.sort(key=lambda r: -r.get("match_score", 0))
        for i, item in enumerate(valid[: args.download_top]):
            try:
                raw = http_get_bytes(item["download_url"], headers=item.get("headers"))
                res = save_zip_or_sub(raw, args.out, f"{item['source']}_{i+1}", args.episode, args.season)
                downloaded.append({"release": item.get("release"), "match_score": item.get("match_score", 0), **res})
            except Exception as e:
                downloaded.append({"release": item.get("release"), "error": str(e)})

    best = pick_best(downloaded)
    oracle = fetch_oracle(subdl_key, subsource_key, args) if args.with_oracle else None
    for r in all_res:
        r.pop("headers", None)
    out = {"best": best, "results": all_res[:10], "downloaded": downloaded}
    if oracle is not None:
        out["oracle"] = oracle
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
