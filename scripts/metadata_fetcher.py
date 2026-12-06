#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AMS Metadata & Cast Grounding (AniList GraphQL + MyAnimeList/Jikan v4 + TMDB API)
Fetches verified character names, genders, roles, and synopsis for Phase 0
so characters_dossier.json is grounded in real data instead of LLM guessing.
- AniList: Public GraphQL API (no key required)
- MAL (MyAnimeList): Public Jikan v4 REST API (no key required)
- TMDB: bearer_token / api_key from ams_config.json "api_keys_file" or env TMDB_API_KEY / TMDB_BEARER_TOKEN

v2:
- --year picks the right work when titles collide (Metropolitan 1990 vs others)
- every result lists "candidates" (top 5 matches with year) so a wrong pick is visible
  and can be corrected with --id
- --max-chars (default 60) pages through AniList / TMDB cast instead of a fixed 25:
  long series (Detective Conan) have hundreds of characters
- network/auth errors are returned as JSON, not a traceback
"""
import argparse
import json
import re
import os
import sys
import time
import urllib.parse
import urllib.request

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ams_common import load_api_keys, load_config  # noqa: E402


def load_tmdb_auth():
    tmdb = load_api_keys(load_config()).get("tmdb", {})
    return tmdb.get("api_key", ""), tmdb.get("bearer_token", "")


def anilist_query(query, variables):
    payload = json.dumps({"query": query, "variables": variables}).encode("utf-8")
    req = urllib.request.Request(
        "https://graphql.anilist.co",
        data=payload,
        headers={"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "AMS-Localization/1.0"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8")).get("data", {})


ANILIST_SEARCH = """
query ($search: String, $year: Int) {
  Page(perPage: 5) {
    media(search: $search, type: ANIME, seasonYear: $year, sort: SEARCH_MATCH) {
      id format seasonYear episodes title { romaji english native }
    }
  }
}"""
ANILIST_MEDIA = """
query ($id: Int, $page: Int) {
  Media(id: $id, type: ANIME) {
    id format seasonYear title { romaji english native } genres description(asHtml: false)
    characters(sort: ROLE, perPage: 25, page: $page) {
      pageInfo { hasNextPage }
      edges { role node { name { full native alternative } gender description(asHtml: false) } }
    }
  }
}"""


PRON_F = re.compile(r"\b(?:she|her|hers|herself)\b", re.I)
PRON_M = re.compile(r"\b(?:he|him|his|himself)\b", re.I)
WORD_F = re.compile(r"\b(?:girl|woman|daughter|sister|mother|queen|princess|empress|lady|wife|heroine|"
                    r"actress|female)\b", re.I)
WORD_M = re.compile(r"\b(?:boy|man|son|brother|father|king|prince|emperor|lord|husband|hero|male)\b", re.I)


def gender_from_text(text):
    """FEMININE / MASCULINE from a character's description (pronouns and nouns), or None."""
    t = re.sub(r"<[^>]+>|~!.*?!~", " ", text or "")[:1500]  # ~!spoiler!~ blocks out
    f = len(PRON_F.findall(t)) + 2 * len(WORD_F.findall(t[:200]))
    m = len(PRON_M.findall(t)) + 2 * len(WORD_M.findall(t[:200]))
    if f >= 2 and f >= 3 * m:
        return "FEMININE"
    if m >= 2 and m >= 3 * f:
        return "MASCULINE"
    # a short description: its first sentence is about the character
    first = re.split(r"(?<=[.!?])\s", t.strip(), maxsplit=1)[0] if t.strip() else ""
    f1, m1 = len(PRON_F.findall(first)) + len(WORD_F.findall(first)), len(PRON_M.findall(first)) + len(WORD_M.findall(first))
    if f1 and not m1 and not m:
        return "FEMININE"
    if m1 and not f1 and not f:
        return "MASCULINE"
    return None


