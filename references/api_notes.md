# API research notes (2026-10-08, updated 2026-12-07)

Decision record for the skill's data sources: Tenrai (primary), MAL HTML
scraping (fallback). Jikan and AniList are both gone as public sources.

## Tenrai — the data source (primary since 2026-12-07)
- `https://api.tenrai.org/v1`, docs at `https://api.tenrai.org/documentation`
  (project home: `https://tenrai.org`). The direct successor to Jikan's
  public API: Jikan-v4-compatible, same MAL ids and response schema, no key,
  120 requests/minute per IP. Verified live from this sandbox on 2026-12-07:
  `/characters?q=David Martinez` → mal_id 213390, `/characters/213390/voices`
  → Japanese VA KENN (people/857); `/people/857/voices`, `/anime?q=...`,
  `/anime/{id}/characters`, `/people/{id}`, `/characters/{id}/anime` all work.
- Pipeline: `/characters?q=` → `/characters/{id}/voices` (filter
  `language == "Japanese"`) → `/people/{id}` (kanji) + `/people/{id}/voices`
  for roles, with native `mal_id` + canonical MAL URLs on every object.
  The `/people/{id}/voices` endpoint returns the full role list in one
  call, recency-ordered (no pagination).
- Limits: 120/min per IP; the script sleeps 0.5s between requests
  (~0.6s request time here keeps it near ~55/min) and retries 429/5xx.
- Tenrai's `title` field is the MAL-style title (often romaji) and
  `title_english` is also supplied, so English `--anime` hints and
  known-anime matching both work (see the alias table in the script).

## Official MAL API v2 — rejected
- Base `https://api.myanimelist.net/v2`. Read-only works with just the
  `X-MAL-CLIENT-ID` header (client ID obtainable instantly at
  myanimelist.net/apiconfig; no OAuth needed for public data).
- **Has NO character/people/seiyuu endpoints** — anime/manga search, details,
  ranking, seasonal, forum, user lists only. Useless for VA lookups.
- Rate limits officially undocumented; community practice ≤ ~1 req/s; abuse
  surfaces as 403 "DoS detected".

## Jikan v4 — public API shut down 2026-10-01
- `https://api.jikan.moe/v4`: MAL-backed REST, no key. Was the ideal
  pipeline: `/characters?q=` → `/characters/{id}/voices` (filter
  `language == "Japanese"`) → `/people/{id}/voices` for roles, with native
  `mal_id` + canonical MAL URLs on every object. Limits 3/s, 60/min.
- **The public API was discontinued on 2026-10-01** (announced 2026-06-14:
  maintenance mode, brownout from 2026-09-01, full shutdown 2026-10-01;
  direct successor: Tenrai). That is why it hangs everywhere, not just
  here: it timed out from this sandbox, from the user's own machine, and
  from the cloud browser on 2026-12-07, while docs.api.jikan.moe still
  loads; independent status checkers showed 0% uptime over the prior
  30 days. Do not use api.jikan.moe — use Tenrai above instead. The
  self-hostable Jikan server (`jikanme/jikan-rest` Docker image) still
  exists, but there is no reason to run it while Tenrai is up.

## AniList GraphQL — dropped 2026-12-06
- `https://graphql.anilist.co` (POST), no key for public reads. Was the
  skill's original VA source: character search with per-media
  `voiceActors(language: JAPANESE)` edges, Staff queries for notable roles
  (matched by AniList id, `idMal` for MAL anime links). Limits normally
  90 req/min (30/min in degraded state).
- **AniList started 403ing this network's egress on 2026-10-13 and never
  recovered** (still 403 on 2026-12-06, confirmed on character search).
  The MAL scrape below was the fallback from 2026-10-14 on; on 2026-12-06
  AniList was removed entirely and the scrape became the sole source, until
  Tenrai (above) replaced it as primary on 2026-12-07.
- **Limitation that also applied while it lasted: Staff/Character types
  have no `idMal`** — AniList cannot produce MAL people/character links,
  only MAL anime links.

## MAL HTML scraping — the fallback (sole source 2026-12-06 → 2026-12-07)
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
