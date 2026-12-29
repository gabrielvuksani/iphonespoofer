// Text from people and from search goes in with textContent, never as HTML.

// ── State ────────────────────────────────────────────────────
let map, marker, mapLayer, routeLayer;
let shown = null;               // the last status from the app
let statusTurn = 0;             // a status asked for before something changed is out of date
let statusTimer = null;
let lastPhone = null;
let route = { points: [], track: false, path: null, distance: 0 };
let findingRoads = false;
let darkTiles = true;
let teleportMode = false;
let followMode = false;
let coordFormat = localStorage.getItem("coord_fmt") || "dd";
let lightTheme = localStorage.getItem("theme") === "light";
let searchTimer = null;
let searchHighlight = -1;

const NEW_YORK = [40.7128, -74.006];

// OpenFreeMap needs no key and has no request limit.
const MAP_STYLES = {
    dark: "https://tiles.openfreemap.org/styles/dark",
    light: "https://tiles.openfreemap.org/styles/positron",
};
const MAP_CREDIT = '<a href="https://openfreemap.org">OpenFreeMap</a> &copy; <a href="https://www.openmaptiles.org/">OpenMapTiles</a> Data from <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

const POPULAR = [
    { name: "Times Square, NYC", lat: 40.7580, lon: -73.9855 },
    { name: "Eiffel Tower, Paris", lat: 48.8584, lon: 2.2945 },
    { name: "Tokyo Tower, Japan", lat: 35.6586, lon: 139.7454 },
    { name: "Big Ben, London", lat: 51.5007, lon: -0.1246 },
    { name: "Sydney Opera House", lat: -33.8568, lon: 151.2153 },
    { name: "Statue of Liberty, NYC", lat: 40.6892, lon: -74.0445 },
    { name: "Colosseum, Rome", lat: 41.8902, lon: 12.4922 },
    { name: "Dubai Mall, UAE", lat: 25.1972, lon: 55.2744 },
];

const PIN_SVG = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0118 0z"/><circle cx="12" cy="10" r="3"/></svg>';

// ── Helpers ──────────────────────────────────────────────────
function $(id) { return document.getElementById(id); }

function show(id, visible) { $(id).classList.toggle("hidden", !visible); }

function element(tag, className, text) {
    const e = document.createElement(tag);
    e.className = className;
    if (text != null) e.textContent = text;
    return e;
}

/** Mark one button of a group as chosen, for eyes and for screen readers. */
function choose(buttons, chosen) {
    buttons.forEach(b => {
        b.classList.toggle("active", b === chosen);
        b.setAttribute("aria-pressed", b === chosen);
    });
}

function toast(message, type = "success") {
    const el = element("div", "toast " + type, message);
    $("toasts").appendChild(el);
    setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 300); }, type === "success" ? 3000 : 6000);
}

/** Talk to the app. Throws, in words for the person, unless it said yes. */
async function request(method, path, body) {
    const changes = method !== "GET";
    if (changes) statusTurn++;
    const options = { method };
    if (body instanceof Blob) options.body = body;
    else if (body) { options.body = JSON.stringify(body); options.headers = { "Content-Type": "application/json" }; }
    let answer;
    try {
        answer = await fetch(path, options);
    } catch (e) {
        throw new Error("The app is not answering. Close it and open it again.");
    } finally {
        if (changes) statusTurn++;
    }
    if (answer.headers.get("Content-Type")?.startsWith("application/gpx")) return answer.blob();
    const data = await answer.json().catch(() => ({}));
    if (!answer.ok) {
        const error = new Error(data.error || "Something went wrong. Try again.");
        error.skipped = answer.status === 409; // something newer took over, so there is nothing to tell
        throw error;
    }
    return data;
}
const get = path => request("GET", path);
const post = (path, body) => request("POST", path, body);
const remove = path => request("DELETE", path);

/** Do what someone asked for, and say so if it did not work. */
async function attempt(action) {
    try {
        await action();
    } catch (e) {
        if (!e.skipped) toast(e.message, "error");
    }
    refresh();
}

function onClick(id, action) { $(id).addEventListener("click", () => attempt(action)); }

