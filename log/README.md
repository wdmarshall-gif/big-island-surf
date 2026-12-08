# Forecast log

Written by `scripts/archive.py` after each page update (same commit). One JSON object per line; months are Hawaii time.

| File | One line per | Contents |
|---|---|---|
| `shown.jsonl` | page update | What the page showed: NWS issuance, the Big Island zone tables, the extended table (`outlook`), alerts |
| `openmeteo.jsonl` | page update | Full 8-day hourly Open-Meteo marine forecast (best_match) at the page's five shore points: combined sea, primary, secondary and tertiary swell, wind waves; height (m), period (s), direction (degrees from). Hourly from `start` for `hours` |
| `srf.jsonl` | NWS issuance | Surf Zone Forecast (SRFHFO), full text including the discussion |
| `afd.jsonl` | NWS issuance | Area Forecast Discussion (AFDHFO), full text (synopsis, marine section) |
| `cwf.jsonl` | NWS issuance | Coastal Waters Forecast (CWFHFO): synopsis and the four Big Island zones (PHZ121-124) |

NWS records carry `key` (WMO header and issue time, unique per product and correction), `issued`, `source` (`nws-api` or `iem`) and `text`.

`backfill/openmeteo-day0-series.json`: the Open-Meteo hourly series for Oct 12 - Dec 8 2026 (each hour from the latest model run, so day-0 values only), used to fit the alternative method. `shown.jsonl` before Dec 8 2026 was rebuilt from the history of `data.json`; NWS text before then came from the IEM archive.

Analysis: `python3 analysis/compare.py` (see its header).
