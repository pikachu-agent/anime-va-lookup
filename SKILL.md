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
`bin/va_lookup.py` (Python 3 stdlib only, no deps). Primary data source, no
API keys: **Tenrai** (`https://api.tenrai.org/v1`) — the successor to Jikan's
public API, Jikan-v4-compatible, same MAL ids and response schema. Docs:
`https://api.tenrai.org/documentation`

- Character search: `/characters?q=<name>` → `/characters/{id}/anime`
  (animeography for the `--anime` hint check) → `/characters/{id}/voices`
  (Japanese VA) → `/people/{id}` (kanji) + `/people/{id}/voices` (roles).
- Person search: `/people?q=<name>` → `/people/{id}` + `/people/{id}/voices`.
- Anime search: `/anime?q=<title>` → `/anime/{id}/characters` (full cast
  with roles + VAs).
- Tenrai returns native `myanimelist.net` URLs, so the MAL people link
  comes straight from the API. Output JSON carries `"source": "tenrai"`.
- **Fallback: MyAnimeList HTML scraping** (`myanimelist.net`), used only
  when Tenrai fails (timeout / 5xx / unreachable) — character search
  `character.php?q=<name>&cat=character` → character page (Animeography +
  Voice Actors table) → people page ("Voice Acting Roles" table); person
  and anime resolve via MAL's `search/prefix.json` autocomplete endpoint.
  Fallback output carries `"source": "mal-scrape"`. A Tenrai "no match"
  is not a failure and does not fall back — it fails loudly instead.
- Roles come in recency order, one entry per character — except roles from
  the user's known anime (local `config.json`) are sorted first, by that
  list's priority. MAL/Tenrai titles are MAL-style (often romaji): the
  script resolves `--anime` hints through the anime search and maps
  English known-anime titles to romaji (`KNOWN_TITLE_ALIASES` in the
  script), so matching still works.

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
None. All sources are keyless read-only. Tenrai allows 120 requests/minute
per IP; the script sleeps 0.5s between Tenrai requests (plus ~0.6s request
time) and retries 429/5xx. The MAL fallback sleeps 1s between requests.
See `references/api_notes.md` for why not the official MAL API (no people
endpoints), Jikan (public API shut down 2026-10-01), or AniList (dropped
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
5. If the script errors (no match, or both Tenrai and MAL unreachable), do
   not guess the VA: report the failure. Only if both sources fail, fall
   back to `browser.search` for the answer and say so.
6. Notable roles should cover anime beyond the user's known titles too, but a
   role from one of the user's known anime must always be included and called
   out. The script reads `config.json` (local-only, never committed/pushed;
   list order = priority, top first) and marks matching roles with
   `"known_anime": true`, sorted by priority first. If the file is missing,
   check memory for the list.
