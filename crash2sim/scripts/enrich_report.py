#!/usr/bin/env python3
"""Add GPS + time enrichment (sun position, historical weather) to a report JSON.

  python scripts/enrich_report.py data/reports/FARS_123.json --lat 33.951 --lon -83.383 --time 2017-10-01T21:40 --tz -4
  python scripts/enrich_report.py data/reports/X.json ... --no-weather      # sun only (offline)

The facts layer then uses the enrichment instead of coded light/weather/surface categories,
and the scenario gets the exact sun elevation/azimuth/illuminance and crash time.
CIREN/CISS have no GPS or crash hour - use FARS, state crash reports or SGO (city-level).
"""
import argparse
import datetime as dt
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from crash2sim import enrich  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("report", type=Path)
ap.add_argument("--lat", type=float, required=True)
ap.add_argument("--lon", type=float, required=True)
ap.add_argument("--time", required=True, help="local crash time, e.g. 2017-10-01T21:40")
ap.add_argument("--tz", type=float, required=True, help="UTC offset in hours, e.g. -4 for EDT")
ap.add_argument("--no-weather", action="store_true")
a = ap.parse_args()
rep = json.loads(a.report.read_text())
rep["enrichment"] = enrich.enrich(a.lat, a.lon, dt.datetime.fromisoformat(a.time), a.tz, not a.no_weather)
a.report.write_text(json.dumps(rep, indent=2, ensure_ascii=False))
print(json.dumps(rep["enrichment"], indent=2))
