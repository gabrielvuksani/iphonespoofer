"""Places on the map, as (latitude, longitude)."""

import math

from errors import Problem

METRES_PER_DEGREE = 111320


def check_place(lat, lon):
    """The one check for every place that comes in, from the page, a file or an import."""
    try:
        if isinstance(lat, bool) or isinstance(lon, bool):  # Python counts them as 0 and 1
            raise ValueError
        lat, lon = float(lat), float(lon)
    except (TypeError, ValueError, OverflowError):
        raise Problem("A place needs a latitude and a longitude.") from None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise Problem("That is not on the map. Latitude goes from -90 to 90, longitude from -180 to 180.")
    return lat, lon


def check_points(points):
    """The same check for a list of {lat, lng}, as the page sends them."""
    try:
        return [check_place(p["lat"], p["lng"]) for p in points]
    except (TypeError, KeyError):
        raise Problem("A route needs a list of points.") from None


def check_above_zero(value, what):
    try:
        value = float(value)
    except (TypeError, ValueError, OverflowError):
        value = 0
    if not 0 < value < math.inf:
        raise Problem(f"Enter a {what} above zero.")
    return value


def distance(a, b):
    """Metres between two places."""
    p1, p2 = math.radians(a[0]), math.radians(b[0])
    dp = math.radians(b[0] - a[0])
    dl = math.radians(b[1] - a[1])
    h = min(1, math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2)  # rounding can go past one
    return 6371000 * 2 * math.atan2(math.sqrt(h), math.sqrt(1 - h))


def _wrap(lon):
    return lon if -180 <= lon <= 180 else (lon + 180) % 360 - 180


def between(a, b, fraction):
    """A place part of the way from a to b, the short way round the world."""
    lat = a[0] + (b[0] - a[0]) * fraction
    lon = a[1] + _wrap(b[1] - a[1]) * fraction
    return lat, _wrap(lon)


def offset(place, north, east):
    """A place some metres north and east of another."""
    lat, lon = place
    lat_change = north / METRES_PER_DEGREE
    lon_change = east / (METRES_PER_DEGREE * max(math.cos(math.radians(lat)), 0.01))
    return max(-90, min(90, lat + lat_change)), _wrap(lon + lon_change)


def circle(center, radius, points=36):
    """Points around a circle, ending where it began."""
    turns = [2 * math.pi * (n % points) / points for n in range(points + 1)]
    return [offset(center, radius * math.cos(a), radius * math.sin(a)) for a in turns]
