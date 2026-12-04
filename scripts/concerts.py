"""Concert alarm for the Rhine-Main / Rhine-Neckar / Karlsruhe / Stuttgart region.

Sources (public WordPress APIs):
  - VISIONS tour dates   https://www.visions.de/wp-json/wp/v2/tourevent  (titles "Band in City")
  - Deaf Forever events  https://www.deaf-forever.de/wp-json/tribe/events/v1/events
Watchlist ("your bands"), refreshed on every run:
  - VISIONS Album der Woche artists, VISIONS reviews with >= 8 points
  - Deaf Forever featured bands (issue texts) and premieres
  - my-bands.txt (your own list, one band per line)

Usage:
  python3 scripts/concerts.py              # daily: last 3 days of VISIONS changes + all Deaf Forever events
  python3 scripts/concerts.py --backfill   # first run: VISIONS dates announced in the last 12 months

Writes concerts.csv, watchlist.csv and README.md. New concerts of watchlist bands are printed to stdout as
JSON lines (the GitHub Action turns them into one issue = email). Standard library only.
"""
import csv, html, json, os, re, sys, time, unicodedata, urllib.parse, urllib.request
from datetime import date, datetime, timedelta
import apple_music

UA = "Mozilla/5.0 (compatible; personal concert alarm; few requests/day)"
VISIONS = "https://www.visions.de/wp-json/wp/v2/"
DF = "https://www.deaf-forever.de/wp-json/"
REGION = [  # city names (lower case, without umlauts) that count as "near me"
    "mannheim", "ludwigshafen", "heidelberg", "weinheim", "schwetzingen", "worms", "speyer", "frankenthal",
    "neustadt", "bensheim", "viernheim", "hockenheim", "sinsheim", "wiesloch",
    "karlsruhe", "pforzheim", "bruchsal", "ettlingen", "rastatt", "baden-baden", "landau", "germersheim",
    "mainz", "wiesbaden", "ingelheim", "bingen", "russelsheim", "darmstadt", "frankfurt", "offenbach",
    "hanau", "bad homburg", "oberursel", "eschborn", "neu-isenburg", "dreieich", "langen", "aschaffenburg",
    "stuttgart", "ludwigsburg", "esslingen", "boblingen", "sindelfingen", "waiblingen", "schorndorf",
    "fellbach", "leonberg", "heilbronn", "tubingen", "reutlingen", "kornwestheim", "bietigheim",
]
CONCERT_FIELDS = ["date", "artist", "city", "venue", "source", "link", "sold_out", "watch", "first_seen", "id"]


def norm(s):
    s = unicodedata.normalize("NFKD", (s or "").lower())
    s = "".join(c for c in s if not unicodedata.combining(c))
    s = re.sub(r"^the\s+", "", s.strip())
    return re.sub(r"[^a-z0-9]+", "", s)


def plain(s):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()


def in_region(city):
    c = unicodedata.normalize("NFKD", (city or "").lower())
    c = "".join(ch for ch in c if not unicodedata.combining(ch))
    if "oder" in c:  # Frankfurt (Oder) is not Frankfurt am Main
        return False
    return any(re.search(rf"\b{re.escape(r)}\b", c) for r in REGION)


def get(url, params=None):
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r), r.headers


