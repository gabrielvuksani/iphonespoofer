import json

import pytest

from location_service import LocationService, _write_json


@pytest.fixture
def service(phone, bridge):
    s = LocationService(phone, bridge)
    yield s
    s.stop_all()
    s._stop_keepalive()


def test_reconnecting_keeps_the_place(service, bridge):
    service.set_location(43.65, -79.38)
    new_phone = type(service.simulator)()
    service.attach(new_phone, bridge)
    assert new_phone.sent[0] == (43.65, -79.38)
    assert service.get_current() == {"lat": 43.65, "lon": -79.38}


def test_reset_stops_moving_the_phone(service, phone):
    service.set_location(43.65, -79.38)
    service.clear_location()
    count = len(phone.sent)
    assert phone.cleared == 1
    assert service.get_current() is None
    service._stop_keepalive()
    assert len(phone.sent) == count


def test_reads_names_from_a_gpx_file(service):
    gpx = """<gpx xmlns="http://www.topografix.com/GPX/1/1">
      <wpt lat="1.5" lon="2.5"><name>Cafe</name></wpt><wpt lat="3" lon="4"/></gpx>"""
    assert service.import_gpx(gpx)["waypoints"] == [
        {"lat": 1.5, "lng": 2.5, "name": "Cafe"},
        {"lat": 3.0, "lng": 4.0, "name": None},
    ]


def test_a_failed_save_keeps_the_old_file(tmp_path):
    path = tmp_path / "saved.json"
    _write_json(path, [{"name": "Home"}])
    with pytest.raises(TypeError):
        _write_json(path, [object()])
    assert json.loads(path.read_text()) == [{"name": "Home"}]
    assert [p.name for p in tmp_path.iterdir()] == ["saved.json"]


def test_saved_places_survive_a_restart(service):
    service.save_location("Home", 1, 2, "work")
    assert any(p["name"] == "Home" for p in LocationService(None, None).get_saved())
