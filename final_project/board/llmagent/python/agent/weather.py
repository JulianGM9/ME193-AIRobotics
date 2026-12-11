"""Current weather from Open-Meteo (free, no API key), fetched by the board itself.

Safety: the two URLs are fixed here. The model can only add a place name, which the validator
requires to appear in the command and PLACE_RE limits to a short name (checked before any
request); it is only ever sent URL-encoded as a query value. Answers are cached per place for
WEATHER_CACHE_S, requests time out after WEATHER_TIMEOUT_S, and only numbers plus the place's
own name come back (formatted here, then made matrix-safe).
"""

import json
import re
import threading
import time
import urllib.parse
import urllib.request

from . import config as cfg

WMO = {0: "clear", 1: "mostly clear", 2: "partly cloudy", 3: "cloudy", 45: "fog", 48: "fog",
       51: "drizzle", 53: "drizzle", 55: "drizzle", 56: "freezing drizzle", 57: "freezing drizzle",
       61: "rain", 63: "rain", 65: "heavy rain", 66: "freezing rain", 67: "freezing rain",
       71: "snow", 73: "snow", 75: "heavy snow", 77: "snow", 80: "showers", 81: "showers",
       82: "heavy showers", 85: "snow showers", 86: "snow showers", 95: "thunderstorm",
       96: "thunderstorm", 99: "thunderstorm"}

_lock = threading.Lock()
_cache = {}                      # place key -> (time, text)
PLACE_RE = re.compile(r"^[^\W\d_][\w .,'\-]{0,39}$")      # letters first; letters, spaces, . , ' - after


class PlaceNotFound(LookupError):
    pass


def _get_json(url, params):
    with urllib.request.urlopen(f"{url}?{urllib.parse.urlencode(params)}", timeout=cfg.WEATHER_TIMEOUT_S) as r:
        if r.status != 200:
            raise RuntimeError(f"weather service HTTP {r.status}")
        return json.loads(r.read(50000))                   # never read more than 50 kB


def geocode(place):
    """(name, lat, lon) for "City" or "City, Region/Country" via Open-Meteo's geocoder."""
    city, _, hint = (p.strip() for p in place.partition(","))
    d = _get_json("https://geocoding-api.open-meteo.com/v1/search",
                  {"name": city, "count": 10, "language": "en", "format": "json"})
    results = d.get("results") or []
    if hint:
        h = hint.lower()
        results = [r for r in results if h in " ".join(str(r.get(k, "")) for k in
                                                       ("admin1", "country", "country_code")).lower()] or results
    if not results:
        raise PlaceNotFound(f"no place called {place!r}")
    r = results[0]
    return str(r["name"])[:20], float(r["latitude"]), float(r["longitude"])


def _fetch(place=None):
    if place:
        name, lat, lon = geocode(place)
    else:
        name, lat, lon = cfg.WEATHER_PLACE, cfg.WEATHER_LAT, cfg.WEATHER_LON
    d = _get_json("https://api.open-meteo.com/v1/forecast", {
        "latitude": lat, "longitude": lon, "timezone": "auto", "forecast_days": 1,
        "current": "temperature_2m,weather_code,wind_speed_10m",
        "daily": "temperature_2m_max,temperature_2m_min",
        "temperature_unit": "fahrenheit" if cfg.WEATHER_UNIT == "F" else "celsius",
        "wind_speed_unit": "mph" if cfg.WEATHER_UNIT == "F" else "kmh"})
    cur, day = d["current"], d["daily"]
    desc = WMO.get(int(cur["weather_code"]), "unknown sky")
    u = cfg.WEATHER_UNIT
    return (f"{name} {float(cur['temperature_2m']):.0f}{u} {desc}, "
            f"H {float(day['temperature_2m_max'][0]):.0f} L {float(day['temperature_2m_min'][0]):.0f}")


def current(place=None):
    """Short weather text for `place` (default: config location), cached per place for
    WEATHER_CACHE_S. Raises PlaceNotFound, or OSError/RuntimeError on network failure."""
    if place and not PLACE_RE.match(place):
        raise PlaceNotFound(f"not a place name: {place[:40]!r}")
    key = (place or "").strip().lower()
    with _lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < cfg.WEATHER_CACHE_S:
            return hit[1]
    text = _fetch(place) if place else _fetch()
    with _lock:
        _cache[key] = (time.monotonic(), text)
    return text