def read_csv(path, fields):
    if not os.path.exists(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [{**{k: "" for k in fields}, **r} for r in csv.DictReader(f)]


def write_csv(path, fields, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- watchlist

def update_watchlist(backfill):
    """watchlist.csv: band, reason. Grows over time; my-bands.txt is always added."""
    wl = {norm(r["band"]): r for r in read_csv("watchlist.csv", ["band", "reason"])}

    def add(band, reason):
        k = norm(band)
        if len(k) >= 2 and k not in wl:
            wl[k] = {"band": band.strip(), "reason": reason}

    # VISIONS reviews (also carries the "Album der Woche" flag)
    days = 365 if backfill else 4
    since = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%dT00:00:00")
    page, raw = 1, []
    while True:
        data, h = get(VISIONS + "review", {"modified_after": since, "per_page": 100, "page": page,
                                           "_fields": "acf.rate,acf.is_plattewoche,acf.rel_band_platte"})
        raw += data
        if page >= int(h.get("X-WP-TotalPages") or 1):
            break
        page += 1
        time.sleep(1.5)
    keep = [x["acf"] for x in raw if x.get("acf") and (x["acf"].get("is_plattewoche") or int(x["acf"].get("rate") or 0) >= 8)]
    ids = sorted({i for a in keep for i in (a.get("rel_band_platte") or [])})
    names = {}
    for i in range(0, len(ids), 100):
        data, _ = get(VISIONS + "artist", {"include": ",".join(map(str, ids[i:i + 100])), "per_page": 100,
                                           "_fields": "id,title"})
        names.update({a["id"]: plain(a["title"]["rendered"]) for a in data})
        time.sleep(1)
    for a in keep:
        reason = "VISIONS Album der Woche" if a.get("is_plattewoche") else f"VISIONS review {a.get('rate')} points"
        for i in a.get("rel_band_platte") or []:
            if names.get(i):
                add(names[i], reason)

    # VISIONS Album der Woche page (newest 30)
    page_html = urllib.request.urlopen(urllib.request.Request(
        "https://www.visions.de/reviews/album-der-woche/", headers={"User-Agent": UA}), timeout=60).read().decode("utf-8", "replace")
    for title in re.findall(r'<h3[^>]*>\s*<a title="([^"]+)" href="https://www\.visions\.de/review/', page_html):
        add(html.unescape(title).partition(" - ")[0], "VISIONS Album der Woche")

    # Deaf Forever: premieres ("Videopremiere: BAND") and featured bands (CAPS names in issue texts)
    data, _ = get(DF + "wp/v2/posts", {"categories": 6, "per_page": 100 if backfill else 20, "_fields": "title"})
    for p in data:
        t = plain(p["title"]["rendered"])
        band = t.partition(":")[2] or t
        add(band.title() if band.isupper() else band, "Deaf Forever premiere")
    data, _ = get(DF + "wp/v2/posts", {"categories": 3, "per_page": 12 if backfill else 2, "_fields": "content"})
    word = r"[A-ZÄÖÜ0-9][A-ZÄÖÜ0-9.´'’&\-]*[A-ZÄÖÜ0-9]"
    for p in data:
        for m in re.finditer(rf"\b{word}(?:\s+{word})*\b", plain(p["content"]["rendered"])):
            name = m.group(0)
            if len(re.sub(r"[^A-ZÄÖÜ]", "", name)) >= 3:
                add(name.title(), "Deaf Forever featured")  # headings that are not bands never match a concert

    # your own list
    if os.path.exists("my-bands.txt"):
        for line in open("my-bands.txt", encoding="utf-8"):
            line = line.split("#")[0].strip()
            if line:
                wl.pop(norm(line), None)
                add(line, "your list")

    rows = sorted(wl.values(), key=lambda r: r["band"].lower())
    write_csv("watchlist.csv", ["band", "reason"], rows)
    return {norm(r["band"]): r["reason"] for r in rows}


# ---------------------------------------------------------------- concerts

def visions_concerts(backfill, venues):
    if backfill:
        params = {"after": (datetime.now() - timedelta(days=365)).strftime("%Y-%m-%dT00:00:00")}
    else:
        params = {"modified_after": (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%dT00:00:00")}
    out, page = [], 1
    while True:
        data, h = get(VISIONS + "tourevent", {**params, "per_page": 100, "page": page, "_fields": "id,title,link,acf"})
        for x in data:
            title = plain(x["title"]["rendered"])
            artist, sep, city = title.rpartition(" in ")
            a = x.get("acf") or {}
            d = a.get("datum") or ""
            if not sep or not in_region(city) or len(d) != 8:
                continue
            vid = (a.get("rel_event_venue") or [None])[0]
            out.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "artist": artist, "city": city, "venue_id": vid,
                        "source": "VISIONS", "link": x["link"], "sold_out": "yes" if a.get("ausverkauft") else "",
                        "id": f"v{x['id']}"})
        if page >= int(h.get("X-WP-TotalPages") or 1):
            break
        page += 1
        time.sleep(1.5)
    for c in out:  # venue names (cached)
        vid = str(c.pop("venue_id") or "")
        if vid and vid not in venues:
            try:
                v, _ = get(VISIONS + f"venue/{vid}", {"_fields": "title"})
                venues[vid] = plain(v["title"]["rendered"])
            except Exception:
                venues[vid] = ""
            time.sleep(0.5)
        c["venue"] = venues.get(vid, "")
    return out


def deaf_forever_concerts():
    out, page = [], 1
    start = date.today().isoformat()
    while True:
        data, _ = get(DF + "tribe/events/v1/events", {"per_page": 50, "page": page, "start_date": start})
        for e in data.get("events", []):
            v = e.get("venue") or {}
            if isinstance(v, list):
                v = v[0] if v else {}
            if not in_region(v.get("city", "")):
                continue
            out.append({"date": e["start_date"][:10], "artist": plain(e["title"]), "city": v.get("city", ""),
                        "venue": plain(v.get("venue", "")), "source": "Deaf Forever", "link": e.get("url", ""),
                        "sold_out": "", "id": f"d{e['id']}"})
        if page >= int(data.get("total_pages") or 1):
            break
        page += 1
        time.sleep(1.5)
    return out


def watch_reason(artist, wl):
    hits = []
    for part in re.split(r",|\s+\+\s+|\s+&\s+|\s+/\s+|\s+(?:und|and|with|mit|feat\.?|support:?)\s+", artist, flags=re.I):
        k = norm(re.sub(r"\(.*?\)", "", part))
        if k in wl:
            hits.append(f"{part.strip()} ({wl[k]})")
    return "; ".join(hits)


# ---------------------------------------------------------------- page

def dedupe(rows):
    """The same show can appear in both sources or twice in one: keep one row per date/band/city."""
    seen, out = {}, []
    for r in rows:
        first = re.split(r",|\s+\+\s+|\s+&\s+", r["artist"])[0]
        key = (r["date"], norm(first), norm(r["city"])[:6])
        if key in seen:
            kept = seen[key]
            if r["source"] not in kept["source"]:
                kept["source"] += " + " + r["source"]
            kept["venue"] = kept["venue"] or r["venue"]
            kept["sold_out"] = kept["sold_out"] or r["sold_out"]
            continue
        seen[key] = dict(r)
        out.append(seen[key])
    return out


def write_readme(rows):
    today = date.today().isoformat()
    upcoming = dedupe([r for r in rows if r["date"] >= today])
    matches = [r for r in upcoming if r["watch"]]

    def md(s):
        return (s or "").replace("|", "\\|")

    lines = ["# 🎤 Konzert-Alarm", "",
             "Concerts near **Mannheim · Karlsruhe · Mainz · Stuttgart · Frankfurt** (and surroundings), from the "
             "[VISIONS](https://www.visions.de) tour dates and the [Deaf Forever](https://www.deaf-forever.de) calendar. "
             "Updated daily; a new concert by one of your bands opens an issue (= email).", "",
             f"**{len(matches)}** concerts by your bands · **{len(upcoming)}** concerts in the region · "
             "your bands: [`watchlist.csv`](watchlist.csv) · add your own: [`my-bands.txt`](my-bands.txt)", "",
             "## 🎯 Your bands", "", "| Date | Band | City | Venue | Why | |", "|---|---|---|---|---|---|"]
    for r in matches:
        so = " ⚠️ sold out" if r["sold_out"] else ""
        lines.append(f"| {r['date']} | [{md(r['artist'])}]({r['link']}){so} | {md(r['city'])} | {md(r['venue'])} "
                     f"| {md(r['watch'])} | [🎧]({apple_music.artist_link(r['artist'].split(',')[0])}) |")
    lines += ["", "## All concerts in the region", ""]
    month = ""
    for r in upcoming:
        if r["date"][:7] != month:
            month = r["date"][:7]
            lines += ["", f"### {datetime.strptime(month, '%Y-%m').strftime('%B %Y')}", "",
                      "| Date | Band | City | Venue | Source |", "|---|---|---|---|---|"]
        star = "🎯 " if r["watch"] else ""
        so = " ⚠️ sold out" if r["sold_out"] else ""
        lines.append(f"| {r['date']} | {star}[{md(r['artist'])}]({r['link']}){so} | {md(r['city'])} | "
                     f"{md(r['venue'])} | {r['source']} |")
    lines += ["", "---", "Data © VISIONS Verlag GmbH and DEAF FOREVER. Dates can change: check the venue before buying tickets."]
    with open("README.md", "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def main():
    backfill = "--backfill" in sys.argv
    wl = update_watchlist(backfill)
    venues = json.load(open("cache/venues.json")) if os.path.exists("cache/venues.json") else {}
    found = visions_concerts(backfill, venues) + deaf_forever_concerts()
    os.makedirs("cache", exist_ok=True)
    json.dump(venues, open("cache/venues.json", "w"), ensure_ascii=False, indent=0, sort_keys=True)

    rows = {r["id"]: r for r in read_csv("concerts.csv", CONCERT_FIELDS)}
    first_run = not rows
    new_matches = []
    for c in found:
        old = rows.get(c["id"])
        c["first_seen"] = old["first_seen"] if old else date.today().isoformat()
        c["watch"] = watch_reason(c["artist"], wl)
        if c["watch"] and not old and c["date"] >= date.today().isoformat():
            new_matches.append(c)
        rows[c["id"]] = {**(old or {}), **c}
    for r in rows.values():  # watchlist may have grown: re-check older entries
        r["watch"] = watch_reason(r["artist"], wl)
    rows = sorted(rows.values(), key=lambda r: (r["date"], r["city"], r["artist"]))
    write_csv("concerts.csv", CONCERT_FIELDS, rows)
    write_readme(rows)
    apple_music.save()
    if not first_run:
        for c in sorted(new_matches, key=lambda r: r["date"]):
            print(json.dumps(c, ensure_ascii=False))
    print(f"watchlist {len(wl)} bands · {len(found)} regional concerts fetched · {len(new_matches)} new matches · "
          f"{len(rows)} stored", file=sys.stderr)


if __name__ == "__main__":
    main()
