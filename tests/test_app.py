import contextlib
import json
import os
import re
import threading
import time
import types
import uuid
from datetime import datetime
from pathlib import Path

import pytest
import requests
from flask.testing import FlaskClient

import app
import geo
import gpx
import location_service
import main_app
import outside
import storage
import tunnel_service
from conftest import Phone
from errors import OtherPhone, StorageError, TunnelError

ROOT = Path(__file__).resolve().parent.parent
OWN = {"Host": "127.0.0.1:8080"}


class Page(FlaskClient):
    """Like the page, it says with everything it sends which phone it shows, and over which connection."""

    shows = None

    def post(self, address, json=None, **more):
        here = {"phone": self.shows, "connection": app.connection.location.status()["connection"]}
        if isinstance(json, dict) and not address.startswith("/api/schedules"):
            json = {**here, **json}
        elif json is None and not more:
            json = here
        return super().post(address, json=json, **more)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(app.app, "test_client_class", Page)
    return app.app.test_client()


@pytest.fixture
def connected(client, phone, bridge, monkeypatch):
    """The app with a stand-in phone attached."""
    location = location_service.LocationService()
    monkeypatch.setattr(app.connection, "location", location)
    monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: points)
    location.attach(phone, bridge, "mine")
    client.shows = "mine"
    yield client
    location.detach()


def run_schedules(now):
    app.run_schedules(storage.schedules.read(), now)


def tell_missed_schedules(last, now):
    app.tell_missed_schedules(storage.schedules.read(), last, now, "the computer was asleep")


# ── Only this app ──────────────────────────────────────────────

def test_the_app_can_use_its_own_server(client):
    assert client.get("/", headers=OWN).status_code == 200
    assert client.get("/api/history", headers={"Host": "localhost:8080", "Sec-Fetch-Site": "same-origin"}).status_code == 200


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"},
    {"Host": "evil.example:8080"},
    {"Host": "127.0.0.1.evil.example"},
    {**OWN, "Origin": "https://evil.example"},
    {**OWN, "Origin": "null"},
    {**OWN, "Sec-Fetch-Site": "cross-site"},
])
def test_other_websites_are_refused(client, headers):
    assert client.get("/api/history", headers=headers).status_code == 403
    assert client.post("/api/location/clear", headers=headers).status_code == 403


@pytest.mark.parametrize("path, headers, status", [
    ("/", OWN, 200), ("/static/js/app.js", OWN, 200), ("/api/status", OWN, 200), ("/nothing", OWN, 404), ("/", {"Host": "evil.example"}, 403),
    ("/api/search?q=", OWN, 200),
])
def test_no_other_website_can_show_the_app_in_its_own_page(client, path, headers, status):
    answer = client.get(path, headers=headers)
    assert answer.status_code == status and answer.headers["X-Frame-Options"] == "DENY"


def test_every_address_the_page_calls_exists():
    script = (ROOT / "static/js/app.js").read_text(encoding="utf-8")
    called = {path.rstrip("/") for path in re.findall(r'["`](/api/[^"`?$]*)', script)}
    rules = [re.sub(r"/<[^>]+>.*$", "", rule.rule) for rule in app.app.url_map.iter_rules()]
    assert len(called) > 15, "too few calls found, so this test is checking nothing"
    assert sorted(called - set(rules)) == []


def test_the_page_has_an_icon(client):
    page = client.get("/", headers=OWN).get_data(as_text=True)
    icon = client.get(re.search(r'<link rel="icon" href="([^"]+)"', page)[1], headers=OWN)
    assert icon.status_code == 200 and icon.mimetype == "image/svg+xml"


@pytest.mark.parametrize("name", ["app.py", "main_app.py", "start.sh", "start.bat"])
def test_the_page_opens_at_the_address_the_app_listens_on(name):
    """Another program can have localhost to itself, over IPv6."""
    assert "http://localhost" not in (ROOT / name).read_text(encoding="utf-8")


def test_nothing_is_loaded_from_another_site():
    page = (ROOT / "templates/index.html").read_text(encoding="utf-8") + (ROOT / "static/css/style.css").read_text(encoding="utf-8")
    assert re.findall(r'(?:src|href)="https?://[^"]+"|@import[^;]+', page) == []


# ── Without a phone ────────────────────────────────────────────

def test_saved_things_do_not_need_a_phone(client):
    saved = {
        "/api/saved": {"name": "Home", "lat": 1, "lon": 2},
        "/api/profiles": {"name": "Bike", "lat": 1, "lon": 2, "speed": 22, "route_mode": "loop"},
        "/api/schedules": {"name": "Work", "lat": 1, "lon": 2, "time": "08:00", "days": ["mon"], "phone": None},
        "/api/routes": {"name": "Park", "waypoints": [{"lat": 1, "lng": 2}, {"lat": 3, "lng": 4}], "speed": 9, "mode": "loop",
                        "distance_km": 1.5, "track": True},
    }
    for address, item in saved.items():
        assert client.post(address, json=item).status_code == 200, address
        listed = client.get(address).json
        assert [{k: i[k] for k in item} for i in listed] == [item], address
        assert client.delete(address, json=listed[0]).status_code == 200
        assert client.get(address).json == []


NAMES = ["Beach", "/Beach", "Beach/", "A//B", "A/B", ".", "..", "100% #1?", "caf\u00e9 \u6d77", "a\\b"]


@pytest.mark.parametrize("address, more", [("/api/saved", {}), ("/api/profiles", {"speed": 5, "route_mode": "once"})])
def test_any_name_can_be_deleted_and_only_that_one(client, address, more):
    for name in NAMES:
        assert client.post(address, json={"name": name, "lat": 1, "lon": 2, **more}).status_code == 200
    left = list(NAMES)
    for name in reversed(NAMES):
        row = next(item for item in client.get(address).json if item["name"] == name)
        assert client.delete(address, json=row).status_code == 200
        left.remove(name)
        assert [item["name"] for item in client.get(address).json] == left


@pytest.mark.parametrize("address, was, now", [
    ("/api/saved", {}, {}), ("/api/profiles", {"speed": 6, "route_mode": "once"}, {"speed": 40, "route_mode": "loop"}),
])
def test_only_the_item_that_the_row_shows_is_deleted(client, address, was, now):
    """Another window saved something else under that name."""
    client.post(address, json={"name": "Morning", "lat": 40.7, "lon": -74, **was})
    client.post(address, json={"name": "Evening", "lat": 1, "lon": 2, **was})
    old = client.get(address).json[0]
    client.post(address, json={"name": "Morning", "lat": 48.9, "lon": 2.3, **now})
    before = client.get(address).json
    refused = client.delete(address, json=old)
    assert refused.status_code == 410 and 'Another window changed "Morning"' in refused.json["error"]
    assert client.get(address).json == before
    assert client.delete(address, json=before[0]).status_code == 200
    assert [item["name"] for item in client.get(address).json] == ["Evening"]
    assert client.delete(address, json=before[0]).status_code == 200, "it is gone already, as asked"


