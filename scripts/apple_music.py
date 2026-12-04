"""Apple Music links via Apple's free iTunes Search API (no account or key needed).

album_link(artist, album) / artist_link(artist) return a direct music.apple.com link, or a
search link when no reliable match is found. Results are cached in cache/apple_music.json so
each album is looked up only once. Apple allows roughly 20 requests per minute, so each run
only resolves a limited number of new lookups (see BUDGET).
"""
import json, os, re, time, unicodedata, urllib.parse, urllib.request

CACHE = "cache/apple_music.json"
BUDGET = int(os.environ.get("APPLE_MUSIC_BUDGET", "60"))  # max. new lookups per run
_cache, _used = None, 0


def norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"^the\s+", "", s)
    return re.sub(r"[^a-z0-9]+", "", s)


def search_url(*terms):
    return "https://music.apple.com/de/search?term=" + urllib.parse.quote(" ".join(t for t in terms if t))


def _load():
    global _cache
    if _cache is None:
        _cache = json.load(open(CACHE, encoding="utf-8")) if os.path.exists(CACHE) else {}
    return _cache


def save():
    if _cache is not None:
        os.makedirs(os.path.dirname(CACHE), exist_ok=True)
        with open(CACHE, "w", encoding="utf-8") as f:
            json.dump(_cache, f, ensure_ascii=False, indent=0, sort_keys=True)


def _query(params):
    global _used
    _used += 1
    time.sleep(3.2)  # stay below Apple's rate limit
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode({**params, "country": "de", "limit": 10})
    req = urllib.request.Request(url, headers={"User-Agent": "personal-music-archive/1.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r).get("results", [])


def _lookup(key, params, pick):
    cache = _load()
    if key in cache:
        return cache[key] or None
    if _used >= BUDGET:
        return None  # try again on the next run
    try:
        hit = pick(_query(params))
    except Exception:
        return None
    cache[key] = hit or ""
    return hit


def album_link(artist, album, fallback=True):
    a, b = norm(artist), norm(re.sub(r"\(.*?\)", "", album))

    def pick(results):
        for r in results:
            if norm(r.get("artistName")).startswith(a[:12]) and b[:12] and norm(r.get("collectionName")).startswith(b[:12]):
                return r.get("collectionViewUrl", "").split("?")[0]
        return ""
    hit = _lookup(f"album|{a}|{b}", {"term": f"{artist} {album}", "entity": "album"}, pick)
    return hit or (search_url(artist, album) if fallback else "")


def artist_link(artist, fallback=True):
    a = norm(artist)

    def pick(results):
        for r in results:
            if norm(r.get("artistName")) == a:
                return r.get("artistLinkUrl", "").split("?")[0]
        return ""
    hit = _lookup(f"artist|{a}", {"term": artist, "entity": "musicArtist"}, pick)
    return hit or (search_url(artist) if fallback else "")


def is_known_artist(name):
    """True if Apple Music has an artist with exactly this name (used to filter band names)."""
    return bool(artist_link(name, fallback=False))
