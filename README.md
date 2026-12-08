# Big Island Surf

A one-page surf forecast for Hawaiʻi Island only: a map with each coastline colored by forecast surf height, a shore-by-shore table (west and south shores first), an extended swell table for the five days after the NWS forecast, the NWS swell outlook, and Kona-side and Hilo-side weather, wind and tides.

**Live page:** https://bigislandsurf.pages.dev/ (also at https://wdmarshall-gif.github.io/big-island-surf/)

## How it updates

A GitHub Actions workflow (`.github/workflows/update.yml`) runs twice a day, at about 4:47 AM and 4:47 PM HST, shortly after each NWS forecast comes out. It runs `scripts/update.py`. It pulls the NWS Honolulu Surf Zone Forecast (SRFHFO), keeping only the discussion and the two Big Island zones, plus 7-day offshore swell height off each shore from Open-Meteo's marine model and 5 days of NOAA tide predictions for Kona, Kawaihae and Hilo, and active NWS alerts (high surf for Big Island shores; small craft, gale and other marine alerts for Big Island waters), then commits the fresh `data.json`. Cloudflare Pages and GitHub Pages both serve this `gh-pages` branch and redeploy on every commit. If a source is unreachable, its previous data stays up. If a scheduled update fails or GitHub skips it, check-in runs 4 and 8 hours later retry it; when the scheduled update worked, they stop within seconds without changing anything.

To refresh right away: **Actions → Update surf data → Run workflow**.

GitHub pauses scheduled workflows in public repos after 60 days without activity. If that happens, open the Actions tab and re-enable the workflow.

## Forecast log

Each update also records its forecasts in `log/YYYY-MM/` (`scripts/archive.py`), in the same commit, so the extended table can be checked against what NWS later forecast: what the page showed, the full 8-day Open-Meteo forecast (every swell with its period and direction), and the full text of every NWS surf forecast, forecast discussion and Big Island coastal waters forecast. See `log/README.md`. `python3 analysis/compare.py` scores the extended table, and a period- and direction-aware alternative, against the NWS "Today" forecast.

## Sources

- [NWS Honolulu surf forecast](https://www.weather.gov/hfo/SRF)
- [Open-Meteo](https://open-meteo.com/) marine API (free for non-commercial use)
- [NOAA Tides & Currents](https://tidesandcurrents.noaa.gov/) tide predictions
- [NWS alerts](https://www.weather.gov/alerts) (api.weather.gov), with the surf forecast's own headlines as a fallback
- Forecast log only: NWS text products from api.weather.gov, or the [Iowa Environmental Mesonet](https://mesonet.agron.iastate.edu/) archive as a fallback

Surf heights are wave faces, trough to crest, in feet. Conditions vary beach to beach; check [hawaiibeachsafety.com](https://hawaiibeachsafety.com) before going in.
