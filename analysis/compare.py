#!/usr/bin/env python3
"""Compare the extended-forecast methods against the NWS "Today" forecast, from the forecast log.

  python3 analysis/compare.py                 scores by days ahead and by shore
  python3 analysis/compare.py --week 2026-12-01   one week, day by day, like the table in the chat
  python3 analysis/compare.py --refit 2026-12-15  refit the new method on Open-Meteo runs before that date

Reference: the NWS surf forecast's "Today" range (that morning's issuance), from log/*/srf.jsonl.
Before: the extended table as the page showed it (log/*/shown.jsonl), daylight high, at each lead.
After:  Open-Meteo swell, 2nd/3rd swell and wind waves, each scaled by period and by how open the shore
        is to its direction, largest one taken, times a per-shore factor (log/*/openmeteo.jsonl).
Lead = days between the page update (Hawaii date) and the forecast day.
"""
import datetime as dt
import glob
import itertools
import json
import math
import os
import re
import statistics as st
import sys
from collections import defaultdict

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import update  # noqa: E402  (the page's own SRF parser)

HST = update.HST
M_TO_FT = 3.28084
SHORES = ["west", "south-kona", "south-kau", "north", "east"]
NAME = {"west": "West", "south-kona": "South Kona", "south-kau": "South Kaʻū", "north": "North", "east": "East"}
NWS_TO_SHORE = {("leeward", "west"): "west", ("leeward", "south"): "south-kona",
                ("windward", "south"): "south-kau", ("windward", "north"): "north", ("windward", "east"): "east"}
# Swell directions (degrees FROM) each shore is fully open to; exposure tapers off outside the arc.
OPEN = {"west": (195, 320), "south-kona": (165, 265), "south-kau": (105, 210), "north": (295, 420), "east": (355, 495)}
# Fitted Dec 7 2026 on Oct 12 - Nov 10 (day-0 Open-Meteo series, log/backfill): period exponent, taper, combine, factor.
PARAMS = {"b": 1.0, "taper": 90, "combine": "max",
          "scale": {"west": 1.22, "south-kona": 1.45, "south-kau": 1.45, "north": 1.43, "east": 1.29}}
COMPONENTS = ("swell_wave", "secondary_swell_wave", "tertiary_swell_wave", "wind_wave")


def rows(kind):
    seen = set()
    for path in sorted(glob.glob(os.path.join(ROOT, "log", "*", kind + ".jsonl"))):
        with open(path, encoding="utf-8") as f:
            for line in f:
                if not line.strip():
                    continue
                r = json.loads(line)
                k = r.get("key") or r.get("fetched") or r.get("updatedAt")
                if k in seen:        # two racing updates can both log the same item
                    continue
                seen.add(k)
                yield r


def rng(v):
    m = re.match(r"^\s*(\d+)\s*(?:-\s*(\d+))?\s*$", str(v))
    if m:
        return int(m.group(1)), int(m.group(2) or m.group(1))
    return (0, 0) if str(v).lower() == "flat" else None


# ---------------------------------------------------------------- reference: NWS "Today"
def nws_today():
    ref = {}
    for r in rows("srf"):
        try:
            d = update.parse_srf(r["text"])
        except Exception:  # noqa: BLE001
            continue
        issued = dt.datetime.fromisoformat(d["issuedISO"])
        if issued.hour >= 12:
            continue
        for z in d["zones"]:
            col = 0
            for per in z["periods"]:
                n = len(per["cols"])
                if per["label"].lower().startswith("today"):
                    for sh in z["shores"]:
                        k = NWS_TO_SHORE.get((z["key"], sh["facing"].lower()))
                        vals = [v for v in (rng(x) for x in sh["values"][col:col + n]) if v]
                        if k and vals:   # later morning issuances (updates) replace earlier ones
                            ref[(issued.date(), k)] = (min(v[0] for v in vals), max(v[1] for v in vals))
                col += n
    return ref


# ---------------------------------------------------------------- before: the page's extended table
def before():
    out = []
    for r in rows("shown"):
        o = r.get("outlook")
        if not o or "shores" not in o:      # the first few days used an older layout
            continue
        gen = dt.datetime.fromisoformat(o["generated"].replace("Z", "+00:00")).astimezone(HST)
        for sh in o["shores"]:
            for d in sh["days"]:
                day = dt.date.fromisoformat(d["date"])
                out.append({"date": day, "shore": sh["key"], "lead": (day - gen.date()).days, "run": o["generated"],
                            "lo": d["lo"], "hi": d["hi"]})
    return out


