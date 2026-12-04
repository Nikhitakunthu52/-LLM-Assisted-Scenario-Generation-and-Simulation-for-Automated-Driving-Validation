"""Scenario enrichment from GPS + time: exact sun position and historical weather.

Report types and what they provide:
  CIREN / CISS (NHTSA in-depth)  : NO GPS (privacy), only crash year+month; weather/light as coded categories
  FARS (NHTSA fatal crashes)     : LATITUDE / LONGITUD, year/month/day/hour/minute, WEATHER, LGT_COND
  SGO (ADS/ADAS incident reports) : city + state + date/time (geocode city for approximate location)
  State police crash reports     : often lat/lon or address + exact time

Given lat/lon + time we can compute:
  * sun elevation/azimuth (NOAA solar position algorithm, no network) -> OpenSCENARIO <Sun>, light category
  * hourly historical weather (Open-Meteo archive API, free, no key; needs internet)
      -> precipitation type/intensity, cloud cover, fog -> OpenSCENARIO <Weather>, surface wet/icy

Usage:
  python scripts/enrich_report.py data/reports/X.json --lat 33.95 --lon -83.38 --time "2017-10-01T21:40" --tz -4
"""
from __future__ import annotations

import datetime as dt
import math

import requests


# ------------------------------------------------------------ sun position (NOAA)
def sun_position(lat: float, lon: float, when_utc: dt.datetime) -> dict:
    """Solar elevation and azimuth in degrees (NOAA spreadsheet algorithm, ~0.1 deg accuracy)."""
    jd = when_utc.timestamp() / 86400.0 + 2440587.5
    jc = (jd - 2451545.0) / 36525.0
    l0 = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360
    m = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
    e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
    c = (math.sin(math.radians(m)) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
         + math.sin(math.radians(2 * m)) * (0.019993 - 0.000101 * jc) + math.sin(math.radians(3 * m)) * 0.000289)
    true_long = l0 + c
    omega = 125.04 - 1934.136 * jc
    app_long = true_long - 0.00569 - 0.00478 * math.sin(math.radians(omega))
    eps0 = 23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60
    eps = eps0 + 0.00256 * math.cos(math.radians(omega))
    decl = math.degrees(math.asin(math.sin(math.radians(eps)) * math.sin(math.radians(app_long))))
    y = math.tan(math.radians(eps / 2)) ** 2
    eqt = 4 * math.degrees(y * math.sin(2 * math.radians(l0)) - 2 * e * math.sin(math.radians(m))
                           + 4 * e * y * math.sin(math.radians(m)) * math.cos(2 * math.radians(l0))
                           - 0.5 * y * y * math.sin(4 * math.radians(l0)) - 1.25 * e * e * math.sin(2 * math.radians(m)))
    minutes = when_utc.hour * 60 + when_utc.minute + when_utc.second / 60
    tst = (minutes + eqt + 4 * lon) % 1440
    ha = tst / 4 - 180 if tst / 4 >= 0 else tst / 4 + 180
    zen = math.degrees(math.acos(math.sin(math.radians(lat)) * math.sin(math.radians(decl))
                                 + math.cos(math.radians(lat)) * math.cos(math.radians(decl)) * math.cos(math.radians(ha))))
    elev = 90 - zen
    az = math.degrees(math.atan2(math.sin(math.radians(ha)),
                                 math.cos(math.radians(ha)) * math.sin(math.radians(lat))
                                 - math.tan(math.radians(decl)) * math.cos(math.radians(lat))))
    return {"elevation_deg": round(elev, 2), "azimuth_deg": round((az + 180) % 360, 2)}


def light_category(elev_deg: float) -> str:
    """Civil twilight boundaries: > 6 deg day, -6..6 dusk/dawn, < -6 night."""
    return "day" if elev_deg > 6 else ("dusk" if elev_deg > -6 else "night")


def illuminance_lux(elev_deg: float, cloud_fraction: float = 0.0) -> float:
    """Rough horizontal illuminance from sun elevation (clear sky), reduced by clouds."""
    if elev_deg <= -6:
        return 0.1
    if elev_deg <= 0:
        return round(10 ** (3 + elev_deg / 3), 1)          # twilight: ~1000 lux at horizon -> ~10 lux at -6
    clear = 1000 + 110000 * math.sin(math.radians(elev_deg)) ** 1.15
    return round(clear * (1 - 0.75 * cloud_fraction ** 3.4), 0)


# ------------------------------------------------------------ historical weather
WMO = {  # WMO weather codes -> our categories
    **{c: "clear" for c in (0, 1, 2, 3)}, 45: "fog", 48: "fog",
    **{c: "rain" for c in (51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 80, 81, 82, 95, 96, 99)},
    **{c: "snow" for c in (71, 73, 75, 77, 85, 86)},
}


def historical_weather(lat: float, lon: float, when_local: dt.datetime, tz_offset_h: float) -> dict:
    """Hourly weather at the crash hour from the Open-Meteo archive (ERA5 reanalysis). Needs internet."""
    day = when_local.date().isoformat()
    r = requests.get("https://archive-api.open-meteo.com/v1/archive", timeout=30, params={
        "latitude": lat, "longitude": lon, "start_date": day, "end_date": day,
        "hourly": "weather_code,precipitation,rain,snowfall,cloud_cover,temperature_2m",
        "timezone": "GMT", })
    r.raise_for_status()
    h = r.json()["hourly"]
    utc_hour = (when_local - dt.timedelta(hours=tz_offset_h)).replace(minute=0, second=0, microsecond=0)
    key = utc_hour.strftime("%Y-%m-%dT%H:00")
    i = h["time"].index(key) if key in h["time"] else 0
    code = int(h["weather_code"][i] or 0)
    temp = h["temperature_2m"][i]
    precip = float(h["precipitation"][i] or 0)
    weather = WMO.get(code, "clear")
    surface = "icy" if (temp is not None and temp <= 0 and precip > 0) or weather == "snow" else \
              ("wet" if precip > 0.1 or weather == "rain" else "dry")
    return {"source": "Open-Meteo archive (ERA5)", "utc_hour": key, "weather_code": code,
            "weather": weather, "surface": surface, "precipitation_mm": precip,
            "cloud_cover_pct": h["cloud_cover"][i], "temperature_c": temp}


def enrich(lat: float, lon: float, when_local: dt.datetime, tz_offset_h: float, fetch_weather: bool = True) -> dict:
    when_utc = (when_local - dt.timedelta(hours=tz_offset_h)).replace(tzinfo=dt.timezone.utc)
    sun = sun_position(lat, lon, when_utc)
    out = {"location": {"lat": lat, "lon": lon, "time_local": when_local.isoformat(), "tz_offset_h": tz_offset_h},
           "sun": sun, "light": light_category(sun["elevation_deg"])}
    cloud = 0.0
    if fetch_weather:
        try:
            w = historical_weather(lat, lon, when_local, tz_offset_h)
            out["weather"] = w
            cloud = (w.get("cloud_cover_pct") or 0) / 100
        except Exception as e:  # noqa: BLE001
            out["weather_error"] = str(e)
    out["sun"]["illuminance_lux"] = illuminance_lux(sun["elevation_deg"], cloud)
    return out