OLD = {     # as the public version wrote them, numbered by the millisecond
    "/api/schedules": (storage.schedules, lambda name, n: {
        "id": "1760000000000", "name": name, "lat": 40.7 + n, "lon": -74, "time": f"0{n}:00", "days": ["mon"], "enabled": True}),
    "/api/routes": (storage.routes, lambda name, n: {
        "id": "1760000000000", "name": name, "waypoints": [{"lat": 1, "lng": n}, {"lat": 3.5, "lng": 4}], "speed": 5, "mode": "once",
        "distance_km": 1.5, "created": "2026-01-01T00:00:00"}),
}


@pytest.mark.parametrize("first", [0, 1])
@pytest.mark.parametrize("address", OLD)
def test_two_old_rows_with_one_number_are_deleted_one_by_one(client, address, first):
    saved, row = OLD[address]
    both = [row("Morning", 1), row("Evening", 2)]
    storage._write_json(saved.path, both)
    shown = client.get(address).json
    assert client.delete(address, json=shown[first]).status_code == 200
    assert saved.read() == [both[1 - first]], "the other one stays, as it was"
    assert client.delete(address, json=shown[first]).status_code == 200, "it is gone already, as asked"
    assert saved.read() == [both[1 - first]]
    assert client.delete(address, json=shown[1 - first]).status_code == 200 and saved.read() == []


@pytest.mark.parametrize("address", OLD)
def test_a_row_that_was_changed_since_is_not_deleted(client, address):
    saved, row = OLD[address]
    storage._write_json(saved.path, [row("Morning", 1)])
    shown = client.get(address).json[0]
    storage._write_json(saved.path, [row("Morning", 2)])
    refused = client.delete(address, json=shown)
    assert refused.status_code == 410 and 'Another window changed "Morning"' in refused.json["error"]
    assert saved.read() == [row("Morning", 2)]
    assert client.delete(address, json=client.get(address).json[0]).status_code == 200 and saved.read() == []


def test_a_profile_is_never_loaded_by_its_name(connected, phone):
    """By then the name can stand for another place than the row on the page."""
    connected.post("/api/profiles", json={"name": "Office", "lat": 1, "lon": 2, "speed": 5, "route_mode": "once"})
    assert connected.post("/api/profiles/load", json={"name": "Office"}).status_code == 404 and phone.sent == []


def test_the_category_of_a_place_saved_earlier_stays_in_the_file(client):
    storage.places.save({"name": "Home", "lat": 1, "lon": 2, "category": "work"})
    client.post("/api/saved", json={"name": "Gym", "lat": 3, "lon": 4})
    client.post("/api/saved", json={"name": "Home", "lat": 5, "lon": 6})
    assert storage.places.read() == [{"name": "Home", "lat": 5, "lon": 6, "category": "work"}, {"name": "Gym", "lat": 3, "lon": 4}]


@pytest.mark.parametrize("address, body", [
    ("/api/location/set", {"lat": 1, "lon": 2}), ("/api/location/clear", None), ("/api/joystick/move", {"direction": "n", "speed": 5}),
    ("/api/route/start", {"waypoints": [{"lat": 1, "lng": 2}, {"lat": 3, "lng": 4}], "speed": 5}),
    ("/api/wander/start", {"lat": 1, "lon": 2, "radius": 100, "speed": 5}),
])
def test_moving_the_phone_needs_one(client, address, body):
    answer = client.post(address, json=body)
    assert answer.status_code == 503 and "No iPhone" in answer.json["error"]


def test_a_damaged_file_is_reported_and_kept(client):
    Path(storage.places.path).write_text("[{", encoding="utf-8")
    assert client.get("/api/saved").status_code == 500
    answer = client.post("/api/saved", json={"name": "Home", "lat": 1, "lon": 2})
    assert answer.status_code == 500 and "Nothing was changed" in answer.json["error"]
    assert Path(storage.places.path).read_text(encoding="utf-8") == "[{"


# ── What comes in is checked ───────────────────────────────────

BAD = [(91, 0), (0, 181), ("nan", 0), (0, "inf"), (None, 0), ("x", 0), (True, 0), (0, False)]


@pytest.mark.parametrize("lat, lon", BAD)
def test_every_way_in_refuses_a_wrong_place(connected, phone, lat, lon):
    point = {"lat": lat, "lng": lon}
    for address, body in {
        "/api/location/set": {"lat": lat, "lon": lon},
        "/api/wander/start": {"lat": lat, "lon": lon, "radius": 100, "speed": 5},
        "/api/route/circular": {"lat": lat, "lon": lon, "radius": 100},
        "/api/route/start": {"waypoints": [{"lat": 0, "lng": 0}, point], "speed": 5},
        "/api/saved": {"name": "x", "lat": lat, "lon": lon},
        "/api/profiles": {"name": "x", "lat": lat, "lon": lon, "speed": 5, "route_mode": "once"},
        "/api/schedules": {"name": "x", "lat": lat, "lon": lon, "time": "08:00", "days": ["mon"], "phone": None},
        "/api/routes": {"name": "x", "waypoints": [{"lat": 0, "lng": 0}, point], "speed": 5, "mode": "once"},
        "/api/gpx/export": {"waypoints": [point]},
    }.items():
        assert connected.post(address, json=body).status_code == 400, address
    assert phone.sent == []
    assert not any(Path(storage.DATA_DIR).iterdir())


def test_a_wrong_place_saved_earlier_never_reaches_the_phone(connected, phone):
    storage.schedules.save({"id": "1", "name": "Old", "lat": 91, "lon": 0, "time": "08:00", "days": ["mon"]})
    run_schedules(datetime(2026, 12, 28, 8, 0))
    assert phone.sent == []
    assert "Old" in connected.get("/api/status").json["notices"][-1]["text"]


@pytest.mark.parametrize("body", [[1], "text", None, {"name": 5}, {"waypoints": 7}])
def test_nonsense_gets_an_answer_and_not_a_crash(connected, body):
    for address in ("/api/location/set", "/api/saved", "/api/routes", "/api/route/start", "/api/profiles", "/api/schedules"):
        assert connected.post(address, json=body).status_code == 400


