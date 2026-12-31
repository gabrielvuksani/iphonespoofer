// Text from people and from search goes in with textContent, never as HTML.

// ── State ────────────────────────────────────────────────────
let map, mapLayer, routeLayer;
let phoneMarker = null, marker = null;
let chosen = false;             // the boxes hold a place someone is choosing, not where the iPhone is
let shown = null;               // the last status from the app
let statusTurn = 0;             // a status asked for before something changed is out of date
let newestLook = 0;             // the last one that was asked for
let statusTimer = null;
let route = { id: null, points: [], track: false, path: null, distance: null };
let starting = null;            // the start this page asked for, until it has an answer or something newer called it off
let lookupsHere = new Set();    // the lookups this page asked for, so it hears itself how they end
let darkTiles = true;
let teleportMode = false;
let followMode = false;
let coordFormat = localStorage.getItem("coord_fmt") || "dd";
let lightTheme = localStorage.getItem("theme") === "light";
let searchTimer = null;         // while a search waits for the next letter

const NEW_YORK = [40.7128, -74.006];

// OpenFreeMap needs no key and has no request limit.
const MAP_STYLES = {
    dark: "https://tiles.openfreemap.org/styles/dark",
    light: "https://tiles.openfreemap.org/styles/positron",
};

// What the road service asks to be shown. The map brings its own credits.
const ROAD_CREDIT = 'Roads by <a href="https://project-osrm.org">OSRM</a>, <a href="https://www.openstreetmap.org/fixthemap">fix the map</a>';
// Roads and search come from here too, so it is named as long as the map does not do that.
const DATA_CREDIT = 'Data from <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a>';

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

const PHONE_ICON = { className: "neon-marker-container", html: '<div class="neon-marker"><div class="neon-marker-pulse"></div><div class="neon-marker-dot"></div></div>', iconSize: [20, 20], iconAnchor: [10, 10] };
const MARKER_ICON = { className: "pin-marker", html: '<svg width="30" height="30" viewBox="0 0 24 24"><path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0118 0z"/><circle cx="12" cy="10" r="3"/></svg>', iconSize: [30, 30], iconAnchor: [15, 29] };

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

/** A message goes by itself. Only one that says what to do once it is closed stays until then. With false nobody can close it. */
function toast(message, type = "success", closed = null) {
    const el = element("div", "toast " + type, message);
    if (closed) {
        const close = element("button", "hud-panel-close", "\u00D7");
        close.setAttribute("aria-label", "Close message");
        close.addEventListener("click", () => { el.remove(); closed(); });
        el.append(close);
    } else if (closed === null) setTimeout(() => { el.classList.add("out"); setTimeout(() => el.remove(), 300); }, type === "success" ? 3000 : 6000);
    $("toasts").appendChild(el);
    el.scrollIntoView({ block: "nearest" }); // there can be many that nobody has closed yet
    return el;
}

/** What happened while nobody was pressing anything stays until it is closed, or until it is solved. The app keeps the list. */
function showNotices(notices) {
    document.querySelectorAll(".toast[data-notice]").forEach(el => {
        if (!notices.some(n => String(n.id) === el.dataset.notice)) el.remove();
    });
    if (document.querySelector("dialog[open]")) return; // behind it nobody would see them
    for (const notice of notices.filter(n => !document.querySelector(`.toast[data-notice="${n.id}"]`)))
        toast(notice.text, notice.type, notice.id !== NO_ANSWER && (() => attempt(() => remove("/api/notices/" + notice.id)))).dataset.notice = notice.id;
}

/** Talk to the app. Throws, in words for the person, unless it said yes. */
async function request(method, path, body, signal) {
    const options = { method, signal };
    if (body instanceof Blob) options.body = body;
    else if (body) { options.body = JSON.stringify(body); options.headers = { "Content-Type": "application/json" }; }
    let answer;
    try {
        answer = await fetch(path, options);
    } catch (e) {
        checkWanted(signal);
        throw Object.assign(new Error(NO_ANSWER), { noAnswer: true });
    }
    if (answer.headers.get("Content-Type")?.startsWith("application/gpx")) return answer.blob();
    const data = await answer.json().catch(() => ({}));
    checkWanted(signal);
    if (!answer.ok) {
        const error = new Error(data.error || "Something went wrong. Try again.");
        error.answered = true;
        error.notice = data.notice; // the number of the message in the status that says this, if there is one
        error.skipped = answer.status === 409; // something newer took over, so there is nothing to tell
        throw error;
    }
    return data;
}
/** One that was called off has nothing to tell, however far it got. */
function checkWanted(signal) {
    if (signal?.aborted) throw Object.assign(new Error("Called off"), { skipped: true });
}
/** Ask for something only to show it, when that can take long. A browser has room for six requests, and whatever comes next
    waits until one is over, also Stop. So there is one of each kind: a newer one ends the older, and so does stopAsking(). */
const asking = {};              // what is on its way
async function ask(what, path) {
    stopAsking(what);
    const mine = asking[what] = new AbortController();
    try { return await request("GET", path, null, mine.signal); } finally { if (asking[what] === mine) delete asking[what]; }
}
function stopAsking(what) {
    asking[what]?.abort();
    delete asking[what];
}
/** A request that changes something, so a status that was asked for before is out of date. */
async function change(method, path, body, signal) {
    statusTurn++;
    try { return await request(method, path, body, signal); } finally { statusTurn++; }
}
const get = path => request("GET", path);
const post = (path, body, signal) => change("POST", path, body, signal);
const remove = (path, body) => change("DELETE", path, body);
/** A command says which phone this page showed when it was given, and over which connection, so nothing else is ever moved
    instead, however long it takes to get there. It also says when that was: the app obeys the commands of a page in this
    order, even when a later one gets there first. */
const PAGE = String(Math.random());
let turn = 0;
function onScreenNow() { return { phone: shown?.target ?? null, connection: shown?.connection ?? null }; }
async function command(path, body, { from = onScreenNow(), given = ++turn, signal } = {}) {
    const about = { ...body, ...from, page: PAGE, turn: given };
    const answer = await (/location|move|start/.test(path) ? whenThereIsRoom(path, about, signal) : post(path, about, signal));
    // Whatever moves the phone ends a start that was asked for before it, and so do its Stop and a switch. A later start goes on.
    if (starting?.given < given && /location|start|move|route.stop|connect/.test(path)) starting = null;
    return answer;
}

/** What may have to wait for the iPhone or for roads. Those take places in the browser too, see ask(). So there are three at
    most, and the next one waits here. That is safe, because it says when it was given and for what. Warp and Reset never
    wait: nothing before them counts any more, so if need be nobody waits for the answers to that. Only the oldest, which can
    be at the iPhone already, and the last Reset before a Warp are still heard. */
const waiting = new Set(), ROOM = 3;
async function whenThereIsRoom(path, about, signal) {
    const isReset = path.endsWith("clear"), setsPlace = isReset || path.endsWith("set");
    stopAsking("start"); // the map goes where the iPhone goes now
    if (!setsPlace) while (waiting.size >= ROOM) await Promise.race([...waiting].map(other => other.isOver));
    else if (waiting.size >= ROOM) {
        const lastReset = isReset ? null : [...waiting].filter(other => other.isReset).at(-1);
        [...waiting].slice(1).forEach(other => { if (other !== lastReset) other.ends.abort(); });
    }
    checkWanted(signal);
    const mine = { isReset, ends: new AbortController() };
    signal?.addEventListener("abort", () => mine.ends.abort());
    const answer = post(path, about, mine.ends.signal).finally(() => waiting.delete(mine));
    mine.isOver = answer.catch(() => {});
    waiting.add(mine);
    return answer;
}