// ── Start ────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
    document.body.classList.toggle("light", lightTheme);
    localStorage.removeItem("recent"); // Recent used to keep a second copy here

    onClick("btn-set", () => warp(chosenPlace()));
    onClick("btn-clear", reset);
    onClick("btn-undo", undo);
    onClick("btn-paste", pasteCoords);
    onClick("btn-route-start", startRoute);
    onClick("btn-route-stop", async () => { await post("/api/route/stop"); toast("Route stopped"); });
    onClick("btn-route-pause", () => post("/api/route/pause"));
    onClick("btn-route-resume", () => post("/api/route/resume"));
    onClick("btn-route-clear", async () => { await post("/api/route/stop"); setRoute([]); });
    onClick("btn-route-save", saveRoute);
    onClick("btn-gpx-export", exportGPX);
    $("btn-gpx-import").addEventListener("click", () => $("gpx-file").click());
    $("gpx-file").addEventListener("change", () => attempt(importGPX));
    onClick("btn-wander-start", startWander);
    onClick("btn-wander-stop", async () => { await post("/api/wander/stop"); toast("Wander stopped"); });
    onClick("btn-circular", makeCircle);
    onClick("btn-clear-recent", async () => { await remove("/api/history"); await loadRecent(); toast("History deleted"); });

    $("btn-connect").addEventListener("click", () => connect(false));
    $("btn-connect-wifi").addEventListener("click", () => connect(true));
    $("device-badge").addEventListener("click", toggleDeviceMenu);

    $("btn-theme").addEventListener("click", toggleTheme);
    $("btn-coord-fmt").addEventListener("click", toggleCoordFormat);
    $("btn-coord-fmt").textContent = coordFormat.toUpperCase();
    $("btn-teleport").addEventListener("click", toggleTeleport);
    $("btn-zoom-in").addEventListener("click", () => map.zoomIn());
    $("btn-zoom-out").addEventListener("click", () => map.zoomOut());
    $("btn-layer").addEventListener("click", () => showMap(!darkTiles));
    $("btn-map-retry").addEventListener("click", () => showMap(darkTiles));
    $("follow-mode").addEventListener("change", e => { followMode = e.target.checked; });

    const speeds = document.querySelectorAll(".seg-btn");
    speeds.forEach(b => b.addEventListener("click", () => setSpeed(b.dataset.speed)));
    $("speed-input").addEventListener("change", e => setSpeed(e.target.value));
    setSpeed($("speed-input").value);

    const tabs = document.querySelectorAll(".tab-btn");
    tabs.forEach(b => b.addEventListener("click", () => {
        choose(tabs, b);
        document.querySelectorAll(".tab-content").forEach(c => c.classList.toggle("active", c.id === "tab-" + b.dataset.tab));
    }));
    choose(tabs, tabs[0]);

    const categories = document.querySelectorAll(".cat-pill");
    categories.forEach(b => b.addEventListener("click", () => choose(categories, b)));
    choose(categories, categories[0]);
    document.querySelectorAll(".day-pill").forEach(b => {
        b.setAttribute("aria-pressed", b.classList.contains("active"));
        b.addEventListener("click", () => b.setAttribute("aria-pressed", b.classList.toggle("active")));
    });

    setUpForm("save", "btn-save", chosenPlace, savePlace);
    setUpForm("schedule", "btn-schedule-add", chosenPlace, saveSchedule);
    setUpForm("profile", "btn-profile-save", () => {}, saveProfile);
    setUpPanels();
    setUpSearch();
    setUpSteering();
    setUpDialogs();
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("click", e => {
        if (!e.target.closest(".search-container")) hideSearch();
        if (!e.target.closest("#device-badge, #device-dropdown")) closeDeviceMenu();
    });

    startMap();
    setRoute([]);
    loadRecent(); loadSaved(); loadProfiles(); loadSchedules(); loadRoutes();
    fillList("popular-list", POPULAR.map(p => ({ name: p.name, pick: () => goTo(p.lat, p.lon) })));
    refresh();
});

// ── What the app is doing ────────────────────────────────────
async function refresh() {
    const turn = ++statusTurn;
    try {
        const state = await get("/api/status");
        if (turn === statusTurn) render(state);
    } catch (e) {
        console.warn(e);
    }
    clearTimeout(statusTimer);
    statusTimer = setTimeout(refresh, shown?.moving ? 500 : 1500);
}

function render(state) {
    const before = shown;
    shown = state;
    renderPhone(state.phone, before?.phone);

    // The marker follows the phone, but stays where someone put it while the phone holds still.
    const was = before?.location, now = state.location;
    const switched = state.phone.udid && lastPhone && state.phone.udid !== lastPhone;
    lastPhone = state.phone.udid || lastPhone;
    if (switched || (was && !now)) clearMarker();
    if (now && (switched || now.lat !== was?.lat || now.lon !== was?.lon)) {
        placeMarker(now.lat, now.lon);
        if (!before) map.setView([now.lat, now.lon]);
        else if (followMode && state.moving) map.panTo([now.lat, now.lon], { animate: true, duration: 0.3 });
    }

    $("btn-undo").disabled = !state.undo;
    $("btn-undo").title = state.undo ? "Back to " + short(state.undo) : "Nothing to undo";
    $("btn-wander-start").disabled = state.moving === "wander";
    $("btn-wander-stop").disabled = state.moving !== "wander";
    renderRoute(state, before);
    renderCooldown(state.cooldown);
    if (state.problem && before && state.problem.id !== before.problem?.id) toast(state.problem.text, "error");
}

