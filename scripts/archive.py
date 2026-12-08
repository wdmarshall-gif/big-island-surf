#!/usr/bin/env python3
"""Keep a running record of forecasts for later accuracy checks (see log/README.md).

Appends to log/YYYY-MM/ (month in Hawaii time):
  shown.jsonl      what the page showed after each update: NWS table, extended table, alerts
  openmeteo.jsonl  each update's full 8-day Open-Meteo marine forecast at the page's five shore points:
                   combined sea, primary/secondary/tertiary swell and wind waves, each with height, period, direction
  srf.jsonl        every NWS Surf Zone Forecast (SRFHFO), full text, discussion included
  afd.jsonl        every NWS Area Forecast Discussion (AFDHFO), full text (synopsis and marine wording)
  cwf.jsonl        every NWS Coastal Waters Forecast (CWFHFO): synopsis and the four Big Island zones

The workflow runs this only after an update that changed data.json, in the same commit, so it never adds
commits or site rebuilds. NWS products come from api.weather.gov, or from the Iowa Environmental Mesonet
text archive if that fails; each product is stored once, whichever run sees it first.

  python3 scripts/archive.py                       normal run (after scripts/update.py)
  python3 scripts/archive.py --backfill 2026-10-01 also load NWS products issued since that date (IEM archive)
"""
import datetime as dt
import json
import os
import re
import sys
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import update  # noqa: E402  (shared fetch helper, NWS user agent, issue-line parser)

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
LOG = os.path.join(ROOT, "log")
HST = update.HST

PRODUCTS = [("SRF", "SRFHFO", "srf"), ("AFD", "AFDHFO", "afd"), ("CWF", "CWFHFO", "cwf")]
NWS_LIST = "https://api.weather.gov/products/types/%s/locations/HFO"
NWS_PRODUCT = "https://api.weather.gov/products/%s"
IEM = "https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py"
RECENT = dt.timedelta(days=4)        # NWS products older than this are assumed already logged

OM_BASE = ["wave_height", "wave_period", "wave_direction",
           "swell_wave_height", "swell_wave_period", "swell_wave_peak_period", "swell_wave_direction",
           "secondary_swell_wave_height", "secondary_swell_wave_period", "secondary_swell_wave_direction",
           "wind_wave_height", "wind_wave_period", "wind_wave_direction"]
OM_EXTRA = ["tertiary_swell_wave_height", "tertiary_swell_wave_period", "tertiary_swell_wave_direction"]


def log(msg):
    print("[archive] " + msg, flush=True)


def month_dir(when):
    d = os.path.join(LOG, when.astimezone(HST).strftime("%Y-%m"))
    os.makedirs(d, exist_ok=True)
    return d


