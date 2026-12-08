#!/usr/bin/env python3
"""Refresh data.json for the Big Island Surf page.

Sources:
  - NWS Honolulu Surf Zone Forecast (SRFHFO): discussion + the two Big Island zones only
  - Open-Meteo marine model: 7-day offshore swell height off each shore
  - NOAA CO-OPS tide predictions: high and low tides for Kona, Kawaihae and Hilo
  - NWS alerts: high surf (and other coastal) alerts for Big Island shores, marine alerts for Big Island
    waters; falls back to the surf forecast's own headlines if the alerts feed is down

A source that fails keeps its previous block in data.json, so the page never goes blank.
Standard library only.

Usage:
  python3 scripts/update.py                     # fetch everything, write data.json
  python3 scripts/update.py --srf-file FILE     # parse a saved SRF product instead of fetching it
  python3 scripts/update.py --no-outlook         # skip the 7-day swell fetch
  python3 scripts/update.py --no-tides           # skip the NOAA tide fetch
  python3 scripts/update.py --no-alerts          # skip the NWS alerts fetch
  python3 scripts/update.py --if-missed          # retry check-in: update only if the last scheduled update never landed
"""
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.normpath(os.path.join(HERE, "..", "data.json"))
HST = dt.timezone(dt.timedelta(hours=-10))
NWS_UA = "big-island-surf (https://github.com/wdmarshall-gif/big-island-surf)"
MONTHS = {m: i for i, m in enumerate(
    ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
WEEKDAYS = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]


def log(msg):
    print(msg, file=sys.stderr)


RETRY_WAITS = (5, 15)   # seconds; at most 2 retries per request, only for temporary failures


def _transient(e):
    """True for errors worth retrying: server errors, rate limiting, timeouts, dropped connections."""
    if isinstance(e, urllib.error.HTTPError):
        return e.code == 429 or e.code >= 500
    return isinstance(e, (urllib.error.URLError, TimeoutError, ConnectionError))


def get(url, accept="*/*", headers=None, meta=None):
    """Fetch url as text. headers: extra request headers; meta: a dict that receives the response headers."""
    req = urllib.request.Request(url, headers=dict({
        "User-Agent": NWS_UA,
        "Accept": accept,
    }, **(headers or {})))
    for attempt in range(len(RETRY_WAITS) + 1):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                if meta is not None:
                    meta.update({k.lower(): v for k, v in r.headers.items()})
                return r.read().decode("utf-8", "replace")
        except Exception as e:  # noqa: BLE001
            if attempt == len(RETRY_WAITS) or not _transient(e):
                raise
            wait = RETRY_WAITS[attempt]
            log("  %s: %s; retrying in %ds" % (urllib.parse.urlsplit(url).netloc, e, wait))
            time.sleep(wait)


def squash(s):
    return re.sub(r"\s+", " ", s or "").strip()


# ---------------------------------------------------------------- NWS surf zone forecast

def fetch_srf_text():
    try:
        lst = json.loads(get("https://api.weather.gov/products/types/SRF/locations/HFO",
                             "application/ld+json"))
        items = sorted(lst.get("@graph", []), key=lambda p: p.get("issuanceTime", ""), reverse=True)
        prod = json.loads(get("https://api.weather.gov/products/" + items[0]["id"],
                              "application/ld+json"))
        return prod["productText"]
    except Exception as e:  # noqa: BLE001
        log("api.weather.gov failed (%s); trying tgftp" % e)
    return get("https://tgftp.nws.noaa.gov/data/raw/fz/fzhw52.phfo.srf.hfo.txt")


def parse_issue(line):
    m = re.match(r"^(\d{1,2})(\d{2}) (AM|PM) HST \w{3} (\w{3}) (\d{1,2}) (\d{4})$", line.strip())
    if not m:
        raise ValueError("unrecognized issue line: %r" % line)
    h, mi, ap, mon, d, y = m.groups()
    hour = int(h) % 12 + (12 if ap == "PM" else 0)
    return dt.datetime(int(y), MONTHS[mon], int(d), hour, int(mi), tzinfo=HST)


def event_date(label, ap, issued):
    base = issued.date()
    L = label.upper()
    if L.startswith("TONIGHT"):
        return base + dt.timedelta(days=1) if ap == "AM" else base
    if L.startswith("TODAY") or L.startswith("THIS") or L.startswith("REST OF"):
        return base
    wd = next((i for i, w in enumerate(WEEKDAYS) if L.startswith(w)), None)
    d = base + dt.timedelta(days=1) if wd is None else base + dt.timedelta(days=(wd - base.weekday()) % 7)
    if "NIGHT" in L and ap == "AM":
        d += dt.timedelta(days=1)
    return d


TIDE_RE = re.compile(r"(High|Low)\s+(-?\d+(?:\.\d+)?)\s+feet\s+(\d{1,2}):(\d{2})\s+(AM|PM)", re.I)


def parse_zone(name, lines, issued):
    zone = {
        "key": "leeward" if "leeward" in name.lower() else "windward",
        "name": name,
        "periods": [],
        "shores": [],
        "days": [],
        "tides": [],
        "headlines": [],
    }

    # Surf table: between the first two underscore rules, then the "X Facing" rows.
    rules = [i for i, l in enumerate(lines) if re.match(r"^_{20,}\s*$", l.strip())]
    # Hazard headlines such as "...HIGH SURF ADVISORY FOR EAST FACING SHORES..." sit above the table.
    pre = squash(" ".join(lines[:rules[0]] if rules else lines[:12]))
    zone["headlines"] = [squash(h) for h in re.findall(r"\.\.\.\s*([A-Z][A-Z0-9 ,/'&-]*?)\s*\.\.\.", pre)]
    body_start = 0
    if len(rules) >= 2:
        head = [l for l in lines[rules[0] + 1:rules[1]] if l.strip()]
        labels = [p for p in re.split(r"\s{2,}", head[0].strip()) if p] if head else []
        cols = re.findall(r"\b(AM|PM)\b", head[-1]) if head else []
        per = len(cols) // max(1, len(labels)) if labels else 0
        for k, p in enumerate(labels):
            zone["periods"].append({"label": p.title() if p.isupper() else p,
                                    "cols": cols[k * per:(k + 1) * per]})
        for j in range(rules[1] + 1, len(lines)):
            l = lines[j]
            if l.strip().startswith("."):
                body_start = j
                break
            m = re.match(r"^\s*([A-Za-z]+)\s+Facing\s+(.*)$", l)
            if m:
                vals = re.findall(r"\d+\s*-\s*\d+|\d+|flat", m.group(2), re.I)
                zone["shores"].append({"facing": m.group(1).title(),
                                       "values": [re.sub(r"\s", "", v) for v in vals]})

    # Day blocks (.TONIGHT... / .WEDNESDAY...) with dotted fields and indented continuations.
    tides = {}
    cur = field = station = None
    for l in lines[body_start:]:
        s = l.strip()
        if not s:
            continue
        if s.startswith("_"):
            break
        mb = re.match(r"^\.([A-Z][A-Z ]*?)\.\.\.\s*$", s)
        if mb:
            cur = {"label": mb.group(1).title(), "weather": "", "tempLabel": "", "temp": "",
                   "winds": "", "sunrise": None, "sunset": None}
            zone["days"].append(cur)
            field = station = None
            continue
        if cur is None:
            continue
        dotted = re.match(r"^(\S.*?)\.{2,}\s*(.*)$", s)
        if l.startswith(" "):
            if field == "tides" and dotted:
                station = dotted.group(1).strip()
                text = dotted.group(2)
            elif field == "tides" and station:
                text = s
            elif field in ("weather", "temp", "winds"):
                cur[field] += " " + s
                continue
            else:
                continue
            for t in TIDE_RE.finditer(text):
                kind, ft, hh, mm, ap = t.groups()
                ap = ap.upper()
                d = event_date(cur["label"], ap, issued)
                hour = int(hh) % 12 + (12 if ap == "PM" else 0)
                when = dt.datetime(d.year, d.month, d.day, hour, int(mm), tzinfo=HST)
                tides.setdefault(station, []).append(
                    {"type": kind.title(), "ft": float(ft), "t": when.isoformat()})
            continue
        if not dotted:
            field = None
            continue
        key, val = dotted.group(1).strip(), dotted.group(2).strip()
        k = key.lower()
        station = None
        if k == "tides":
            field = "tides"
        elif k == "weather":
            field, cur["weather"] = "weather", val
        elif "temperature" in k:
            field, cur["tempLabel"], cur["temp"] = "temp", key.split()[0].title(), val
        elif k == "winds":
            field, cur["winds"] = "winds", val
        elif k in ("sunrise", "sunset"):
            field = None
            cur[k] = re.sub(r"\s*HST\.?$", "", val).strip()
        else:
            field = None

    for d in zone["days"]:
        for f in ("weather", "temp", "winds"):
            d[f] = squash(d[f])
    zone["tides"] = [{"station": s, "events": sorted(ev, key=lambda e: e["t"])}
                     for s, ev in tides.items()]
    return zone


def parse_srf(text):
    full = text.replace("\r", "")
    lines = [l.rstrip() for l in full.split("\n")]
    header = next((l.strip() for l in lines if re.match(r"^[A-Z]{4}\d{2} [A-Z]{4} \d{6}", l.strip())), "")
    issue_line = next(l.strip() for l in lines if re.match(r"^\d{3,4} (AM|PM) HST ", l.strip()))
    issued = parse_issue(issue_line)
    m = re.search(r"^\.DISCUSSION\.\.\.(.*?)(?=^HIZ\d|^&&|^\$\$)", full, re.S | re.M)
    discussion = squash(m.group(1)) if m else ""

    zones = []
    for chunk in full.split("$$"):
        cl = chunk.split("\n")
        idx = next((i for i, l in enumerate(cl) if re.match(r"^HIZ\d", l.strip())), None)
        if idx is None:
            continue
        j = idx
        while j < len(cl) and re.match(r"^[A-Z0-9>\-]+-$", cl[j].strip()):
            j += 1
        if j >= len(cl):
            continue
        name = cl[j].strip().rstrip("-").strip()
        if not name.lower().startswith("big island"):
            continue
        zones.append(parse_zone(name, cl[j + 1:], issued))
    if not zones:
        raise ValueError("no Big Island zones found in SRF product")
    return {
        "header": header,
        "issued": issue_line,
        "issuedISO": issued.isoformat(),
        "discussion": discussion,
        "zones": zones,
    }


# ---------------------------------------------------------------- 7-day swell (Open-Meteo)

MARINE_API = "https://marine-api.open-meteo.com/v1/marine"
M_TO_FT = 3.28084
# One open-water point off each shore, in the same order as the NWS table. Points are tried in
# order until one has wave data (points the model treats as land come back empty).
OUTLOOK_SHORES = [
    {"key": "west", "name": "West", "sub": "Kona · Kohala",
     "sea": [(19.70, -156.15), (19.70, -156.30), (19.60, -156.20)]},
    {"key": "south-kona", "name": "South", "sub": "South Kona · Ka Lae",
     "sea": [(19.05, -156.00), (18.95, -156.10), (18.85, -155.95)]},
    {"key": "south-kau", "name": "South", "sub": "Kaʻū · Puna",
     "sea": [(18.95, -155.45), (18.85, -155.45), (18.80, -155.60)]},
    {"key": "north", "name": "North", "sub": "Hāmākua · Kohala",
     "sea": [(20.30, -155.55), (20.40, -155.55), (20.45, -155.70)]},
    {"key": "east", "name": "East", "sub": "Hilo · Puna",
     "sea": [(19.80, -154.85), (19.85, -154.70), (19.70, -154.70)]},
]


def om(url, params):
    return json.loads(get(url + "?" + urllib.parse.urlencode(params), "application/json"))


def fetch_shore(sh):
    for lat, lon in sh["sea"]:
        m = om(MARINE_API, {
            "latitude": lat, "longitude": lon, "hourly": "swell_wave_height",
            "timezone": "Pacific/Honolulu", "forecast_days": 7,
        })
        h = m.get("hourly", {})
        if any(v is not None for v in h.get("swell_wave_height") or []):
            break
    else:
        raise ValueError("no wave data off %s shores (%s)" % (sh["name"], sh["sub"]))
    unit = (m.get("hourly_units", {}).get("swell_wave_height") or "m").strip().lower()
    k = M_TO_FT if unit in ("m", "meters", "metre", "metres") else 1.0
    days = {}
    for t, v in zip(h["time"], h["swell_wave_height"]):
        if v is None or not 6 <= int(t[11:13]) <= 18:   # daylight hours only
            continue
        days.setdefault(t[:10], []).append(v * k)
    return {
        "key": sh["key"], "name": sh["name"], "sub": sh["sub"], "lat": lat, "lon": lon,
        "days": [{"date": d, "lo": round(min(v), 1), "hi": round(max(v), 1)} for d, v in sorted(days.items())],
    }


def fetch_outlook():
    return {
        "source": "Open-Meteo marine model, swell wave height",
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "shores": [fetch_shore(sh) for sh in OUTLOOK_SHORES],
    }


# ---------------------------------------------------------------- tides (NOAA CO-OPS)

TIDE_API = "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
# Names match the tide stations in the NWS surf forecast, so the page can line them up.
TIDE_STATIONS = [("Kona", "1617846"), ("Kawaihae", "1617433"), ("Hilo Bay", "1617760")]


def fetch_tides():
    start = dt.datetime.now(HST).date() - dt.timedelta(days=1)   # yesterday onward, so a 2-day view always has data
    stations, errors = {}, []
    for name, sid in TIDE_STATIONS:
        try:
            j = json.loads(get(TIDE_API + "?" + urllib.parse.urlencode({
                "product": "predictions", "application": "big-island-surf",
                "begin_date": start.strftime("%Y%m%d"), "range": 24 * 5,
                "datum": "MLLW", "station": sid, "time_zone": "lst_ldt",
                "units": "english", "interval": "hilo", "format": "json",
            }), "application/json"))
            preds = j.get("predictions") or []
            if not preds:
                raise ValueError(j.get("error", {}).get("message", "no predictions"))
            stations[name] = {"id": sid, "events": [{
                "type": "High" if p["type"].upper().startswith("H") else "Low",
                "ft": round(float(p["v"]), 2),
                "t": p["t"].replace(" ", "T") + ":00-10:00",
            } for p in preds]}
        except Exception as e:  # noqa: BLE001
            errors.append("%s (%s): %s" % (name, sid, e))
    for e in errors:
        log("tide station failed: " + e)
    if not stations:
        raise ValueError("no tide stations returned data")
    return {
        "source": "NOAA CO-OPS tide predictions, feet above MLLW",
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "stations": stations,
    }


# ---------------------------------------------------------------- NWS alerts

ALERTS_API = "https://api.weather.gov/alerts/active?area=HI"
# Big Island public zones, by the side of the island the surf forecast puts them on.
BI_LEEWARD = {"HIZ023", "HIZ026", "HIZ051"}
BI_WINDWARD = {"HIZ024", "HIZ025", "HIZ052", "HIZ053", "HIZ054"}
# Big Island marine zones, matched by their full names in a marine (PHZ) alert's area list.
# (Land zones have similar names, such as "Big Island Southeast", so the full names matter.)
BI_WATERS = [("alenuihaha channel", "channel", "ʻAlenuihāhā Channel"),
             ("big island windward waters", "windward", "windward waters"),
             ("big island leeward waters", "leeward", "leeward waters"),
             ("big island southeast waters", "southeast", "southeast waters")]
SHORE_EVENT = re.compile(r"surf|tsunami|coastal|rip current", re.I)
FACINGS = ["north", "east", "south", "west"]


def shore_segments(text, sides):
    """Which coastline stretches (the page map's segments) an alert covers, from its wording and zones."""
    t = text.lower()
    facings = set()
    for m in re.finditer(r"((?:(?:north|east|south|west)-?\s*(?:,|and|/|&)?\s*)+)[- ]?facing", t):
        facings |= set(re.findall(r"north|east|south|west", m.group(1)))
    if not facings:                       # no direction named: the whole coast of the zones it covers
        facings = {"west", "south"} if sides == {"leeward"} else {"north", "east", "south"} if sides == {"windward"} else set(FACINGS)
    segs = set()
    for f in facings:
        if f == "south":
            if "leeward" in sides or not sides:
                segs.add("southLee")
            if "windward" in sides or not sides:
                segs.add("southSE")
        else:
            segs.add(f)                      # north and east are windward-only, west is leeward-only
    return sorted(segs), [f for f in FACINGS if f in facings]


def facing_label(facings):
    if len(facings) == 4:
        return "All shores"
    names = [f.capitalize() if i == 0 else f for i, f in enumerate(facings)]
    joined = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
    return joined + "-facing shores"


def waters_label(keys):
    names = [label for _, k, label in BI_WATERS if k in keys]
    return names[0][0].upper() + names[0][1:] if len(names) == 1 else (", ".join(names[:-1]) + " and " + names[-1])


def alert_detail(desc):
    """WHAT and IMPACTS from an NWS alert description, or its first sentences."""
    parts = []
    for key in ("WHAT", "IMPACTS"):
        m = re.search(r"\*\s*" + key + r"\.\.\.(.*?)(?=\n\s*\*|\Z)", desc or "", re.S)
        if m:
            # IMPACTS often opens with a one-word level ("Moderate."); the sentence after says it plainly
            parts.append(re.sub(r"^(Low|Moderate|High|Major|Extreme)\.\s*", "", squash(m.group(1))))
    return " ".join(parts) or squash(desc)[:300]


def merge_items(items):
    """One entry per alert type: NWS often issues the same alert as several pieces by zone."""
    out = {}
    for it in items:
        k = (it["event"], it["level"])
        if k not in out:
            out[k] = dict(it, segs=list(it.get("segs", [])), waters=list(it.get("waters", [])), facings=list(it.get("facings", [])))
            continue
        o = out[k]
        o["segs"] = sorted(set(o["segs"]) | set(it.get("segs", [])))
        o["waters"] = [w for _, w, _ in BI_WATERS if w in set(o["waters"]) | set(it.get("waters", []))]
        o["facings"] = [f for f in FACINGS if f in set(o["facings"]) | set(it.get("facings", []))]
        o["ends"] = max(filter(None, [o.get("ends"), it.get("ends")]), default=None)
        if not o.get("detail"):
            o["detail"] = it.get("detail")
    for o in out.values():
        bits = []
        if o["facings"]:
            bits.append(facing_label(o["facings"]))
        if o["waters"]:
            bits.append(waters_label(o["waters"]))
        o["area"] = "; ".join(bits)
    order = {"warning": 0, "advisory": 1}
    return sorted(out.values(), key=lambda o: (order[o["level"]], 0 if o["segs"] else 1, o["event"]))


def headline_items(noaa):
    """High surf alerts read from the surf forecast's own zone headlines (no end time)."""
    items = []
    for z in (noaa or {}).get("zones", []):
        for h in z.get("headlines", []):
            m = re.search(r"HIGH SURF (ADVISORY|WARNING)", h, re.I)
            if not m:
                continue
            segs, facings = shore_segments(h, {z.get("key", "windward")})
            items.append({"event": "High Surf " + m.group(1).title(), "level": m.group(1).lower(),
                          "segs": segs, "facings": facings, "waters": [], "ends": None, "detail": None})
    return items


PAGE_ORIGIN = "https://bigislandsurf.pages.dev"


def fetch_alerts(noaa):
    # Ask the way the page does from visitors' browsers, and log whether NWS allows that (CORS).
    meta = {}
    feed = json.loads(get(ALERTS_API, "application/geo+json", headers={"Origin": PAGE_ORIGIN}, meta=meta))
    log("  alerts feed: access-control-allow-origin=%r for %s" % (meta.get("access-control-allow-origin"), PAGE_ORIGIN))
    items = []
    for f in feed.get("features", []):
        p = f.get("properties", {})
        if p.get("status") != "Actual" or p.get("messageType") == "Cancel":
            continue
        ugc = set((p.get("geocode") or {}).get("UGC") or [])
        area = (p.get("areaDesc") or "").lower()
        event = p.get("event") or ""
        sides = ({"leeward"} if ugc & BI_LEEWARD else set()) | ({"windward"} if ugc & BI_WINDWARD else set())
        waters = [k for key, k, _ in BI_WATERS if key in area] if any(u.startswith("PHZ") for u in ugc) else []
        segs, facings = [], []
        if sides and SHORE_EVENT.search(event):
            text = " ".join((p.get("parameters") or {}).get("NWSheadline") or []) + " " + (p.get("description") or "")
            segs, facings = shore_segments(text, sides)
        if not segs and not waters:
            continue
        items.append({
            "event": event, "level": "warning" if "warning" in event.lower() else "advisory",
            "segs": segs, "facings": facings, "waters": waters,
            "ends": p.get("ends") or p.get("expires"), "detail": alert_detail(p.get("description")),
        })
    # High surf alerts usually cover several islands in one statement, so their wording can't say which
    # Big Island shores are affected. The surf forecast's Big Island headlines can: they decide the shores,
    # and the feed adds the end time and details. A feed alert the headlines don't mention is kept as is.
    heads = headline_items(noaa)
    named = {h["event"] for h in heads}
    for h in heads:
        same = [i for i in items if i["event"] == h["event"]]
        h["ends"] = max(filter(None, [i["ends"] for i in same]), default=None)
        h["detail"] = next((i["detail"] for i in same if i["detail"]), None)
    kept = []
    for i in items:
        if i["event"] in named:
            if not i["waters"]:
                continue
            i = dict(i, segs=[], facings=[])     # keep only its marine part
        kept.append(i)
    return merge_items(kept + heads)


# ---------------------------------------------------------------- retry check-ins

# The twice-daily schedule in .github/workflows/update.yml, as (hour, minute) UTC. Keep the two in sync.
SCHEDULED_UTC = ((2, 47), (14, 47))
# Check-ins run 4 and 8 hours after a scheduled update, so the update a check-in covers
# is the latest scheduled time at least this long before it actually starts.
CHECKIN_GAP = dt.timedelta(hours=4)


def scheduled_before(t):
    """The latest scheduled update time at or before t."""
    for back in (0, 1):
        d = t.date() - dt.timedelta(days=back)
        for h, m in reversed(SCHEDULED_UTC):
            s = dt.datetime(d.year, d.month, d.day, h, m, tzinfo=dt.timezone.utc)
            if s <= t:
                return s


def missed_update(prev, now):
    """For a check-in: the scheduled time it covers, and True if nothing was published since then."""
    due = scheduled_before(now - CHECKIN_GAP)
    try:
        last = dt.datetime.strptime(prev["updatedAt"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (KeyError, TypeError, ValueError):
        return due, True
    return due, last < due


# ---------------------------------------------------------------- main

def main(argv):
    srf_file = argv[argv.index("--srf-file") + 1] if "--srf-file" in argv else None
    try:
        with open(OUT, encoding="utf-8") as f:
            prev = json.load(f)
    except Exception:  # noqa: BLE001
        prev = {}

    if "--if-missed" in argv:
        due, missed = missed_update(prev, dt.datetime.now(dt.timezone.utc))
        if not missed:
            log("data.json was updated %s, after the %s scheduled update; nothing to retry"
                % (prev["updatedAt"], due.strftime("%Y-%m-%d %H:%M UTC")))
            return 0
        log("nothing published since the %s scheduled update; retrying it" % due.strftime("%Y-%m-%d %H:%M UTC"))

    data = dict(prev)
    data.pop("bin", None)
    data.pop("buoy", None)
    ok = []
    try:
        text = open(srf_file, encoding="utf-8").read() if srf_file else fetch_srf_text()
        data["noaa"] = parse_srf(text)
        ok.append("noaa")
    except Exception as e:  # noqa: BLE001
        log("NWS forecast failed: %s" % e)
    if "--no-tides" not in argv:
        try:
            data["tides"] = fetch_tides()
            ok.append("tides")
        except Exception as e:  # noqa: BLE001
            log("tides failed: %s" % e)
    if "--no-alerts" not in argv:
        now_iso = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        try:
            data["alerts"] = {"source": "NWS alerts feed", "generated": now_iso, "items": fetch_alerts(data.get("noaa"))}
            ok.append("alerts")
        except Exception as e:  # noqa: BLE001
            log("NWS alerts failed (%s); using the surf forecast's headlines" % e)
            data["alerts"] = {"source": "NWS surf forecast headlines", "generated": now_iso,
                              "items": merge_items(headline_items(data.get("noaa")))}
    if "--no-outlook" not in argv:
        try:
            data["outlook"] = fetch_outlook()
            ok.append("outlook")
        except Exception as e:  # noqa: BLE001
            log("7-day swell failed: %s" % e)

    if not ok:
        log("every source failed; data.json left unchanged")
        return 1 if not prev else 0
    data["updatedAt"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
        f.write("\n")
    noaa = data.get("noaa", {})
    log("wrote %s: sources ok=%s, NWS issued %s" % (OUT, ",".join(ok), noaa.get("issued")))
    for it in data.get("alerts", {}).get("items", []):
        log("  alert %s [%s] %s segs=%s waters=%s ends=%s" % (it["event"], it["level"], it["area"], it["segs"], it["waters"], it["ends"]))
    for name, st in data.get("tides", {}).get("stations", {}).items():
        log("  tide %-9s %s: %d events, %s .. %s" % (name, st["id"], len(st["events"]), st["events"][0]["t"], st["events"][-1]["t"]))
    for sh in data.get("outlook", {}).get("shores", []):
        log("  %-5s %-20s %s" % (sh["name"], sh["sub"], "  ".join("%s %s-%s" % (x["date"][5:], x["lo"], x["hi"]) for x in sh["days"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
