"""The local server the page talks to."""

import signal
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta

import requests as http_requests
from flask import Flask, jsonify, render_template, request
from werkzeug.serving import make_server

import geo
import gpx
import storage
from connection import Connection
from errors import LookupFailed, Problem, StorageError
from location_service import ROUTE_MODES

PORT = 8080
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

app = Flask(__name__)
connection = Connection()
save_file = None    # set by the app's own window: asks where to save, and says whether it did


class Pace:
    """Keeps the requests to one service at least this many seconds apart, also when they come side by side."""

    def __init__(self, gap):
        self._gap = gap
        self._free = 0
        self._lock = threading.Lock()

    def next_turn(self):
        with self._lock:
            turn = max(time.monotonic(), self._free)
            self._free = turn + self._gap
            return turn

    def wait(self):
        turn = self.next_turn()
        time.sleep(max(0, turn - time.monotonic()))


photon = Pace(0.3)
nominatim = Pace(1)     # its rules allow one a second


@app.before_request
def _only_this_app():
    """Refuse other websites. They can reach a local server through the browser."""
    host = request.host.rsplit(":", 1)[0]
    if host not in ("127.0.0.1", "localhost"):
        return jsonify({"error": "Forbidden"}), 403
    origin = request.headers.get("Origin")
    if origin and origin != f"http://{request.host}":
        return jsonify({"error": "Forbidden"}), 403
    if request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
        return jsonify({"error": "Forbidden"}), 403


@app.errorhandler(Problem)
def _tell(problem):
    return jsonify({"error": str(problem)}), problem.status


def _body():
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _name(data):
    name = data.get("name")
    if not isinstance(name, str) or not name.strip():
        raise Problem("Enter a name.")
    return name.strip()


def _place(data):
    lat, lon = geo.check_place(data.get("lat"), data.get("lon"))
    return {"lat": lat, "lon": lon}


def _mode(value):
    if value not in ROUTE_MODES:
        raise Problem("Pick how the route repeats.")
    return value


def _now():
    return datetime.now().isoformat()


# ── Pages ──────────────────────────────────────────────────────

@app.route("/")
def index():
    return render_template("index.html")


# ── The phone ──────────────────────────────────────────────────

@app.route("/api/status")
def api_status():
    """Everything the page shows that can change by itself."""
    return jsonify({"phone": connection.info(), **connection.location.status()})


@app.route("/api/devices")
def api_devices_list():
    """List all unique devices visible to the tunnel."""
    return jsonify(connection.devices.get_all_devices())


@app.route("/api/device/connect", methods=["POST"])
def api_device_connect():
    data = _body()
    return jsonify(connection.connect(wifi=bool(data.get("wifi")), udid=data.get("udid")))


# ── Default location ───────────────────────────────────────────

@app.route("/api/default-location")
def api_default_location():
    """Where to open the map: near this computer's internet address."""
    for url, read in (
        ("https://ipinfo.io/json", lambda data: data["loc"].split(",")),
        ("https://ipwho.is/", lambda data: (data["latitude"], data["longitude"])),
    ):
        try:
            data = http_requests.get(url, headers={"User-Agent": "iPhoneSpoofer/1.0"}, timeout=3).json()
            lat, lon = geo.check_place(*read(data))
            return jsonify({"lat": lat, "lon": lon})
        except Exception as e:
            print(f"[!] No location from {url}: {e!r}")
    return jsonify({"lat": 40.7128, "lon": -74.006})


# ── Location API ───────────────────────────────────────────────

@app.route("/api/location/set", methods=["POST"])
def api_set_location():
    place = _place(_body())
    connection.location.set_location(place["lat"], place["lon"])
    try:
        storage.history.save({**place, "ts": time.time()}, first=True, limit=100)
    except StorageError as e:
        print(f"[!] {e}")
        return jsonify({"warning": "The place is set, but it could not be added to Recent."})
    return jsonify({})