def append(kind, when, rec):
    with open(os.path.join(month_dir(when), kind + ".jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")


def logged_keys(kind, months):
    keys = set()
    for m in months:
        path = os.path.join(LOG, m, kind + ".jsonl")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                for line in f:
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue
                    keys.add(r.get("key"))
                    keys.add(r.get("nws_id"))      # lets a run skip products it has already fetched
    return keys


# ---------------------------------------------------------------- NWS text products

WMO_RE = re.compile(r"^[A-Z]{4}\d{2} [A-Z]{4} \d{6}(?: [A-Z]{3})?\s*$", re.M)
ISSUE_RE = re.compile(r"^(\d{3,4} (?:AM|PM) HST \w{3} \w{3} \d{1,2} \d{4})\s*$", re.M)


def normalize(text):
    """Product text from the WMO header line on, without transmission characters. -> (key, issued, text)."""
    text = text.replace("\r", "").replace("\x01", "").replace("\x03", "")
    m = WMO_RE.search(text)
    if not m:
        return None
    text = text[m.start():].strip() + "\n"
    il = ISSUE_RE.search(text)
    if not il:
        return None
    issued = update.parse_issue(il.group(1))
    return m.group(0).strip() + " | " + il.group(1), issued, text


def trim_cwf(text):
    """Statewide CWF -> header and synopsis plus the Big Island zones (PHZ121-124)."""
    chunks = text.split("$$")
    keep = [chunks[0]] + [c for c in chunks[1:] if re.search(r"^\s*PHZ12[1-4]-", c, re.M)]
    return "$$".join(keep).rstrip() + "\n$$\n"


def nws_recent(type_id):
    """-> product texts issued in the last few days, from api.weather.gov."""
    listing = json.loads(update.get(NWS_LIST % type_id, "application/ld+json"))
    now = dt.datetime.now(dt.timezone.utc)
    out = []
    for p in listing.get("@graph", []):
        t = dt.datetime.fromisoformat(p["issuanceTime"].replace("Z", "+00:00"))
        if now - t <= RECENT:
            out.append(p["id"])
    return out


def iem_texts(pil, since):
    """All products since a date, from the IEM archive, 10 days per request to keep each one quick."""
    out, d, end = [], since, dt.date.today() + dt.timedelta(days=2)
    while d < end:
        q = {"pil": pil, "fmt": "text", "limit": 9999, "sdate": d.isoformat(),
             "edate": min(d + dt.timedelta(days=10), end).isoformat()}
        out += [p for p in update.get(IEM + "?" + urllib.parse.urlencode(q)).split("\x01") if pil in p]
        d += dt.timedelta(days=10)
    return out


def archive_products(backfill=None):
    now = dt.datetime.now(HST)
    months = sorted({(now - dt.timedelta(days=d)).strftime("%Y-%m") for d in range(0, 40)})
    if backfill:
        d = backfill
        while d <= now.date():
            months.append(d.strftime("%Y-%m"))
            d += dt.timedelta(days=28)
        months = sorted(set(months))
    for type_id, pil, kind in PRODUCTS:
        have = logged_keys(kind, months)
        texts, source = [], None
        if backfill:
            texts, source = [(t, None) for t in iem_texts(pil, backfill)], "iem"
        else:
            try:
                ids = [i for i in nws_recent(type_id) if i not in have]
                texts = [(json.loads(update.get(NWS_PRODUCT % i, "application/ld+json"))["productText"], i) for i in ids]
                source = "nws-api"
            except Exception as e:  # noqa: BLE001
                log("%s: api.weather.gov failed (%s); trying the IEM archive" % (pil, e))
                try:
                    texts, source = [(t, None) for t in iem_texts(pil, (now - RECENT).date())], "iem"
                except Exception as e2:  # noqa: BLE001
                    log("%s: IEM failed too (%s); will catch up next run" % (pil, e2))
                    continue
        new = []
        for t, nws_id in texts:
            n = normalize(t)
            if not n or n[0] in have:
                continue
            key, issued, text = n
            have.add(key)
            new.append(dict({"key": key, "pil": pil, "issued": issued.isoformat(), "source": source},
                            **({"nws_id": nws_id} if nws_id else {}),
                            text=trim_cwf(text) if kind == "cwf" else text))
        for rec in sorted(new, key=lambda r: r["issued"]):
            append(kind, dt.datetime.fromisoformat(rec["issued"]), rec)
        log("%s: %d new of %d seen (%s)" % (pil, len(new), len(texts), source))


# ---------------------------------------------------------------- Open-Meteo full forecast

def compact(hourly, names):
    t = hourly["time"]
    start = dt.datetime.fromisoformat(t[0])
    hourly_ok = all(dt.datetime.fromisoformat(x) == start + dt.timedelta(hours=i) for i, x in enumerate(t))
    out = {"start": t[0], "hours": len(t)} if hourly_ok else {"time": t}
    for n in names:
        nd = 0 if n.endswith("direction") else 1 if "period" in n else 2
        out[n] = [None if v is None else (round(v) if nd == 0 else round(v, nd)) for v in hourly.get(n, [])]
    return out


def archive_openmeteo(data):
    points = [(s["key"], s["lat"], s["lon"]) for s in (data.get("outlook") or {}).get("shores", [])]
    if not points:
        points = [(s["key"],) + s["sea"][0] for s in update.OUTLOOK_SHORES]
    shores, names = {}, OM_BASE + OM_EXTRA
    for key, lat, lon in points:
        q = {"latitude": lat, "longitude": lon, "timezone": "Pacific/Honolulu", "forecast_days": 8}
        try:
            m = update.om(update.MARINE_API, dict(q, hourly=",".join(names)))
        except Exception:  # noqa: BLE001  (in case tertiary swell is not offered)
            names = OM_BASE
            m = update.om(update.MARINE_API, dict(q, hourly=",".join(names)))
        units = m.get("hourly_units", {})
        if (units.get("swell_wave_height") or "m").strip().lower() not in ("m", "meters", "metre", "metres"):
            raise ValueError("unexpected height unit %r" % units.get("swell_wave_height"))
        shores[key] = dict({"lat": lat, "lon": lon}, **compact(m["hourly"], names))
    now = dt.datetime.now(dt.timezone.utc)
    append("openmeteo", now, {"fetched": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "model": "best_match",
                              "units": "m, s, deg from; Hawaii time", "shores": shores})
    log("Open-Meteo: %d shores x %d hours (%s)" % (len(shores), next(iter(shores.values())).get("hours", 0), ",".join(names[-3:])))


# ---------------------------------------------------------------- what the page showed

def shown_record(data):
    noaa = data.get("noaa") or {}
    return {
        "updatedAt": data.get("updatedAt"),
        "noaa": {"issued": noaa.get("issued"), "issuedISO": noaa.get("issuedISO")},
        "zones": [{k: z.get(k) for k in ("key", "name", "periods", "shores", "headlines")} for z in noaa.get("zones", [])],
        "outlook": data.get("outlook"),
        "alerts": [{k: a.get(k) for k in ("event", "level", "area", "segs", "waters", "ends")}
                   for a in (data.get("alerts") or {}).get("items", [])],
    }


def archive_shown(data):
    when = dt.datetime.fromisoformat(data["updatedAt"].replace("Z", "+00:00"))
    append("shown", when, shown_record(data))
    log("shown: page as of %s" % data["updatedAt"])


def main(argv):
    backfill = dt.date.fromisoformat(argv[argv.index("--backfill") + 1]) if "--backfill" in argv else None
    with open(os.path.join(ROOT, "data.json"), encoding="utf-8") as f:
        data = json.load(f)
    failed = []
    for name, fn in (("shown", lambda: archive_shown(data)),
                     ("Open-Meteo", lambda: archive_openmeteo(data)),
                     ("NWS text", lambda: archive_products(backfill))):
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            failed.append(name)
            log("%s failed: %s" % (name, e))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
