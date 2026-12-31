"""The local server the page talks to."""

import re
import signal
import socket
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta

from flask import Flask, g, jsonify, render_template, request
from werkzeug.serving import make_server

import geo
import gpx
import outside
import storage
from connection import Connection
from errors import NoPhone, OtherPhone, Problem, StorageError
from location_service import ROUTE_MODES, Order

PORT = 8080
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

app = Flask(__name__)
connection = Connection()
save_file = None    # set by the app's own window: asks where to save, and says whether it did
paste = None        # set by the app's own window on a Mac, where the page may not read the clipboard: does what Cmd+V does


@app.before_request
def _note_when_it_came():
    """Before the rest of it is read, because a long one takes longer than the next one does."""
    g.order = Order()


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


@app.after_request
def _never_inside_another_page(answer):
    """Or a website could lay its own buttons over this page. Safari before 16.4 does not say who shows it, so it is not refused above."""
    answer.headers["X-Frame-Options"] = "DENY"
    return answer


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


def _phone(data):
    """The phone the page showed. That it showed none is no permission to move one."""
    phone = data.get("phone")
    return phone if isinstance(phone, str) else ""


def _connection(data):
    """The connection the page showed, as a number. Showing none is no permission either."""
    connection = data.get("connection")
    return connection if type(connection) is int else 0


def _order(data):
    """When this command was given. The page numbers its commands, so a later one can be told from one that only came later."""
    if isinstance(data.get("page"), str) and type(data.get("turn")) is int:
        g.order.page, g.order.turn = data["page"], data["turn"]
    return g.order


def _given(data):
    """All that a Stop or a Reset goes by: a Stop ends what was given before it, and a Reset waits for its phone."""
    return {"phone": _phone(data), "order": _order(data)}


def _given_here(data):
    return {**_given(data), "connection": _connection(data)}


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
    link = connection.location.link.now     # once, so badge and message agree. And first, so no newer phone is named than shown
    return jsonify({"phone": connection.info(link), **connection.location.status(link)})


@app.route("/api/notices/<int:notice_id>", methods=["DELETE"])
def api_notice_close(notice_id):
    connection.location.close_notice(notice_id)
    return jsonify({})


@app.route("/api/devices")
def api_devices_list():
    """List all unique devices visible to the tunnel."""
    return jsonify(connection.devices.get_all_devices())


@app.route("/api/device/connect", methods=["POST"])
def api_device_connect():
    """If it fails every window shows why, from the status. This one only has to know which message that is."""
    data = _body()
    try:
        return jsonify(connection.connect(wifi=bool(data.get("wifi")), udid=data.get("udid")))
    except Problem as e:
        return jsonify({"error": str(e), "notice": e.notice}), e.status


# ── Default location ───────────────────────────────────────────

@app.route("/api/default-location")
def api_default_location():
    """Where to open the map: near this computer's internet address."""
    for url, read in (
        ("https://ipinfo.io/json", lambda data: data["loc"].split(",")),
        ("https://ipwho.is/", lambda data: (data["latitude"], data["longitude"])),
    ):
        try:
            lat, lon = geo.check_place(*read(outside.get(url, timeout=3).json()))
            return jsonify({"lat": lat, "lon": lon})
        except Exception as e:
            print(f"[!] No location from {url}: {e!r}")
    return jsonify({"lat": 40.7128, "lon": -74.006})


# ── Location API ───────────────────────────────────────────────

@app.route("/api/location/set", methods=["POST"])
def api_set_location():
    data = _body()
    place = _place(data)
    connection.location.set_location(place["lat"], place["lon"], **_given_here(data))
    try:
        storage.history.save({**place, "ts": time.time()}, first=True, limit=100)
    except StorageError as e:
        print(f"[!] {e}")
        return jsonify({"warning": "The place is set, but it could not be added to Recent."})
    return jsonify({})


@app.route("/api/location/undo", methods=["POST"])
def api_undo():
    data = _body()
    connection.location.undo(**_place(data), **_given_here(data))
    return jsonify({})


@app.route("/api/location/clear", methods=["POST"])
def api_clear_location():
    connection.location.clear_location(**_given(_body()))
    return jsonify({})


# ── Joystick API ───────────────────────────────────────────────