@app.route("/api/location/undo", methods=["POST"])
def api_undo():
    connection.location.undo()
    return jsonify({})


@app.route("/api/location/clear", methods=["POST"])
def api_clear_location():
    connection.location.clear_location()
    return jsonify({})


# ── Joystick API ───────────────────────────────────────────────

@app.route("/api/joystick/move", methods=["POST"])
def api_joystick_move():
    data = _body()
    connection.location.start_joystick(data.get("direction"), data.get("speed"))
    return jsonify({})


@app.route("/api/joystick/stop", methods=["POST"])
def api_joystick_stop():
    connection.location.stop("joystick")
    return jsonify({})


# ── Search API ────────────────────────────────────────────────

def _dedup_results(results):
    seen_names = set()
    seen_coords = []
    out = []
    for r in results:
        name_key = r["display_name"].lower().strip()
        if name_key in seen_names:
            continue
        lat, lon = r["lat"], r["lon"]
        too_close = False
        for slat, slon in seen_coords:
            if abs(lat - slat) < 0.002 and abs(lon - slon) < 0.002:
                too_close = True
                break
        if too_close:
            continue
        seen_names.add(name_key)
        seen_coords.append((lat, lon))
        out.append(r)
    return out


def _parse_photon(data):
    results = []
    for f in data.get("features", []):
        props = f.get("properties", {})
        coords = f.get("geometry", {}).get("coordinates", [])
        if len(coords) < 2:
            continue
        name = props.get("name", "")
        if not name:
            continue
        parts = [name]
        for key in ("street", "city", "state", "country"):
            val = props.get(key)
            if val and val != name:
                parts.append(val)
        results.append({
            "display_name": ", ".join(parts),
            "lat": coords[1], "lon": coords[0],
            "type": props.get("osm_value", props.get("type", "")),
        })
    return results


def _parse_nominatim(data):
    results = []
    for r in data:
        try:
            results.append({
                "display_name": r["display_name"],
                "lat": float(r["lat"]), "lon": float(r["lon"]),
                "type": r.get("type", ""),
            })
        except (KeyError, ValueError):
            continue
    return results


@app.route("/api/search")
def api_search():
    """Photon answers while someone types. Nominatim's rules forbid that, so it is asked only on Enter, if Photon found nothing."""
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])

    services = [(photon, "https://photon.komoot.io/api/", {"q": query, "limit": 15}, _parse_photon)]
    if request.args.get("enter"):
        services.append((nominatim, "https://nominatim.openstreetmap.org/search",
                         {"q": query, "format": "json", "limit": 10, "addressdetails": 0}, _parse_nominatim))

    results, answered = [], False
    for pace, url, params, parse in services:
        pace.wait()
        try:
            answer = http_requests.get(url, params=params, headers={"User-Agent": "iPhoneSpoofer/1.0"}, timeout=5)
            results = parse(answer.json())
            answered = True
            if results:
                break
        except Exception as e:
            print(f"[!] Search failed: {e!r}")
    if not answered:
        raise LookupFailed("Search did not answer. Check your internet connection and try again.")
    return jsonify(_dedup_results(results)[:12])


# ── Route API ──────────────────────────────────────────────────

@app.route("/api/route")
def api_route():
    """The route the phone is following, for a page that was opened later."""
    return jsonify(connection.location.running_route())


@app.route("/api/route/start", methods=["POST"])
def api_route_start():
    data = _body()
    return jsonify(connection.location.start_route(
        data.get("waypoints"), data.get("speed"), mode=data.get("mode", "once"),
        vary_speed=bool(data.get("randomize_speed")), track=bool(data.get("track")),
    ))


@app.route("/api/route/stop", methods=["POST"])
def api_route_stop():
    connection.location.stop("route")
    return jsonify({})


@app.route("/api/route/pause", methods=["POST"])
def api_route_pause():
    connection.location.pause_route(True)
    return jsonify({})


@app.route("/api/route/resume", methods=["POST"])
def api_route_resume():
    connection.location.pause_route(False)
    return jsonify({})