function renderPhone(phone, before) {
    const type = phone.connected ? phone.connection_type : "";
    $("device-dot").classList.toggle("connected", phone.connected);
    $("device-label").textContent = phone.connected ? phone.name : phone.connecting ? "Connecting..." : "No device";
    $("dev-conn").textContent = $("status-conn-text").textContent = type;
    $("dev-conn").className = "conn-badge " + type.toLowerCase();
    show("dev-conn", phone.connected);
    show("status-connection", phone.connected);
    show("device-info-compact", phone.connected);
    show("setup-guide", !phone.connected);
    $("dev-ios").textContent = phone.ios_version || "";
    $("dev-model").textContent = phone.model || "";
    $("dev-udid").textContent = phone.udid || "";
    if (phone.connected && !before?.connected) { $("connect-status").textContent = ""; toast("iPhone connected (" + type + ")"); }
    if (!phone.connected && before?.connected) toast("The iPhone disconnected", "error");
}

function renderRoute(state, before) {
    const running = state.moving === "route", now = state.route;
    $("btn-route-stop").disabled = !running;
    show("btn-route-pause", running && !now.paused);
    show("btn-route-resume", running && now.paused);
    show("route-progress", running);
    show("status-route", running);
    updateRouteButtons();
    if (running) {
        const percent = Math.round(now.progress_pct) + "%";
        $("progress-bar").style.width = percent;
        $("route-pct").textContent = percent;
        $("status-route-text").textContent = now.left_km.toFixed(1) + " km | " + Math.ceil(now.left_km / now.speed_kmh * 60) + " min | " + percent;
    } else if (before?.moving === "route" && now?.completed) {
        toast("Route completed");
        show("btn-route-save", route.points.length > 1);
    }
}

function renderCooldown(c) {
    const two = n => String(Math.floor(n)).padStart(2, "0");
    $("cooldown-time").textContent = c.active ? two(c.remaining_seconds / 60) + ":" + two(c.remaining_seconds % 60) : "00:00";
    $("cooldown-bar").style.width = (c.active ? (1 - c.remaining_seconds / c.total_seconds) * 100 : 100) + "%";
    $("cooldown-badge").textContent = $("status-cooldown-text").textContent = c.active ? "WAIT" : "READY";
    $("cooldown-badge").classList.toggle("active", c.active);
    $("status-cooldown-text").style.color = c.active ? "var(--red)" : "var(--green)";
    $("status-dot").classList.toggle("connected", !c.active);
}

// ── The phone ────────────────────────────────────────────────
async function connect(wifi, udid = null) {
    const buttons = [$("btn-connect"), $("btn-connect-wifi")];
    buttons.forEach(b => { b.disabled = true; });
    buttons[wifi ? 1 : 0].classList.add("btn-loading");
    $("connect-status").textContent = wifi ? "Looking for your iPhone on WiFi..." : "Looking for your iPhone...";
    try {
        await post("/api/device/connect", { wifi, udid });
        $("connect-status").textContent = "";
    } catch (e) {
        $("connect-status").textContent = e.message;
        toast(e.message, "error");
    }
    buttons.forEach(b => { b.disabled = false; b.classList.remove("btn-loading"); });
    refresh();
}

async function toggleDeviceMenu() {
    const menu = $("device-dropdown"), badge = $("device-badge");
    if (!menu.classList.contains("hidden")) return closeDeviceMenu();
    let phones;
    try { phones = await get("/api/devices"); } catch (e) { return toast(e.message, "error"); }
    menu.replaceChildren(...phones.map(phone => {
        const option = element("button", "device-option");
        option.append(element("span", "mono", phone.udid.substring(0, 12) + "..."),
            ...phone.connection_types.map(t => element("span", "conn-badge " + t.toLowerCase(), t)));
        option.addEventListener("click", () => {
            closeDeviceMenu();
            badge.focus();
            connect(!phone.connection_types.includes("USB"), phone.udid);
        });
        return option;
    }));
    if (!phones.length) menu.append(element("div", "empty-state", "No devices found"));
    const box = badge.getBoundingClientRect();
    menu.style.top = (box.bottom + 4) + "px";
    menu.style.right = (window.innerWidth - box.right) + "px";
    menu.classList.remove("hidden");
    badge.setAttribute("aria-expanded", "true");
    menu.querySelector("button")?.focus();
}

function closeDeviceMenu() {
    show("device-dropdown", false);
    $("device-badge").setAttribute("aria-expanded", "false");
}

// ── Map ──────────────────────────────────────────────────────
function startMap() {
    map = L.map("map", { zoomControl: false, maxZoom: 19, worldCopyJump: true }).setView(NEW_YORK, 13);
    routeLayer = L.layerGroup().addTo(map);
    showMap(!lightTheme);
    map.on("click", e => {
        const { lat, lng } = e.latlng.wrap();
        if (e.originalEvent.shiftKey) setRoute([...route.points, { lat, lng }], { track: route.track });
        else goTo(lat, lng, null);
    });
    map.on("mousemove", e => {
        const { lat, lng } = e.latlng.wrap();
        $("coord-hud-text").textContent = lat.toFixed(6) + ", " + lng.toFixed(6);
        show("coord-hud", true);
    });
    map.on("mouseout", () => show("coord-hud", false));

    // Open near the person, unless they have already gone somewhere.
    const start = map.getCenter();
    get("/api/default-location").then(d => {
        if (!marker && map.getCenter().equals(start)) map.setView([d.lat, d.lon], 13);
    }).catch(e => console.warn(e));
}

