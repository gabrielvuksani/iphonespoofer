import pytest

import gpx
from errors import Problem

V11 = 'xmlns="http://www.topografix.com/GPX/1/1"'


def test_reads_names_from_a_gpx_file():
    text = f"""<gpx {V11}>
      <wpt lat="1.5" lon="2.5"><name>Cafe</name></wpt><wpt lat="3" lon="4"/></gpx>"""
    assert gpx.read(text.encode())["waypoints"] == [
        {"lat": 1.5, "lng": 2.5, "name": "Cafe"},
        {"lat": 3.0, "lng": 4.0, "name": None},
    ]


@pytest.mark.parametrize("space", [V11, 'xmlns="http://www.topografix.com/GPX/1/0"', ""])
@pytest.mark.parametrize("tag, track", [("trkpt", True), ("rtept", False), ("wpt", False)])
def test_reads_every_kind_of_point(space, tag, track):
    found = gpx.read(f'<gpx {space}><x><{tag} lat="1" lon="2"/><{tag} lat="3" lon="4"/></x></gpx>'.encode())
    assert [(p["lat"], p["lng"]) for p in found["waypoints"]] == [(1, 2), (3, 4)]
    assert found["track"] is track


@pytest.mark.parametrize("data", [b"", b"hello", b"<gpx/>", b'<gpx><wpt lat="91" lon="0"/></gpx>', b'<gpx><wpt lon="0"/></gpx>'])
def test_refuses_a_file_without_real_points(data):
    with pytest.raises(Problem):
        gpx.read(data)


@pytest.mark.parametrize("points, track", [([(1.5, 2.5), (3, 4)], True), ([(1.5, 2.5), (3, 4)], False), ([(1, 2)], False)])
def test_what_it_writes_it_can_read_back(points, track):
    found = gpx.read(gpx.write(points, "Caf\u00e9 walk", track))
    assert [(p["lat"], p["lng"]) for p in found["waypoints"]] == points
    assert found["track"] is track