@app.route("/api/route/circular", methods=["POST"])
def api_route_circular():
    data = _body()
    center = geo.check_place(data.get("lat"), data.get("lon"))
    points = geo.circle(center, geo.check_above_zero(data.get("radius"), "radius"))
    return jsonify({"waypoints": [{"lat": lat, "lng": lon} for lat, lon in points], "track": True})


# ── Wander API ─────────────────────────────────────────────────

@app.route("/api/wander/start", methods=["POST"])
def api_wander_start():
    data = _body()
    connection.location.start_wander(data.get("lat"), data.get("lon"), data.get("radius"), data.get("speed"))
    return jsonify({})


@app.route("/api/wander/stop", methods=["POST"])
def api_wander_stop():
    connection.location.stop("wander")
    return jsonify({})


# ── GPX API ────────────────────────────────────────────────────

@app.route("/api/gpx/import", methods=["POST"])
def api_gpx_import():
    return jsonify(gpx.read(request.get_data()))


@app.route("/api/gpx/export", methods=["POST"])
def api_gpx_export():
    data = _body()
    points = geo.check_points(data.get("waypoints"))
    if not points:
        raise Problem("There is nothing to export yet.")
    content = gpx.write(points, "iPhone Spoofer route", bool(data.get("track")))
    if save_file:
        return jsonify({"saved": save_file("route.gpx", content)})
    return app.response_class(content, mimetype="application/gpx+xml")


# ── Saved things, which need no phone ──────────────────────────

@app.route("/api/saved")
def api_saved_list():
    return jsonify(storage.places.read())


@app.route("/api/saved", methods=["POST"])
def api_saved_add():
    data = _body()
    storage.places.save({"name": _name(data), **_place(data)})
    return jsonify({})


@app.route("/api/saved", methods=["DELETE"])
def api_saved_delete():
    storage.places.delete(_body().get("name"))
    return jsonify({})


@app.route("/api/history")
def api_history():
    return jsonify(storage.history.read())


@app.route("/api/history", methods=["DELETE"])
def api_history_clear():
    storage.history.clear()
    return jsonify({})


@app.route("/api/routes")
def api_routes_list():
    return jsonify(storage.routes.read())


@app.route("/api/routes", methods=["POST"])
def api_routes_save():
    data = _body()
    name = _name(data)
    points = geo.check_points(data.get("waypoints"))
    if len(points) < 2:
        raise Problem("A route needs at least two points.")
    distance = data.get("distance_km")
    storage.routes.save({
        "id": uuid.uuid4().hex,
        "name": name,
        "waypoints": [{"lat": lat, "lng": lon} for lat, lon in points],
        "track": bool(data.get("track")),
        "speed": geo.check_above_zero(data.get("speed"), "speed"),
        "mode": _mode(data.get("mode")),
        "distance_km": distance if isinstance(distance, (int, float)) and distance > 0 else None,
        "created": _now(),
    }, first=True)
    return jsonify({})


@app.route("/api/routes/<route_id>", methods=["DELETE"])
def api_routes_delete(route_id):
    storage.routes.delete(route_id)
    return jsonify({})


@app.route("/api/profiles")
def api_profiles_list():
    return jsonify(storage.profiles.read())


@app.route("/api/profiles", methods=["POST"])
def api_profiles_save():
    data = _body()
    name = _name(data)
    no_place = data.get("lat") is None and data.get("lon") is None
    storage.profiles.save({
        "name": name,
        **({"lat": None, "lon": None} if no_place else _place(data)),
        "speed": geo.check_above_zero(data.get("speed"), "speed"),
        "route_mode": _mode(data.get("route_mode")),
        "created": _now(),
    })
    return jsonify({})


@app.route("/api/profiles/load", methods=["POST"])
def api_profiles_load():
    name = _body().get("name")
    profile = next((p for p in storage.profiles.read() if p.get("name") == name), None)
    if profile is None:
        raise Problem("That profile is not there any more.")
    if profile.get("lat") is not None or profile.get("lon") is not None:
        connection.location.set_location(profile.get("lat"), profile.get("lon"))
    return jsonify(profile)