# ── Setting a place and its history ────────────────────────────

def test_setting_a_place_is_remembered_and_can_be_cleared(connected):
    for lat in (1, 2, 3):
        assert connected.post("/api/location/set", json={"lat": lat, "lon": 0}).status_code == 200
    assert [h["lat"] for h in connected.get("/api/history").json] == [3, 2, 1]
    assert connected.delete("/api/history").status_code == 200
    assert connected.get("/api/history").json == []
    assert not Path(storage.history.path).exists()


def test_a_full_disk_does_not_make_a_good_warp_look_failed(connected, phone, monkeypatch):
    def full(*args):
        raise OSError("no space left")

    monkeypatch.setattr(storage, "_write_json", full)
    answer = connected.post("/api/location/set", json={"lat": 1, "lon": 2})
    assert answer.status_code == 200 and "Recent" in answer.json["warning"]
    assert phone.sent[0] == (1, 2)


def test_a_reset_the_phone_refused_is_an_error(connected, phone):
    connected.post("/api/location/set", json={"lat": 1, "lon": 2})
    phone.broken = True
    answer = connected.post("/api/location/clear")
    assert answer.status_code == 502 and "did not answer" in answer.json["error"]
    assert connected.get("/api/status").json["location"] == {"lat": 1, "lon": 2}


def test_undo(connected):
    connected.post("/api/location/set", json={"lat": 1, "lon": 2})
    connected.post("/api/location/set", json={"lat": 3, "lon": 4})
    assert connected.post("/api/location/undo", json={"lat": 3, "lon": 4}).status_code == 410, "that is not where it goes back to"
    assert connected.post("/api/location/undo", json={"lat": 1, "lon": 2}).status_code == 200
    state = connected.get("/api/status").json
    assert state["location"] == {"lat": 1, "lon": 2} and state["undo"] is None
    nothing = connected.post("/api/location/undo", json={"lat": 1, "lon": 2})
    assert nothing.status_code == 400 and nothing.json["error"] == "There is nothing to undo."


# ── Profiles, schedules and routes ─────────────────────────────

def test_a_profile_can_hold_only_settings(client):
    fast = {"name": "Fast", "lat": None, "lon": None, "speed": 40, "route_mode": "once"}
    assert client.post("/api/profiles", json=fast).status_code == 200
    assert {key: client.get("/api/profiles").json[0][key] for key in fast} == fast


@pytest.mark.parametrize("days", [[], None, "mon", ["someday"]])
def test_a_schedule_needs_a_day(client, days):
    answer = client.post("/api/schedules", json={"name": "x", "lat": 1, "lon": 2, "time": "08:00", "days": days, "phone": None})
    assert answer.status_code == 400 and answer.json["error"] == "Pick a day."


@pytest.mark.parametrize("time_text", ["", None, "25:00", "8"])
def test_a_schedule_needs_a_time(client, time_text):
    assert client.post("/api/schedules", json={"name": "x", "lat": 1, "lon": 2, "time": time_text, "days": ["mon"], "phone": None}).status_code == 400


def test_a_schedule_runs_only_on_its_day_and_ends_a_route(connected, phone):
    connected.post("/api/schedules", json={**AT_8, "phone": None})
    connected.post("/api/route/start", json={"waypoints": [{"lat": 1, "lng": 1}, {"lat": 2, "lng": 1}], "speed": 5})
    monday, tuesday = datetime(2026, 12, 28, 8, 0), datetime(2026, 12, 29, 8, 0)
    run_schedules(tuesday)
    run_schedules(monday.replace(hour=9))
    assert connected.get("/api/status").json["moving"] == "route"
    run_schedules(monday)
    state = connected.get("/api/status").json
    assert state["moving"] is None and state["location"] == {"lat": 10, "lon": 20}


MONDAY_8 = datetime(2026, 12, 28, 8, 0)
AT_8 = {"name": "Work", "lat": 10, "lon": 20, "time": "08:00", "days": ["mon"]}      # and a phone


@pytest.fixture
def in_use(connected, monkeypatch):
    """Says which phone is connected, and connects another stand-in when told."""
    def use(udid, phone=None):
        connected.shows = udid
        if phone:
            app.connection.location.attach(phone, app.connection.devices.bridge, udid)

    use("mine")
    return use


def notices(client):
    return [n["text"] for n in client.get("/api/status").json["notices"]]


MOVES = {
    "/api/location/set": {"lat": 1, "lon": 2}, "/api/location/undo": {"lat": 1, "lon": 2}, "/api/location/clear": {},
    "/api/joystick/move": {"direction": "n", "speed": 5, "press": "1"}, "/api/route/resume": {}, "/api/route/pause": {},
    "/api/route/start": {"waypoints": [{"lat": 1, "lng": 2}, {"lat": 3, "lng": 4}], "speed": 5},
    "/api/wander/start": {"lat": 1, "lon": 2, "radius": 100, "speed": 5},
    "/api/route/stop": {}, "/api/wander/stop": {}, "/api/joystick/stop": {"press": "1"},
}


@pytest.mark.parametrize("address", MOVES)
@pytest.mark.parametrize("shown", ["yours", None, 7])
def test_whatever_moves_a_phone_names_the_one_on_the_page(connected, phone, address, shown):
    """Another page can have switched phones, or one was connected since."""
    said = connected.post(address, json={**MOVES[address], "phone": shown})
    assert said.status_code == 412 and "nothing was changed" in said.json["error"]
    assert phone.sent == [] and phone.cleared == 0
    assert connected.get("/api/history").json == []


def test_a_schedule_only_moves_the_phone_it_was_made_for(connected, phone, in_use):
    connected.post("/api/schedules", json={**AT_8, "phone": "mine"})
    assert connected.get("/api/schedules").json[0]["phone"] == "mine"
    yours = Phone()
    in_use("yours", yours)
    connected.post("/api/location/set", json={"lat": 1, "lon": 1})
    connected.post("/api/route/start", json={"waypoints": [{"lat": 1, "lng": 1}, {"lat": 2, "lng": 1}], "speed": 5})
    run_schedules(MONDAY_8)
    assert (10, 20) not in yours.sent
    assert connected.get("/api/status").json["moving"] == "route", "the other phone goes on with what it was doing"
    assert notices(connected) == ['The schedule "Work" did not run, because another iPhone was in use.']
    in_use("mine", phone)
    run_schedules(MONDAY_8)
    assert phone.sent[0] == (10, 20)