@app.route("/api/joystick/move", methods=["POST"])
def api_joystick_move():
    data = _body()
    connection.location.start_joystick(data.get("direction"), data.get("speed"), press=data.get("press"), **_given_here(data))
    return jsonify({})


@app.route("/api/joystick/hold", methods=["POST"])
def api_joystick_hold():
    connection.location.keep_steering(_body().get("press"))
    return jsonify({})


@app.route("/api/joystick/stop", methods=["POST"])
def api_joystick_stop():
    data = _body()
    connection.location.stop("joystick", press=data.get("press"), **_given(data))
    return jsonify({})


# ── Search API ────────────────────────────────────────────────

def _is_same(a, b):
    """The same words, or the same name close by. An address next to a shop is not the shop."""
    if a["display_name"].lower() == b["display_name"].lower():
        return True
    return a["name"].lower() == b["name"].lower() and abs(a["lat"] - b["lat"]) < 0.002 and abs(a["lon"] - b["lon"]) < 0.002


def _parse_photon(data):
    """Each place once. A house has no name of its own, so its number and street are its name."""
    results = []
    for f in data.get("features", []):
        props = f.get("properties", {})
        coords = f.get("geometry", {}).get("coordinates", [])
        address = " ".join(props[key] for key in ("housenumber", "street") if props.get(key))
        name = props.get("name") or address
        if len(coords) < 2 or not name:
            continue
        town = props.get("city") or props.get("county")     # two streets of one name can be in one state, neither in a town
        parts = [name, *(part for part in (address, town, props.get("state"), props.get("country")) if part and part != name)]
        result = {"name": name, "display_name": ", ".join(parts), "lat": coords[1], "lon": coords[0]}
        if not any(_is_same(result, other) for other in results):
            results.append(result)
    return [{key: r[key] for key in ("display_name", "lat", "lon")} for r in results]


@app.route("/api/search")
def api_search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])
    found = outside.photon.ask(params={"q": query, "limit": 15, "lang": "en"})
    if not isinstance(found.get("features"), list):
        raise outside.photon.trouble()
    return jsonify(_parse_photon(found)[:12])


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
        vary_speed=bool(data.get("randomize_speed")), track=bool(data.get("track")), **_given_here(data),
    ))


@app.route("/api/route/stop", methods=["POST"])
def api_route_stop():
    connection.location.stop("route", **_given(_body()))
    return jsonify({})


@app.route("/api/route/pause", methods=["POST"])
def api_route_pause():
    connection.location.pause_route(True, **_given_here(_body()))
    return jsonify({})


@app.route("/api/route/resume", methods=["POST"])
def api_route_resume():
    connection.location.pause_route(False, **_given_here(_body()))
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
    connection.location.start_wander(data.get("lat"), data.get("lon"), data.get("radius"), data.get("speed"), **_given_here(data))
    return jsonify({})


@app.route("/api/wander/stop", methods=["POST"])
def api_wander_stop():
    connection.location.stop("wander", **_given(_body()))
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


@app.route("/api/paste", methods=["POST"])
def api_paste():
    if paste:
        paste()
    return jsonify({"pastes": bool(paste)})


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
    storage.places.delete_shown(_body())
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


@app.route("/api/routes", methods=["DELETE"])
def api_routes_delete():
    storage.routes.delete_shown(_body())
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


@app.route("/api/profiles", methods=["DELETE"])
def api_profiles_delete():
    storage.profiles.delete_shown(_body())
    return jsonify({})


def _as_shown(s):
    """A schedule as the page gets it."""
    return {**s, "id": str(s.get("id")), "damaged": _is_damaged(s)}


@app.route("/api/schedules")
def api_schedules_list():
    return jsonify([_as_shown(s) for s in storage.schedules.read()])


@app.route("/api/schedules", methods=["POST"])
def api_schedules_create():
    """It moves the phone the form showed. When that said any iPhone, it moves whichever is in use when its time comes."""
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
    if "phone" not in data or not isinstance(data["phone"], (str, type(None))):
        raise Problem("Say which iPhone it is for.")
    storage.schedules.save({"id": uuid.uuid4().hex, "name": name, **place, "time": at, "days": days,
                            "phone": data["phone"]})
    return jsonify({})


@app.route("/api/schedules", methods=["DELETE"])
def api_schedules_delete():
    storage.schedules.delete_shown(_body(), _as_shown)
    return jsonify({})


# ── Running schedules ──────────────────────────────────────────

