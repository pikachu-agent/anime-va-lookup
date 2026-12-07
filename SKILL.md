---
name: "anime-va-lookup"
description: "Look up anime character voice actors (Japanese seiyuu by default) with MyAnimeList links and notable roles. Use when the user asks who voices a character, what else a seiyuu voices, or for a MAL people page link."
metadata: { "includeInPrompt": true }
---

# Anime VA Lookup

## Purpose
Deterministic character → voice actor → notable-roles lookups backed by MAL data,
so answers come from a real API instead of model memory.

## Tooling
`bin/va_lookup.py` (Python 3 stdlib only, no deps). One data source, no API keys:
**MyAnimeList HTML scraping** (`myanimelist.net`):

- Character search: `character.php?q=<name>&cat=character` → character page
  (Animeography for the `--anime` hint check + Voice Actors table with
  language labels) → people page ("Voice Acting Roles" table).
- Person search: MAL's autocomplete endpoint
  `search/prefix.json?type=person&keyword=...` (people.php search misbehaves
  for some queries — all-caps "KENN" returns an empty 200 — so it is only
  the fallback; it 303-redirects on an exact match).
- Anime search: `search/prefix.json?type=anime&keyword=...` → anime
  `/characters` page (full cast with roles + VAs). MAL intermittently serves
  the main anime page's HTML at that URL instead; the script retries once,
  then parses the main page's "Characters & Voice Actors" section (top cast
  only) as a degraded fallback.
- MAL titles are romaji only: the script resolves `--anime` hints through the
  anime search and maps English known-anime titles to romaji
  (`KNOWN_TITLE_ALIASES` in the script), so matching still works.
- Output JSON carries `"source": "mal-scrape"`. Roles come in MAL's recency
  order, one entry per character — except roles from the user's known anime
  (local `config.json`) are sorted first, by that list's priority.

- Character mode: `bin/va_lookup.py character "Gyari" [--anime "Iruma-kun"] [--lang Japanese] [--roles 8]`
  - Searches MAL characters, picks the exact name match (or uses `--anime`
    to disambiguate), reads the Japanese voiceActors from the Voice Actors
    table, attaches each VA's notable roles + MAL people link.
  - If `--anime` is given but no candidate appears in that anime, it errors
    out — it never falls back to a different anime's character (that once
    returned Akame ga Kill!'s Susanoo for a Kusunoki question).
- Anime mode: `bin/va_lookup.py anime "Kusunoki's Garden of Gods" [--character "Tsumugi"] [--role MAIN|SUPPORTING|BACKGROUND] [--limit 20]`
  - Resolves the anime, then lists its cast (role-sorted) with Japanese VAs,
    MAL people links, and notable roles. Use when the user asks about a
    show's cast, or when character mode can't find someone.
- Person mode: `bin/va_lookup.py person "Misato Matsuoka" [--roles 12]`
  - Resolves the VA to their MAL people page, returns notable roles with
    MAL anime links.

Output is JSON. Always run it fresh — never answer VA questions from memory
when the tool is available.

## Auth
None. All sources are keyless read-only. The script sleeps 1s between MAL
requests and retries 429/5xx.
See `references/api_notes.md` for why not the official MAL API (no people
endpoints), Jikan (unreachable from this network), or AniList (dropped
2026-12-06 after 403ing this network since 2026-10-13).

## Operating Rules
1. Default language is Japanese ("Always sub" user preference); only look up dub
   actors when the user explicitly asks for a dub.
2. The answer must always include the VA's **MyAnimeList people link**
   (user preference). Research may draw on any source — AniList, Wikipedia,
   fandom wikis, whatever resolves the answer — but MAL is the required link
   target. The script's `mal_url` field is the canonical way to get it.
3. If the character search returns multiple candidates and no `--anime` hint was
   given, pass the anime title from the user's question as `--anime`.
4. MAL links in the JSON are the answer's source links — verify each URL points
   at the claimed page before shipping it to the user.
5. If the script errors (no match, or MAL unreachable), do not guess the VA:
   report the failure. Only if MAL itself fails, fall back to `browser.search`
   for the answer and say so.
6. Notable roles should cover anime beyond the user's known titles too, but a
   role from one of the user's known anime must always be included and called
   out. The script reads `config.json` (local-only, never committed/pushed;
   list order = priority, top first) and marks matching roles with
   `"known_anime": true`, sorted by priority first. If the file is missing,
   check memory for the list.