def test_a_schedule_is_for_the_phone_its_form_showed(connected, in_use):
    """Whichever one is connected by the time it is saved."""
    in_use("yours", Phone())
    connected.post("/api/schedules", json={**AT_8, "phone": "mine"})
    connected.post("/api/schedules", json={**AT_8, "phone": None})
    assert [s["phone"] for s in connected.get("/api/schedules").json] == ["mine", None]
    assert connected.post("/api/schedules", json={**AT_8, "phone": 7}).status_code == 400
    assert connected.post("/api/schedules", json=AT_8).status_code == 400, "it has to be said, also when it is any iPhone"


def test_a_phone_switched_at_the_last_moment_is_not_moved(connected, in_use, monkeypatch):
    """The phone is switched between the first look and the move."""
    location, yours = app.connection.location, Phone()
    real = location._arrive

    def switch_first(*about):
        monkeypatch.setattr(location, "_arrive", real)
        move = real(*about)
        in_use("yours", yours)
        return move

    monkeypatch.setattr(location, "_arrive", switch_first)
    with pytest.raises(OtherPhone):
        location.set_location(10, 20, phone="mine")
    assert yours.sent == []


def test_a_schedule_whose_connection_ends_first_says_so(connected, in_use, monkeypatch):
    """It is for any iPhone, but its time came for the one that was there."""
    connected.post("/api/schedules", json={**AT_8, "phone": None})
    location, yours = app.connection.location, Phone()
    real = location._arrive

    def switch_first(*about, **more):
        move = real(*about, **more)
        location.detach(on_purpose=True)
        in_use("yours", yours)
        return move

    monkeypatch.setattr(location, "_arrive", switch_first)
    run_schedules(MONDAY_8)
    assert yours.sent == [] and len(notices(connected)) == 1
    assert notices(connected)[0].startswith('The schedule "Work" did not run. The connection to the iPhone was not the same any more')


@pytest.mark.parametrize("made_for", [None, "mine", "yours"])
@pytest.mark.parametrize("connecting", [False, True])
def test_a_schedule_without_an_iphone_says_how_it_was(connected, connecting, made_for):
    """The message stays until someone closes it. By then the app can be connecting, or be connected. And with none there,
    no other one was in use, whichever was there last."""
    connected.post("/api/schedules", json={**AT_8, "phone": made_for})
    location = app.connection.location
    location.link.looked(False, False)
    location.detach()
    with location.link.attempt() if connecting else contextlib.nullcontext():
        run_schedules(MONDAY_8)
    assert notices(connected) == ['The schedule "Work" did not run, because no iPhone was connected.']


@pytest.mark.parametrize("made", ["for any iPhone", "by an older version"])
def test_a_schedule_without_a_phone_follows_the_one_in_use(connected, in_use, made):
    if made == "by an older version":
        storage.schedules.save({"id": "1760000000000", **AT_8})
    else:
        connected.post("/api/schedules", json={**AT_8, "phone": None})
    yours = Phone()
    in_use("yours", yours)
    watch = app.ScheduleWatch()
    watch.check(at(8, 0))
    assert yours.sent[0] == (10, 20) and notices(connected) == []


@pytest.mark.parametrize("made", [uuid.uuid4().hex, "1", 1760000000000, None], ids=["by this version", "short", "a number", "none"])
def test_a_schedule_that_lost_its_phone_moves_none(connected, phone, made):
    """Only the public version wrote rows without one. In any other it is damage, and could have been for another iPhone."""
    storage.schedules.save({"id": made, **AT_8})
    assert connected.get("/api/schedules").json[0]["damaged"]
    app.ScheduleWatch().check(at(8, 0))
    assert phone.sent == [] and "is damaged, so it does not run" in notices(connected)[0]


def test_two_schedules_that_do_not_run_are_both_told(connected, in_use):
    for name in ("Work", "Gym"):
        connected.post("/api/schedules", json={**AT_8, "name": name, "phone": "mine"})
    in_use("yours", Phone())
    run_schedules(MONDAY_8)
    assert len(notices(connected)) == 2


@pytest.mark.parametrize("last, now, missed", [
    ((28, 7, 59), (28, 8, 0), []),                          # nothing slept
    ((28, 7, 59), (28, 8, 1), ["Work"]),
    ((28, 7, 0), (28, 12, 0), ["Work", "Lunch"]),
    ((28, 8, 0), (28, 9, 0), []),                           # it ran before the computer slept
    ((27, 22, 0), (28, 8, 0), []),                          # it woke just in time
    ((27, 22, 0), (29, 9, 0), ["Work", "Lunch"]),           # once each, however long it slept
    ((28, 12, 0), (30, 9, 0), []),                          # another day
    ((28, 9, 0), (28, 8, 0), []),                           # the clock was set back
])
def test_a_schedule_missed_while_asleep_is_told_and_does_not_run_late(connected, phone, last, now, missed):
    for name, at in (("Work", "08:00"), ("Lunch", "11:30")):
        connected.post("/api/schedules", json={**AT_8, "name": name, "time": at, "phone": None})
    storage.schedules.save({"id": "off", **AT_8, "name": "Off", "enabled": False})
    tell_missed_schedules(datetime(2026, 12, *last), datetime(2026, 12, *now))
    said = notices(connected)
    assert len(said) == (1 if missed else 0) and all(f'"{name}"' in said[0] for name in missed)
    assert phone.sent == []


@pytest.fixture
def watch(connected, monkeypatch):
    """The schedules at work, for a phone that is walking a route. The file can be locked by another program."""
    storage.schedules.save({"id": "1", **AT_8, "phone": "mine"})
    storage.schedules.save({"id": "2", **AT_8, "name": "Lunch", "time": "12:00", "phone": "mine"})
    real, watch = storage.SavedList.read, app.ScheduleWatch()
    watch.reads, watch.locked = 0, False

    def read(saved):
        if saved is storage.schedules:
            watch.reads += 1
            if watch.locked:
                raise StorageError("Could not read your saved schedules. Nothing was changed.")
        return real(saved)

    monkeypatch.setattr(storage.SavedList, "read", read)
    return watch


def at(hour, minute):
    return datetime(2026, 12, 28, hour, minute)


def test_the_schedules_are_read_once_a_minute(watch, phone):
    watch.check(at(7, 59))
    watch.check(at(7, 59))
    assert watch.reads == 1 and phone.sent == []
    watch.check(at(8, 0))
    watch.check(at(8, 0))
    assert watch.reads == 2 and phone.sent.count((10, 20)) == 1