def _is_damaged(s):
    """Whether a row says something that no version of the app wrote. Such a row is never run, because it could mean anything.
    Only the public version wrote no phone. Its rows are for any iPhone, and have the time in milliseconds as their id."""
    try:
        if "phone" not in s and not re.fullmatch(r"\d{13}", s["id"], re.ASCII):
            return True
        geo.check_place(s["lat"], s["lon"])
        good_time = datetime.strptime(s["time"], "%H:%M").strftime("%H:%M") == s["time"]
        good_days = isinstance(s["days"], list) and all(day in DAYS for day in s["days"])
        return not (good_time and good_days and isinstance(s["name"], str) and isinstance(s.get("phone"), (str, type(None)))
                    and isinstance(s.get("enabled", True), bool))
    except (Problem, KeyError, TypeError, ValueError):
        return True


def _is_due(s, at):
    return s["time"] == at.strftime("%H:%M") and DAYS[at.weekday()] in s["days"] and s.get("enabled", True)


def run_schedules(schedules, now):
    """Set the place of every schedule due in this minute."""
    for s in schedules:
        if not _is_due(s, now):
            continue
        name = f"The schedule \"{s['name']}\""
        try:
            ended = connection.location.set_location(s["lat"], s["lon"], phone=s.get("phone"))
            if ended:
                connection.location.report(f"{name} ran, so the {ended} stopped.", "warning")
        except OtherPhone:
            connection.location.report(f"{name} did not run, because another iPhone was in use.")
        except NoPhone:
            connection.location.report(f"{name} did not run, because no iPhone was connected.")
        except Problem as e:
            connection.location.report(f"{name} did not run. {e}")


def tell_missed_schedules(schedules, last, now, why):
    """Tell about the schedules whose time passed between these two minutes. They do not run late."""
    missed = []
    for s in schedules:
        at = datetime.strptime(s["time"], "%H:%M").time()
        days = (datetime.combine(last.date() + timedelta(n), at) for n in range((now.date() - last.date()).days + 1))
        if any(last < day < now and _is_due(s, day) for day in days):
            missed.append(f"\"{s['name']}\" ({s['time']})")
    if missed:
        connection.location.report(f"Missed while {why}: " + ", ".join(missed) + ".", "warning")


class ScheduleWatch:
    """Looks at the schedules once a minute. A minute in which they cannot be read is looked at again."""

    def __init__(self):
        self._last = None           # the last minute that was looked at
        self._unreadable = False
        self._damaged = set()       # what was said about rows that are still damaged

    def _good(self, schedules):
        """Those that can run. The others are named once, and once more if they were good in between."""
        names = ["No name" if s.get("name") is None else s["name"] for s in schedules if _is_damaged(s)]
        damaged = {f"The schedule \"{name}\" is damaged, so it does not run. Delete it and add it again." for name in names}
        for text in sorted(damaged - self._damaged):
            connection.location.report(text)
        self._damaged = damaged
        return [s for s in schedules if not _is_damaged(s)]

    def check(self, now):
        if self._last is None:
            self._last = now - timedelta(minutes=1)
        if now == self._last:
            return
        try:
            schedules = self._good(storage.schedules.read())
        except StorageError as e:
            print(f"[!] {e}")
            if not self._unreadable:
                connection.location.report("Your schedules could not be read, so none of them could run. The app keeps trying.")
            self._unreadable = True
            return
        tell_missed_schedules(schedules, self._last, now,
                              "your schedules could not be read" if self._unreadable else "the computer was asleep")
        self._last, self._unreadable = now, False
        run_schedules(schedules, now)


def _schedule_loop():
    watch = ScheduleWatch()
    while True:
        try:
            watch.check(datetime.now().replace(second=0, microsecond=0))
        except Exception as e:  # whatever it is, the next minute counts again
            print(f"[!] The schedules of this minute failed: {e!r}")
            connection.location.report("Something went wrong with your schedules, so one may not have run. The app goes on with the next ones.")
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
        # Taken here, because the library would look up this computer's name, and macOS asks people about that:
        # "Allow iPhone Spoofer to find devices on local networks?"
        with socket.create_server(("127.0.0.1", PORT), backlog=128) as taken:
            return make_server("127.0.0.1", PORT, app, threaded=True, fd=taken.fileno())
    except OSError:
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