# ---------------------------------------------------------------- after: period + direction conversion
def exposure(shore, deg, taper):
    lo, hi = OPEN[shore]
    best = 0.0
    for d in (deg, deg + 360, deg - 360):
        if lo <= d <= hi:
            return 1.0
        gap = lo - d if d < lo else d - hi
        if gap < taper:
            best = max(best, math.cos(math.pi / 2 * gap / taper) ** 2)
    return best


def surf_index(comps, shore, b, taper, combine):
    hs = [h * (max(t, 4) / 10.0) ** b * exposure(shore, d, taper) for h, t, d in comps]
    if not hs:
        return 0.0
    return max(hs) if combine == "max" else math.sqrt(sum(h * h for h in hs))


def hourly_components(s):
    """One shore of an openmeteo.jsonl record -> {date: [hourly component lists, daylight only]}."""
    times = s.get("time") or [(dt.datetime.fromisoformat(s["start"]) + dt.timedelta(hours=i)).isoformat()
                              for i in range(s["hours"])]
    days = defaultdict(list)
    for i, t in enumerate(times):
        ts = dt.datetime.fromisoformat(t)
        if not 6 <= ts.hour <= 18:
            continue
        c = []
        for pre in COMPONENTS:
            h, p, d = (s.get(pre + x, [None] * (i + 1))[i] for x in ("_height", "_period", "_direction"))
            if h is not None and p is not None and d is not None:
                c.append((h * M_TO_FT, p, d))
        days[ts.date()].append(c)
    return days


def after_runs():
    """-> list of {date, shore, lead, run, hours} from every logged Open-Meteo run."""
    out = []
    for r in rows("openmeteo"):
        gen = dt.datetime.fromisoformat(r["fetched"].replace("Z", "+00:00")).astimezone(HST)
        for key, s in r["shores"].items():
            for day, hours in hourly_components(s).items():
                out.append({"date": day, "shore": key, "lead": (day - gen.date()).days, "run": r["fetched"], "hours": hours})
    return out


def predict(rec, p):
    vals = [p["scale"][rec["shore"]] * surf_index(c, rec["shore"], p["b"], p["taper"], p["combine"]) for c in rec["hours"]]
    return (min(vals), max(vals)) if vals else (0.0, 0.0)


def refit(recs, ref, cut):
    """Pick period exponent / taper / combine and per-shore factors on runs before cut (training MAE)."""
    train = [r for r in recs if r["date"] < cut and (r["date"], r["shore"]) in ref]
    best = None
    for b, taper, combine in itertools.product([0, 0.5, 1.0, 1.5], [30, 60, 90], ["max", "rss"]):
        p = {"b": b, "taper": taper, "combine": combine, "scale": {k: 1.0 for k in SHORES}}
        raw = [(r, predict(r, p)[1]) for r in train]
        for k in SHORES:
            ratios = sorted(ref[(r["date"], k)][1] / x for r, x in raw if r["shore"] == k and x > 0.3)
            p["scale"][k] = st.median(ratios) if ratios else 1.0
        mae = st.mean(abs(p["scale"][r["shore"]] * x - ref[(r["date"], r["shore"])][1]) for r, x in raw)
        if best is None or mae < best[0]:
            best = (mae, p)
    return best[1]


# ---------------------------------------------------------------- scoring
def metrics(recs):
    if not recs:
        return None
    e = [r["pred"] - r["nhi"] for r in recs]
    big = [r for r in recs if r["nhi"] >= 8]
    agree = tot = 0
    byrun = defaultdict(dict)
    for r in recs:
        byrun[(r["run"], r["shore"])][r["date"]] = r
    for g in byrun.values():
        ds = sorted(g)
        for a, b in zip(ds, ds[1:]):
            dn, dm = g[b]["nhi"] - g[a]["nhi"], g[b]["pred"] - g[a]["pred"]
            if (b - a).days == 1 and abs(dn) >= 1:
                tot += 1
                agree += (dn > 0) == (dm > 0)
    return {"n": len(recs), "miss": st.mean(abs(x) for x in e), "bias": st.mean(e),
            "inrange": 100 * sum(r["nlo"] - 0.5 <= r["pred"] <= r["nhi"] + 0.5 for r in recs) / len(recs),
            "big": (len(big), st.mean(r["nhi"] for r in big), st.mean(r["pred"] for r in big)) if big else None,
            "trend": (100 * agree / tot, tot) if tot else None}