/** Draw the map. When that fails, say so in its place and leave the rest of the app working. */
function showMap(dark) {
    darkTiles = dark;
    if (mapLayer) map.removeLayer(mapLayer);
    show("map-message", false);
    const layer = L.maplibreGL({ style: dark ? MAP_STYLES.dark : MAP_STYLES.light, attribution: MAP_CREDIT });
    try {
        layer.addTo(map);
    } catch (e) {
        console.warn(e);
        map.off(layer.getEvents(), layer);
        mapLayer = null;
        return showMapMessage("This computer cannot draw the map. You can still search, use saved places and type coordinates.");
    }
    mapLayer = layer;
    let drawn = false;
    layer.getMaplibreMap().once("style.load", () => { drawn = true; });
    layer.getMaplibreMap().on("error", () => {
        if (!drawn && layer === mapLayer) showMapMessage("The map did not load. Check your internet connection.");
    });
}

function showMapMessage(text) {
    $("map-message-text").textContent = text;
    show("map-message", true);
}

function toggleTheme() {
    lightTheme = !lightTheme;
    document.body.classList.toggle("light", lightTheme);
    localStorage.setItem("theme", lightTheme ? "light" : "dark");
    showMap(!lightTheme);
}

// ── Choosing a place ─────────────────────────────────────────
function short(place) { return place.lat.toFixed(4) + ", " + place.lon.toFixed(4); }

function isPlace(lat, lon) {
    return Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
}

/** What the boxes say. Everything that needs a place reads it here. */
function chosenPlace() {
    const lat = parseFloat($("lat-input").value), lon = parseFloat($("lon-input").value);
    if (isNaN(lat) || isNaN(lon)) throw new Error("Place a marker on the map first");
    return { lat, lon };
}

/** Put the marker on a place. In teleport mode the phone goes there too. */
function goTo(lat, lon, zoom = 15) {
    if (!isPlace(lat, lon)) return toast("That place is not on the map", "error");
    if (zoom) map.flyTo([lat, lon], zoom, { duration: 1 });
    placeMarker(lat, lon);
    if (teleportMode) attempt(() => warp({ lat, lon }));
}

function placeMarker(lat, lon) {
    if (marker) marker.setLatLng([lat, lon]);
    else {
        const icon = L.divIcon({ className: "neon-marker-container", html: '<div class="neon-marker"><div class="neon-marker-pulse"></div><div class="neon-marker-dot"></div></div>', iconSize: [20, 20], iconAnchor: [10, 10] });
        marker = L.marker([lat, lon], { icon, keyboard: false }).addTo(map);
    }
    showCoords(lat, lon);
    updateRouteButtons();
}

function clearMarker() {
    marker?.remove();
    marker = null;
    $("lat-input").value = $("lon-input").value = "";
    $("coord-text").textContent = "Click map to set location";
    updateRouteButtons();
}

function showCoords(lat, lon) {
    // The boxes always hold decimals, because every button reads them. The format only changes the text above.
    $("lat-input").value = lat.toFixed(6);
    $("lon-input").value = lon.toFixed(6);
    $("coord-text").textContent = coordFormat === "dms" ? toDMS(lat, "N", "S") + " " + toDMS(lon, "E", "W") : lat.toFixed(6) + ", " + lon.toFixed(6);
}

function toDMS(degrees, positive, negative) {
    const tenths = Math.round(Math.abs(degrees) * 36000);
    const d = Math.floor(tenths / 36000), m = Math.floor(tenths % 36000 / 600), s = (tenths % 600 / 10).toFixed(1);
    return d + "\u00B0" + m + "'" + s + '"' + (degrees >= 0 ? positive : negative);
}

function toggleCoordFormat() {
    coordFormat = coordFormat === "dd" ? "dms" : "dd";
    localStorage.setItem("coord_fmt", coordFormat);
    $("btn-coord-fmt").textContent = coordFormat.toUpperCase();
    if (marker) showCoords(marker.getLatLng().lat, marker.getLatLng().lng);
}

function toggleTeleport() {
    teleportMode = !teleportMode;
    $("btn-teleport").classList.toggle("active", teleportMode);
    $("btn-teleport").setAttribute("aria-pressed", teleportMode);
    toast(teleportMode ? "Teleport is on. Click the map to move there at once." : "Teleport is off");
}

async function pasteCoords() {
    let text;
    try { text = await navigator.clipboard.readText(); } catch (e) { throw new Error("The app may not read the clipboard"); }
    const found = text.match(/@(-?\d+\.?\d*),(-?\d+\.?\d*)/) || text.match(/(-?\d+\.?\d*)[,\s]+(-?\d+\.?\d*)/);
    const lat = parseFloat(found?.[1]), lon = parseFloat(found?.[2]);
    if (!isPlace(lat, lon)) throw new Error("No coordinates in the clipboard");
    map.flyTo([lat, lon], 15, { duration: 1 });
    placeMarker(lat, lon);
    toast("Pasted " + short({ lat, lon }));
}