/** Do what someone asked for, and say so if it did not work. */
async function attempt(action) {
    try {
        await action();
    } catch (e) {
        sayWhy(e);
    }
    refresh();
}

/** The app's answers say how it was, so they are true whenever someone reads them. They go with the next press on Connect here. */
function sayWhy(e) {
    const press = ownPress;
    if (e.noAnswer) heardNothing();
    else if (!e.skipped) tell(e.message, "error", () => ownPress === press);
}

function onClick(id, action) { $(id).addEventListener("click", () => attempt(action)); }

/** What lies over the page closes when the focus leaves it, or it would cover what comes next. A press inside is no way
    out, so all of it can have the focus: text never has it, and Safari gives buttons none. */
function closeWhenLeft(around, close) {
    around.tabIndex = -1;
    around.addEventListener("focusout", e => { if (!around.contains(e.relatedTarget)) close(); });
    window.addEventListener("blur", close); // when the whole window loses it, Safari tells only the window
}

// ── Start ────────────────────────────────────────────────────
document.addEventListener("DOMContentLoaded", () => {
    document.body.classList.toggle("light", lightTheme);
    localStorage.removeItem("recent"); // Recent used to keep a second copy here

    onClick("btn-set", () => warp(chosenPlace()));
    onClick("btn-clear", reset);
    onClick("btn-undo", undo);
    onClick("btn-paste", pasteCoords);
    onClick("btn-marker-clear", () => { chosen = false; showPlaces(); });
    placeBoxes().forEach(box => {
        box.addEventListener("input", () => { chosen = placeBoxes().some(b => b.value); showPlaces(); });
        box.addEventListener("blur", () => { dropMarkerAt(shown?.location); showPlaces(); });
    });
    onClick("btn-route-start", startRoute);
    onClick("btn-route-stop", async () => { await command("/api/route/stop"); toast("Route stopped"); });
    onClick("btn-route-pause", () => command("/api/route/pause"));
    onClick("btn-route-resume", () => command("/api/route/resume"));
    onClick("btn-route-clear", clearRoute);
    onClick("btn-route-add", () => { const { lat, lon } = chosenPlace(); addPoint(lat, lon); });
    onClick("btn-gpx-export", exportGPX);
    $("btn-gpx-import").addEventListener("click", () => $("gpx-file").click());
    $("gpx-file").addEventListener("change", () => attempt(importGPX));
    onClick("btn-wander-start", startWander);
    onClick("btn-wander-stop", async () => { await command("/api/wander/stop"); toast("Wander stopped"); });
    onClick("btn-circular", makeCircle);
    onClick("btn-clear-recent", async () => { await remove("/api/history"); await loadRecent(); toast("History deleted"); });

    $("btn-connect").addEventListener("click", () => connect(false));
    $("btn-connect-wifi").addEventListener("click", () => connect(true));
    $("device-badge").addEventListener("click", toggleDeviceMenu);
    closeWhenLeft($("device-badge").parentElement, closeDeviceMenu);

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
    $("speed-input").addEventListener("keydown", e => { if (e.key === "Enter") e.target.blur(); }); // then the keys steer again
    setSpeed($("speed-input").value);

    const tabs = document.querySelectorAll(".tab-btn");
    tabs.forEach(b => b.addEventListener("click", () => {
        choose(tabs, b);
        document.querySelectorAll(".tab-content").forEach(c => c.classList.toggle("active", c.id === "tab-" + b.dataset.tab));
    }));
    choose(tabs, tabs[0]);

    document.querySelectorAll(".day-pill").forEach(b => {
        b.setAttribute("aria-pressed", b.classList.contains("active"));
        b.addEventListener("click", () => b.setAttribute("aria-pressed", b.classList.toggle("active")));
    });

    setUpForm("save", "btn-save", chosenPlace, savePlace);
    setUpForm("schedule", "btn-schedule-add", schedulePlace, saveSchedule);
    setUpForm("profile", "btn-profile-save", () => { const place = typedPlace(); return isPlace(place) ? place : null; }, saveProfile);
    setUpForm("route", "btn-route-save", shownRoute, saveRoute, ({ waypoints, distance_km, speed, mode }) =>
        [waypoints.length + " points", ...(distance_km ? [distance_km.toFixed(1) + " km"] : []), speed + " km/h", modeName(mode)].join(", "));
    setUpPanels();
    setUpSearch();
    setUpSteering();
    setUpDialogs();
    document.addEventListener("keydown", onKeyDown);
    document.addEventListener("paste", onPaste);
    document.addEventListener("click", e => {
        if (!e.target.closest(".search-container")) endSearch();
        if (!e.target.closest(".device-picker")) closeDeviceMenu();
    });

    startMap();
    setRoute([]);
    loadRecent(); loadSaved(); loadProfiles(); loadSchedules(); loadRoutes();
    fillList("popular-list", POPULAR.map(p => ({ name: p.name, pick: () => goTo(p.lat, p.lon) })));
    refresh();
});

// ── What the app is doing ────────────────────────────────────
async function refresh() {
    const turn = newestLook = ++statusTurn;
    clearTimeout(statusTimer);
    try {
        const state = await get("/api/status");
        unanswered = 0;
        loadUnread();
        if (turn === statusTurn) render(state);
    } catch (e) {
        console.warn(e);
        if (e.noAnswer && turn === newestLook) heardNothing(unanswered + 1);
    }
    if (turn !== newestLook) return; // the one that was asked for after this goes on
    statusTimer = setTimeout(refresh, turn !== statusTurn ? 0 : shown?.moving || lookingUp() ? 500 : 1500);
}

function render(state) {
    const before = shown, was = before?.location, now = state.location;
    shown = state;
    if (!before && state.moving) setSpeed(state.speed_kmh);
    if (ownPress?.isAnswered) ownPress.isOver = true; // this status is from after it
    drawConnection();
    if (now && (now.lat !== was?.lat || now.lon !== was?.lon)) {
        if (!before) map.setView([now.lat, now.lon]);
        else if (followMode && state.moving) map.panTo([now.lat, now.lon], { animate: true, duration: 0.3 });
    }
    $("btn-undo").disabled = !state.undo;
    $("btn-undo").title = state.undo ? "Back to " + short(state.undo) : "Nothing to undo";
    $("btn-wander-start").disabled = state.moving === "wander";
    $("btn-wander-stop").disabled = state.moving !== "wander";
    renderRoute(state, before);
    showPlaces();
    renderCooldown(state.cooldown);
}

