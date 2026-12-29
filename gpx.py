"""Reading and writing GPX files."""

import xml.etree.ElementTree as ET

import geo
from errors import Problem

NAMESPACE = "http://www.topografix.com/GPX/1/1"
TINY_GAP = 50   # metres, as when a recorder is paused at a crossing


def _kind(element):
    """Files differ in GPX version, and some name none, so only the end of each tag counts."""
    return element.tag.rpartition("}")[2]


def read(data):
    """The points in a GPX file. A track is already a path. Route points and places are only stops along the way."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise Problem("That is not a GPX file.") from None

    kinds = {_kind(element) for element in root.iter()}
    tag = next((tag for tag in ("trkpt", "rtept", "wpt") if tag in kinds), None)
    if tag is None:
        raise Problem("That GPX file has no points in it.")

    parts = [[_point(e, tag) for e in parent if _kind(e) == tag] for parent in root.iter()]
    parts = [part for part in parts if part]
    if any(_metres(a[-1], b[0]) > TINY_GAP for a, b in zip(parts, parts[1:])):
        raise Problem(f"That GPX file has {len(parts)} separate parts, and the phone would have to cross the gaps between them. "
                      "Save one part as its own file and import that.")
    return {"waypoints": [point for part in parts for point in part], "track": tag == "trkpt"}


def _metres(a, b):
    return geo.distance((a["lat"], a["lng"]), (b["lat"], b["lng"]))


def _point(element, tag):
    lat, lon = geo.check_place(element.get("lat"), element.get("lon"))
    point = {"lat": lat, "lng": lon}
    if tag == "wpt":
        point["name"] = next((e.text for e in element if _kind(e) == "name"), None)
    return point


def write(points, name, track):
    """A GPX file: one place, stops to find a way between, or a track to follow exactly."""
    root = ET.Element("gpx", version="1.1", creator="iPhoneSpoofer", xmlns=NAMESPACE)
    if len(points) == 1:
        parent, tag = root, "wpt"
    elif track:
        outer = ET.SubElement(root, "trk")
        ET.SubElement(outer, "name").text = name
        parent, tag = ET.SubElement(outer, "trkseg"), "trkpt"
    else:
        parent, tag = ET.SubElement(root, "rte"), "rtept"
        ET.SubElement(parent, "name").text = name
    for lat, lon in points:
        ET.SubElement(parent, tag, lat=str(lat), lon=str(lon))
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)