# ---------------------------------------------------------------- Fandom (any work with a wiki)
# Fandom wikis tag character pages with categories such as «Females» / «Male characters», and their
# infoboxes carry «gender = Female». They cover western films and series too, where TMDB gives only
# the actor's gender and leaves small or animated roles unknown. Only UNKNOWN genders are filled.
# Only a WHOLE gender category counts: words inside other names («People from Queens», «The Boys
# members», «Men in Black agents», «Heroes») say nothing about the character's gender.
FANDOM_F_CATS = ("Females", "Female", "Female characters", "Female Characters", "Women", "Female individuals")
FANDOM_M_CATS = ("Males", "Male", "Male characters", "Male Characters", "Men", "Male individuals")
FANDOM_F_CAT = frozenset(c.lower() for c in FANDOM_F_CATS)
FANDOM_M_CAT = frozenset(c.lower() for c in FANDOM_M_CATS)
FANDOM_BUDGET = 30.0  # seconds for all Fandom calls of one run (wiki guesses + pages + parses)
FANDOM_INFOBOX = re.compile(r"\|\s*(?:gender|sex)\s*=\s*\[*\s*(female|woman|male|man)\b", re.I)


def fandom_api(wiki, params, timeout=12):
    """One call to <wiki>.fandom.com/api.php (MediaWiki). Self-tests replace this function."""
    q = urllib.parse.urlencode({**params, "format": "json", "formatversion": "2"})
    req = urllib.request.Request(f"https://{wiki}.fandom.com/api.php?{q}",
                                 headers={"User-Agent": "AMS-localization/1.0", "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _fandom_call(wiki, params, deadline=None):
    """fandom_api within the run's time budget: no call once the budget is spent, and none longer than it."""
    if deadline is None:
        return fandom_api(wiki, params)
    left = deadline - time.monotonic()
    if left <= 0.5:
        raise TimeoutError("Fandom time budget spent")
    return fandom_api(wiki, params, timeout=min(12, left))


def fandom_candidates(title):
    """Wiki names to try for a title: «The Lincoln Lawyer» -> lincolnlawyer, thelincolnlawyer, lincoln-lawyer."""
    t = re.sub(r"\(\d{4}\)|[:\-–].*$", "", title or "").strip().lower()
    words = re.findall(r"[a-z0-9]+", t)
    core = [w for w in words if w not in ("the", "a", "an")] or words
    out = ["".join(core), "".join(words), "-".join(core), core[0] if core else ""]
    return [c for c in dict.fromkeys(out) if len(c) >= 3]


def _fandom_name(c):
    """A cast entry's name: «name» (AniList / MAL) or «character» (TMDB); «Natasha Romanoff / Black Widow»."""
    n = c.get("name") or c.get("character") if isinstance(c, dict) else c
    return re.split(r"\s*/\s*|\s*\(", n or "")[0].strip()


def fandom_pages(wiki, names, deadline=None):
    """{asked name: page dict with its gender categories} for the names that have a page. Redirects followed;
    several names may lead to one page («Milhouse» and «Milhouse Van Houten»): each gets it.
    Only the gender categories are asked for (clcategories), and «continue» is followed, so a page with
    hundreds of categories on a big wiki does not push the others' out of the answer."""
    found = {}
    cats = "|".join("Category:" + c for c in FANDOM_F_CATS + FANDOM_M_CATS)
    for i in range(0, len(names), 50):
        chunk = names[i:i + 50]
        base = {"action": "query", "titles": "|".join(chunk), "redirects": "1",
                "prop": "categories", "cllimit": "max", "clcategories": cats}
        params, step, by_title = base, {}, {}
        for _ in range(20):
            d = _fandom_call(wiki, params, deadline)
            q = d.get("query", {})
            for kind in ("normalized", "redirects"):
                for r in q.get(kind, []):
                    step[r["from"]] = r["to"]
            for pg in q.get("pages", []):
                if pg.get("missing") or pg.get("invalid"):
                    continue
                have = by_title.setdefault(pg["title"], dict(pg, categories=[]))
                have["categories"] += pg.get("categories") or []
            if not d.get("continue"):
                break
            params = {**base, **d["continue"]}
        for name in chunk:
            t, seen = name, set()
            while t in step and t not in seen:
                seen.add(t)
                t = step[t]
            if t in by_title:
                found[name] = by_title[t]
    return found


def fandom_gender(wiki, page, deadline=None):
    cats = {c.get("title", "").split(":", 1)[-1].strip().lower() for c in page.get("categories", [])}
    f, m = bool(cats & FANDOM_F_CAT), bool(cats & FANDOM_M_CAT)
    if f != m:
        return "FEMININE" if f else "MASCULINE"
    try:  # no gender category: the infobox, else the pronouns of the lead section
        d = _fandom_call(wiki, {"action": "parse", "page": page["title"], "prop": "wikitext", "section": "0"}, deadline)
        wt = (d.get("parse") or {}).get("wikitext") or ""
        wt = wt.get("*", "") if isinstance(wt, dict) else wt
    except Exception:
        return None
    mm = FANDOM_INFOBOX.search(wt)
    if mm:
        return "FEMININE" if mm.group(1).lower() in ("female", "woman") else "MASCULINE"
    return gender_from_text(re.sub(r"\{\{.*?\}\}|\[\[(?:[^|\]]*\|)?([^\]]*)\]\]|'''?", r"\1", wt, flags=re.S))


def fill_from_fandom(res, title, wiki=None, max_pages=60, max_parse=30, budget=FANDOM_BUDGET):
    """Fills UNKNOWN genders from the work's Fandom wiki. Returns (count, wiki or None).
    A guessed wiki is used only when it has pages for several of the work's characters,
    so an unrelated wiki of the same name is not used. All calls share one time budget
    (seconds): a slow or silent wiki costs at most that, then the genders found so far are kept."""
    deadline = time.monotonic() + budget
    chars = res.get("characters") or []
    unknown = [c for c in chars if (c.get("gender") or "UNKNOWN") == "UNKNOWN" and _fandom_name(c)]
    if not unknown:
        return 0, None
    probe = [_fandom_name(c) for c in chars if _fandom_name(c)][:20]
    pages, used = {}, None
    for cand in ([wiki] if wiki else fandom_candidates(title))[:4]:
        try:
            hits = fandom_pages(cand, probe, deadline)
        except Exception:
            if time.monotonic() >= deadline:
                break
            continue
        if wiki or (len(hits) >= 2 and len(hits) >= 0.25 * len(probe)):
            used = cand
            try:
                pages = fandom_pages(cand, [_fandom_name(c) for c in unknown][:max_pages], deadline)
            except Exception:
                pages = hits
            break
    if not used:
        return 0, None
    n = parsed = 0
    for c in unknown:
        pg = pages.get(_fandom_name(c))
        if not pg:
            continue
        has_cat = bool(pg.get("categories"))
        if not has_cat and (parsed >= max_parse or time.monotonic() >= deadline):
            continue
        parsed += 0 if has_cat else 1
        g = fandom_gender(used, pg, deadline)
        if g:
            c["gender"], c["gender_from"] = g, "fandom"
            n += 1
    return n, used


def fetch_anilist(title, year=None, media_id=None, max_chars=60):
    cands = []
    if not media_id:
        found = anilist_query(ANILIST_SEARCH, {"search": title, "year": year}).get("Page", {}).get("media", [])
        if not found and year:  # seasonYear is the airing start; long series may not match
            found = anilist_query(ANILIST_SEARCH, {"search": title}).get("Page", {}).get("media", [])
        if not found:
            return None
        cands = [{"id": m["id"], "title": (m["title"] or {}).get("english") or (m["title"] or {}).get("romaji"),
                  "format": m.get("format"), "year": m.get("seasonYear"), "episodes": m.get("episodes")}
                 for m in found]
        media_id = found[0]["id"]
    media, edges, page = None, [], 1
    while len(edges) < max_chars:
        data = anilist_query(ANILIST_MEDIA, {"id": int(media_id), "page": page}).get("Media")
        if not data:
            break
        media = media or data
        edges.extend(data.get("characters", {}).get("edges", []))
        if not data.get("characters", {}).get("pageInfo", {}).get("hasNextPage"):
            break
        page += 1
    if not media:
        return None
    chars = []
    for edge in edges[:max_chars]:
        node = edge.get("node", {})
        g = (node.get("gender") or "UNKNOWN").upper()
        how = "anilist" if g in ("MALE", "FEMALE") else None
        if g == "MALE":
            g = "MASCULINE"
        elif g == "FEMALE":
            g = "FEMININE"
        if g not in ("MASCULINE", "FEMININE"):
            g2 = gender_from_text(node.get("description"))
            if g2:
                g, how = g2, "description"
            else:  # the voice actor is no evidence: men voice girls (avatars, disguises) and women boys
                g = "UNKNOWN"
        chars.append({
            "name": node.get("name", {}).get("full", ""),
            "native_name": node.get("name", {}).get("native", ""),
            "aliases": [a for a in (node.get("name", {}).get("alternative") or []) if a],
            "role": edge.get("role", ""),
            "gender": g,
            **({"gender_from": how} if how and how != "anilist" else {}),
        })
    return {
        "source": "anilist",
        "id": media.get("id"),
        "format": media.get("format"),
        "year": media.get("seasonYear"),
        "candidates": cands,
        "title": media.get("title", {}),
        "genres": media.get("genres", []),
        "synopsis": (media.get("description") or "")[:600],
        "characters": chars,
    }


JIKAN_DOWN = []  # set after the site cannot be reached once: later calls fail at once


def jikan_get(path, tries=2):
    """Jikan (MyAnimeList): slow at times, and unreachable from some networks. A busy answer
    (429/5xx) is retried after a pause; a connection that cannot be made is tried once more,
    then MAL is skipped for the rest of the run instead of waiting minutes."""
    import time
    import urllib.error
    if JIKAN_DOWN:
        raise JIKAN_DOWN[0]
    last = None
    for i in range(tries):
        req = urllib.request.Request(
            f"https://api.jikan.moe/v4{path}",
            headers={"User-Agent": "AMS-Localization/1.0", "Accept": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:  # the site answered: busy or not found
            last = e
            if e.code == 404:
                raise
            time.sleep(2 + 3 * i)
        except Exception as e:  # no connection / timeout
            last = e
            time.sleep(1)
    if not isinstance(last, urllib.error.HTTPError):
        JIKAN_DOWN.append(RuntimeError(f"MyAnimeList (api.jikan.moe) not reachable: {str(last)[:80]}"))
    raise last


def _flip_mal_name(name):
    """Convert MAL 'Last, First' format to 'First Last' while keeping clean spacing."""
    if "," in name:
        parts = [p.strip() for p in name.split(",", 1)]
        if parts[0] and parts[1]:
            return f"{parts[1]} {parts[0]}"
    return name


def mal_genders(chars, limit=25):
    """Fill UNKNOWN genders from each MAL character page («about» text). Jikan allows about 3
    requests a second: main characters first, at most `limit` pages."""
    import time
    todo = [c for c in chars if c.get("gender") == "UNKNOWN" and c.get("mal_char_id")]
    todo.sort(key=lambda c: 0 if c.get("role") == "Main" else 1)
    for c in todo[:limit]:
        try:
            about = (jikan_get(f"/characters/{int(c['mal_char_id'])}").get("data") or {}).get("about") or ""
        except Exception:
            break  # rate limit or offline: keep what we have
        g = gender_from_text(about)
        if g:
            c["gender"], c["gender_from"] = g, "mal"
        time.sleep(0.4)
    return chars


def _name_key(n):
    return frozenset(w for w in re.findall(r"[a-z]+", (n or "").lower()) if len(w) > 1)


def fill_from_mal(res, title, year=None, max_chars=60):
    """AniList found the show but left genders unknown (or found few characters): ask MAL too,
    match characters by name and take what AniList lacks."""
    unknown = [c for c in res.get("characters", []) if c.get("gender") == "UNKNOWN"]
    if not unknown and len(res.get("characters", [])) >= 5:
        return res, 0
    mal = fetch_mal(title, year, None, max_chars)
    if not mal:
        return res, 0
    by_key = {}
    for c in mal.get("characters", []):
        for n in [c["name"]] + c.get("aliases", []):
            by_key.setdefault(_name_key(n), c)
    filled = 0
    have = {_name_key(c["name"]) for c in res.get("characters", [])}
    for c in res.get("characters", []):
        if c.get("gender") != "UNKNOWN":
            continue
        keys = [_name_key(n) for n in [c["name"]] + c.get("aliases", [])]
        m = next((by_key[k] for k in keys if k in by_key), None)
        if m is None:  # same words in another order («Rai Ryuga» / «Ryuga Rai»)
            m = next((v for k, v in by_key.items() for kk in keys if kk and kk == k), None)
        if m and m.get("gender") != "UNKNOWN":
            c["gender"], c["gender_from"] = m["gender"], "mal"
            filled += 1
    for c in mal.get("characters", []):  # characters only MAL lists
        if _name_key(c["name"]) not in have and len(res["characters"]) < max_chars:
            res["characters"].append({k: v for k, v in c.items() if k != "mal_char_id"})
    res.setdefault("also_from", []).append("mal")
    return res, filled


def fetch_mal(title, year=None, media_id=None, max_chars=60):
    candidates = []
    if not media_id:
        q = urllib.parse.quote(title)
        found = jikan_get(f"/anime?q={q}&limit=8").get("data", [])
        if not found:
            return None
        for m in found:
            y = m.get("year") or (m.get("aired", {}).get("prop", {}).get("from", {}).get("year"))
            candidates.append({
                "id": m["mal_id"],
                "type": "anime",
                "title": m.get("title_english") or m.get("title"),
                "year": y,
            })
        if year:
            year_hits = [c for c in candidates if c.get("year") == year]
            media_id = (year_hits[0] if year_hits else candidates[0])["id"]
        else:
            media_id = candidates[0]["id"]

    info = jikan_get(f"/anime/{int(media_id)}").get("data")
    if not info:
        return None
    char_data = jikan_get(f"/anime/{int(media_id)}/characters").get("data", [])
    # Sort Main roles before Supporting
    char_data.sort(key=lambda c: 0 if c.get("role") == "Main" else 1)

    chars = []
    for entry in char_data[:max_chars]:
        ch = entry.get("character", {})
        raw_name = ch.get("name", "")
        full_name = _flip_mal_name(raw_name)
        aliases = [raw_name] if raw_name and raw_name != full_name else []
        chars.append({
            "name": full_name,
            "native": "",
            "aliases": aliases,
            "gender": "UNKNOWN",
            "role": entry.get("role", ""),
            "mal_char_id": ch.get("mal_id"),
        })
    mal_genders(chars)

    y = info.get("year") or info.get("aired", {}).get("prop", {}).get("from", {}).get("year")
    genres = [g.get("name") for g in info.get("genres", []) if g.get("name")]
    return {
        "source": "mal",
        "id": info["mal_id"],
        "type": "anime",
        "title": info.get("title_english") or info.get("title"),
        "native_title": info.get("title_japanese"),
        "year": y,
        "genres": genres,
        "synopsis": re.sub(r"<[^>]+>", "", info.get("synopsis") or "")[:400],
        "candidates": candidates[:5],
        "characters": chars,
    }


def tmdb_get(path, api_key, bearer):
    headers = {"Accept": "application/json", "User-Agent": "AMS-Localization/1.0"}
    sep = "&" if "?" in path else "?"
    url = f"https://api.themoviedb.org/3{path}"
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    elif api_key:
        url += f"{sep}api_key={api_key}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


# TMDB genre ids (movie and tv); the names feed genre_packs.py
TMDB_GENRES = {28: "Action", 12: "Adventure", 16: "Animation", 35: "Comedy", 80: "Crime", 99: "Documentary",
               18: "Drama", 10751: "Family", 14: "Fantasy", 36: "History", 27: "Horror", 10402: "Music",
               9648: "Mystery", 10749: "Romance", 878: "Science Fiction", 10770: "TV Movie", 53: "Thriller",
               10752: "War", 37: "Western", 10759: "Action & Adventure", 10762: "Kids", 10763: "News",
               10764: "Reality", 10765: "Sci-Fi & Fantasy", 10766: "Soap", 10767: "Talk", 10768: "War & Politics"}


def _year(r):
    d = r.get("release_date") or r.get("first_air_date") or ""
    return int(d[:4]) if d[:4].isdigit() else None


# Role words that are not names: a character made only of these is an unnamed role ("Nurse", "Guard #2",
# "Old Man", "Chad's Girlfriend") and its gender would be applied to every nurse or guard in the film.
GENERIC_ROLE_WORDS = set((
    "man woman men women boy girl kid child children baby guy lady old young little big older younger nurse doctor "
    "officer police cop guard soldier agent detective sergeant captain lieutenant waiter waitress bartender driver "
    "reporter patient student teacher customer clerk receptionist neighbor neighbour stranger passenger pilot priest "
    "judge lawyer prisoner inmate thug henchman security bouncer worker mother father husband wife son daughter friend "
    "dancer singer host announcer narrator voice self himself herself themselves various additional background crowd "
    "member members girlfriend boyfriend messenger jock bus emt paramedic the a an of at in on and").split())


def character_name(raw):
    """The character's own name, or "" for an unnamed role ("Nurse", "Guard #2", "Gus' Messenger", "Self")."""
    if not isinstance(raw, str):
        return ""
    name = re.sub(r"(?i)\((?:voice|uncredited|archive footage|credit only)[^)]*\)", "", raw)
    name = re.sub(r"\s+", " ", re.split(r"\s+/\s+", name)[0]).replace('"', "").strip()
    if not name or len(name) > 40 or re.search(r"[#\d]", name) \
            or re.match(r"(?i)(?:self|himself|herself|themselves|narrator)\b", name):
        return ""
    words = [w for w in re.sub(r"[.,'\"()\u201c\u201d-]", " ", name.lower()).split() if w]
    # a role named after someone else ("Chad's Girlfriend", "Gus' Messenger") or only initials ("E.M.T.")
    if re.search(r"\w(?:'s|s')\s", name) or not any(len(w) >= 3 for w in words):
        return ""
    if all(w in GENERIC_ROLE_WORDS for w in words) or not any(ch.isupper() for ch in name):
        return ""
    return name


def _tmdb_gender(code):
    return "FEMININE" if code == 1 else ("MASCULINE" if code == 2 else "UNKNOWN")


def cast_rows(rows, max_chars):
    """[(character, actor, gender)] -> characters in billing order. Every role of an actor is kept (one actor may
    play two characters); unnamed roles are dropped; a name listed with both genders becomes UNKNOWN."""
    chars, by_key = [], {}
    for character, actor, gender in rows:
        name = character_name(character)
        if not name:
            continue
        key = name.lower()
        if key in by_key:
            c = by_key[key]
            if c["gender"] != gender:
                c["gender"] = "UNKNOWN"
            continue
        if len(chars) >= max_chars:
            continue
        c = {"character": name, "actor": actor or "", "gender": gender}
        by_key[key] = c
        chars.append(c)
    return chars


def fetch_tmdb(title, media_type="multi", year=None, media_id=None, max_chars=60, imdb=None, season=None,
               episode=None):
    api_key, bearer = load_tmdb_auth()
    if not api_key and not bearer:
        raise RuntimeError("TMDB credentials not found: set them in the file named by ams_config.json "
                           "\"api_keys_file\" or in env TMDB_API_KEY / TMDB_BEARER_TOKEN")

    if imdb and not media_id:  # an IMDb id (tt0903747) is exact: no title search, no wrong pick
        found = tmdb_get(f"/find/{urllib.parse.quote(imdb)}?external_source=imdb_id", api_key, bearer)
        for kind, key in (("tv", "tv_results"), ("movie", "movie_results")):
            if media_type in (kind, "multi") and found.get(key):
                media_type, media_id = kind, found[key][0]["id"]
                break
    if media_id:
        if media_type not in ("movie", "tv"):
            raise RuntimeError("--id needs --type movie or --type tv")
        top = tmdb_get(f"/{media_type}/{media_id}", api_key, bearer)
        top["media_type"] = media_type
        results = [top]
    else:
        q = urllib.parse.quote(title)
        extra = ""
        if year and media_type == "movie":
            extra = f"&year={year}"
        elif year and media_type == "tv":
            extra = f"&first_air_date_year={year}"
        search = tmdb_get(f"/search/{media_type}?query={q}{extra}", api_key, bearer)
        results = [r for r in search.get("results", []) if r.get("media_type", media_type) in ("movie", "tv")]
        if year:  # multi search has no year filter: prefer exact year, then +-1
            results.sort(key=lambda r: (abs((_year(r) or 0) - year) > 1, abs((_year(r) or 0) - year)))
    if not results:
        return None

    top = results[0]
    mtype = top.get("media_type", media_type)
    tid = top["id"]
    cands = [{"id": r["id"], "type": r.get("media_type", media_type), "title": r.get("title") or r.get("name"),
              "year": _year(r)} for r in results[:5]]
    genre_ids = set(top.get("genre_ids") or []) | {g.get("id") for g in top.get("genres", []) if isinstance(g, dict)}
    # Animation: TMDB's gender is the voice actor's, not the character's (Naruto, Conan and Bart Simpson are
    # voiced by women), so it is no evidence here: names only, genders left for the user, AniList or MAL.
    animated = 16 in genre_ids
    rows = []
    if mtype == "tv" and season and episode:  # this episode's cast and guest stars first: who is in it
        try:
            ep = tmdb_get(f"/tv/{tid}/season/{int(season)}/episode/{int(episode)}/credits", api_key, bearer)
            rows += [(c.get("character"), c.get("name"), _tmdb_gender(c.get("gender")))
                     for c in (ep.get("cast") or []) + (ep.get("guest_stars") or [])]
        except Exception:
            pass
    credits_ep = f"/{mtype}/{tid}/aggregate_credits" if mtype == "tv" else f"/{mtype}/{tid}/credits"
    credits = tmdb_get(credits_ep, api_key, bearer)
    for c in credits.get("cast", []):
        roles = c.get("roles") if isinstance(c.get("roles"), list) else [{"character": c.get("character")}]
        rows += [(r.get("character"), c.get("name"), _tmdb_gender(c.get("gender"))) for r in roles]
    if animated:
        rows = [(ch, actor, "UNKNOWN") for ch, actor, _ in rows]
    chars = cast_rows(rows, max_chars)

    return {
        "source": "tmdb",
        "media_type": mtype,
        "id": tid,
        "candidates": cands,
        "title": top.get("title") or top.get("name"),
        "release_date": top.get("release_date") or top.get("first_air_date"),
        "year": _year(top),
        # search results carry genre_ids; a lookup by --id carries genres [{id, name}]
        "genres": ([TMDB_GENRES[g] for g in top.get("genre_ids", []) if g in TMDB_GENRES]
                   or [g.get("name") for g in top.get("genres", []) if isinstance(g, dict) and g.get("name")]),
        "original_language": top.get("original_language"),
        "synopsis": top.get("overview", ""),
        "characters": chars,
        **({"note": "animation: TMDB genders are the voice actors', left UNKNOWN"} if animated else {}),
    }


def write_project_files(res, folder):
    """metadata.json + draft characters_dossier.json, so the model never reads the raw fetch."""
    os.makedirs(folder, exist_ok=True)
    meta = {"title": res.get("title"), "year": res.get("year"), "genres": res.get("genres", [])}
    if res.get("media_type"):
        meta["type"] = res["media_type"]
    with open(os.path.join(folder, "metadata.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, indent=1)
    dossier_path = os.path.join(folder, "characters_dossier.json")
    chars, seen = [], set()
    for c in res.get("characters", []):
        name = (c.get("character") or c.get("name") or "").replace('"', "").strip()
        name = re.split(r"\s*/\s*|\s*\(", name)[0].strip()
        if not name or name.lower() in seen or re.search(r"(?i)\b(uncredited|voice|himself|herself)\b", name):
            continue
        seen.add(name.lower())
        parts = [w for w in re.findall(r"[A-Za-z][A-Za-z'.-]+", name)
                 if len(w) > 2 and w.lower() not in {"the", "mr.", "mrs.", "dr.", "jr.", "uncle", "officer",
                                                    "detective", "lieutenant", "sergeant", "man", "woman", "guy"}]
        chars.append({"name": name, "ar": "", "gender": c.get("gender", "UNKNOWN"),
                      "aliases": parts if len(parts) > 1 else []})
    wrote = False
    if not os.path.exists(dossier_path):
        with open(dossier_path, "w", encoding="utf-8") as f:
            f.write('{"characters": [\n' + ",\n".join(json.dumps(c, ensure_ascii=False) for c in chars) + "\n]}\n")
        wrote = True
    return {"metadata": meta, "candidates": res.get("candidates", [])[:3],
            "dossier": dossier_path if wrote else f"{dossier_path} already exists (not changed)",
            "characters": len(chars),
            "next": "fill only the \"ar\" field of each character in characters_dossier.json (Arabic name); "
                    "delete minor characters that never speak. If the picked title is wrong, run again with --id."}


def main():
    ap = argparse.ArgumentParser(description="AMS Metadata & Cast Fetcher (AniList / MAL / TMDB)")
    ap.add_argument("title", help="Anime, Movie, or Series title")
    ap.add_argument("--type", choices=["anime", "movie", "tv", "auto"], default="auto")
    ap.add_argument("--source", choices=["auto", "anilist", "mal", "tmdb"], default="auto",
                    help="Metadata source (default auto; use 'mal' for MyAnimeList via Jikan v4)")
    ap.add_argument("--year", type=int, help="Release / first-air year to disambiguate titles")
    ap.add_argument("--id", help="Exact AniList, MAL, or TMDB id (after checking 'candidates')")
    ap.add_argument("--imdb", help="IMDb id (tt0903747): exact TMDB lookup instead of a title search")
    ap.add_argument("--season", type=int, help="TV: with --episode, that episode's cast and guest stars come first")
    ap.add_argument("--episode", type=int)
    ap.add_argument("--fandom", help="the work's Fandom wiki name (marvelcinematicuniverse for "
                    "marvelcinematicuniverse.fandom.com); guessed from the title when omitted")
    ap.add_argument("--no-fandom", action="store_true", help="do not ask Fandom for unknown genders")
    ap.add_argument("--max-chars", type=int, default=60, help="Max characters to fetch (default 60)")
    ap.add_argument("--out", help="Optional output JSON path")
    ap.add_argument("--write-dir", help="Write metadata.json and a draft characters_dossier.json (names and "
                    "genders; only the Arabic names are left to fill) into this folder, and print a short "
                    "summary instead of the whole result")
    args = ap.parse_args()

    res, errors = None, []
    tmdb_extra = {"imdb": args.imdb, "season": args.season, "episode": args.episode}
    try:
        if args.source == "mal":
            res = fetch_mal(args.title, args.year, args.id, args.max_chars)
        elif args.source == "anilist":
            res = fetch_anilist(args.title, args.year, args.id, args.max_chars)
        elif args.source == "tmdb":
            t = args.type if args.type in ("movie", "tv") else "multi"
            res = fetch_tmdb(args.title, t, args.year, args.id, args.max_chars, **tmdb_extra)
        elif args.type == "anime":
            try:
                res = fetch_anilist(args.title, args.year, args.id, args.max_chars)
            except Exception as e:
                errors.append(f"anilist: {e}")
            if not res:
                res = fetch_mal(args.title, args.year, args.id, args.max_chars)
            elif not args.id:
                try:  # AniList left genders unknown or found few: MAL fills the gaps
                    res, n = fill_from_mal(res, args.title, args.year, args.max_chars)
                    if n:
                        res["genders_from_mal"] = n
                except Exception as e:
                    errors.append(f"mal: {e}")
        elif args.type in ("movie", "tv"):
            res = fetch_tmdb(args.title, args.type, args.year, args.id, args.max_chars, **tmdb_extra)
        else:
            try:
                res = fetch_tmdb(args.title, "multi", args.year, None, args.max_chars, **tmdb_extra)
            except Exception as e:
                errors.append(f"tmdb: {e}")
            if res and "Animation" in res.get("genres", []) and res.get("original_language") == "ja":
                try:  # anime found on TMDB: AniList has the characters' own genders, TMDB only the voice actors'
                    res = fetch_anilist(args.title, args.year, None, args.max_chars) or res
                except Exception as e:
                    errors.append(f"anilist: {e}")
            if not res:
                try:
                    res = fetch_anilist(args.title, args.year, None, args.max_chars)
                except Exception as e:
                    errors.append(f"anilist: {e}")
            if not res:
                res = fetch_mal(args.title, args.year, None, args.max_chars)
    except Exception as e:
        errors.append(str(e))
    if res and not args.no_fandom:
        try:  # Fandom wikis fill genders that TMDB / AniList / MAL left unknown
            n, wiki = fill_from_fandom(res, args.title, args.fandom)
            if n:
                res["genders_from_fandom"], res["fandom_wiki"] = n, wiki
        except Exception as e:
            errors.append(f"fandom: {e}")
    if errors and res:
        res["warnings"] = errors
    if not res:
        res = {"error": "Not found" if not errors else "; ".join(errors)}

    out_str = json.dumps(res, ensure_ascii=False, indent=2)
    if args.write_dir and "error" not in res:
        print(json.dumps(write_project_files(res, args.write_dir), ensure_ascii=False, indent=1))
        return
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out_str)
        print(json.dumps({"saved": args.out, "picked": res.get("title"), "year": res.get("year") or res.get("release_date"),
                          "characters": len(res.get("characters", [])), "candidates": res.get("candidates", []),
                          **({"error": res["error"]} if "error" in res else {})}, ensure_ascii=False))
    else:
        print(out_str)


if __name__ == "__main__":
    main()