// ── Moving the phone there ───────────────────────────────────
/** The phone is here now, or back on real GPS. Noted at once, so the next status leaves a place chosen since then alone. */
function arrived(place) {
    if (place) placeMarker(place.lat, place.lon);
    else clearMarker();
    if (shown) shown.location = place && { lat: place.lat, lon: place.lon };
}

async function warp(place) {
    const { warning } = await post("/api/location/set", place);
    arrived(place);
    toast("Location set: " + short(place));
    if (warning) toast(warning, "warning");
    loadRecent();
}

async function undo() {
    const place = shown.undo;
    await post("/api/location/undo");
    arrived(place);
    map.flyTo([place.lat, place.lon], map.getZoom(), { duration: 0.8 });
    toast("Back to " + short(place));
}

async function reset() {
    await post("/api/location/clear");
    arrived(null);
    toast("Reset to real GPS");
}

// ── Search ───────────────────────────────────────────────────
function setUpSearch() {
    const input = $("search-input");
    input.addEventListener("input", () => {
        clearTimeout(searchTimer);
        if (input.value.trim().length < 2) return hideSearch();
        searchTimer = setTimeout(() => search(false), 250);
    });
    input.addEventListener("focus", () => { if ($("search-results").children.length) $("search-results").classList.add("visible"); });
    input.addEventListener("keydown", e => {
        const items = [...$("search-results").querySelectorAll(".search-item")];
        if (e.key === "ArrowDown") highlight(items, Math.min(searchHighlight + 1, items.length - 1));
        else if (e.key === "ArrowUp") highlight(items, Math.max(searchHighlight - 1, 0));
        else if (e.key === "Enter") items[searchHighlight] ? items[searchHighlight].click() : search(true);
        else return;
        e.preventDefault();
    });
}

function hideSearch() {
    $("search-results").classList.remove("visible");
    searchHighlight = -1;
}

function highlight(items, index) {
    searchHighlight = index;
    items.forEach((item, i) => item.classList.toggle("highlighted", i === index));
    items[index]?.scrollIntoView({ block: "nearest" });
}

/** While someone types this stays quiet. Enter asks more places, and always gives an answer. */
async function search(enter) {
    clearTimeout(searchTimer);
    const input = $("search-input"), box = $("search-results"), query = input.value.trim();
    if (!query) return;
    let results = [], failed = null;
    try { results = await get("/api/search?q=" + encodeURIComponent(query) + (enter ? "&enter=1" : "")); } catch (e) { failed = e.message; }
    if (query !== input.value.trim()) return;
    hideSearch();
    box.replaceChildren(...results.map(result => {
        const item = element("button", "search-item"), icon = element("div", "search-item-icon");
        icon.innerHTML = PIN_SVG;
        item.append(icon, element("div", "search-item-text", result.display_name));
        item.addEventListener("click", () => {
            hideSearch();
            input.value = result.display_name;
            goTo(result.lat, result.lon, 16);
        });
        return item;
    }));
    if (!results.length && enter) box.append(element("div", "empty-state", failed || "No places found"));
    box.classList.toggle("visible", box.children.length > 0);
}

// ── Lists of saved things ────────────────────────────────────
/** Rows of {name, detail, title, pick, drop}: a button to use one, and a button to delete it. */
function fillList(id, rows, emptyText) {
    $(id).replaceChildren(...rows.map(row => {
        const item = element("div", "saved-item"), main = element(row.pick ? "button" : "div", "saved-pick");
        main.append(element("span", "saved-name", row.name));
        if (row.detail) main.append(element("span", "saved-coords", row.detail));
        if (row.title) main.title = row.title;
        if (row.pick) main.addEventListener("click", row.pick);
        item.append(main);
        if (row.drop) {
            const button = element("button", "saved-del", "\u00D7");
            button.title = "Delete";
            button.setAttribute("aria-label", "Delete " + row.name);
            button.addEventListener("click", () => attempt(async () => {
                const place = [...$(id).children].indexOf(item);
                await row.drop();
                toast('Deleted "' + row.name + '"');
                const left = $(id).querySelectorAll(".saved-del");
                left[Math.min(place, left.length - 1)]?.focus();
            }));
            item.append(button);
        }
        return item;
    }));
    if (!rows.length) $(id).append(element("div", "empty-state", emptyText));
}

async function loadList(id, path, emptyText, toRow, keep = () => true) {
    try {
        fillList(id, (await get(path)).map(toRow).filter(keep), emptyText);
    } catch (e) {
        $(id).replaceChildren(element("div", "empty-state", e.message));
    }
}

function near(place) { return isPlace(place.lat, place.lon) ? place.lat.toFixed(2) + ", " + place.lon.toFixed(2) : "--"; }

