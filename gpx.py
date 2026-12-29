"""Reading and writing GPX files."""

import xml.etree.ElementTree as ET

from errors import Problem
from geo import check_place

NAMESPACE = "http://www.topografix.com/GPX/1/1"


def read(data):
    """The points in a GPX file. A track is already a path. Route points and places are only stops along the way."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise Problem("That is not a GPX file.") from None

    # Files differ in GPX version, and some name none, so only the end of each tag counts.
    kinds = {"trkpt": [], "rtept": [], "wpt": []}
    for element in root.iter():
        kind = kinds.get(element.tag.rpartition("}")[2])
        if kind is not None:
            kind.append(element)
    tag = next((tag for tag, found in kinds.items() if found), None)
    if tag is None:
        raise Problem("That GPX file has no points in it.")

    waypoints = []
    for element in kinds[tag]:
        lat, lon = check_place(element.get("lat"), element.get("lon"))
        point = {"lat": lat, "lng": lon}
        if tag == "wpt":
            point["name"] = next((e.text for e in element if e.tag.rpartition("}")[2] == "name"), None)
        waypoints.append(point)
    return {"waypoints": waypoints, "track": tag == "trkpt"}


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
