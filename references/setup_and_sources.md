# AMS: setup, helper subtitles, source language, translator style, thorough mode

Open only the section you need. SKILL.md has the everyday workflow.

## 1. First use on a new computer
- `python scripts/ams_run.py doctor`: what works and what is missing (tools, API keys), with where to get each.
  Only translating needs nothing extra; each missing item only turns off the feature it names.
- `python scripts/self_test.py`: every part of the skill. Any change to a check or rule: the golden set
  (full manual, section «قبل أول استخدام»).
- **API keys.** Before downloading subtitles or cast for movies/series, the keys must be in the file named by
  `api_keys_file` in `ams_config.json` (default `~/.ams/api_keys.json`) or in the environment
  (`SUBDL_API_KEY`, `SUBSOURCE_API_KEY`, `TMDB_API_KEY`). If missing, stop and ask the user for them, offer to
  save them as `{"services": {"subdl": {"api_key": "..."}, "subsource": {"api_key": "..."}, "tmdb": {"api_key": "..."}}}`,
  and **never print a key**. Anime cast (AniList) needs no key.
- **Tools.** alass (re-times helper subtitles, no video needed), ffmpeg/ffprobe (subtitles inside videos),
  lapse (sync to a video by audio). Put them in the skill's `bin/` folder or set their paths in
  `ams_config.json` "tools". Downloads: `doctor` prints them.

## 2. `prepare` in detail
`python scripts/ams_run.py prepare <source> [options]` runs, in order, only what was asked:
- `--title "<title>" [--year Y] [--type anime|movie|tv]`: `metadata.json` + draft `characters_dossier.json`
  (fill only the empty `"ar"` names; delete characters who never speak). Skipped if `metadata.json` exists.
  `--imdb tt…` picks the exact title on TMDB; with `--season/--episode` (or SxxEyy in the file name) that
  episode's cast and guest stars come first. Unnamed roles ("Nurse", "Guard #2") are left out, and animation
  on TMDB gets no genders (they are the voice actors'): AniList, MAL or the user fills them.
  Anime: AniList first; a gender it lacks comes from the character's description (never from the voice actor),
  then from MyAnimeList (Jikan, no key) when genders are still unknown or few characters were found.
  Any work: genders still unknown come from its Fandom wiki (categories «Females»/«Males», infobox
  `gender =`). The wiki is guessed from the title and used only if it has pages for several of the cast;
  give it with `--fandom <name>` (`marvelcinematicuniverse` for marvelcinematicuniverse.fandom.com) when the
  title differs (a film of a franchise). `gender_from: fandom` marks them. Only whole gender categories
  count («Females», «Male characters», «Women»…), not words inside other names («People from Queens»).
  All Fandom calls share a 30 s budget; `--no-fandom` (also on `ams_run.py prepare`) skips Fandom.
- Helper subtitles from another release are re-timed onto the source: alass when installed, else the
  built-in aligner (numpy; offsets, 23.976/24/25 speed, cut scenes).
  Without a title, write both by hand:
  `{"title": "...", "year": 2000, "genres": ["Crime"]}` and
  `{"characters": [{"name": "Carmen", "ar": "كارمن", "gender": "FEMININE", "aliases": []}]}`.
- `--video <file>`: subtitles inside the video become helpers (Russian is often there).
- `--fetch-helpers`: downloads one Spanish/Portuguese, one Russian/Polish/Ukrainian and one English SDH
  (speaker names) helper
  (needs keys; uses `--title`/`--imdb`, episode from the file name or `--season/--episode`).
- `--oracle <files>`: helpers you already have.
- `--style-ref AR.ass:EN.srt ...`: translator style (section 5).
- then `start`. Its output is the same as `start`, plus `setup_missing` if something asked for cannot run.

## 3. Helper subtitles (`--oracle`)
They show the gender and number of speaker and addressee.
- Spanish/Portuguese: shown as `~ES:`/`~PT:` and also used for the automatic check after translating.
- Russian/Ukrainian/Polish: verbs show the gender of «I» and «you»: `~RU:`/`~UK:`/`~PL:` (hints only).
- The language of each file is detected; a file whose timing does not match is re-timed onto the source with
  alass (`<name>.alass.srt`, no video needed) and dropped if it still does not match.
- Fetching the English itself: the fetcher downloads the best 3, audits each (timing, OCR, broken English,
  raw AI transcription) and returns `best`; a `warning` there means: tell the user before translating.

## 4. Source language
Translate from the text **closest to the original and best written**: an English film from English; a work
originally in Spanish, or an anime whose English is poor and has an official Spanish/Japanese subtitle, from
that language. **The user decides**: suggest it only when the audit says «Broken English» or they ask.
- Spanish/Portuguese/Japanese sources are detected (`source_lang` in the `start` output). Pass the English as
  `--oracle`: `~EN:` appears where it names who is spoken to or about (she / they / both of you).
- A Spanish/Portuguese source is itself the gender reference for the automatic check; negation and question
  marks are checked in that language; English-only checks stay quiet.
- Fetch: `--lang es --subsource-lang spanish` or `--lang ja --subsource-lang japanese`.
- **Japanese source:** `（ライ）` or `(ライ)` at the start of a line is the speaker's name: use it for gender, do
  not write it in the translation. Speech style shows the speaker's gender (`わ`, `のよ`, `あたし` usually a woman;
  `俺`, `ぜ`, `ぞ` a man). The subject is often dropped: find it from the scene and `~EN:`.