/** The file keeps every visit. The list shows each place once, newest first. */
function loadRecent() {
    const seen = new Set();
    return loadList("recent-list", "/api/history", "No recent locations", h => ({
        name: isPlace(h.lat, h.lon) ? short(h) : "--", detail: timeAgo(h.ts), pick: () => goTo(h.lat, h.lon),
    }), row => !seen.has(row.name) && seen.add(row.name));
}

function timeAgo(seconds) {
    const s = Date.now() / 1000 - seconds;
    if (s < 60) return "just now";
    if (s < 3600) return Math.floor(s / 60) + "m ago";
    if (s < 86400) return Math.floor(s / 3600) + "h ago";
    return Math.floor(s / 86400) + "d ago";
}

function loadSaved() {
    return loadList("saved-list", "/api/saved", "No saved locations", p => ({
        name: p.name, detail: near(p), pick: () => goTo(p.lat, p.lon),
        drop: async () => { await remove("/api/saved/" + encodeURIComponent(p.name)); await loadSaved(); },
    }));
}

function loadSchedules() {
    return loadList("schedule-list", "/api/schedules", "No schedules", s => ({
        name: s.name, detail: s.time + " " + dayNames(s.days || []), title: near(s),
        drop: async () => { await remove("/api/schedules/" + encodeURIComponent(s.id)); await loadSchedules(); },
    }));
}

function dayNames(days) {
    const joined = days.join(" ");
    if (days.length === 7) return "Every day";
    if (joined === "mon tue wed thu fri") return "Weekdays";
    if (joined === "sat sun") return "Weekends";
    return days.map(d => d[0].toUpperCase() + d[1]).join(" ");
}

function loadProfiles() {
    return loadList("profile-list", "/api/profiles", "No profiles", p => ({
        name: p.name, detail: near(p),
        pick: () => attempt(async () => {
            const profile = await post("/api/profiles/" + encodeURIComponent(p.name) + "/load");
            useSettings(profile.speed, profile.route_mode);
            if (isPlace(profile.lat, profile.lon)) {
                arrived(profile);
                map.flyTo([profile.lat, profile.lon], 15);
            }
            toast('Profile "' + p.name + '" loaded');
        }),
        drop: async () => { await remove("/api/profiles/" + encodeURIComponent(p.name)); await loadProfiles(); },
    }));
}

function loadRoutes() {
    return loadList("route-history-list", "/api/routes", "No saved routes", r => ({
        name: r.name, detail: Number.isFinite(r.distance_km) ? r.distance_km.toFixed(1) + " km" : "",
        pick: () => {
            const points = Array.isArray(r.waypoints) ? r.waypoints : [];
            if (points.length < 2 || !points.every(p => isPlace(p.lat, p.lng))) return toast("That route has points that are not on the map", "error");
            setRoute(points, { track: r.track, distance: r.distance_km });
            useSettings(r.speed, r.mode);
            map.flyTo([points[0].lat, points[0].lng], 14);
            toast('Loaded "' + r.name + '"');
        },
        drop: async () => { await remove("/api/routes/" + encodeURIComponent(r.id)); await loadRoutes(); },
    }));
}

// ── Forms inside the panels ──────────────────────────────────
function setUpForm(name, opener, check, save) {
    const form = $(name + "-form"), field = $(name + "-name");
    const close = () => { form.classList.add("hidden"); $(opener).focus(); };
    form.close = close;
    onClick(opener, () => {
        check();
        form.classList.remove("hidden");
        field.value = "";
        field.focus();
        form.scrollIntoView({ block: "nearest" });
    });
    $("btn-" + name + "-cancel").addEventListener("click", close);
    onClick("btn-" + name + "-confirm", async () => { await save(field.value); close(); });
}

async function savePlace(name) {
    await post("/api/saved", { name, ...chosenPlace(), category: document.querySelector(".cat-pill.active").dataset.cat });
    toast('Saved "' + name.trim() + '"');
    loadSaved();
}

async function saveSchedule(name) {
    const days = [...document.querySelectorAll(".day-pill.active")].map(b => b.dataset.day);
    await post("/api/schedules", { name, ...chosenPlace(), time: $("schedule-time").value, days });
    toast("Schedule added");
    loadSchedules();
}

async function saveProfile(name) {
    let place = { lat: null, lon: null };
    try { place = chosenPlace(); } catch (e) { /* a profile can hold only the speed and mode */ }
    await post("/api/profiles", { name, ...place, speed: speed(), route_mode: $("route-mode").value });
    toast('Profile "' + name.trim() + '" saved');
    loadProfiles();
}

// ── Speed ────────────────────────────────────────────────────
function speed() { return parseFloat($("speed-input").value); }

function setSpeed(value) {
    $("speed-input").value = value;
    const buttons = [...document.querySelectorAll(".seg-btn")];
    choose(buttons, buttons.find(b => parseFloat(b.dataset.speed) === speed()));
    $("status-speed-text").textContent = (speed() || 0) + " km/h";
}

