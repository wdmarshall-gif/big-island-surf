#!/usr/bin/env python3
"""One-time data collection for the extended-forecast backtest (Oct 14 - Dec 8 2026).

Prints each data set to the job log as a gzip+base64 blob between markers, so it can be read back
from the log. Collects:
  1. NWS Coastal Waters Forecasts (CWFHFO) and Surf Zone Forecasts (SRFHFO) from the Iowa
     Environmental Mesonet text archive
  2. Open-Meteo marine hourly series (height, period, direction of swell and wind waves) at the five
     offshore points the page uses, plus a probe for archived earlier model runs
  3. PacIOOS SWAN Big Island nearshore model series at a point off each shore
"""
import base64, gzip, json, time, urllib.parse, urllib.request

START, END = "2026-10-12", "2026-12-08"
UA = "big-island-surf backtest (https://github.com/wdmarshall-gif/big-island-surf)"
OM_POINTS = {"west": (19.7, -156.15), "south-kona": (19.05, -156.0), "south-kau": (18.95, -155.45),
             "north": (20.3, -155.55), "east": (19.8, -154.85)}
SWAN_TARGETS = {"west": (19.64, -156.02), "south-kona": (19.37, -155.92), "south-kau": (19.12, -155.50),
                "north": (20.14, -155.58), "east": (19.77, -155.08)}


def get(url, accept="*/*", tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept})
            with urllib.request.urlopen(req, timeout=120) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            print("  fetch failed (%s): %s" % (url[:140], e), flush=True)
            if i == tries - 1:
                raise
            time.sleep(10 * (i + 1))