def test_schedules_that_cannot_be_read_say_so_once_and_name_what_was_missed(watch, connected, phone):
    watch.check(at(7, 59))
    watch.locked = True
    for minute in range(3):
        watch.check(at(8, minute))
        watch.check(at(8, minute))
    said = connected.get("/api/status").json["notices"]
    assert len(said) == 1 and "so none of them could run" in said[0]["text"]
    connected.delete(f"/api/notices/{said[0]['id']}")
    watch.check(at(8, 3))
    assert notices(connected) == [], "read and closed, and it is still the same trouble"
    watch.locked = False
    watch.check(at(8, 4))
    assert phone.sent == [], "nothing runs late"
    assert notices(connected) == ['Missed while your schedules could not be read: "Work" (08:00).']
    watch.locked = True
    watch.check(at(9, 0))
    assert len(notices(connected)) == 2, "this is another time"


def test_a_file_that_can_be_read_again_within_the_minute_runs_on_time(watch, connected, phone):
    watch.check(at(7, 59))
    watch.locked = True
    watch.check(at(8, 0))
    watch.locked = False
    watch.check(at(8, 0))
    assert phone.sent[0] == (10, 20)


def test_schedules_that_cannot_be_read_from_the_start(watch, connected, phone):
    watch.locked = True
    watch.check(at(8, 0))
    watch.locked = False
    watch.check(at(8, 2))
    assert '"Work" (08:00)' in notices(connected)[-1]


DAMAGE = {
    "days": [1, "monday", None, ["mon", 5], ["someday"], {"mon": 1}], "time": [None, 800, "8:00", "25:00", ""],
    "lat": [None, "north", 91, False], "lon": [[], 181, True], "phone": [7, ["mine"], {}, float("nan")], "name": [None, 5], "enabled": ["no", 0],
}


@pytest.mark.parametrize("key, value", [(key, value) for key, values in DAMAGE.items() for value in values])
def test_one_damaged_schedule_does_not_stop_the_others(connected, phone, key, value):
    storage.schedules.save({"id": "1", **AT_8, "name": "Broken", "lat": 1, "phone": "mine", key: value})
    storage.schedules.save({"id": "2", **AT_8, "phone": "mine"})
    watch = app.ScheduleWatch()
    watch.check(at(7, 59))
    said = connected.get("/api/status").json["notices"]
    assert len(said) == 1 and "is damaged, so it does not run" in said[0]["text"]
    assert f'The schedule "{"Broken" if key != "name" else value or "No name"}"' in said[0]["text"]
    connected.delete(f"/api/notices/{said[0]['id']}")
    watch.check(at(8, 0))
    assert phone.sent[0] == (10, 20) and not any(lat == 1 for lat, _ in phone.sent), "the damaged one goes nowhere"
    watch.check(at(8, 1))
    assert notices(connected) == [], "it was named, read and closed"
    shown = connected.get("/api/schedules").json
    assert [s["damaged"] for s in shown] == [True, False]
    assert connected.delete("/api/schedules", json=shown[0]).status_code == 200 and connected.get("/api/schedules").json == shown[1:]


@pytest.mark.parametrize("row", [{"id": 5}, {}, {"id": None, "days": 1}])
def test_any_row_in_the_schedules_can_be_deleted(client, row):
    Path(storage.schedules.path).write_text(json.dumps([{**AT_8, "id": "1"}, {**AT_8, **row}]), encoding="utf-8")
    assert client.delete("/api/schedules", json=client.get("/api/schedules").json[1]).status_code == 200
    assert [s["id"] for s in client.get("/api/schedules").json] == ["1"]


def test_a_schedule_that_was_repaired_runs_and_is_named_again_when_it_breaks_again(connected, phone):
    watch = app.ScheduleWatch()
    for minute, days in ((57, 1), (58, ["mon"]), (59, 1)):
        storage.schedules.save({"id": "1", **AT_8, "phone": "mine", "days": days})
        watch.check(at(7, minute))
        for said in connected.get("/api/status").json["notices"]:
            assert days == 1
            connected.delete(f"/api/notices/{said['id']}")
    storage.schedules.save({"id": "1", **AT_8, "days": ["mon"]})
    watch.check(at(8, 0))
    assert phone.sent[0] == (10, 20) and notices(connected) == []


def test_a_schedule_from_an_older_version_is_not_damaged(connected):
    storage.schedules.save({"id": "1767000000000", "name": "Old", "lat": 1.0, "lon": 2, "time": "08:00", "days": list(app.DAYS), "enabled": True})
    storage.schedules.save({"id": "1767000000001", **AT_8})
    assert [s["damaged"] for s in connected.get("/api/schedules").json] == [False, False]


def test_nothing_ends_the_schedules(connected, monkeypatch):
    """Whatever goes wrong in one minute, the next one is looked at too, and it is said."""
    class Enough(BaseException):
        pass

    checked = []

    def check(watch, now):
        checked.append(now)
        raise RuntimeError("nobody thought of this")

    def sleep(seconds):
        if len(checked) == 3:
            raise Enough

    monkeypatch.setattr(app.ScheduleWatch, "check", check)
    monkeypatch.setattr(app, "time", types.SimpleNamespace(sleep=sleep))
    with pytest.raises(Enough):
        app._schedule_loop()
    assert len(checked) == 3 and len(notices(connected)) == 1 and "schedules" in notices(connected)[0]


def test_a_schedule_that_ends_a_movement_says_so(connected, phone):
    """Someone may come back to a phone that is not where they left it."""
    storage.schedules.save({"id": "1", **AT_8, "phone": "mine"})
    run_schedules(MONDAY_8)
    assert notices(connected) == [], "nothing was going on"
    connected.post("/api/route/start", json={"waypoints": [{"lat": 1, "lng": 1}, {"lat": 2, "lng": 1}], "speed": 5})
    run_schedules(MONDAY_8)
    assert notices(connected) == ['The schedule "Work" ran, so the route stopped.']


# ── Messages about what happened by itself ─────────────────────

def test_a_message_stays_until_it_is_closed(connected):
    location = app.connection.location
    for n in range(8):
        location.report(f"Number {n}")
    location.report("Number 3")
    assert notices(connected) == [f"Number {n}" for n in range(8)], "none is pushed out, and none is there twice"
    shown = connected.get("/api/status").json["notices"]
    assert connected.delete(f"/api/notices/{shown[6]['id']}").status_code == 200
    assert notices(connected) == [f"Number {n}" for n in range(8) if n != 6], "the earlier ones stay"
    assert connected.delete(f"/api/notices/{shown[6]['id']}").status_code == 200
    location.report("Number 6")
    assert notices(connected)[-1] == "Number 6", "after it was closed it can happen again"