/** Bring back what was saved. Older saves may lack one or both. */
function useSettings(savedSpeed, mode) {
    if (savedSpeed > 0) setSpeed(savedSpeed);
    if ([...$("route-mode").options].some(o => o.value === mode)) $("route-mode").value = mode;
}

// ── Routes ───────────────────────────────────────────────────
/** Show these points as the route. A track is already a path, so it is followed as it is. */
function setRoute(points, { track = false, path = null, distance = 0 } = {}) {
    route = { points, track: Boolean(track), path, distance };
    routeLayer.clearLayers();
    const line = path || points.map(p => [p.lat, p.lng]);
    if (line.length > 1) L.polyline(line, path ? { color: "#8B5CF6", weight: 3, opacity: 0.6 } : { color: "#8B5CF6", weight: 2, dashArray: "8 6", opacity: 0.6 }).addTo(routeLayer);
    points.forEach((p, i) => {
        if (route.track && i > 0 && i < points.length - 1) return;
        L.circleMarker([p.lat, p.lng], { radius: 6, color: "#8B5CF6", fillColor: "#8B5CF6", fillOpacity: 1, weight: 0 })
            .bindTooltip(String(i + 1), { permanent: true, direction: "center", className: "route-label" }).addTo(routeLayer);
    });
    $("route-hint").textContent = !points.length ? "Shift+click map to add route points"
        : points.length + (points.length > 1 ? " points" : " point") + ". Shift+click to add more";
    show("btn-route-save", false);
    updateRouteButtons();
}

/** The line, the points or the marker, whichever is on the map. */
function onScreen() {
    if (route.path) return { waypoints: route.path.map(([lat, lng]) => ({ lat, lng })), track: true };
    if (route.points.length) return { waypoints: route.points, track: route.track };
    return { waypoints: marker ? [marker.getLatLng()] : [], track: false };
}

function updateRouteButtons() {
    $("btn-route-start").disabled = route.points.length < 2 || findingRoads || shown?.moving === "route";
    $("btn-gpx-export").disabled = !onScreen().waypoints.length;
}

async function startRoute() {
    const { points, track } = route, mode = $("route-mode").value;
    findingRoads = true;
    updateRouteButtons();
    try {
        const started = await post("/api/route/start", { waypoints: points, track, speed: speed(), mode, randomize_speed: $("speed-randomize").checked });
        if (points === route.points) setRoute(points, { track, path: started.path, distance: started.distance_km });
        toast("Route started: " + started.distance_km + " km");
    } finally {
        findingRoads = false;
        updateRouteButtons();
    }
}

async function saveRoute() {
    const name = prompt("Name this route:");
    if (!name?.trim()) return;
    await post("/api/routes", { name, waypoints: route.points, track: route.track, speed: speed(), mode: $("route-mode").value, distance_km: route.distance });
    toast('Route "' + name.trim() + '" saved');
    show("btn-route-save", false);
    loadRoutes();
}

async function importGPX() {
    const file = $("gpx-file").files[0];
    $("gpx-file").value = "";
    if (!file) return;
    const { waypoints, track } = await post("/api/gpx/import", file);
    setRoute(waypoints, { track });
    map.flyTo([waypoints[0].lat, waypoints[0].lng], 14);
    toast("Imported " + waypoints.length + (waypoints.length > 1 ? " points" : " point"));
}

async function exportGPX() {
    const answer = await post("/api/gpx/export", onScreen());
    if (!(answer instanceof Blob)) {
        if (answer.saved) toast("Route exported");
        return;
    }
    const link = element("a", "");
    link.href = URL.createObjectURL(answer);
    link.download = "route.gpx";
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 60000);
    toast("Your browser is saving route.gpx");
}

// ── Wander and circle ────────────────────────────────────────
function radius() { return parseFloat($("wander-radius").value); }

async function startWander() {
    await post("/api/wander/start", { ...chosenPlace(), radius: radius(), speed: speed() });
    toast("Wandering within " + radius() + " m");
}

async function makeCircle() {
    const { waypoints } = await post("/api/route/circular", { ...chosenPlace(), radius: radius() });
    setRoute(waypoints);
    toast("Circle ready. Press Start to walk it.");
}

// ── Steering ─────────────────────────────────────────────────
const KEYS = { w: "n", a: "w", s: "s", d: "e", arrowup: "n", arrowdown: "s", arrowleft: "w", arrowright: "e" };
const heldKeys = new Set();
let heldPad = null;
let wantedDirection = null, sentDirection = null, steering = false;

