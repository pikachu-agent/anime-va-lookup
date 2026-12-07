#!/usr/bin/env python3
"""Deterministic anime voice-actor lookups via the Tenrai API (Jikan v4).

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

Data sources (see references/api_notes.md), Python 3 stdlib only:

  Primary: Tenrai (https://api.tenrai.org/v1) — the successor to Jikan's
  public API, Jikan-v4-compatible, keyless, 120 requests/minute per IP,
  same MAL ids and response schema. Docs: https://api.tenrai.org/documentation
    - Character search: /characters?q=... -> /characters/{id}/anime
      (animeography for the --anime hint check) -> /characters/{id}/voices
      (Voice Actors table equivalent, with language labels).
    - Person search: /people?q=... -> /people/{id} (name + kanji) ->
      /people/{id}/voices ("Voice Acting Roles").
    - Anime search: /anime?q=... -> /anime/{id}/characters (full cast).
    - Tenrai returns native myanimelist.net URLs, so mal_url comes
      straight from the API. Output carries "source": "tenrai".

  Fallback: MyAnimeList HTML scraping (the previous sole source), used
  only when Tenrai fails (timeout / 5xx / unreachable). Output then
  carries "source": "mal-scrape". A Tenrai "no match" is NOT a failure:
  it fails loudly instead of falling back, so a miss never silently
  becomes a different anime's character.

Output is JSON with stable myanimelist.net links. Roles come in recency
order, except roles from the user's known anime (local config.json) are
sorted first, by that list's priority.

History: the skill originally used AniList GraphQL. AniList started 403ing
this network's egress on 2026-10-13 and never recovered, so AniList was
dropped on 2026-12-06 and MAL scraping became the sole source. Jikan's
public API — the obvious replacement — was shut down on 2026-10-01; its
successor Tenrai was verified live on 2026-12-07 and adopted the same day.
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
TENRAI_BASE = "https://api.tenrai.org/v1"
# Tenrai allows 120 requests/minute per IP (2/s). A request takes ~0.6s
# here, so a 0.5s sleep after each one keeps us comfortably under the cap.
TENRAI_SLEEP = 0.5
CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config.json")

# Cache of fetched people pages within a run (roles + name/kanji come from
# the same page, and anime mode looks many characters' VAs up).
_PEOPLE_HTML_CACHE = {}
# Cache of Tenrai person lookups within a run: mal_id -> (kanji, roles).
_TENRAI_PERSON_CACHE = {}


class TenraiError(Exception):
    """Tenrai request failed after retries (transport / 5xx / 429)."""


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
# titles MAL uses, so known-anime flagging still works: MAL role tables and
# Tenrai's `title` field both carry MAL-style (often romaji) titles, while
# Tenrai also supplies `title_english`. Add entries here if the user's
# known-anime list grows with a title whose romaji form differs.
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


def _slug_from_url(url):
    """'https://myanimelist.net/character/213390/David_Martinez' -> 'David Martinez'."""
    m = re.search(r"/(\d+)/([^/?#]+)$", url or "")
    return urllib.parse.unquote(m.group(2)).replace("_", " ") if m else ""


def _has_non_ascii(text):
    return any(ord(c) > 127 for c in (text or ""))


# ---------------------------------------------------------------------------
# Tenrai (primary)
# ---------------------------------------------------------------------------

def tenrai_get(path, params=None, _retries=2):
    """GET a Tenrai endpoint, returning parsed JSON (or None on 404).

    Raises TenraiError on transport failures and HTTP errors other than
    404 after retries, so the caller can fall back to the MAL scrape.
    """
    url = TENRAI_BASE + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": MAL_UA,
                                              "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        if e.code in (429, 500, 502, 503) and _retries > 0:
            time.sleep(3)
            return tenrai_get(path, params, _retries - 1)
        raise TenraiError(f"Tenrai {path} -> HTTP {e.code}")
    except (OSError, ValueError) as e:
        # Transient drops (RemoteDisconnected / reset) or bad JSON:
        # retry like a 5xx instead of dying mid-lookup.
        if _retries > 0:
            time.sleep(3)
            return tenrai_get(path, params, _retries - 1)
        raise TenraiError(f"Tenrai {path} failed: {e}")
    finally:
        time.sleep(TENRAI_SLEEP)


def tenrai_character_search(name, limit=25):
    """GET /characters?q=... -> [{"mal_id", "url", "name"}]."""
    data = tenrai_get("/characters", {"q": name, "limit": limit})
    if not data:
        return []
    return [{"mal_id": it["mal_id"], "url": it.get("url", ""),
             "name": it.get("name", "")} for it in data.get("data", [])]


def tenrai_character_anime(char_id):
    """GET /characters/{id}/anime -> [(anime_id, url, [titles])]."""
    data = tenrai_get(f"/characters/{char_id}/anime")
    if not data:
        return []
    out = []
    for it in data.get("data", []):
        a = it.get("anime", {})
        titles = [t for t in (a.get("title"), a.get("title_english")) if t]
        out.append((str(a.get("mal_id", "")), a.get("url", ""), titles))
    return out


def tenrai_character_voices(char_id):
    """GET /characters/{id}/voices -> [{name, mal_url, language, person_id}]."""
    data = tenrai_get(f"/characters/{char_id}/voices")
    if not data:
        return []
    out = []
    for it in data.get("data", []):
        p = it.get("person", {})
        out.append({"name": p.get("name", ""),
                    "mal_url": p.get("url", ""),
                    "language": it.get("language"),
                    "person_id": p.get("mal_id")})
    return out


def tenrai_person_search(name, limit=10):
    """GET /people?q=... -> person dict or None (exact match, else first)."""
    data = tenrai_get("/people", {"q": name, "limit": limit})
    if not data:
        return None
    items = data.get("data", [])
    if not items:
        return None
    query = normalize(name)
    for it in items:
        if (normalize(it.get("name")) == query
                or normalize(mal_display_name(it.get("name"))) == query):
            return it
    return items[0]


def tenrai_person_detail(person_id):
    """GET /people/{id} -> (display_name, name_kanji or None, url)."""
    data = tenrai_get(f"/people/{person_id}")
    if not data:
        return None, None, None
    p = data.get("data", {})
    given, family = p.get("given_name"), p.get("family_name")
    kanji = None
    if given and family and (_has_non_ascii(given) or _has_non_ascii(family)):
        kanji = family + given
    return p.get("name"), kanji, p.get("url")


def tenrai_person_roles(person_id, limit=12):
    """GET /people/{id}/voices -> notable roles with MAL anime links.

    The endpoint returns the full role list in one call, recency-ordered
    (same order as MAL's table). One entry per character (every season is
    listed separately, which would flood the list); all roles are parsed
    before the known-anime sort, so a known-anime role is never cut off.
    """
    data = tenrai_get(f"/people/{person_id}/voices")
    if not data:
        return []
    roles, seen_characters = [], set()
    for it in data.get("data", []):
        a, c = it.get("anime", {}), it.get("character", {})
        character = mal_display_name(c.get("name", ""))
        if not character or character in seen_characters:
            continue
        seen_characters.add(character)
        titles = [t for t in (a.get("title"), a.get("title_english")) if t]
        roles.append({"character": character,
                      "anime": a.get("title", ""),
                      "anime_mal_url": a.get("url", ""),
                      "_titles": titles})
    known = load_known_anime()
    for r in roles:
        rank = known_rank(r["_titles"], known)
        r["known_anime"] = rank is not None
        r["_rank"] = rank if rank is not None else 0
    roles.sort(key=lambda r: (not r["known_anime"], r["_rank"]))
    for r in roles:
        del r["_rank"], r["_titles"]
    return roles[:limit]


def tenrai_va_result(person, language, roles_limit):
    """Shared Tenrai VA result: MAL link + kanji (when listed) + roles.

    `person` is a dict with mal_id / url / name from a voices or search
    response. Detail + roles are cached per run (anime mode reuses VAs).
    """
    pid = person.get("person_id") or person.get("mal_id")
    if pid in _TENRAI_PERSON_CACHE:
        kanji, roles = _TENRAI_PERSON_CACHE[pid]
    else:
        _name, kanji, url = tenrai_person_detail(pid)
        roles = tenrai_person_roles(pid, limit=50)
        _TENRAI_PERSON_CACHE[pid] = (kanji, roles)
    entry = {"name": mal_display_name(person.get("name", "")),
             "mal_url": person.get("mal_url") or person.get("url", ""),
             "language": language,
             "notable_roles": roles[:roles_limit]}
    if kanji:
        entry["name_kanji"] = kanji
    return entry


def tenrai_anime_search(title, limit=10):
    """GET /anime?q=... -> {"id", "url", "name", "type", "year"} or None.

    Pick order: exact title match (MAL title or English title); otherwise,
    among titles containing the query, the earliest TV/ONA season (the
    first season of a franchise); otherwise the top relevance-ranked result.
    """
    data = tenrai_get("/anime", {"q": title, "limit": limit})
    if not data:
        return None
    items = data.get("data", [])
    if not items:
        return None
    query = normalize(title)
    for it in items:
        if (normalize(it.get("title")) == query
                or normalize(it.get("title_english")) == query):
            return _tenrai_anime_item(it)
    cands = [it for it in items
             if query and (query in normalize(it.get("title"))
                           or query in normalize(it.get("title_english")))]
    if cands:
        series = [it for it in cands if (it.get("type") or "") in ("TV", "ONA")]
        pool = series or cands
        pool.sort(key=lambda it: (it.get("year") or 9999,
                                  len(it.get("title") or "")))
        return _tenrai_anime_item(pool[0])
    return _tenrai_anime_item(items[0])


def _tenrai_anime_item(it):
    return {"id": str(it["mal_id"]), "url": it.get("url", ""),
            "name": it.get("title", ""),
            "type": it.get("type"), "year": it.get("year")}


def tenrai_anime_cast(anime_id, want=20):
    """GET /anime/{id}/characters -> [{character, character_mal_url, role,
    voice_actors: [{name, mal_url, language, person_id}]}]. Paged if needed."""
    out, page = [], 1
    while len(out) < want and page <= 4:
        data = tenrai_get(f"/anime/{anime_id}/characters",
                          {"limit": 25, "page": page})
        if not data:
            break
        for it in data.get("data", []):
            c = it.get("character", {})
            vas = []
            for v in it.get("voice_actors", []):
                p = v.get("person", {})
                vas.append({"name": p.get("name", ""),
                            "mal_url": p.get("url", ""),
                            "language": v.get("language"),
                            "person_id": p.get("mal_id")})
            out.append({"character": mal_display_name(c.get("name", "")),
                        "character_mal_url": c.get("url", ""),
                        "role": it.get("role"),
                        "voice_actors": vas})
        pagination = data.get("pagination") or {}
        if not pagination.get("has_next_page"):
            break
        page += 1
    return out


# ---------------------------------------------------------------------------
# Tenrai commands
# ---------------------------------------------------------------------------

def _lang_match(label, wanted):
    return (label or "").strip().lower() == wanted.strip().lower()


def cmd_character_tenrai(args):
    """Character -> Japanese (or requested-language) VA via Tenrai."""
    wanted = args.lang or "Japanese"
    hint_variants = []
    if args.anime:
        hint_variants.append(normalize(args.anime))
        resolved = tenrai_anime_search(args.anime)
        if resolved and resolved.get("name"):
            hint_variants.append(normalize(resolved["name"]))
    cands = tenrai_character_search(args.name)
    query = normalize(args.name)
    exact = [c for c in cands
             if normalize(c["name"]) == query
             or normalize(_slug_from_url(c["url"])) == query]
    pool = exact or cands
    for cand in pool:
        animes = tenrai_character_anime(cand["mal_id"])
        if hint_variants:
            titles = [t for _aid, _url, ts in animes for t in ts]
            if not any(h in normalize(t) or normalize(t) in h
                       for h in hint_variants for t in titles):
                # Never fall back to a different anime's character: the
                # Susanoo lesson (Akame ga Kill!'s Susanoo once answered
                # for a Kusunoki question). Keep looking, else fail loudly.
                continue
        vas = tenrai_character_voices(cand["mal_id"])
        matched = [v for v in vas if _lang_match(v["language"], wanted)]
        if not matched:
            continue
        seen, actors = set(), []
        for v in matched:
            if v["mal_url"] in seen:
                continue
            seen.add(v["mal_url"])
            actors.append(tenrai_va_result(v, v["language"] or wanted,
                                           args.roles))
        result = {"character": mal_display_name(cand["name"]),
                  "character_mal_url": cand["url"],
                  "source": "tenrai",
                  "voice_actors": actors}
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    hint = f" in {args.anime!r}" if args.anime else ""
    print(json.dumps({"error": f"no character {args.name!r}{hint} found (tenrai)"}))
    return 1


def cmd_person_tenrai(args):
    """Person -> notable roles via Tenrai."""
    person = tenrai_person_search(args.name)
    if not person:
        print(json.dumps({"error": f"no person found for {args.name!r} (tenrai)"}))
        return 1
    pid = person["mal_id"]
    name, kanji, url = tenrai_person_detail(pid)
    roles = tenrai_person_roles(pid, args.roles)
    result = {"name": mal_display_name(name or person.get("name", "")),
              "mal_url": url or person.get("url", ""),
              "source": "tenrai",
              "notable_roles": roles}
    if kanji:
        result["name_kanji"] = kanji
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


def cmd_anime_tenrai(args):
    """Anime -> full cast with VAs via Tenrai."""
    wanted = args.lang or "Japanese"
    anime = tenrai_anime_search(args.name)
    if not anime:
        print(json.dumps({"error": f"no anime found for {args.name!r} (tenrai)"}))
        return 1
    cast = tenrai_anime_cast(anime["id"], want=args.limit)
    if args.character:
        query = normalize(args.character)
        cast = [c for c in cast if normalize(c["character"]) == query]
        if not cast:
            print(json.dumps(
                {"error": f"no character {args.character!r} in {anime['name']!r} (tenrai)"}))
            return 1
    if args.role:
        cast = [c for c in cast if (c.get("role") or "").upper() == args.role.upper()]
    result = {"anime": anime["name"],
              "anime_mal_url": anime["url"],
              "source": "tenrai",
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
            actors.append(tenrai_va_result(v, v["language"] or wanted,
                                           args.roles))
        result["characters"].append({
            "character": entry["character"],
            "character_mal_url": entry["character_mal_url"],
            "role": entry["role"],
            "voice_actors": actors,
        })
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------------------
# MAL HTML scraping (fallback when Tenrai fails)
# ---------------------------------------------------------------------------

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
    """Shared MAL VA result shape: MAL link + kanji (when listed) + roles."""
    _display, kanji = mal_person_detail(people_url)
    entry = {"name": mal_display_name(name),
             "mal_url": people_url,
             "language": language,
             "notable_roles": mal_person_roles(people_url, roles_limit)}
    if kanji:
        entry["name_kanji"] = kanji
    return entry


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
# MAL commands (fallback)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Entry point: Tenrai first, MAL scrape on Tenrai failure only
# ---------------------------------------------------------------------------

def _run_tenrai(args):
    if args.mode == "character":
        return cmd_character_tenrai(args)
    if args.mode == "anime":
        return cmd_anime_tenrai(args)
    return cmd_person_tenrai(args)


def _run_mal(args):
    if args.mode == "character":
        return cmd_character(args)
    if args.mode == "anime":
        return cmd_anime(args)
    return cmd_person(args)


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Anime voice-actor lookups via the Tenrai API "
                    "(MAL HTML scraping fallback).")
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
        return _run_tenrai(args)
    except TenraiError:
        # Tenrai unreachable/down: fall back to the MAL HTML scrape.
        # (A Tenrai "no match" is not an error — it already printed its
        # own error JSON and returned 1 above, so it never reaches here.)
        pass
    try:
        return _run_mal(args)
    except (OSError, ValueError) as e:
        print(json.dumps({"error": f"MAL request failed: {e}"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
