#!/usr/bin/env python3
"""Deterministic anime voice-actor lookups via MyAnimeList HTML scraping.

Modes:

  Character lookup (default):
      va_lookup.py character "Gyari" [--anime "Iruma-kun"] [--lang Japanese]
      -> the character's voice actor(s) in the requested language,
         each with a MyAnimeList people link, plus the VA's notable roles.

  Person lookup:
      va_lookup.py person "Misato Matsuoka" [--roles 10]
      -> the voice actor's notable roles with MyAnimeList links.

  Anime lookup:
      va_lookup.py anime "Cyberpunk: Edgerunners" [--character "David Martinez"]
      -> the anime's cast with Japanese voice actors and MAL links.

Data source (see references/api_notes.md): MAL's own HTML pages, keyless and
read-only, Python 3 stdlib only, no dependencies.

  - Character search: https://myanimelist.net/character.php?q=...&cat=character
    -> character page (Animeography for the --anime hint check + Voice Actors
    table with language labels) -> people page ("Voice Acting Roles" table).
  - Person search: https://myanimelist.net/people.php?q=...&cat=person
    (MAL 303-redirects on an exact match; otherwise first result is parsed).
  - Anime search: MAL's autocomplete endpoint
    https://myanimelist.net/search/prefix.json?type=anime&keyword=...
    -> anime page /anime/{id}/characters (full cast with roles + VAs).

Output is JSON with stable myanimelist.net links and "source": "mal-scrape".
Roles come in MAL's recency order, except roles from the user's known anime
(local config.json) are sorted first, by that list's priority.

History: the skill originally used AniList GraphQL as its VA source. AniList
started 403ing this network's egress on 2026-10-13 and never recovered, so
AniList was dropped entirely on 2026-12-06 and the MAL scrape (previously
only a fallback) became the sole data source.
"""

import argparse
import html
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
import urllib.error

MAL_BASE = "https://myanimelist.net"
MAL_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
          "(KHTML, like Gecko) Chrome/126.0 Safari/537.36")
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config.json")

# Cache of fetched people pages within a run (roles + name/kanji come from
# the same page, and anime mode looks many characters' VAs up).
_PEOPLE_HTML_CACHE = {}


def load_known_anime():
    """Local-only user config (never committed). Returns ordered title list."""
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fh:
            data = json.load(fh)
        return [t for t in data.get("known_anime", []) if t]
    except (OSError, ValueError):
        return []


def known_rank(anime_titles, known):
    """Priority rank of an anime in the user's list, or None.

    Matches on either the English or romaji title, exact or substring, so
    "Cherry Magic" matches "Cherry Magic! Thirty Years of Virginity...".
    Lower rank = higher priority (list order).
    """
    titles = [normalize(t) for t in anime_titles if t]
    for i, k in enumerate(known):
        variants = [normalize(k)] + KNOWN_TITLE_ALIASES.get(normalize(k), [])
        for v in variants:
            for t in titles:
                if v == t or v in t or t in v:
                    return i
    return None


# English titles (as the user lists them in config.json) mapped to the romaji
# titles MAL uses, so known-anime flagging still works now that MAL is the
# only source: MAL role tables carry romaji titles only, while the old
# AniList path also supplied English titles to match against. Add entries
# here if the user's known-anime list grows with a title whose romaji form
# differs from its English one.
KNOWN_TITLE_ALIASES = {
    "my hero academia": ["boku no hero academia"],
    "fire force": ["enen no shouboutai"],
    "cherry magic": ["30 sai made doutei da to mahoutsukai ni nareru rashii"],
    "cool doji danshi": ["play it cool guys"],
}


def normalize(text):
    """Lowercase, punctuation-free, single-spaced text for title/name matching."""
    if not text:
        return ""
    text = html.unescape(text).lower()
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def mal_display_name(name):
    """'Taniyama, Kishou' -> 'Kishou Taniyama' for friendlier output."""
    m = re.match(r"^([^,]+),\s*(.+)$", name)
    return f"{m.group(2)} {m.group(1)}" if m else name