def emit(name, data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    b = base64.b64encode(gzip.compress(data, 9)).decode()
    print("===BLOB %s %d===" % (name, len(data)))
    for i in range(0, len(b), 3000):
        print(b[i:i + 3000])
    print("===END %s===" % name, flush=True)


def section(title, fn):
    print("--- %s" % title, flush=True)
    try:
        fn()
    except Exception as e:  # noqa: BLE001
        print("  SECTION FAILED: %s" % e, flush=True)


# 1. NWS text archive
def nws_text():
    for pil in ("CWFHFO", "SRFHFO"):
        url = ("https://mesonet.agron.iastate.edu/cgi-bin/afos/retrieve.py?"
               + urllib.parse.urlencode({"pil": pil, "fmt": "text", "limit": 9999, "sdate": START, "edate": "2026-12-09"}))
        txt = get(url).decode("utf-8", "replace")
        print("  %s: %d bytes, %d products" % (pil, len(txt), txt.count(pil)))
        emit(pil, txt)


# 2. Open-Meteo marine
OM_VARS = ["wave_height", "wave_period", "wave_direction", "swell_wave_height", "swell_wave_period",
           "swell_wave_peak_period", "swell_wave_direction", "secondary_swell_wave_height",
           "secondary_swell_wave_period", "secondary_swell_wave_direction", "wind_wave_height",
           "wind_wave_period", "wind_wave_direction"]


def open_meteo():
    out = {}
    for key, (lat, lon) in OM_POINTS.items():
        url = "https://marine-api.open-meteo.com/v1/marine?" + urllib.parse.urlencode({
            "latitude": lat, "longitude": lon, "hourly": ",".join(OM_VARS),
            "start_date": START, "end_date": END, "timezone": "Pacific/Honolulu"})
        out[key] = json.loads(get(url, "application/json"))
        h = out[key].get("hourly", {})
        print("  %-10s %d hours, swell periods present: %s" % (key, len(h.get("time", [])),
              sum(v is not None for v in h.get("swell_wave_period", []))))
    emit("openmeteo", json.dumps(out))
    # probe: does the marine API keep earlier model runs (forecasts made days before)?
    for var in ("swell_wave_height_previous_day3", "swell_wave_period_previous_day3"):
        url = "https://marine-api.open-meteo.com/v1/marine?" + urllib.parse.urlencode({
            "latitude": 19.7, "longitude": -156.15, "hourly": var, "past_days": 5, "forecast_days": 1})
        try:
            j = json.loads(get(url, "application/json", tries=1))
            vals = j.get("hourly", {}).get(var, [])
            print("  probe %s: OK, %d values, %d non-null" % (var, len(vals), sum(v is not None for v in vals)))
        except Exception as e:  # noqa: BLE001
            print("  probe %s: not available (%s)" % (var, e))
    for host in ("previous-runs-api.open-meteo.com",):
        url = "https://%s/v1/forecast?" % host + urllib.parse.urlencode({
            "latitude": 19.7, "longitude": -156.15, "hourly": "wind_speed_10m,wind_speed_10m_previous_day3", "past_days": 3})
        try:
            j = json.loads(get(url, "application/json", tries=1))
            print("  probe %s wind previous_day3: OK (%d values)" % (host, len(j.get("hourly", {}).get("wind_speed_10m_previous_day3", []))))
        except Exception as e:  # noqa: BLE001
            print("  probe %s: %s" % (host, e))


# 3. PacIOOS SWAN Big Island
def swan():
    base = "https://pae-paha.pacioos.hawaii.edu/erddap"
    info = get(base + "/info/swan_bigi/index.csv").decode("utf-8", "replace")
    dims, vars_, attrs = [], [], {}
    for line in info.splitlines()[1:]:
        parts = [p.strip('"') for p in line.split(",", 4)]
        if len(parts) < 5:
            continue
        rowtype, name, attr, typ, val = parts
        if rowtype == "dimension":
            dims.append(name)
        elif rowtype == "variable":
            vars_.append(name)
        elif rowtype == "attribute" and attr in ("actual_range", "long_name", "units"):
            attrs.setdefault(name, {})[attr] = val
    print("  dims:", dims)
    print("  variables:", vars_)
    for n in dims + vars_:
        print("   ", n, attrs.get(n, {}))
    emit("swan_info", info)
    var = next((v for v in vars_ if v.lower() in ("shgt", "hs", "swh", "hsig")), vars_[0])
    lat_dim = next(d for d in dims if d.lower().startswith("lat"))
    lon_dim = next(d for d in dims if d.lower().startswith("lon"))
    other = [d for d in dims if d not in (lat_dim, lon_dim) and d != "time"]

    def sel(d, lo, hi=None, stride=1):
        if hi is None:
            return "[(%s)]" % lo
        return "[(%s):%d:(%s)]" % (lo, stride, hi)

    def constraint(tsel, la, lo):
        parts = []
        for d in dims:
            if d == "time":
                parts.append(tsel)
            elif d == lat_dim:
                parts.append(la)
            elif d == lon_dim:
                parts.append(lo)
            else:
                rng = attrs.get(d, {}).get("actual_range", "0, 0").split(",")[0].strip()
                parts.append("[(%s)]" % rng)
        return "".join(parts)

    t_last = attrs.get("time", {}).get("actual_range", "").split(",")
    print("  time range:", t_last, "other dims:", other)
    cells = {}
    for key, (lat, lon) in SWAN_TARGETS.items():
        lon360 = lon % 360
        q = var + constraint(sel("time", "2026-11-20T00:00:00Z"), sel("lat", lat - 0.05, lat + 0.05), sel("lon", lon360 - 0.05, lon360 + 0.05))
        csv = get(base + "/griddap/swan_bigi.csv?" + urllib.parse.quote(q, safe="[]():,=")).decode()
        best = None
        for line in csv.splitlines()[2:]:
            p = line.split(",")
            try:
                v = float(p[-1])
            except ValueError:
                continue
            if v != v:
                continue
            la, lo = float(p[dims.index(lat_dim)]), float(p[dims.index(lon_dim)])
            d2 = (la - lat) ** 2 + ((lo - lon360) * 0.94) ** 2
            if best is None or d2 < best[0]:
                best = (d2, la, lo)
        if not best:
            print("  %s: no ocean cell near target" % key)
            continue
        cells[key] = (best[1], best[2])
        print("  %-10s target %.3f,%.3f -> cell %.4f,%.4f (%.2f km away)" % (key, lat, lon360, best[1], best[2], best[0] ** .5 * 111))
    out = {}
    want = [v for v in vars_ if v.lower() in ("shgt", "mper", "mdir", "pper", "pdir", "mwp", "peak_period", "per", "dir")] or [var]
    for key, (la, lo) in cells.items():
        q = ",".join(v + constraint(sel("time", "2026-10-12T00:00:00Z", "2026-12-08T23:00:00Z"), sel("lat", la), sel("lon", lo)) for v in want)
        out[key] = {"cell": [la, lo], "vars": want,
                    "csv": get(base + "/griddap/swan_bigi.csv?" + urllib.parse.quote(q, safe="[]():,=")).decode()}
        print("  %-10s %d rows" % (key, out[key]["csv"].count("\n") - 2))
    emit("swan", json.dumps(out))


section("NWS text archive", nws_text)
section("Open-Meteo marine", open_meteo)
section("PacIOOS SWAN", swan)
print("done")
