# anime-va-lookup

Deterministic anime voice-actor lookups from the command line. Given a
character name, it returns the Japanese voice actor(s), their MyAnimeList
people link, and their notable roles — all from live MAL pages, never from
model memory.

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
  "source": "mal-scrape",
  "voice_actors": [
    {
      "name": "Junichi Suwabe",
      "name_kanji": "諏訪部順一",
      "mal_url": "https://myanimelist.net/people/95/Junichi_Suwabe",
      "language": "Japanese",
      "notable_roles": [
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

One keyless, read-only data source (Python 3 stdlib only, no dependencies):
**MyAnimeList HTML scraping** — character search → character page
(Animeography + Voice Actors table) → people page ("Voice Acting Roles"
table); anime titles resolve via MAL's autocomplete endpoint
(`search/prefix.json`) and casts come from the anime's `/characters` page.
The script sleeps 1s between requests and retries 429/5xx.

See `references/api_notes.md` for the research behind this design: the official
MAL API v2 has no character/people endpoints at all, Jikan (the ideal
MAL-backed REST API) is unreachable from some networks, and AniList GraphQL
— the skill's original data source — was dropped on 2026-12-06 after 403ing
this network since 2026-10-13.

Built as a [Muse](https://muse.ai) skill (`SKILL.md`); also usable standalone.

## Local config

Copy `config.example.json` to `config.json` and list the anime the user knows
well — the skill prefers those titles when summarizing notable roles.
`config.json` is local-only and is never published to the repo.