def test_a_schedule_switched_off_earlier_stays_off(connected, phone):
    storage.schedules.save({"id": "1", "name": "Off", "lat": 1, "lon": 2, "time": "08:00", "days": ["mon"], "enabled": False})
    run_schedules(datetime(2026, 12, 28, 8, 0))
    assert phone.sent == []


def test_a_running_route_can_be_asked_for(connected):
    assert connected.get("/api/route").status_code == 400
    started = connected.post("/api/route/start", json={"waypoints": [{"lat": 1, "lng": 1}, {"lat": 2, "lng": 1}], "speed": 5}).json
    assert connected.get("/api/route").json == started
    assert connected.get("/api/status").json["route"]["id"] == started["id"]


def test_a_circle_is_walked_as_it_is_drawn(connected, monkeypatch):
    monkeypatch.setattr(location_service, "find_roads", lambda points, called_off: pytest.fail("a circle needs no roads"))
    circle = connected.post("/api/route/circular", json={"lat": 40, "lon": -74, "radius": 200}).json
    started = connected.post("/api/route/start", json={**circle, "speed": 5}).json
    assert started["distance_km"] == pytest.approx(1.25, abs=0.01)


@pytest.mark.parametrize("distance", [None, 0, "far"])
def test_a_route_that_was_not_measured_has_no_distance(client, distance):
    client.post("/api/routes", json={"name": "Park", "waypoints": [{"lat": 1, "lng": 2}, {"lat": 3, "lng": 4}], "speed": 9,
                                     "mode": "loop", "distance_km": distance})
    assert client.get("/api/routes").json[0]["distance_km"] is None


def test_a_circle_needs_no_phone_and_a_real_radius(client):
    points = client.post("/api/route/circular", json={"lat": 40, "lon": -74, "radius": 200}).json["waypoints"]
    assert points[0] == points[-1]
    assert all(195 < geo.distance((40, -74), (p["lat"], p["lng"])) < 205 for p in points)
    assert client.post("/api/route/circular", json={"lat": 40, "lon": -74, "radius": 0}).status_code == 400


# ── GPX ────────────────────────────────────────────────────────

POINTS = [{"lat": 1, "lng": 2}, {"lat": 3, "lng": 4}]


def test_export_in_a_browser_sends_the_file(client):
    answer = client.post("/api/gpx/export", json={"waypoints": POINTS, "track": True})
    assert answer.mimetype == "application/gpx+xml"
    assert gpx.read(answer.data)["waypoints"] == POINTS
    assert client.post("/api/gpx/import", data=answer.data).json["track"]
    assert client.post("/api/gpx/export", json={"waypoints": []}).status_code == 400


class Hooks(list):
    def __iadd__(self, hook):
        self.append(hook)
        return self


class Window:
    def __init__(self, chosen):
        self.chosen = chosen

    def create_file_dialog(self, kind, save_filename):
        return self.chosen


@pytest.mark.parametrize("wrap", [str, lambda path: (str(path),)], ids=["mac", "windows"])
def test_export_in_the_window_really_saves(client, tmp_path, monkeypatch, wrap):
    target = tmp_path / "my route.gpx"
    monkeypatch.setattr(app, "save_file", lambda name, content: main_app.save_file(Window(wrap(target)), name, content))
    assert client.post("/api/gpx/export", json={"waypoints": POINTS}).json == {"saved": True}
    assert gpx.read(target.read_bytes())["waypoints"] == POINTS


@pytest.mark.skipif(tunnel_service.IS_WINDOWS, reason="Windows has no such rights")
@pytest.mark.parametrize("before, umask, after", [
    (None, 0o022, 0o644), (None, 0o027, 0o640), (None, 0o077, 0o600),       # a new file gets the usual rights here
    (0o600, 0o022, 0o600), (0o640, 0o077, 0o640), (0o664, 0o022, 0o664),    # one that is there keeps its own
])
def test_an_export_leaves_the_rights_of_a_file_alone(client, tmp_path, monkeypatch, before, umask, after):
    target, seen, real = tmp_path / "route.gpx", [], os.fdopen
    if before is not None:
        target.write_text("old", encoding="utf-8")
        target.chmod(before)

    def watched(fd, *args, **kwargs):
        seen.append(os.fstat(fd).st_mode & 0o777)
        return real(fd, *args, **kwargs)

    monkeypatch.setattr(os, "fdopen", watched)
    monkeypatch.setattr(app, "save_file", lambda name, content: main_app.save_file(Window(str(target)), name, content))
    usual = os.umask(umask)
    try:
        assert client.post("/api/gpx/export", json={"waypoints": POINTS}).json == {"saved": True}
    finally:
        os.umask(usual)
    assert target.stat().st_mode & 0o777 == after
    assert seen[0] & ~after == 0, "not even for a moment open to more people"


def test_a_failed_export_leaves_the_old_file_alone(client, tmp_path, monkeypatch):
    target = tmp_path / "route.gpx"
    target.write_text("the route from last week", encoding="utf-8")
    monkeypatch.setattr(app, "save_file", lambda name, content: main_app.save_file(Window(str(target)), name, content))
    real = os.fdopen

    def full(*args, **kwargs):
        file = real(*args, **kwargs)
        file.write = lambda content: (_ for _ in ()).throw(OSError("no space left"))
        return file

    monkeypatch.setattr(os, "fdopen", full)
    assert client.post("/api/gpx/export", json={"waypoints": POINTS}).status_code == 500
    assert target.read_text(encoding="utf-8") == "the route from last week"
    assert [f.name for f in tmp_path.iterdir()] == ["route.gpx"]


def test_a_cancelled_or_failed_export_is_not_called_saved(client, tmp_path, monkeypatch):
    monkeypatch.setattr(app, "save_file", lambda name, content: main_app.save_file(Window(None), name, content))
    assert client.post("/api/gpx/export", json={"waypoints": POINTS}).json == {"saved": False}
    missing = str(tmp_path / "gone" / "route.gpx")
    monkeypatch.setattr(app, "save_file", lambda name, content: main_app.save_file(Window(missing), name, content))
    assert client.post("/api/gpx/export", json={"waypoints": POINTS}).status_code == 500


# ── Search ─────────────────────────────────────────────────────

def answer(data, status=200):
    """What a service sends back. Text stands for a page that is not data."""
    reply = requests.Response()
    reply.status_code = status
    reply._content = (data if isinstance(data, str) else json.dumps(data)).encode()
    return reply