def mal_get(url, _retries=2):
    """GET a MAL page with a browser User-Agent. Returns (final_url, html)."""
    req = urllib.request.Request(url, headers={"User-Agent": MAL_UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.geturl(), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code in (429, 500, 502, 503) and _retries > 0:
            time.sleep(3)
            return mal_get(url, _retries - 1)
        raise
    except OSError:
        # Transient drops (RemoteDisconnected / reset under rapid requests):
        # retry like a 5xx instead of dying mid-lookup.
        if _retries > 0:
            time.sleep(3)
            return mal_get(url, _retries - 1)
        raise
    finally:
        time.sleep(1.0)  # be gentle with MAL


def mal_people_html(people_url):
    """Fetch a people page once per run (roles + name/kanji share the fetch)."""
    if people_url not in _PEOPLE_HTML_CACHE:
        _PEOPLE_HTML_CACHE[people_url] = mal_get(people_url)[1]
    return _PEOPLE_HTML_CACHE[people_url]


# ---------------------------------------------------------------------------
# Character search + character page
# ---------------------------------------------------------------------------

def mal_character_search(name, limit=25):
    """character.php search -> [{"id", "url", "name", "slug_name"}]."""
    url = (f"{MAL_BASE}/character.php?" +
           urllib.parse.urlencode({"q": name, "cat": "character"}))
    try:
        final_url, body = mal_get(url)
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return []  # MAL 404s searches with no results
        raise
    # A single unambiguous match redirects straight to the character page.
    m = re.match(r"https://myanimelist\.net/character/(\d+)/([^/?#]+)", final_url)
    if m:
        return [{"id": m.group(1), "url": final_url,
                 "name": mal_display_name(urllib.parse.unquote(m.group(2)).replace("_", " ")),
                 "slug_name": urllib.parse.unquote(m.group(2)).replace("_", " ")}]
    out, seen = [], set()
    for m in re.finditer(
            r'href="(https://myanimelist\.net/character/(\d+)/([^"/]+))"[^>]*>([^<]{1,80})',
            body):
        cid, slug, text = m.group(2), m.group(3), html.unescape(m.group(4)).strip()
        if cid in seen or not text:
            continue
        seen.add(cid)
        out.append({"id": cid, "url": m.group(1), "name": text,
                    "slug_name": urllib.parse.unquote(slug).replace("_", " ")})
        if len(out) >= limit:
            break
    return out


def mal_character_detail(char_url):
    """Character page -> (canonical_name, [(anime_id, anime_url, title)],
    [(va_name, va_url, language)])."""
    _, body = mal_get(char_url)
    # Canonical name from the <title>: "Julius Juukulius (Re:Zero ...) - MAL".
    name = None
    m = re.search(r"<title>\s*(.+?)\s*(?:\([^)]*\)\s*)?-\s*MyAnimeList\.net", body, re.S)
    if m:
        name = html.unescape(m.group(1)).strip()

    animes = []
    start = body.find("Animeography")
    if start >= 0:
        ends = [body.find("Mangaography", start), body.find("Voice Actors", start)]
        end = min(e for e in ends if e > start) if any(e > start for e in ends) else len(body)
        sec = body[start:end]
        for m in re.finditer(
                r'href="(https://myanimelist\.net/anime/(\d+)/([^"/]+))"[^>]*>([^<]{1,120})',
                sec):
            url, aid, text = m.group(1), m.group(2), html.unescape(m.group(4)).strip()
            if "/video" in url or not text:
                continue
            if aid not in {a[0] for a in animes}:
                animes.append((aid, url, text))

    vas = []
    vstart = body.find("Voice Actors")
    if vstart >= 0:
        # Each VA is its own <table>; the section runs to the page's ad block.
        # Bound the slice so footer tables can't leak in as phantom VAs.
        sec = body[vstart:vstart + 30000]
        for table in re.findall(r"<table[^>]*>(.*?)</table>", sec, re.S):
            m = re.search(
                r'href="(https://myanimelist\.net/people/(\d+)/[^"]+)"[^>]*>([^<]+)</a>',
                table)
            if not m:
                continue
            lang = re.search(r"<small>([^<]+)</small>", table)
            vas.append((html.unescape(m.group(3)).strip(), m.group(1),
                        lang.group(1).strip() if lang else None))
    return name, animes, vas


# ---------------------------------------------------------------------------
# People pages: name/kanji + Voice Acting Roles
# ---------------------------------------------------------------------------

def mal_people_url(name):
    """Resolve a VA name to its MyAnimeList people URL.

    Primary: MAL's autocomplete endpoint (prefix.json?type=person) — exact
    name match wins, else the top relevance-ranked result. This is needed
    because people.php search misbehaves for some queries (e.g. all-caps
    "KENN" returns an empty 200 with cat=person).
    Fallback: MAL's people search 303-redirects to the person page on an
    exact match; urllib follows the redirect, so resp.geturl() is the
    answer. Otherwise parse the first search-result link out of the HTML.
    """
    url = (f"{MAL_BASE}/search/prefix.json?" +
           urllib.parse.urlencode({"type": "person", "keyword": name}))
    try:
        _, body = mal_get(url)
        data = json.loads(body)
        items = []
        for cat in data.get("categories", []):
            if cat.get("type") == "person":
                items.extend(cat.get("items", []))
        if items:
            query = normalize(name)
            for it in items:
                if (normalize(mal_display_name(it.get("name"))) == query
                        or normalize(it.get("name")) == query):
                    return it["url"]
            return items[0]["url"]
    except ValueError:
        pass
    url = (f"{MAL_BASE}/people.php?" +
           urllib.parse.urlencode({"q": name, "cat": "person"}))
    final_url, body = mal_get(url)
    m = re.search(r"https://myanimelist\.net/people/(\d+)/([A-Za-z0-9_%-]+)", final_url)
    if m:
        return f"https://myanimelist.net/people/{m.group(1)}/{m.group(2)}"
    m = re.search(r'href="(https://myanimelist\.net/people/\d+/[^"]+)"', body)
    return m.group(1) if m else None


def mal_person_detail(people_url):
    """People page -> (display_name, name_kanji or None).

    Kanji comes from the sidebar's Given/Family name fields, e.g.
    Given name: 拓也 / Family name: 江口 -> 江口拓也.
    """
    body = mal_people_html(people_url)
    name = None
    m = re.search(r"<title>\s*([^-<]+?)\s*-\s*MyAnimeList\.net", body)
    if m:
        name = html.unescape(m.group(1)).strip()
    given = re.search(r"Given name:</span>\s*([^<\s][^<]*)", body)
    family = re.search(r"Family name:</span>\s*([^<\s][^<]*)", body)
    kanji = None
    if given and family:
        kanji = (family.group(1).strip() + given.group(1).strip())
    return name, kanji


def mal_person_roles(people_url, limit=12):
    """People page 'Voice Acting Roles' table -> roles with MAL anime links.

    Parsed per table row (anime link first, then character link within the
    same row) — pairing across rows misattributes roles. All roles are
    parsed before the known-anime sort, so a known-anime role is never cut
    off by the recency-ordered head of the list.
    """
    body = mal_people_html(people_url)
    roles, seen, seen_characters = [], set(), set()
    start = body.find("js-table-people-character")
    if start >= 0:
        table_end = body.find("</table>", start)
        sec = body[start:table_end if table_end > start else len(body)]
        for row in re.split(r"<tr[ >]", sec):
            am = re.search(
                r'href="(https://myanimelist\.net/anime/\d+/[^"]+)" '
                r'class="js-people-title">([^<]+)</a>', row)
            cm = re.search(
                r'href="(https://myanimelist\.net/character/\d+/[^"]+)"[^>]*>([^<]+)</a>',
                row)
            if not am or not cm:
                continue
            character = mal_display_name(html.unescape(cm.group(2)).strip())
            anime = html.unescape(am.group(2)).strip()
            # One entry per character (MAL lists every season separately,
            # which would flood the list with e.g. six Aizawa entries);
            # the first occurrence is the most recent, since MAL's default
            # sort is Most Recent.
            if character in seen_characters:
                continue
            seen_characters.add(character)
            if (character, anime) in seen:
                continue
            seen.add((character, anime))
            roles.append({"character": character, "anime": anime,
                          "anime_mal_url": am.group(1)})
    known = load_known_anime()
    for r in roles:
        rank = known_rank([r["anime"]], known)
        r["known_anime"] = rank is not None
        r["_rank"] = rank if rank is not None else 0
    roles.sort(key=lambda r: (not r["known_anime"], r["_rank"]))
    for r in roles:
        del r["_rank"]
    return roles[:limit]


def va_result(name, people_url, language, roles_limit):
    """Shared VA result shape: MAL link + kanji (when listed) + notable roles."""
    _display, kanji = mal_person_detail(people_url)
    entry = {"name": mal_display_name(name),
             "mal_url": people_url,
             "language": language,
             "notable_roles": mal_person_roles(people_url, roles_limit)}
    if kanji:
        entry["name_kanji"] = kanji
    return entry


# ---------------------------------------------------------------------------
# Anime search (prefix.json autocomplete) + cast page
# ---------------------------------------------------------------------------

def mal_anime_search(title):
    """Resolve an anime title via MAL's autocomplete endpoint.

    Returns {"id", "url", "name", "media_type", "start_year"} or None.
    Pick order: exact title match; otherwise, among titles containing the
    query, the earliest TV/ONA season (the first season of a franchise);
    otherwise the top relevance-ranked result.
    """
    url = (f"{MAL_BASE}/search/prefix.json?" +
           urllib.parse.urlencode({"type": "anime", "keyword": title}))
    _, body = mal_get(url)
    try:
        data = json.loads(body)
    except ValueError:
        return None
    items = []
    for cat in data.get("categories", []):
        if cat.get("type") == "anime":
            items.extend(cat.get("items", []))
    if not items:
        return None
    query = normalize(title)
    for it in items:
        if normalize(it.get("name")) == query:
            return _anime_item(it)
    cands = [it for it in items if query and query in normalize(it.get("name"))]
    if cands:
        series = [it for it in cands
                  if (it.get("payload") or {}).get("media_type") in ("TV", "ONA")]
        pool = series or cands
        pool.sort(key=lambda it: (
            (it.get("payload") or {}).get("start_year") or 9999,
            len(it.get("name") or "")))
        return _anime_item(pool[0])
    return _anime_item(items[0])


def _anime_item(it):
    payload = it.get("payload") or {}
    return {"id": str(it["id"]), "url": it["url"], "name": it.get("name"),
            "media_type": payload.get("media_type"),
            "start_year": payload.get("start_year")}


def mal_anime_cast(anime_id):
    """Anime /characters page -> [{character, character_mal_url, role,
    voice_actors: [{name, mal_url, language}]}]. Full cast, role-sorted
    as MAL lists it (main characters first).

    MAL intermittently serves the main anime page's HTML at the
    /characters URL (same URL, main-page title, only the top cast); if the
    full-cast marker is missing, retry once, then parse the main page's
    "Characters & Voice Actors" section as a degraded fallback.
    """
    _, body = mal_get(f"{MAL_BASE}/anime/{anime_id}/characters")
    if "js-anime-character-table" not in body:
        _, body = mal_get(f"{MAL_BASE}/anime/{anime_id}/characters")
    if "js-anime-character-table" in body:
        return _parse_cast_full(body)
    _, main = mal_get(f"{MAL_BASE}/anime/{anime_id}")
    return _parse_cast_main(main)


def _parse_cast_full(body):
    out = []
    for table in re.finditer(
            r'<table[^>]*class="js-anime-character-table"[^>]*>(.*?)</table>\s*</td>',
            body, re.S):
        block = table.group(1)
        cm = re.search(
            r'href="(https://myanimelist\.net/character/\d+/[^"]+)"[^>]*>'
            r'\s*<h3 class="h3_character_name">([^<]+)</h3>', block)
        if not cm:
            continue
        char_url, char_name = cm.group(1), html.unescape(cm.group(2)).strip()
        role = None
        rm = re.search(
            r'<div class="spaceit_pad">\s*(Main|Supporting|Background)&nbsp;',
            block)
        if rm:
            role = rm.group(1)
        vas = []
        for vm in re.finditer(
                r'<tr class="js-anime-character-va-lang">(.*?)</tr>', block, re.S):
            vblock = vm.group(1)
            pm = re.search(
                r'href="(https://myanimelist\.net/people/\d+/[^"]+)"[^>]*>([^<]+)</a>',
                vblock)
            if not pm:
                continue
            lang = re.search(
                r'class="[^"]*js-anime-character-language[^"]*"[^>]*>\s*([^<]+)',
                vblock)
            vas.append({"name": html.unescape(pm.group(2)).strip(),
                        "mal_url": pm.group(1),
                        "language": lang.group(1).strip() if lang else None})
        out.append({"character": mal_display_name(char_name),
                    "character_mal_url": char_url, "role": role,
                    "voice_actors": vas})
    return out


def _parse_cast_main(body):
    """Main anime page's "Characters & Voice Actors" section (top cast only).

    Each character is an outer <table width="100%"> (the nested VA table
    has no width attribute, so splitting on the outer opening tag is safe).
    """
    out = []
    start = body.find("detail-characters-list")
    sec = body[start:] if start >= 0 else body
    for block in re.split(
            r'<table border="0" cellpadding="0" cellspacing="0" width="100%">',
            sec)[1:]:
        cm = re.search(
            r'<h3 class="h3_characters_voice_actors">'
            r'<a href="(https://myanimelist\.net/character/\d+/[^"]+)">([^<]+)</a>',
            block)
        if not cm:
            continue
        char_url, char_name = cm.group(1), html.unescape(cm.group(2)).strip()
        role = None
        rm = re.search(r"<small>(Main|Supporting|Background)</small>", block)
        if rm:
            role = rm.group(1)
        vas = []
        for pm in re.finditer(
                r'<a href="(https://myanimelist\.net/people/\d+/[^"]+)"[^>]*>'
                r"([^<]+)</a><br>\s*<small>([^<]+)</small>", block):
            vas.append({"name": html.unescape(pm.group(2)).strip(),
                        "mal_url": pm.group(1),
                        "language": pm.group(3).strip()})
        out.append({"character": mal_display_name(char_name),
                    "character_mal_url": char_url, "role": role,
                    "voice_actors": vas})
    return out


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _lang_match(label, wanted):
    return (label or "").strip().lower() == wanted.strip().lower()


def cmd_character(args):
    """Character -> Japanese (or requested-language) VA via MAL scrape."""
    wanted = args.lang or "Japanese"
    # Resolve the --anime hint to MAL's romaji title as well as keeping the
    # raw hint: MAL animeography lists romaji titles only, so an English
    # hint like "Kusunoki's Garden of Gods" would never match
    # "Kami no Niwatsuki Kusunoki-tei" on its own.
    hint_variants = []
    if args.anime:
        hint_variants.append(normalize(args.anime))
        resolved = mal_anime_search(args.anime)
        if resolved and resolved.get("name"):
            hint_variants.append(normalize(resolved["name"]))
    cands = mal_character_search(args.name)
    query = normalize(args.name)
    exact = [c for c in cands
             if normalize(c["name"]) == query or normalize(c["slug_name"]) == query]
    pool = exact or cands
    for cand in pool:
        canon_name, animes, vas = mal_character_detail(cand["url"])
        if hint_variants:
            if not any(h in normalize(t) or normalize(t) in h
                       for h in hint_variants
                       for _aid, _url, t in animes):
                # Never fall back to a different anime's character: the
                # Susanoo lesson (Akame ga Kill!'s Susanoo once answered
                # for a Kusunoki question). Keep looking, else fail loudly.
                continue
        matched = [v for v in vas if _lang_match(v[2], wanted)]
        if not matched:
            continue
        seen, actors = set(), []
        for vname, vurl, vlang in matched:
            if vurl in seen:
                continue
            seen.add(vurl)
            actors.append(va_result(vname, vurl, vlang or wanted, args.roles))
        result = {"character": canon_name or mal_display_name(cand["name"]),
                  "character_mal_url": cand["url"],
                  "source": "mal-scrape",
                  "voice_actors": actors}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    hint = f" in {args.anime!r}" if args.anime else ""
    print(json.dumps({"error": f"no character {args.name!r}{hint} found (mal)"}))
    return 1


def cmd_person(args):
    """Person -> notable roles via MAL scrape."""
    url = mal_people_url(args.name)
    if not url:
        print(json.dumps({"error": f"no person found for {args.name!r} (mal)"}))
        return 1
    name, kanji = mal_person_detail(url)
    result = {"name": name or args.name,
              "mal_url": url,
              "source": "mal-scrape",
              "notable_roles": mal_person_roles(url, args.roles)}
    if kanji:
        result["name_kanji"] = kanji
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_anime(args):
    """Anime -> full cast with VAs via MAL scrape."""
    wanted = args.lang or "Japanese"
    anime = mal_anime_search(args.name)
    if not anime:
        print(json.dumps({"error": f"no anime found for {args.name!r} (mal)"}))
        return 1
    cast = mal_anime_cast(anime["id"])
    if args.character:
        query = normalize(args.character)
        cast = [c for c in cast
                if normalize(c["character"]) == query]
        if not cast:
            print(json.dumps(
                {"error": f"no character {args.character!r} in {anime['name']!r} (mal)"}))
            return 1
    if args.role:
        cast = [c for c in cast if (c.get("role") or "").upper() == args.role.upper()]
    result = {"anime": anime["name"],
              "anime_mal_url": anime["url"],
              "source": "mal-scrape",
              "characters": []}
    for entry in cast[:args.limit]:
        actors = []
        seen = set()
        for v in entry["voice_actors"]:
            if not _lang_match(v["language"], wanted):
                continue
            if v["mal_url"] in seen:
                continue
            seen.add(v["mal_url"])
            actors.append(va_result(v["name"], v["mal_url"],
                                    v["language"] or wanted, args.roles))
        result["characters"].append({
            "character": entry["character"],
            "character_mal_url": entry["character_mal_url"],
            "role": entry["role"],
            "voice_actors": actors,
        })
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Anime voice-actor lookups via MyAnimeList HTML scraping.")
    sub = ap.add_subparsers(dest="mode", required=True)

    c = sub.add_parser("character", help="find a character's voice actor(s)")
    c.add_argument("name")
    c.add_argument("--anime", help="anime title hint for disambiguation")
    c.add_argument("--lang", default="Japanese")
    c.add_argument("--roles", type=int, default=8, help="notable roles to include per VA")

    p = sub.add_parser("person", help="look up a voice actor and their roles")
    p.add_argument("name")
    p.add_argument("--roles", type=int, default=12)

    a = sub.add_parser("anime", help="list an anime's cast and their voice actors")
    a.add_argument("name")
    a.add_argument("--character", help="only this character from the cast")
    a.add_argument("--role", choices=["MAIN", "SUPPORTING", "BACKGROUND"],
                   help="only characters with this role type")
    a.add_argument("--lang", default="Japanese")
    a.add_argument("--roles", type=int, default=5, help="notable roles to include per VA")
    a.add_argument("--limit", type=int, default=20, help="max characters to list")

    args = ap.parse_args(argv)
    try:
        if args.mode == "character":
            return cmd_character(args)
        if args.mode == "anime":
            return cmd_anime(args)
        return cmd_person(args)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": f"MAL request failed: {e}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