function renderRoute(state, before) {
    const running = state.moving === "route", now = state.route;
    show("btn-route-pause", running && !now.paused);
    show("btn-route-resume", running && now.paused);
    show("route-progress", running);
    show("status-route", running);
    if (state.connection !== before?.connection) starting = null; // it was for the one before
    if (starting?.lookup && !running && state.lookup?.id !== starting.lookup) starting = null; // called off elsewhere, as by a schedule
    if (starting && state.lookup && !state.lookup.error) lookupsHere.add(starting.lookup = state.lookup.id);
    showSpeed();
    updateRouteButtons();
    if (running) {
        const percent = Math.round(now.progress_pct) + "%";
        $("progress-bar").style.width = percent;
        $("route-pct").textContent = percent;
        $("status-route-text").textContent = now.left_km.toFixed(1) + " km | " + Math.ceil(now.left_km / now.speed_kmh * 60) + " min | " + percent;
    }
    if (!starting && (lookingUp() ? state.lookup.id !== route.id : running && !(now.id === route.id && route.path))) showCurrentRoute();
    const failed = before?.lookup && !before.lookup.error && state.lookup?.id === before.lookup.id && state.lookup.error;
    if (failed && !lookupsHere.has(state.lookup.id)) toast(failed, "error");
    const finished = before?.route?.completed && before.route.id;
    if (before && now?.completed && now.id !== finished) toast("Route completed");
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

// ── The connection ───────────────────────────────────────────
// All that the page says about it is drawn in one place, drawConnection(), from the last status and from what the app cannot
// tell: that this window has pressed Connect and waits, and that the app does not answer. Nothing else writes there. Why
// connecting did not work is known only to the app, so every window says the same. While anyone connects, the page says only that.
let ownPress = null;            // the last one: { wifi }, then what it stopped. It is over with the next status, so both are drawn at once
let unanswered = 0;             // how often in a row the app did not answer. From two on the page says so, until the next status
let drawn = "connecting";       // what the badge says: no answer, connecting, none, or the number of the connection
let toldOf = null;              // the connection that this window has said is there
let news = [];                  // what it said about the connection or why something failed, and for how long that is true
let menuText = "", menuFailed = false; // what the open list of iPhones says while it has no rows, and whether it cannot be read

const NO_ANSWER = "The app did not answer. Close it and open it again.";

/** A press without an answer is enough. A look has to fail twice in a row, or one hiccup would flash. */
function heardNothing(times = 2) {
    unanswered = times;
    drawConnection();
}

function isWaiting() { return Boolean(ownPress && !ownPress.isOver && unanswered < 2); }

async function connect(wifi, udid = null) {
    // Each one waits for the one before it, and enough of them would hold up everything else, also Stop.
    if (isWaiting()) return tell("The app is still connecting. Pick again once that is over.", "error", () => drawn === "connecting");
    const press = ownPress = { wifi };
    drawConnection();
    try {
        press.stopped = (await command("/api/device/connect", { wifi, udid })).stopped;
    } catch (e) {
        if (!e.notice) sayWhy(e);
    }
    press.isAnswered = true;
    refresh();
}

/** Say something that is only true for a while. It goes as soon as it is not any more, and is never there twice. */
function tell(text, type, isTrue) {
    news.filter(n => n.text === text).forEach(n => n.el.remove());
    if (isTrue()) news = [...news.filter(n => n.el.isConnected), { text, isTrue, el: toast(text, type) }];
}

/** Only what changed, or a screen reader would say it again. */
function write(el, text) { if (el.textContent !== text) el.textContent = text; }

function drawConnection() {
    const isGone = unanswered > 1, waits = isWaiting();
    const phone = shown?.phone ?? { connecting: true }, connecting = !isGone && (waits || phone.connecting);
    const type = phone.connected ? phone.connection_type || "Connected" : "", settled = phone.connected && !connecting && !isGone;
    $("device-dot").classList.toggle("connected", Boolean(settled));
    $("device-label").textContent = isGone ? "No answer" : connecting ? "Connecting..." : phone.connected ? phone.name : "No device";
    $("dev-conn").textContent = $("status-conn-text").textContent = type;
    $("dev-conn").className = "conn-badge " + type.toLowerCase();
    show("dev-conn", settled);
    show("status-connection", phone.connected && !isGone);
    show("device-info-compact", phone.connected);
    show("setup-guide", !phone.connected);
    $("dev-ios").textContent = phone.ios_version || "";
    $("dev-model").textContent = phone.model || "";
    $("dev-udid").textContent = phone.udid ? shortId(phone.udid) : "";
    $("dev-udid").title = phone.udid || "";
    [$("btn-connect"), $("btn-connect-wifi")].forEach((button, n) => {
        button.disabled = waits;
        button.classList.toggle("btn-loading", waits && n === (ownPress.wifi ? 1 : 0));
    });
    write($("connect-status"), !waits ? "" : ownPress.wifi ? "Looking for your iPhone on WiFi..." : "Looking for your iPhone...");

    // The list of iPhones, if it is open. The rows stay, because someone can be on one of them.
    const text = $("device-dropdown").querySelector(".empty-state");
    if (text) write(text, isGone ? NO_ANSWER : menuFailed && connecting ? "The app is still connecting. Look again once that is over." : menuText);
    $("device-dropdown").querySelectorAll(".device-option").forEach(option => {
        const isInUse = !isGone && option.title === phone.udid, mark = option.querySelector(".in-use");
        if (isInUse === Boolean(mark)) return;
        if (!isInUse) { mark.remove(); option.removeAttribute("aria-current"); return; }
        option.setAttribute("aria-current", "true");
        option.append(element("span", "in-use", "In use"));
    });

    // Messages. Until the app has heard of a press here, its status can still say why an older one failed.
    const notices = (shown?.notices ?? []).filter(n => n.about !== "connection" || !isGone && (!waits || phone.connecting));
    if (isGone) notices.push({ id: NO_ANSWER, text: NO_ANSWER, type: "error" });
    const connection = phone.connected ? shown.connection : null;
    drawn = isGone ? "no answer" : connecting ? "connecting" : connection ?? "none";
    news.forEach(n => { if (!n.isTrue()) n.el.remove(); });
    showNotices(notices);
    if (connecting || isGone) return;
    const also = ownPress?.stopped ? ". The " + ownPress.stopped + " stopped." : "";
    if (ownPress) ownPress.stopped = null; // said once
    if (connection && connection !== toldOf) tell("iPhone connected" + (phone.connection_type ? " (" + phone.connection_type + ")" : "") + also, "success", () => drawn === connection);
    if (!connection && toldOf && phone.lost) tell("The iPhone disconnected" + also, "error", () => drawn === "none");
    toldOf = connection;
}

/** Phones with the same chip have ids that begin alike, so the end tells them apart. */
function shortId(udid) { return "\u2026" + udid.slice(-8); }

async function toggleDeviceMenu() {
    const menu = $("device-dropdown"), badge = $("device-badge");
    if (!menu.classList.contains("hidden")) return closeDeviceMenu();
    menu.replaceChildren(textInList());
    menu.classList.remove("hidden");
    badge.setAttribute("aria-expanded", "true");
    const says = (text, failed = false) => { menuText = text; menuFailed = failed; drawConnection(); };
    says("Looking for iPhones..."); // that can take a few seconds
    let phones = [];
    try {
        phones = await ask("iPhones", "/api/devices");
    } catch (e) {
        if (e.noAnswer) sayWhy(e);
        if (!e.skipped) says(e.noAnswer ? "The app did not answer. Look again." : e.message, e.answered);
        return;
    }
    if (!phones.length) return says("No devices found");
    menu.replaceChildren(...phones.map(phone => {
        const option = element("button", "device-option");
        option.append(element("span", "mono", "iPhone " + shortId(phone.udid)),
            ...phone.connection_types.map(t => element("span", "conn-badge " + t.toLowerCase(), t)));
        option.title = phone.udid;
        option.addEventListener("click", () => {
            closeDeviceMenu();
            badge.focus();
            connect(false, phone.udid);
        });
        return option;
    }));
    drawConnection(); // which one is in use
    menu.querySelector("button").focus();
}

/** Text in a list is read out, because it cannot have the focus. For that it has to be there before it says anything. */
function textInList() {
    const text = element("div", "empty-state");
    text.setAttribute("role", "status");
    return text;
}

function closeDeviceMenu() {
    stopAsking("iPhones");
    show("device-dropdown", false);
    $("device-badge").setAttribute("aria-expanded", "false");
}

// ── Map ──────────────────────────────────────────────────────
function startMap() {
    // Its own keys would move the map while the same keys steer the phone.
    map = L.map("map", { zoomControl: false, maxZoom: 19, worldCopyJump: true, keyboard: false }).setView(NEW_YORK, 13);
    map.attributionControl.addAttribution(ROAD_CREDIT);
    routeLayer = L.layerGroup().addTo(map);
    showMap(!lightTheme);
    map.on("click", e => {
        const { lat, lng } = e.latlng.wrap();
        if (e.originalEvent.shiftKey) attempt(() => addPoint(lat, lng));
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
    ask("start", "/api/default-location").then(d => {
        if (!chosen && !shown?.location && map.getCenter().equals(start)) map.setView([d.lat, d.lon], 13);
    }).catch(e => console.warn(e));
}

/** Draw the map. When that fails, say so in its place and leave the rest of the app working. */
function showMap(dark) {
    darkTiles = dark;
    creditData(true);
    if (mapLayer) map.removeLayer(mapLayer);
    show("map-message", false);
    const layer = L.maplibreGL(dark ? { style: MAP_STYLES.dark, className: "dark-map" } : { style: MAP_STYLES.light });
    try {
        layer.addTo(map);
    } catch (e) {
        console.warn(e);
        map.off(layer.getEvents(), layer);
        layer.getContainer()?.remove();
        mapLayer = null;
        return showMapMessage("This computer cannot draw the map. You can still search, use saved places and type coordinates.");
    }
    mapLayer = layer;
    let drawn = false;
    layer.getMaplibreMap().once("style.load", () => { drawn = true; });
    layer.getMaplibreMap().once("load", () => {
        if (layer === mapLayer) creditData(!layer.getAttribution().includes("OpenStreetMap"));
    });
    layer.getMaplibreMap().on("error", () => {
        if (!drawn && layer === mapLayer) showMapMessage("The map did not load. Check your internet connection.");
    });
}

function creditData(needed) {
    map.attributionControl.removeAttribution(DATA_CREDIT);
    if (needed) map.attributionControl.addAttribution(DATA_CREDIT);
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

// ── Two places ───────────────────────────────────────────────
// Where the iPhone is comes from the app. The marker is the place someone is choosing: it stays until it is used or
// cleared, whatever the iPhone does. The boxes hold the marker's place, and the iPhone's when there is no marker.
function short(place) { return place.lat.toFixed(4) + ", " + place.lon.toFixed(4); }

function written({ lat, lon }) {
    return coordFormat === "dms" ? toDMS(lat, "N", "S") + " " + toDMS(lon, "E", "W") : lat.toFixed(6) + ", " + lon.toFixed(6);
}

function isPlace({ lat, lon }) {
    return Number.isFinite(lat) && Number.isFinite(lon) && Math.abs(lat) <= 90 && Math.abs(lon) <= 180;
}

function samePlace(a, b) { return a.lat.toFixed(6) === b.lat.toFixed(6) && a.lon.toFixed(6) === b.lon.toFixed(6); }

function placeBoxes() { return [$("lat-input"), $("lon-input")]; }

/** Decimals, however coordinates are written elsewhere. */
function fillBoxes(place) {
    $("lat-input").value = place ? place.lat.toFixed(6) : "";
    $("lon-input").value = place ? place.lon.toFixed(6) : "";
}

function typedPlace() {
    const [lat, lon] = placeBoxes().map(box => parseFloat(box.value));
    return { lat, lon };
}

/** What the boxes say. Everything that needs a place reads it here. */
function chosenPlace() {
    const place = typedPlace();
    if (isNaN(place.lat) || isNaN(place.lon)) throw new Error("Place a marker on the map first");
    if (!isPlace(place)) throw new Error("That place is not on the map");
    return place;
}

function showPlaces() {
    const phone = shown?.location;
    if (!chosen && !placeBoxes().includes(document.activeElement)) fillBoxes(phone);
    const typed = typedPlace(), marked = chosen && isPlace(typed) && !(phone && samePlace(typed, phone));
    phoneMarker = put(phoneMarker, phone, PHONE_ICON, "iPhone");
    marker = put(marker, marked && typed, MARKER_ICON, "Marker");
    $("phone-coords").textContent = phone ? written(phone) : !shown?.phone.connected ? "--" : shown.real ? "Real location" : "No place set";
    $("marker-coords").textContent = marked ? written(typed) : "Click the map to place it";
    $("marker-coords").classList.toggle("hint", !marked);
    show("btn-marker-clear", marked);
    updateRouteButtons();
}

/** Move a marker, or make it, or take it away when it has no place. */
function put(existing, place, icon, title) {
    if (!place) existing?.remove();
    else if (existing) existing.setLatLng([place.lat, place.lon]);
    else return L.marker([place.lat, place.lon], { icon: L.divIcon(icon), title, keyboard: false }).addTo(map);
    return place ? existing : null;
}

function pick(lat, lon) {
    chosen = true;
    fillBoxes({ lat, lon });
    dropMarkerAt(shown?.location);
    showPlaces();
}

/** Where the iPhone is there is nothing left to choose. Otherwise a marker would turn up once it moves on. */
function dropMarkerAt(place) {
    if (place && samePlace(typedPlace(), place)) chosen = false;
}

/** Put the marker on a place. In teleport mode the phone goes there too. */
function goTo(lat, lon, zoom = 15) {
    if (!isPlace({ lat, lon })) return toast("That place is not on the map", "error");
    if (zoom) map.flyTo([lat, lon], zoom, { duration: 1 });
    pick(lat, lon);
    if (teleportMode) attempt(() => warp({ lat, lon }));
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
    showPlaces();
}

function toggleTeleport() {
    teleportMode = !teleportMode;
    $("btn-teleport").classList.toggle("active", teleportMode);
    $("btn-teleport").setAttribute("aria-pressed", teleportMode);
    toast(teleportMode ? "Teleport is on. Click the map to move there at once." : "Teleport is off");
}

async function pasteCoords() {
    let text;
    try { text = await navigator.clipboard.readText(); } catch (e) {
        if ((await request("POST", "/api/paste")).pastes) return; // the app's own window on a Mac, and then onPaste hears of it
        throw new Error("The browser does not let the app read the clipboard. Press \u2318V, or Ctrl+V on Windows.");
    }
    usePasted(placeIn(text));
}

function usePasted(place) {
    map.flyTo([place.lat, place.lon], 15, { duration: 1 });
    pick(place.lat, place.lon);
    toast("Pasted " + short(place));
}

/** Pasting with the keys does what the button does. In a field they paste as always, only a whole place in one of the two boxes fills both. */
function onPaste(e) {
    if (document.querySelector("dialog[open]")) return;
    const inBoxes = placeBoxes().includes(e.target), text = e.clipboardData.getData("text/plain");
    if (inBoxes ? !isNaN(text) : fieldAt(e.target)) return;
    e.preventDefault();
    attempt(() => usePasted(placeIn(text)));
}

/** The place in a map link or in one pair of coordinates, with nothing around it. Never a guess, because the phone may be sent there. */
function placeIn(text) {
    text = text.trim();
    const link = /^(https?:\/\/|([\w-]+\.)+[a-z]{2,}\/)\S*$/i.test(text), place = link ? placeInLink(text) : placeInPair(text);
    if (place && isPlace(place)) return place;
    throw new Error(link ? "That link does not say exactly where the place is. Open it in your browser, click the place, then copy the address from there."
        : "Copy only the coordinates, such as 40.7580,\u00A0-73.9855, or only a map link. Then press Paste again.");
}

/** Latitude, then longitude, and nothing else. A letter for the direction takes the place of a minus. */
function placeInPair(text) {
    const number = "(-?\\d+(?:\\.\\d+)?)\\s*[\u00B0\u00BA]?", between = "(?:\\s*,\\s*|\\s+)";
    const bare = text.replaceAll("\u2212", "-").replace(/^\((.*)\)$|^\[(.*)\]$/s, "$1$2").trim().toUpperCase();
    const found = bare.match(new RegExp("^" + number + "\\s*([NS]?)" + between + number + "\\s*([EW]?)$"));
    const before = found ? null : bare.match(new RegExp("^([NS])\\s*" + number + between + "([EW])\\s*" + number + "$"));
    const [lat, ns, lon, ew] = found ? found.slice(1) : before ? [before[2], before[1], before[4], before[3]] : [];
    if (!lat || ns && lat.startsWith("-") || ew && lon.startsWith("-")) return null;
    return { lat: ns === "S" ? -lat : +lat, lon: ew === "W" ? -lon : +lon };
}

/** What kind of link it is comes first, then what is in it. Directions are no place, and a search is one only when it is for
    coordinates, whatever map either of them opens. The middle of the map only counts in a link that is just a view. */
function placeInLink(link) {
    let url, path;
    try {
        url = new URL(/^https?:/i.test(link) ? link : "https://" + link);
        path = decodeURIComponent(url.pathname.replaceAll("+", " "));
    } catch (e) { return null; }
    const has = names => names.some(name => url.searchParams.has(name)), apple = url.hostname === "maps.apple.com";
    const google = url.hostname.match(/^(www\.|maps\.)?google\.(com|cat|[a-z]{2}|com?\.[a-z]{2})$/); // and not google.com.example.com
    if (!apple && !(google && (google[1] === "maps." || /^\/maps(\/|$)/.test(path)))) return null;
    if (/\/dir(ections)?(\/|$)/.test(path) || has(["saddr", "daddr", "origin", "destination", "waypoints", "dirflg"])) return null;
    // Without a comma it can be a name, such as 7 11. A label can follow in brackets.
    const pair = text => text?.startsWith("loc:") ? placeInPair(text.slice(4)) : text?.includes(",") ? placeInPair(text.replace(/\s*\([^()]*\)$/, "")) : null;
    const field = name => pair(url.searchParams.get(name));

    const [, kind, name] = path.match(/\/(place|search)(?:\/([^/]*)|$)/) ?? [], exact = pair(name) || field("q") || field("query");
    if (kind === "search" || has(["near", "sll"])) return exact;
    const pin = [...path.matchAll(/!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)/g)].at(-1);
    if (pin) return { lat: +pin[1], lon: +pin[2] };
    const written = exact || field("coordinate") || apple && field("ll"); // Apple writes the place itself into ll
    if (written) return written;
    if (kind || has(["q", "query", "address", "cid", "ftid"])) return null;
    return field("ll") || field("center") || pair(path.match(/^(?:\/maps)?(?:\/u\/\d+)?\/@([^,/]+,[^,/]+)(?:[,/]|$)/)?.[1]);
}

// ── Moving the phone there ───────────────────────────────────
/** The phone is there now, or back on real GPS. The marker is used then, unless someone has moved it on since. */
function arrived(place) {
    if (shown) { shown.location = place && { lat: place.lat, lon: place.lon }; shown.real = !place; }
    if (place) dropMarkerAt(place);
    showPlaces();
}

async function warp({ lat, lon }, done = "Location set: " + short({ lat, lon })) {
    const { warning } = await command("/api/location/set", { lat, lon });
    arrived({ lat, lon });
    toast(done);
    if (warning) toast(warning, "warning");
    loadRecent();
}

async function undo() {
    const place = shown.undo;
    await command("/api/location/undo", place);
    arrived(place);
    map.flyTo([place.lat, place.lon], map.getZoom(), { duration: 0.8 });
    toast("Back to " + short(place));
}

async function reset() {
    await command("/api/location/clear");
    arrived(null);
    toast("Reset to real GPS");
}

// ── Search ───────────────────────────────────────────────────
function setUpSearch() {
    const input = $("search-input"), box = $("search-results");
    input.addEventListener("input", () => {
        endSearch(); // the rows were for what the box said before
        box.replaceChildren();
        if (input.value.trim().length < 2) return;
        searchTimer = setTimeout(() => search(false), 250);
    });
    input.addEventListener("focus", showResults);
    closeWhenLeft(input.parentElement, endSearch);
    box.addEventListener("focusin", stopSearching); // or the row someone is on would be replaced
    input.addEventListener("keydown", e => {
        const current = box.querySelector(".highlighted");
        if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            showResults();
            const next = e.key === "ArrowUp" ? current?.previousElementSibling : current ? current.nextElementSibling : box.querySelector(".search-item");
            highlight(next || current);
            if (next || current) stopSearching();
        } else if (e.key === "Enter") current ? current.click() : search(true);
        else return;
        e.preventDefault();
    });
}

function endSearch() {
    stopSearching();
    hideSearch();
}

/** Whatever is still on its way will not show. */
function stopSearching() {
    clearTimeout(searchTimer);
    searchTimer = null;
    stopAsking("search");
}

function showResults() {
    const box = $("search-results");
    box.classList.toggle("visible", box.children.length > 0);
}

function hideSearch() {
    $("search-results").classList.remove("visible");
    highlight(null);
}

function highlight(item) {
    $("search-results").querySelector(".highlighted")?.classList.remove("highlighted");
    item?.classList.add("highlighted");
    item?.scrollIntoView({ block: "nearest" });
}

/** While someone types this stays quiet. Enter always gives an answer. */
async function search(enter) {
    stopSearching();
    const input = $("search-input"), box = $("search-results"), query = input.value.trim();
    if (!query) return;
    let results = [], failed = null;
    try { results = await ask("search", "/api/search?q=" + encodeURIComponent(query)); } catch (e) { if (e.skipped || e.noAnswer) return sayWhy(e); failed = e.message; }
    hideSearch();
    box.replaceChildren(...results.map(result => {
        const item = element("button", "search-item"), icon = element("div", "search-item-icon");
        icon.innerHTML = PIN_SVG;
        item.append(icon, element("div", "search-item-text", result.display_name));
        item.addEventListener("click", () => {
            endSearch();
            box.replaceChildren(); // they are not for what the box says now
            input.value = result.display_name;
            goTo(result.lat, result.lon, 16);
        });
        return item;
    }));
    const text = !results.length && enter ? textInList() : null;
    if (text) box.append(text);
    showResults();
    if (text) text.textContent = failed || "No places found";
}

// ── Lists of saved things ────────────────────────────────────
/** Rows of {name, note, detail, title, pick, drop}: a button to use one, and a button to delete it. */
function fillList(id, rows, emptyText) {
    $(id).replaceChildren(...rows.map(row => {
        const item = element("div", "saved-item"), main = element(row.pick ? "button" : "div", "saved-pick");
        main.append(element("span", "saved-name", row.name));
        if (row.detail) main.append(element("span", "saved-coords", row.detail));
        if (row.note) main.append(element("span", "saved-note", row.note));
        main.title = row.title ? row.name + ", " + row.title : row.name;     // a long name is cut off with dots
        if (row.pick) main.addEventListener("click", row.pick);
        item.append(main);
        if (row.drop) {
            const button = element("button", "saved-del", "\u00D7");
            button.title = "Delete";
            button.setAttribute("aria-label", "Delete " + row.name);
            button.addEventListener("click", () => attempt(async () => {
                const place = [...$(id).children].indexOf(item);
                try {
                    await row.drop();
                    toast('Deleted "' + row.name + '"');
                } finally {
                    const left = $(id).querySelectorAll(".saved-del");
                    left[Math.min(place, left.length - 1)]?.focus();
                }
            }));
            item.append(button);
        }
        return item;
    }));
    if (!rows.length) $(id).append(element("div", "empty-state", emptyText));
}

const unread = new Map();       // the lists the app gave no answer for. They stay as they are until it answers again
async function loadList(id, ...about) {
    const [path, emptyText, toRow, keep = () => true] = about;
    try {
        fillList(id, (await get(path)).map(toRow).filter(keep), emptyText);
    } catch (e) {
        if (e.noAnswer) unread.set(id, about);
        else $(id).replaceChildren(element("div", "empty-state", e.message));
    }
}

function loadUnread() {
    const again = [...unread];
    unread.clear();
    again.forEach(([id, about]) => loadList(id, ...about));
}

function near(place) { return isPlace(place) ? place.lat.toFixed(2) + ", " + place.lon.toFixed(2) : "--"; }

/** The file keeps every visit. The list shows each place once, newest first. */
function loadRecent() {
    const seen = new Set();
    return loadList("recent-list", "/api/history", "No recent locations", h => ({
        name: isPlace(h) ? short(h) : "--", detail: timeAgo(h.ts), pick: () => goTo(h.lat, h.lon),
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
        drop: () => remove("/api/saved", p).finally(loadSaved),
    }));
}

function loadSchedules() {
    return loadList("schedule-list", "/api/schedules", "No schedules", s => ({
        name: s.name ?? "No name", title: near(s),
        note: s.damaged ? "Damaged, so it does not run" : (s.phone ? "iPhone " + shortId(s.phone) : "Any iPhone") + ", " + dayNames(s.days),
        detail: s.damaged ? "" : s.time,
        drop: () => remove("/api/schedules", s).finally(loadSchedules),
    }));
}

function dayNames(days) {
    const joined = days.join(" ");
    if (days.length === 7) return "every day";
    if (joined === "mon tue wed thu fri") return "weekdays";
    if (joined === "sat sun") return "weekends";
    return days.map(d => d[0].toUpperCase() + d[1]).join(" ");
}

function loadProfiles() {
    return loadList("profile-list", "/api/profiles", "No profiles", p => ({
        name: p.name, detail: near(p),
        // All that is on the page happens at once, so a slow answer cannot undo what someone does next.
        pick: () => attempt(async () => {
            const loaded = 'Profile "' + p.name + '" loaded', hasPlace = p.lat != null || p.lon != null;
            if (hasPlace && !isPlace(p)) throw new Error("That place is not on the map");
            useSettings(p.speed, p.route_mode);
            if (!hasPlace) return toast(loaded);
            pick(p.lat, p.lon);
            map.flyTo([p.lat, p.lon], 15);
            await warp(p, loaded);
        }),
        drop: () => remove("/api/profiles", p).finally(loadProfiles),
    }));
}

function loadRoutes() {
    return loadList("route-history-list", "/api/routes", "No saved routes", r => ({
        name: r.name, detail: Number.isFinite(r.distance_km) && r.distance_km > 0 ? r.distance_km.toFixed(1) + " km" : "",
        pick: () => attempt(() => {
            const points = Array.isArray(r.waypoints) ? r.waypoints : [];
            if (points.length < 2 || !points.every(p => isPlace({ lat: p.lat, lon: p.lng }))) throw new Error("That route has points that are not on the map");
            changeRoute(points, { track: r.track, distance: r.distance_km, mode: r.mode });
            useSettings(r.speed, r.mode);
            map.flyTo([points[0].lat, points[0].lng], 14);
            toast('Loaded "' + r.name + '"');
        }),
        drop: () => remove("/api/routes", r).finally(loadRoutes),
    }));
}

// ── Forms inside the panels ──────────────────────────────────
/** A form keeps the place or the route it was opened with, and says which. Clicks on the map after that are for later. */
function setUpForm(name, opener, choose, save, describe = place => place ? written(place) : "No place, only speed and mode") {
    const form = $(name + "-form"), field = $(name + "-name");
    let chosen = null, saving = false;
    form.close = () => { form.classList.add("hidden"); $(opener).focus(); };
    onClick(opener, () => {
        chosen = choose();
        $(name + "-place").textContent = describe(chosen);
        form.classList.remove("hidden");
        field.value = "";
        field.focus();
        form.scrollIntoView({ block: "nearest" });
    });
    $("btn-" + name + "-cancel").addEventListener("click", form.close);
    form.addEventListener("submit", e => {
        e.preventDefault();
        if (saving) return;
        saving = true;
        attempt(async () => {
            try { await save(field.value, chosen); form.close(); } finally { saving = false; }
        });
    });
}

async function savePlace(name, place) {
    await post("/api/saved", { name, ...place });
    toast('Saved "' + name.trim() + '"');
    loadSaved();
}

/** A schedule is for the iPhone that is connected when its form opens, and the form says which. */
function schedulePlace() {
    const place = chosenPlace(), phone = shown?.phone.udid ?? null;
    $("schedule-phone").textContent = phone ? "For iPhone " + shortId(phone) : "For any iPhone";
    return { ...place, phone };
}

async function saveSchedule(name, place) {
    const days = [...document.querySelectorAll(".day-pill.active")].map(b => b.dataset.day);
    await post("/api/schedules", { name, ...place, time: $("schedule-time").value, days });
    toast("Schedule added");
    loadSchedules();
}

async function saveProfile(name, place) {
    await post("/api/profiles", { name, ...(place || { lat: null, lon: null }), speed: speed(), route_mode: $("route-mode").value });
    toast('Profile "' + name.trim() + '" saved');
    loadProfiles();
}

// ── Speed ────────────────────────────────────────────────────
function speed() { return parseFloat($("speed-input").value); }

function setSpeed(value) {
    $("speed-input").value = value;
    const buttons = [...document.querySelectorAll(".seg-btn")];
    choose(buttons, buttons.find(b => parseFloat(b.dataset.speed) === speed()));
    showSpeed();
}

/** Whatever moves the iPhone keeps the speed it was started with. */
function showSpeed() {
    $("status-speed-text").textContent = (shown?.moving ? shown.speed_kmh : speed() || 0) + " km/h";
}

/** Bring back what was saved. Older saves may lack one or both. */
function useSettings(savedSpeed, mode) {
    if (savedSpeed > 0) setSpeed(savedSpeed);
    if ([...$("route-mode").options].some(o => o.value === mode)) $("route-mode").value = mode;
}

// ── Routes ───────────────────────────────────────────────────
// The line on the map is the route the phone is following. So while one runs, or its roads are being looked up,
// it cannot be changed, only stopped.
function lookingUp() { return Boolean(starting || shown?.lookup && !shown.lookup.error); }

function routeIsBusy() { return lookingUp() || shown?.moving === "route"; }

/** The speed and mode of the route on the map: the ones it runs with, or else the ones that are chosen now. */
function routeSettings() {
    if (starting) return starting;
    return routeIsBusy() && route.id ? { speed: route.speed, mode: route.mode } : { speed: speed(), mode: $("route-mode").value };
}

function changeRoute(points, about) {
    if (routeIsBusy()) throw new Error("Stop the route first, then change it");
    setRoute(points, about);
}

/** Show these points as the route. A track is already a path, so it is followed as it is. */
function setRoute(points, { id = null, track = false, path = null, distance = null, speed = null, mode = null } = {}) {
    route = { id, points, track: Boolean(track), path, distance, speed, mode };
    routeLayer.clearLayers();
    const line = path || points.map(p => [p.lat, p.lng]);
    if (line.length > 1) L.polyline(line, path ? { color: "#8B5CF6", weight: 3, opacity: 0.6 } : { color: "#8B5CF6", weight: 2, dashArray: "8 6", opacity: 0.6 }).addTo(routeLayer);
    const last = points.length - 1, closed = last > 0 && points[0].lat === points[last].lat && points[0].lng === points[last].lng;
    points.forEach((p, i) => {
        if (route.track && i > 0 && (i < last || closed)) return;
        L.circleMarker([p.lat, p.lng], { radius: 6, color: "#8B5CF6", fillColor: "#8B5CF6", fillOpacity: 1, weight: 0 })
            .bindTooltip(String(i + 1), { permanent: true, direction: "center", className: "route-label" }).addTo(routeLayer);
    });
    updateRouteButtons();
}

function addPoint(lat, lng) {
    const last = route.points.at(-1);
    if (last && last.lat === lat && last.lng === lng) throw new Error("That is already the last point. Pick another place first");
    changeRoute([...route.points, { lat, lng }], { track: route.track });
}

/** The line, the points or the place in the boxes, whichever there is. */
function onScreen() {
    if (route.path) return { waypoints: route.path.map(([lat, lng]) => ({ lat, lng })), track: true };
    if (route.points.length) return { waypoints: route.points, track: route.track };
    const place = typedPlace();
    return { waypoints: isPlace(place) ? [{ lat: place.lat, lng: place.lon }] : [], track: false };
}

function updateRouteButtons() {
    const busy = routeIsBusy(), count = route.points.length, points = count + (count === 1 ? " point" : " points");
    $("btn-route-start").disabled = busy || count < 2;
    $("btn-route-stop").disabled = !busy;
    $("btn-gpx-import").disabled = $("btn-circular").disabled = busy;
    $("btn-gpx-export").disabled = !onScreen().waypoints.length;
    show("btn-route-add", !busy);
    show("btn-route-save", count > 1);
    $("route-hint").textContent = lookingUp() ? "Looking up roads..."
        : busy ? points + ". Stop to change them."
        : count ? points + ". Shift+click, or" : "Shift+click the map, or";
}

function showStarted(started) {
    setRoute(started.waypoints, { id: started.id, track: started.track, path: started.path, distance: started.distance_km, speed: started.speed_kmh, mode: started.mode });
}

async function startRoute() {
    const settings = routeSettings(), mine = starting = { ...settings, given: ++turn };
    updateRouteButtons();
    try {
        const answer = command("/api/route/start", { waypoints: route.points, track: route.track, ...settings, randomize_speed: $("speed-randomize").checked }, { given: mine.given });
        refresh(); // looking up roads can take a while, and the status says how that goes
        const started = await answer;
        if (starting !== mine) return; // called off while it was on its way
        showStarted(started);
        toast("Route started: " + started.distance_km + " km");
    } finally {
        if (starting === mine) starting = null;
        updateRouteButtons();
    }
}

/** A route that runs has to be stopped first. Any other goes at once, so a point added right after this stays. */
async function clearRoute() {
    const busy = routeIsBusy();
    if (!busy) setRoute([]);
    await command("/api/route/stop");
    if (busy) setRoute([]);
}

/** A route this page did not start, as after a reload. Late answers do not replace what came since. */
async function showCurrentRoute() {
    if (asking.route) return; // every status comes here, so a slow answer would never arrive if the next one ended it
    const old = route;
    try {
        const current = await ask("route", "/api/route");
        if (route !== old || starting || ![shown.lookup?.id, shown.moving === "route" && shown.route.id].includes(current.id)) return;
        if (current.id !== old.id) {
            useSettings(current.speed_kmh, current.mode);
            $("speed-randomize").checked = current.vary_speed;
        }
        showStarted(current);
    } catch (e) { console.warn(e); }
}

function modeName(mode) { return [...$("route-mode").options].find(o => o.value === mode).text; }

function shownRoute() {
    const settings = routeSettings();
    if (!(settings.speed > 0)) throw new Error("Enter a speed above zero.");
    // A loop goes back to the start as well, so the distance only counts for the mode it was worked out for.
    return { waypoints: route.points, track: route.track, ...settings, distance_km: settings.mode === route.mode ? route.distance : null };
}

async function saveRoute(name, shownThen) {
    await post("/api/routes", { name, ...shownThen });
    toast('Route "' + name.trim() + '" saved');
    loadRoutes();
}

async function importGPX() {
    const file = $("gpx-file").files[0];
    $("gpx-file").value = "";
    if (!file) return;
    const { waypoints, track } = await post("/api/gpx/import", file), [first] = waypoints;
    if (waypoints.length === 1) pick(first.lat, first.lng);
    else changeRoute(waypoints, { track });
    map.flyTo([first.lat, first.lng], 14);
    toast(waypoints.length === 1 ? "That file holds one place. The marker is there now." : "Imported " + waypoints.length + " points");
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
    const within = radius();
    await command("/api/wander/start", { ...chosenPlace(), radius: within, speed: speed() });
    toast("Wandering within " + within + " m");
}

async function makeCircle() {
    const { waypoints, track } = await post("/api/route/circular", { ...chosenPlace(), radius: radius() });
    changeRoute(waypoints, { track });
    toast("Circle ready. Press Start to walk it.");
}

// ── Steering ─────────────────────────────────────────────────
const KEYS = { w: "n", a: "w", s: "s", d: "e", arrowup: "n", arrowdown: "s", arrowleft: "w", arrowright: "e" };
const heldKeys = new Map();     // every key that is down and counts, and the direction it steers in, if any
let heldPad = null;
let padPointer = null;          // the finger or mouse button that went down on the pad
// What is held, and when that changed. One press goes from the first key down to the last one up, for the phone shown then.
let wanted = { direction: null };
let steering = null;            // the last message about a direction. Once something else is held nobody needs its answer
const STILL_HELD_EVERY = 500;   // the app ends steering by itself soon after this stops coming

function setUpSteering() {
    const pad = document.querySelector(".joystick-grid"), press = direction => { heldPad = direction; steer(); };
    pad.querySelectorAll(".joy-btn[data-dir]").forEach(button => {
        button.addEventListener("keydown", e => {
            if (e.key !== "Enter" && e.key !== " ") return;
            e.preventDefault();
            if (!e.repeat) press(button.dataset.dir);
        });
        button.addEventListener("keyup", e => { if (e.key === "Enter" || e.key === " ") press(null); });
        button.addEventListener("blur", () => { if (padPointer === null) press(null); });
    });
    // The pad follows the pointer from where it went down until it is let go, so it can slide from one button to the next.
    pad.addEventListener("pointerdown", e => {
        const direction = e.target.closest(".joy-btn")?.dataset.dir;
        if (!direction || e.button || padPointer !== null) return;
        padPointer = e.pointerId;
        pad.setPointerCapture(e.pointerId);
        press(direction);
    });
    pad.addEventListener("pointermove", e => {
        if (e.pointerId !== padPointer) return;
        const under = document.elementFromPoint(e.clientX, e.clientY), button = under?.closest(".joy-btn");
        if (button) press(button.dataset.dir ?? null);
        else if (!pad.contains(under)) press(null); // the gaps between the buttons change nothing
    });
    ["pointerup", "pointercancel", "lostpointercapture"].forEach(type => pad.addEventListener(type, e => {
        if (e.pointerId !== padPointer) return;
        padPointer = null;
        press(null);
    }));
    onClick("btn-joy-stop", () => { letGo(); return command("/api/joystick/stop"); });
    document.addEventListener("keydown", countKey, true);
    document.addEventListener("keyup", e => { if (heldKeys.delete(e.key.toLowerCase())) steer(); });
    // From here on the keys are for that field. Not "focusin", because Safari sends none when Tab goes to a time.
    document.addEventListener("focus", () => { if (fieldAt(document.activeElement)) letGo(); }, true);
    window.addEventListener("blur", letGo);
    // A menu or a window of the system takes the keys without a word, and then nobody hears that one is released. Any button
    // may open one, except the pad and those on the map, which people use while they steer.
    document.addEventListener("click", e => { if (e.target.closest("button:not(.joy-btn, .map-btn)")) letGo(); }, true);
    document.addEventListener("contextmenu", letGo, true);
    setInterval(sayStillHeld, STILL_HELD_EVERY);
}

/** The field where someone types or chooses, if this is one. Keys are for that, and nothing steers there. */
function fieldAt(el) { return el.closest("input:not([type=checkbox]), select, textarea"); }

/** The one place that says which key counts, in front of all others that listen: one that was down when everything was let go
    does nothing until it is pressed anew, wherever the focus is by then. Only Tab goes on, or it would end at the search box.
    And Enter counts once, however long it is held, or it would pick, open and search again and again. */
function countKey(e) {
    const key = e.key.toLowerCase();
    if (!e.repeat) {
        if (e.metaKey || e.ctrlKey || e.altKey) letGo(); // a Mac does not report letters released while Cmd is down
        heldKeys.set(key, null);
    } else if (key === "enter" || !heldKeys.has(key) && key !== "tab") {
        e.preventDefault();
        e.stopImmediatePropagation();
    }
}

/** Let go of every key and button, as when a list opens, or the window loses focus and will not see them released. */
function letGo() {
    dropKeys();
    steer();
}

/** The same without a message, when the app has already ended it. Something newer may be moving the phone. */
function forgetPress() {
    dropKeys();
    look();
}

function dropKeys() {
    heldKeys.clear();
    heldPad = padPointer = null;
}

function heldDirection() {
    if (heldPad) return heldPad;
    const held = new Set(heldKeys.values());
    const ns = held.has("n") ? "n" : held.has("s") ? "s" : "", ew = held.has("e") ? "e" : held.has("w") ? "w" : "";
    return ns + ew || null;
}

/** Look at what is held now. A change counts from this moment, however long its message has to wait. */
function look() {
    const direction = heldDirection();
    if (direction !== wanted.direction) {
        const press = wanted.direction ? wanted.press : { id: String(Math.random()), from: onScreenNow() };
        wanted = { direction, press, given: ++turn };
        turn++; // kept for the stop, in case this fails
    }
    document.querySelectorAll(".joy-btn").forEach(b => b.classList.toggle("active", b.dataset.dir === direction));
}

/** Tell the phone every change of what is held, at once. The app goes by their numbers, so none waits for another. */
async function steer() {
    const before = wanted;
    look();
    if (wanted === before) return;
    steering?.abort(); // a browser has room for only a few that wait for an answer, and nobody needs this one now
    if (!wanted.direction) return attempt(() => stopPress(before.press, wanted.given));
    const mine = wanted, { direction, press, given } = mine, { signal } = steering = new AbortController();
    try {
        await command("/api/joystick/move", { direction, speed: speed(), press: press.id }, { from: press.from, given, signal });
        mine.begun = true;
        refresh();
    } catch (e) {
        if (signal.aborted) return;
        // It may have arrived all the same. It is not tried again in a loop, so whoever still holds on has to press again.
        const stopped = stopPress(press, given + 1).catch(() => {});
        steeringEnded(e);
        await stopped;
        refresh(); // the connection can be another one now, and the next press is for that
    }
}

/** Two keys can fail for one reason. As long as that is on the screen it is not said again. */
function steeringEnded(e) {
    forgetPress();
    if (![...document.querySelectorAll(".toast:not(.out)")].some(t => t.textContent === e.message)) sayWhy(e);
}

function stopPress(press, given) { return command("/api/joystick/stop", { press: press.id }, { from: press.from, given }); }

/** Without this the app stops steering, as when this page is closed or hangs. */
async function sayStillHeld() {
    const held = wanted, { direction, press, begun } = held;
    if (!direction) return;
    try {
        await request("POST", "/api/joystick/hold", { press: press.id });
    } catch (e) {
        if (!e.answered || !begun || wanted !== held) return; // the app did not know this one yet, or it is over already
        steeringEnded(e);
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
    if (e.metaKey || e.ctrlKey || e.altKey) return;
    const typing = fieldAt(e.target), list = openList();
    if (KEYS[key] && list && !typing) {
        goToRow(list, e.target, key);
        return e.preventDefault();
    }
    if (e.repeat || typing) {
        if (KEYS[key] && !typing) e.preventDefault();
        return;
    }
    if (KEYS[key]) { heldKeys.set(key, KEYS[key]); steer(); }
    else if (key === "?") openDialog("shortcuts");
    else if (key === "g") openDialog("notes");
    else if (key === "t") toggleTeleport();
    else if (key === "+" || key === "=") map.zoomIn();
    else if (key === "-") map.zoomOut();
    else return;
    e.preventDefault();
}

/** The list that is on the screen or on its way, if any. As long as there is one no key steers, wherever the focus is. */
function openList() {
    const menu = $("device-dropdown"), results = $("search-results");
    if (!menu.classList.contains("hidden")) return menu;
    return searchTimer || asking.search || results.classList.contains("visible") ? results : null;
}

/** In an open list the arrows choose a row. From anywhere else Down goes to the first one, once it is there. */
function goToRow(list, from, key) {
    const row = list.contains(from) ? from : null, first = list.querySelector("button");
    const next = key === "arrowdown" ? row ? row.nextElementSibling : first : key === "arrowup" ? row?.previousElementSibling : null;
    if (!next) return;
    highlight(null); // the one that was marked from the search box
    next.focus();
}

function closeWhatIsOpen() {
    const list = openList();
    if (list === $("device-dropdown")) { closeDeviceMenu(); $("device-badge").focus(); }
    else if (list || document.activeElement === $("search-input")) endSearch();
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
    document.querySelectorAll("dialog").forEach(d => d.addEventListener("close", drawConnection)); // what came meanwhile is told now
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
    document.querySelector("#ob-page-" + page + " .btn-blue").focus();
}
function obSkip() { localStorage.setItem("ob_done", "1"); $("onboarding").close(); }
function obDone() { if ($("ob-dismiss").checked) localStorage.setItem("ob_done", "1"); $("onboarding").close(); }