def found(lat, lon, **properties):
    return {"properties": properties, "geometry": {"coordinates": [lon, lat]}}


PARIS = {"features": [found(48.85, 2.35, name="Paris", country="France")]}


@pytest.fixture
def web(monkeypatch):
    """Stands in for every service. The least time between two questions is shorter here."""
    seen = types.SimpleNamespace(reply=answer(PARIS), asked=[])

    def get(url, params=None, headers=None, timeout=None):
        seen.asked.append((url.split("/")[2], (headers or {}).get("User-Agent"), params, time.monotonic()))
        if isinstance(seen.reply, Exception):
            raise seen.reply
        return seen.reply

    monkeypatch.setattr(outside.http_requests, "get", get)
    for service in (outside.photon, outside.osrm):
        monkeypatch.setattr(service, "_free", 0)
        monkeypatch.setattr(service, "_gap", 0.1)
    return seen


def test_search_asks_photon_and_gives_its_name(client, web):
    assert client.get("/api/search?q=paris").json == [{"display_name": "Paris, France", "lat": 48.85, "lon": 2.35}]
    web.reply = answer({"features": []})
    assert client.get("/api/search?q=nowhere").json == []
    assert [(host, name) for host, name, _, _ in web.asked] == [("photon.komoot.io", "iPhoneSpoofer")] * 2
    assert [asked["lang"] for _, _, asked, _ in web.asked] == ["en", "en"], "the app is in English"


def search(client, web, *features):
    web.reply = answer({"features": list(features)})
    return [row["display_name"] for row in client.get("/api/search?q=x").json]


def test_an_address_is_found_by_its_number_and_street(client, web):
    where = {"city": "Cambridge", "state": "Massachusetts", "country": "United States"}
    assert search(client, web,
                  found(42.3626, -71.0935, housenumber="123", street="Main Street", **where),
                  found(42.3627, -71.0936, name="Corner Shop", housenumber="125", street="Main Street", **where),
                  found(42.3628, -71.0937, name="Town Hall", street="Main Street", **where),
                  found(42.3629, -71.0938, street="Main Street", **where),
                  found(42.3700, -71.1000, **where)) == [
        "123 Main Street, Cambridge, Massachusetts, United States",
        "Corner Shop, 125 Main Street, Cambridge, Massachusetts, United States",
        "Town Hall, Main Street, Cambridge, Massachusetts, United States",
        "Main Street, Cambridge, Massachusetts, United States",
    ], "one without a name, a number or a street says nothing"


def test_an_address_never_disappears_behind_a_place_next_to_it(client, web):
    paris = {"city": "Paris", "country": "France"}
    assert search(client, web,
                  found(48.85560, 2.35850, name="Le Rivoli", housenumber="12", street="Rue de Rivoli", **paris),
                  found(48.85561, 2.35851, housenumber="12", street="Rue de Rivoli", **paris),
                  found(48.85570, 2.35840, housenumber="14", street="Rue de Rivoli", **paris),
                  found(48.85560, 2.35850, name="Hotel", **paris)) == [
        "Le Rivoli, 12 Rue de Rivoli, Paris, France", "12 Rue de Rivoli, Paris, France",
        "14 Rue de Rivoli, Paris, France", "Hotel, Paris, France"]


def test_a_street_without_a_town_names_its_county(client, web):
    texas = {"name": "Firenze Drive", "state": "Texas", "country": "United States"}
    assert search(client, web,
                  found(29.9, -95.5, county="Harris", **texas), found(30.3, -97.8, county="Travis", **texas),
                  found(32.8, -96.8, county="Dallas County", city="Dallas", **texas)) == [
        "Firenze Drive, Harris, Texas, United States", "Firenze Drive, Travis, Texas, United States",
        "Firenze Drive, Dallas, Texas, United States"]


def test_the_same_place_is_listed_once(client, web):
    tower = {"name": "Eiffel Tower", "city": "Paris"}
    assert search(client, web,
                  found(48.8583, 2.2945, **tower), found(48.8584, 2.2946, **tower, street="Avenue Gustave Eiffel"),
                  found(48.8590, 2.3300, **tower),      # the same words, however far away
                  found(36.2900, -88.3000, name="Eiffel Tower", city="Paris", state="Tennessee")) == [
        "Eiffel Tower, Paris", "Eiffel Tower, Paris, Tennessee"]


@pytest.mark.parametrize("reply, says", [
    (requests.ConnectionError(), "internet connection"),
    (requests.Timeout(), "internet connection"),
    (answer({"message": "too many requests"}, 429), "Wait a minute"),
    (answer({"limit": [{"message": "TYPE_CONVERSION_FAILED"}]}, 400), "Wait a minute"),
    (answer("<h1>Bad gateway</h1>", 502), "Wait a minute"),
    (answer([], 200), "Wait a minute"),
])
def test_a_search_that_did_not_work_is_not_an_empty_one(client, web, reply, says):
    web.reply = reply
    said = client.get("/api/search?q=paris")
    assert said.status_code == 502 and says in said.json["error"]


def test_a_service_is_not_asked_too_often(client, web):
    began = time.monotonic()
    side_by_side = [threading.Thread(target=outside.photon.ask) for _ in range(4)]
    for each in side_by_side:
        each.start()
    for each in side_by_side:
        each.join(5)
    for _ in range(3):
        client.get("/api/search?q=paris")
    times = [at for _, _, _, at in web.asked]
    # A busy computer may note one late, but never before its turn.
    assert len(times) == 7 and all(at - began > n * 0.1 - 0.001 for n, at in enumerate(times))


def test_the_services_get_the_time_their_rules_ask_for():
    assert outside.osrm._gap >= 1 and outside.photon._gap >= 0.3


@pytest.mark.parametrize("answers, expected", [
    ([{"loc": "10.5,20.5"}], (10.5, 20.5)),
    ([{"loc": None}, {"latitude": 1, "longitude": 2}], (1, 2)),
    ([[], {"success": False}], (40.7128, -74.006)),
])
def test_the_map_opens_somewhere_real(client, monkeypatch, answers, expected):
    left = iter(answers)
    monkeypatch.setattr(outside.http_requests, "get", lambda url, **kw: answer(next(left)))
    place = client.get("/api/default-location").json
    assert (place["lat"], place["lon"]) == expected


# ── Starting and quitting ──────────────────────────────────────

@pytest.fixture
def free_port(monkeypatch):
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setattr(app, "PORT", port)
    return port


