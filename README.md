# anime-va-lookup

Deterministic anime voice-actor lookups from the command line. Given a
character name, it returns the Japanese voice actor(s), their MyAnimeList
people link, and their notable roles — all from the live Tenrai API (with a
MAL-scraping fallback), never from model memory.

## Usage

```bash
# Who voices this character? (Japanese by default)
python3 bin/va_lookup.py character "Baal" --anime "Iruma-kun"

# Look up a voice actor directly
python3 bin/va_lookup.py person "Junichi Suwabe" --roles 12

# List an anime's cast
python3 bin/va_lookup.py anime "Cyberpunk: Edgerunners" --character "David Martinez"
```

Output is JSON with stable `myanimelist.net` links:

```json
{
  "character": "Baal",
  "character_mal_url": "https://myanimelist.net/character/180910/Baal",
  "source": "tenrai",
  "voice_actors": [
    {
      "name": "Junichi Suwabe",
      "name_kanji": "諏訪部順一",
      "mal_url": "https://myanimelist.net/people/95/Junichi_Suwabe",
      "language": "Japanese",
      "notable_roles": [
        { "character": "Shouta Aizawa",
          "anime": "Boku no Hero Academia: I Am a Hero Too",
          "anime_mal_url": "https://myanimelist.net/anime/64107/Boku_no_Hero_Academia__I_Am_a_Hero_Too",
          "known_anime": true },
        { "character": "Sukuna Ryoumen",
          "anime": "Jujutsu Kaisen: Shimetsu Kaiyuu - Zenpen",
          "anime_mal_url": "https://myanimelist.net/anime/57658/Jujutsu_Kaisen__Shimetsu_Kaiyuu_-_Zenpen",
          "known_anime": true }
      ]
    }
  ]
}
```

Roles from anime listed in the local `config.json` are flagged with
`"known_anime": true` and sorted first; other notable roles follow.

## How it works

Keyless, read-only data sources (Python 3 stdlib only, no dependencies).
Primary: **Tenrai** (`https://api.tenrai.org/v1`, docs at
`https://api.tenrai.org/documentation`) — the successor to Jikan's public
API, Jikan-v4-compatible, 120 requests/minute per IP. Character search →
`/characters/{id}/voices` (Japanese VA) → `/people/{id}/voices` (notable
roles); anime titles resolve via `/anime?q=` and casts come from
`/anime/{id}/characters`. Tenrai returns native MAL URLs, so the people
link comes straight from the API. The script sleeps 0.5s between Tenrai
requests and retries 429/5xx. Fallback, used only when Tenrai fails:
**MyAnimeList HTML scraping** — the same chain against MAL's own pages
(`character.php`, the Voice Actors table, the "Voice Acting Roles" table,
`search/prefix.json` autocomplete); output is then tagged
`"source": "mal-scrape"`.

See `references/api_notes.md` for the research behind this design: the official
MAL API v2 has no character/people endpoints at all, Jikan's public API was
shut down on 2026-10-01 (Tenrai is its successor), and AniList GraphQL —
the skill's original data source — was dropped on 2026-12-06 after 403ing
this network since 2026-10-13.

Built as a [Muse](https://muse.ai) skill (`SKILL.md`); also usable standalone.

## Local config

Copy `config.example.json` to `config.json` and list the anime the user knows
well — the skill prefers those titles when summarizing notable roles.
`config.json` is local-only and is never published to the repo.
