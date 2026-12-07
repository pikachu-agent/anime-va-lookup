# API research notes (2026-10-08, updated 2026-12-06)

Decision record for why this skill scrapes MyAnimeList HTML instead of
using an anime API.

## Official MAL API v2 — rejected
- Base `https://api.myanimelist.net/v2`. Read-only works with just the
  `X-MAL-CLIENT-ID` header (client ID obtainable instantly at
  myanimelist.net/apiconfig; no OAuth needed for public data).
- **Has NO character/people/seiyuu endpoints** — anime/manga search, details,
  ranking, seasonal, forum, user lists only. Useless for VA lookups.
- Rate limits officially undocumented; community practice ≤ ~1 req/s; abuse
  surfaces as 403 "DoS detected".

## Jikan v4 — ideal but unreachable from here
- `https://api.jikan.moe/v4`: MAL-backed REST, no key. Would give the perfect
  pipeline: `/characters?q=` → `/characters/{id}/voices` (filter
  `language == "Japanese"`) → `/people/{id}/voices` for roles, with native
  `mal_id` + canonical MAL URLs on every object. Limits 3/s, 60/min.
- **api.jikan.moe consistently times out from this sandbox's egress**
  (docs.api.jikan.moe works fine), so the skill cannot depend on it.
  If Jikan ever becomes reachable, prefer it: one REST chain replaces the
  scraping below.

## AniList GraphQL — dropped 2026-12-06
- `https://graphql.anilist.co` (POST), no key for public reads. Was the
  skill's original VA source: character search with per-media
  `voiceActors(language: JAPANESE)` edges, Staff queries for notable roles
  (matched by AniList id, `idMal` for MAL anime links). Limits normally
  90 req/min (30/min in degraded state).
- **AniList started 403ing this network's egress on 2026-10-13 and never
  recovered** (still 403 on 2026-12-06, confirmed on character search).
  The MAL scrape below was the fallback from 2026-10-14 on; on 2026-12-06
  AniList was removed entirely and the scrape became the sole source.
- **Limitation that also applied while it lasted: Staff/Character types
  have no `idMal`** — AniList cannot produce MAL people/character links,
  only MAL anime links.

## MAL HTML scraping — the data source (primary since 2026-12-06)
- Verified reachable with plain curl/urllib from this network (fast, no
  Cloudflare block) using a browser User-Agent; 1s between requests,
  retries on 429/5xx.
- Character: `character.php?q=…&cat=character` → character page
  (Animeography anime titles for the `--anime` hint check + Voice Actors
  table with language labels, one table per VA) → people page
  "Voice Acting Roles" table (character → anime → anime URL). Parse the
  roles table **per row** — anime link first, then the character link in
  the same row. A regex spanning rows misattributes roles by one row
  (found 2026-12-06: Loid Forger was paired with the wrong anime).
- Person: `search/prefix.json?type=person&keyword=…` (MAL's autocomplete
  endpoint) — exact name match wins, else top relevance result. Needed
  because `people.php?q=…&cat=person` misbehaves for some queries
  (all-caps "KENN" returns an empty 200); people.php is the fallback
  (303-redirects on an exact match, else first result link).
- Anime: `search/prefix.json?type=anime&keyword=…` → anime `/characters`
  page (full cast, `js-anime-character-table` tables with role + per-language
  VAs). Pick order: exact title match; else the earliest TV/ONA season
  among titles containing the query (the franchise's first season); else
  the top relevance-ranked result. MAL intermittently serves the main anime
  page's HTML at the `/characters` URL (same URL, main-page title, top cast
  only) — the script retries once, then parses the main page's
  "Characters & Voice Actors" section as a degraded fallback.
- MAL's `anime.php?q=` ignores the query via plain GET — never use it for
  anime search; prefix.json is the working route.
- Output carries `"source": "mal-scrape"`; roles are in MAL's recency
  order (one entry per character), not favourites order.
- MAL titles are romaji only, while the user's known-anime list is in
  English: `--anime` hints are resolved through the anime search, and
  known-anime matching uses an English→romaji alias table
  (`KNOWN_TITLE_ALIASES` in the script, e.g. "My Hero Academia" →
  "Boku no Hero Academia", "Fire Force" → "Enen no Shouboutai").
- Quirks found while building this: `character.php` search 404s when there
  are no results (treated as "no match"); the Voice Actors table can list
  a second Japanese VA for a later season (e.g. Misato Matsuoka as Julius
  in Re:Zero 4th Season alongside Takuya Eguchi) — the script reports all
  of them, first-listed first.