def line(label, m):
    if not m:
        return "  %-8s (no data)" % label
    big = "big days %d: NWS %.1f vs %.1f" % m["big"] if m["big"] else "no big days"
    trend = "trend right %.0f%% (n=%d)" % m["trend"] if m["trend"] else ""
    return "  %-8s n=%-4d miss %.1f ft  bias %+.1f  in NWS range %3.0f%%  %s  %s" % (
        label, m["n"], m["miss"], m["bias"], m["inrange"], big, trend)


def joined(recs, ref, pred):
    out = []
    for r in recs:
        if (r["date"], r["shore"]) in ref:
            lo, hi = ref[(r["date"], r["shore"])]
            out.append(dict(r, nlo=lo, nhi=hi, pred=pred(r)))
    return out


def fmt(lo, hi):
    lo, hi = round(lo), max(round(hi), round(lo))
    return "<1" if hi < 1 else str(hi) if lo == hi else "%d–%d" % (max(lo, 0), hi)


def main(argv):
    ref = nws_today()
    p = PARAMS
    aft = after_runs()
    if "--refit" in argv:
        cut = dt.date.fromisoformat(argv[argv.index("--refit") + 1])
        p = refit(aft, ref, cut)
        aft = [r for r in aft if r["date"] >= cut]
        print("refit on runs before %s: %s\n" % (cut, json.dumps(p)))
    bef = joined(before(), ref, lambda r: r["hi"])
    aft = joined(aft, ref, lambda r: predict(r, p)[1])
    if not ref:
        print("no NWS surf forecasts in the log yet")
        return 1
    days = sorted({d for d, _ in ref})
    print("NWS 'Today' days: %s .. %s;  Open-Meteo runs logged: %d" % (days[0], days[-1], len({r["run"] for r in aft})))

    if "--week" in argv:
        d0 = dt.date.fromisoformat(argv[argv.index("--week") + 1])
        lead = int(argv[argv.index("--lead") + 1]) if "--lead" in argv else 0
        print("\nweek of %s, forecasts made %d day(s) ahead (latest run each day)" % (d0, lead))
        for k in SHORES:
            print("\n%s\n  day       NWS     before  after" % NAME[k])
            for i in range(7):
                d = d0 + dt.timedelta(days=i)
                pick = lambda rs: max((r for r in rs if r["date"] == d and r["shore"] == k and r["lead"] == lead),
                                      key=lambda r: r["run"], default=None)
                b, a = pick(bef), pick(aft)
                n = ref.get((d, k))
                print("  %s  %-7s %-7s %s" % (d.strftime("%a %m/%d"), fmt(*n) if n else "-",
                                              fmt(b["lo"], b["hi"]) if b else "-",
                                              fmt(*predict(a, p)) if a else "-"))
        return 0

    if aft:   # score both on the same days, shores and leads
        kb = {(r["date"], r["shore"], r["lead"]) for r in bef}
        ka = {(r["date"], r["shore"], r["lead"]) for r in aft}
        bef = [r for r in bef if (r["date"], r["shore"], r["lead"]) in ka]
        aft = [r for r in aft if (r["date"], r["shore"], r["lead"]) in kb]
    print("\nBY DAYS AHEAD (all shores)")
    for L in range(0, 7):
        print(" %d days ahead" % L)
        print(line("before", metrics([r for r in bef if r["lead"] == L])))
        print(line("after", metrics([r for r in aft if r["lead"] == L])))
    print("\nBY SHORE, 2-6 days ahead (the extended table)")
    for k in SHORES:
        print(" " + NAME[k])
        print(line("before", metrics([r for r in bef if r["shore"] == k and 2 <= r["lead"] <= 6])))
        print(line("after", metrics([r for r in aft if r["shore"] == k and 2 <= r["lead"] <= 6])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