function setUpSteering() {
    document.querySelectorAll(".joy-btn[data-dir]").forEach(button => {
        const press = () => { heldPad = button.dataset.dir; steer(); };
        const release = () => { if (heldPad === button.dataset.dir) { heldPad = null; steer(); } };
        button.addEventListener("pointerdown", press);
        ["pointerup", "pointerleave", "pointercancel", "blur"].forEach(type => button.addEventListener(type, release));
        button.addEventListener("keydown", e => {
            if (e.key !== "Enter" && e.key !== " ") return;
            e.preventDefault();
            if (!e.repeat) press();
        });
        button.addEventListener("keyup", e => { if (e.key === "Enter" || e.key === " ") release(); });
    });
    onClick("btn-joy-stop", () => { letGo(); return post("/api/joystick/stop"); });
    document.addEventListener("keyup", e => { if (heldKeys.delete(e.key.toLowerCase())) steer(); });
    window.addEventListener("blur", letGo);
}

/** Let go of every key and button, as when the window loses focus and will not see them released. */
function letGo() {
    heldKeys.clear();
    heldPad = null;
    steer();
}

function heldDirection() {
    if (heldPad) return heldPad;
    const held = new Set([...heldKeys].map(key => KEYS[key]));
    const ns = held.has("n") ? "n" : held.has("s") ? "s" : "", ew = held.has("e") ? "e" : held.has("w") ? "w" : "";
    return ns + ew || null;
}

/** Tell the phone the direction being held. One message at a time, so a stop can never overtake its start. */
async function steer() {
    wantedDirection = heldDirection();
    document.querySelectorAll(".joy-btn").forEach(b => b.classList.toggle("active", b.dataset.dir === wantedDirection));
    if (steering) return;
    steering = true;
    try {
        while (wantedDirection !== sentDirection) {
            const direction = wantedDirection;
            if (direction) await post("/api/joystick/move", { direction, speed: speed() });
            else await post("/api/joystick/stop");
            sentDirection = direction;
            refresh();
        }
    } catch (e) {
        sentDirection = wantedDirection; // try again at the next press or release, not in a loop
        if (!e.skipped) toast(e.message, "error");
    } finally {
        steering = false;
    }
}

// ── Keyboard ─────────────────────────────────────────────────
function onKeyDown(e) {
    const key = e.key.toLowerCase(), open = document.querySelector("dialog[open]");
    if (open) {
        if ((open.id === "shortcuts" && key === "?") || (open.id === "notes" && key === "g")) open.close();
        return;
    }
    if (key === "escape") return closeWhatIsOpen();
    if (e.metaKey || e.ctrlKey || e.altKey) return letGo(); // a Mac does not report letters released while Cmd is down
    if (e.repeat || e.target.closest("input, select, textarea")) {
        if (KEYS[key] && !e.target.closest("input, select, textarea")) e.preventDefault();
        return;
    }
    if (KEYS[key]) { heldKeys.add(key); steer(); }
    else if (key === "?") openDialog("shortcuts");
    else if (key === "g") openDialog("notes");
    else if (key === "t") toggleTeleport();
    else if (key === "+" || key === "=") map.zoomIn();
    else if (key === "-") map.zoomOut();
    else return;
    e.preventDefault();
}

function closeWhatIsOpen() {
    if (!$("device-dropdown").classList.contains("hidden")) { closeDeviceMenu(); $("device-badge").focus(); }
    else if ($("search-results").classList.contains("visible")) hideSearch();
    else document.querySelectorAll(".inline-form:not(.hidden)").forEach(form => form.close());
}

// ── Panels and dialogs ───────────────────────────────────────
function setUpPanels() {
    document.querySelectorAll(".hud-panel").forEach(panel => {
        const button = panel.querySelector(".hud-panel-close");
        const collapse = closed => {
            panel.classList.toggle("collapsed", closed);
            button.setAttribute("aria-expanded", !closed);
        };
        collapse(localStorage.getItem("panel_" + panel.id) === "collapsed");
        panel.querySelector(".hud-panel-header").addEventListener("click", () => {
            collapse(!panel.classList.contains("collapsed"));
            localStorage.setItem("panel_" + panel.id, panel.classList.contains("collapsed") ? "collapsed" : "open");
        });
    });
}

function setUpDialogs() {
    $("btn-shortcuts").addEventListener("click", () => openDialog("shortcuts"));
    $("btn-notes").addEventListener("click", () => openDialog("notes"));
    ["shortcuts", "notes"].forEach(id => {
        const dialog = $(id);
        dialog.querySelector(".dialog-close").addEventListener("click", () => dialog.close());
        dialog.addEventListener("click", e => { if (e.target === dialog) dialog.close(); });
    });
    if (!localStorage.getItem("ob_done")) openDialog("onboarding");
}

function openDialog(id) {
    letGo();
    $(id).showModal();
}

// ── Welcome screens ──────────────────────────────────────────
function obNext(page) {
    document.querySelectorAll(".ob-page").forEach(p => p.classList.toggle("hidden", p.id !== "ob-page-" + page));
    document.querySelectorAll(".ob-dot").forEach((d, i) => d.classList.toggle("active", i + 1 === page));
}
function obSkip() { localStorage.setItem("ob_done", "1"); $("onboarding").close(); }
function obDone() { if ($("ob-dismiss").checked) localStorage.setItem("ob_done", "1"); $("onboarding").close(); }