@app.route("/api/profiles", methods=["DELETE"])
def api_profiles_delete():
    storage.profiles.delete(_body().get("name"))
    return jsonify({})


@app.route("/api/schedules")
def api_schedules_list():
    return jsonify(storage.schedules.read())


@app.route("/api/schedules", methods=["POST"])
def api_schedules_create():
    """It moves the phone that is connected now. Made without one, it moves whichever is in use when its time comes."""
    data = _body()
    name, place = _name(data), _place(data)
    try:
        at = datetime.strptime(str(data.get("time")), "%H:%M").strftime("%H:%M")
    except ValueError:
        raise Problem("Set a time.") from None
    chosen = data.get("days")
    days = [day for day in DAYS if isinstance(chosen, list) and day in chosen]
    if not days:
        raise Problem("Pick a day.")
    storage.schedules.save({"id": uuid.uuid4().hex, "name": name, **place, "time": at, "days": days,
                            "phone": connection.info()["udid"]})
    return jsonify({})


@app.route("/api/schedules/<schedule_id>", methods=["DELETE"])
def api_schedules_delete(schedule_id):
    storage.schedules.delete(schedule_id)
    return jsonify({})


# ── Running schedules ──────────────────────────────────────────

def _is_due(s, at):
    return s.get("time") == at.strftime("%H:%M") and DAYS[at.weekday()] in (s.get("days") or []) and s.get("enabled", True)


def run_schedules(now):
    """Set the place of every schedule due in this minute."""
    for s in storage.schedules.read():
        if not _is_due(s, now):
            continue
        try:
            connection.location.set_location(s.get("lat"), s.get("lon"), phone=s.get("phone"))
        except Problem as e:
            connection.location.report(f"The schedule \"{s.get('name')}\" did not run. {e}")


def tell_missed_schedules(last, now):
    """Tell about the schedules whose time passed between these two minutes. They do not run late."""
    missed = []
    for s in storage.schedules.read():
        try:
            at = datetime.strptime(str(s.get("time")), "%H:%M").time()
        except ValueError:
            continue
        days = (datetime.combine(last.date() + timedelta(n), at) for n in range((now.date() - last.date()).days + 1))
        if any(last < day < now and _is_due(s, day) for day in days):
            missed.append(f"\"{s.get('name')}\" ({s['time']})")
    if missed:
        connection.location.report("Missed while the computer was asleep: " + ", ".join(missed) + ".", "warning")


def _schedule_loop():
    last = None
    while True:
        now = datetime.now().replace(second=0, microsecond=0)
        if now != last:
            try:
                if last:
                    tell_missed_schedules(last, now)
                run_schedules(now)
            except StorageError as e:
                print(f"[!] {e}")
            last = now
        time.sleep(30)


# ── Starting ───────────────────────────────────────────────────

def port_taken_message():
    return f"Port {PORT} is already in use. Close the other app and try again."


def open_server():
    """Take the port. None when another program has it."""
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=0.5).close()
        return None
    except OSError:
        pass
    try:
        return make_server("127.0.0.1", PORT, app, threaded=True)
    except (OSError, SystemExit):  # the library exits when it cannot have the port
        return None


def start_background():
    """The slow parts, beside the running page: the password prompt, finding the phone and the schedules."""
    connection.start()
    threading.Thread(target=_schedule_loop, daemon=True).start()


def main():
    """Without the app's own window, for start.sh and start.bat."""
    server = open_server()
    if server is None:
        sys.exit(f"[!] {port_taken_message()}")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    try:
        start_background()
        print(f"[+] Ready! Open http://127.0.0.1:{PORT} in your browser")
        print("    Press Ctrl+C to stop")
        server.serve_forever()
    finally:
        connection.close()


if __name__ == "__main__":
    main()