- With a non-English source, terms learned from a translator's style (keyed in English) are not matched; the
  style card and names in `glossary.json` / `characters_dossier.json` still apply.

## 5. Translator style (episodes a human already translated)
`--style-ref <E01.ar.ass>:<E01.en.srt> ...` in `prepare` (or `style_learner.py learn --ref ... --dossier ...
--glossary ... --out <folder>`). One episode is enough; more is more accurate; the English after the colon is
needed to learn names and phrases. Run the metadata step first: the original cast names let new names be
written the translator's way. Output: `style_card.txt` (top of batch 1), the translator's names and phrases in
TERMS where they occur, and his form (dash side, dialect, numerals, numbers in words) applied to the output and
not counted as errors. **Do not read `style_profile.json`.** Never add episodes you translated as references
unless the user corrected them by hand. If `style_drift` says one episode differs (another translator?), tell
the user before translating.

## 6. Thorough mode (second translation of the sensitive lines, in a NEW chat; ≈1.6× the cost)
1. After `check` (or `apply`) of the first translation: `ams_run.py second <work> <out.ar.srt> --source <src>`.
   It picks the lines where gender/number can go wrong (≈35%) and prints `message_for_new_chat`.
   **Stop and give the user that exact message.** The new chat must not see the first translation: that is the
   point (two independent runs rarely make the same speaker mistake).
2. When the user says the second chat finished: `ams_run.py merge <work> <out.ar.srt> --source <src>`.
   It lists the disputed lines and prepares the scene review: each disputed line shows the second run as `B:`.
   Decide by evidence (a name said, a reply, the helper subtitle), not by preferring one run.
3. Then `apply` as usual.

## 7. Learning from the user's corrections, and season mode
- `ams_run.py learn-fixes <model.ar.srt> <corrected.ar.srt> --source <src>` compares the model's file
  with the user's corrected copy and lists proposals: names (a spelling fix that sounds like the English
  name) and phrases changed 2+ times. **Show them to the user**; advise rejecting general ones
  («لا → كلا», deleting «هو»). Then `--apply all` or `--apply 1,4`. Saved names go to `glossary.json`,
  phrase rules to the user's preferences file, and `check` flags them in future work.
- `--golden <name>` also adds the corrected lines to the golden set (the folder in `ams_config.json`
  "golden_dir"), so later changes to the skill are measured against the user's real fixes.
- Season: `prepare ... --carry-from <previous episode folder>` copies the names, terms and cast genders
  settled there (only what the new folder lacks; nothing overwritten).

## 8. What the checks after translating look for (for the scene review)
- `CharGender(...)`: a character of known gender (cast file) written with the other gender right next
  to their name («أرسل دوكوغانريو» for a woman), or addressed with the other gender.
- `AddresseeSwitch(...)`: the same person addressed in the plural in one line and in the feminine in the
  next (or the plural with «ma'am/sir» in the English). Decide which line is wrong from the scene.
- `spk:` in the batch: the speaker named by the English SDH subtitle.