def test_a_busy_port_is_noticed(free_port):
    server = app.open_server()
    assert server is not None
    assert app.open_server() is None
    server.server_close()


@pytest.fixture
def window(monkeypatch):
    """Records what the window would show, and closes it when told."""
    import webview

    seen = types.SimpleNamespace(opened=[], started=[], closed=0, during=lambda: None)

    def start(**kwargs):
        seen.started.append(kwargs)
        seen.during()

    monkeypatch.setattr(webview, "start", start)
    monkeypatch.setattr(webview, "create_window", lambda title, url=None, **kw: seen.opened.append((url, kw)) or
                        types.SimpleNamespace(events=types.SimpleNamespace(closing=Hooks())))
    monkeypatch.setattr(app, "start_background", lambda: None)
    monkeypatch.setattr(app.connection, "close", lambda: setattr(seen, "closed", seen.closed + 1))
    for what in ("save_file", "paste"):     # the window gives the app these two, and the next test has none
        monkeypatch.setattr(app, what, None)
    return seen


def test_the_window_opens_at_once_and_remembers_its_settings(free_port, window):
    def look():
        assert requests.get(f"http://127.0.0.1:{free_port}/api/status", timeout=5).status_code == 200

    window.during = look
    began = time.monotonic()
    main_app.main()
    assert time.monotonic() - began < 5
    assert window.opened[0][0] == f"http://127.0.0.1:{free_port}"
    assert window.started == [{"private_mode": False, "storage_path": storage.DATA_DIR}]
    assert window.closed >= 1


def test_the_page_can_have_the_macs_window_paste(client, monkeypatch):
    """There it may not read the clipboard. Everywhere else it hears that nobody pastes for it."""
    assert client.post("/api/paste").json == {"pastes": False}
    pasted = []
    monkeypatch.setattr(app, "paste", lambda: pasted.append(1))
    assert client.post("/api/paste").json == {"pastes": True} and pasted == [1]


def test_starting_looks_up_no_name(free_port, monkeypatch):
    """macOS takes that for a search of the network, and asks the person whether the app may do it."""
    for name in ("getfqdn", "gethostbyaddr", "gethostname"):
        monkeypatch.setattr(app.socket, name, lambda *args: pytest.fail("looked up a name"))
    server = app.open_server()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    assert requests.get(f"http://127.0.0.1:{free_port}/api/status", timeout=5).status_code == 200
    assert app.open_server() is None, "the port is taken"
    server.shutdown()
    server.server_close()


def test_a_busy_port_shows_a_message_and_starts_nothing(free_port, window, monkeypatch):
    monkeypatch.setattr(app, "start_background", lambda: pytest.fail("started anyway"))
    busy = app.open_server()
    main_app.main()
    busy.server_close()
    url, shown = window.opened[0]
    assert url is None and f"Port {free_port} is already in use" in shown["html"]
    assert window.started[0]["private_mode"] is False, "private mode would wipe the open copy's settings"


def test_it_cleans_up_when_the_window_fails(free_port, window, monkeypatch):
    def crash():
        raise SystemExit

    window.during = crash
    with pytest.raises(SystemExit):
        main_app.main()
    assert window.closed >= 1


def test_the_page_answers_while_the_phone_is_slow(connected):
    location = app.connection.location
    with location._lock:
        answer = []
        asking = threading.Thread(target=lambda: answer.append(connected.get("/api/status").status_code))
        asking.start()
        asking.join(2)
    assert answer == [200]


def test_saved_json_is_plain(client):
    client.post("/api/saved", json={"name": "Caf\u00e9", "lat": 1, "lon": 2})
    assert json.loads(Path(storage.places.path).read_text(encoding="utf-8"))[0]["name"] == "Caf\u00e9"


def test_the_status_reads_the_connection_first_and_once(connected, monkeypatch):
    """So it never names a newer iPhone than the one whose place it shows, and the badge and the message say the same."""
    location, read = app.connection.location, []

    def info(*link, real=app.connection.info):
        read.append("info")
        location.link.stopped_answering()       # just now
        return real(*link)

    def status(*link, real=location.status):
        read.append("status")
        return real(*link)

    monkeypatch.setattr(app.connection, "info", info)
    monkeypatch.setattr(location, "status", status)
    before, after = connected.get("/api/status").get_json(), connected.get("/api/status").get_json()
    assert read == ["info", "status"] * 2
    assert before["phone"]["connected"] and before["notices"] == []
    assert after["phone"]["connecting"] and [n["about"] for n in after["notices"]] == ["connection"]


def test_the_answer_to_a_failed_connect_names_the_message_that_says_why(client, monkeypatch):
    """So the window that pressed leaves it to the status, as every other window does. Closed in one, it is gone in all."""
    location, there = location_service.LocationService(), []
    monkeypatch.setattr(app.connection, "location", location)

    def refused():
        if there:
            location.link.connected({"udid": "mine", "connection": 7})
        raise TunnelError("The admin prompt was not accepted.")

    def press():
        answer = client.post("/api/device/connect", json={"wifi": False, "udid": None})
        assert answer.status_code == 503 and answer.json["error"] == "The admin prompt was not accepted."
        return answer.json["notice"], [(n["id"], n["text"]) for n in client.get("/api/status").json["notices"]]

    monkeypatch.setattr(tunnel_service, "ensure_tunnel", refused)
    first, shown = press()
    assert shown == [(first, "The admin prompt was not accepted.")]
    second, shown = press()
    assert second != first and shown == [(second, "The admin prompt was not accepted.")], "closing the first does not close it"
    client.delete(f"/api/notices/{first}")
    assert client.get("/api/status").json["notices"]
    client.delete(f"/api/notices/{second}")
    assert client.get("/api/status").json["notices"] == []
    there.append(1)
    third, shown = press()
    assert third and shown == [], "one was connected meanwhile, so there is nothing left to say"


def test_a_refusal_is_only_its_words(connected):
    """They are true whenever someone reads them, so the page needs to know nothing else about them."""
    location = app.connection.location
    location.link.looked(False, False)
    location.detach()
    answers = [connected.post("/api/location/set", json={"lat": 1, "lon": 2})]
    with location.link.attempt():
        answers.append(connected.post("/api/location/set", json={"lat": 1, "lon": 2}))
    answers += [connected.post("/api/location/clear"), connected.post("/api/location/set", json={"lat": 91, "lon": 2})]
    assert [answer.status_code for answer in answers] == [503, 503, 503, 400]
    assert all(list(answer.json) == ["error"] for answer in answers)
