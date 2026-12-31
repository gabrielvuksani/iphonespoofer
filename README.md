<p align="center">
  <img src="static/icon.svg" width="96" height="96" alt="" />
</p>

# iPhone Spoofer

Change where your iPhone thinks it is, from your Mac or PC. Pick a spot on the map, press Warp, and the phone's GPS moves there. No jailbreak, no account, no fee.

[Download the latest version](../../releases/latest)

![The app with its map, location panel and movement panel](docs/screenshot.png)

It uses the same developer feature Xcode uses to test apps, through [pymobiledevice3](https://github.com/doronz88/pymobiledevice3). Nothing on the phone is modified. Press Reset and the real location comes back.

**Before you use it:** many games and services forbid changing your location and may ban your account. Do not use it to mislead people who rely on knowing where you are.

## What you need

- A Mac with Apple silicon (M1 or later) and macOS 12.3 or newer. On an Intel Mac, build the app yourself as shown below.
- Or a PC with Windows 10 or 11 and [iTunes](https://www.apple.com/itunes/).
- An iPhone with iOS 17 or newer, which means an iPhone XR, XS or later.
- A cable for the first connection. After that Wi-Fi works too, once it is switched on.

## Set up the phone once

1. Plug it in with a cable, unlock it, tap **Trust** and enter its passcode.
2. Go to **Settings > Privacy & Security > Developer Mode** and turn it on. The phone restarts.
3. Unlock it and tap **Turn On**.
4. Only for Wi-Fi: with the cable still in, pick the phone in Finder, turn on **Show this iPhone when on Wi-Fi** and press **Apply**. On Windows, it is **Sync with this iPhone over Wi-Fi** in iTunes. From then on the cable can stay out, as long as both are on the same Wi-Fi.

If you cannot see Developer Mode, the phone has never been connected to a developer tool. Plug it into a Mac with Xcode open, or run this from the source folder after `start.sh` or `start.bat` has set it up once:

```bash
.venv/bin/python3 -m pymobiledevice3 amfi reveal-developer-mode       # Mac
.venv\Scripts\python -m pymobiledevice3 amfi reveal-developer-mode    # Windows
```

## Open it the first time

The app is not registered with Apple or Microsoft, so your computer stops it once.

- **Mac:** drag it to Applications and open it. When macOS refuses, go to **System Settings > Privacy & Security**, scroll down and click **Open Anyway**.
- **Windows:** unpack the whole zip file and open **iPhone Spoofer** in the new folder. Click **More info**, then **Run anyway**.

## Use it

1. Open the app and accept the admin prompt. The connection to the phone needs it, and your password is not stored.
2. Click the map to place a marker, then press **Warp**. Or turn on **Teleport** to move with a single click.
3. Press **Reset** to go back to your real location. Do this before you unplug.

On the map the dot is your iPhone and the pin is the marker, the place you are choosing. The marker stays where you put it while the phone moves.

A phone that you just connected shows "No place set". The app cannot see whether an older place is still on it, so press **Reset** if you are not sure. After a Reset it says "Real location".

If you unplug without Reset, the place can stay. Over Wi-Fi the app stays connected and keeps it. When the connection ends too, the real location comes back by itself from iOS 18. On iOS 17 it can take until the phone restarts.

You can also:

- search for a place or an address, or paste coordinates or a Google or Apple Maps link
- draw a route with Shift and click, or with **Add point**, then walk, bike or drive along real roads
- steer with W A S D or the arrow keys, or wander inside a circle
- save places, routes and profiles, and set a place for a time of day
- open and save GPX files. A recorded track is followed exactly, single points along roads, up to 100 of them
- switch between several iPhones from the badge at the top right

Press `?` in the app for all the shortcuts, and `G` for what is good to know.

**Pasting:** copy one pair of coordinates or one link, with nothing around it, then press **Paste**, or ⌘V (Ctrl+V on Windows). `40.7580, -73.9855` and `40.7580 N, 73.9855 W` both work. For a link, use the long address from your browser, with the place open. A short link, such as `maps.app.goo.gl/...`, a search or directions do not say exactly where the place is. Open it in your browser, click the place, then copy the address from there.

**Schedules:** a schedule moves the iPhone that its form shows. Made without one, it moves whichever iPhone is in use. The app has to be open. If the computer was asleep at that time, the app says the schedule was missed and does not run it late.

## If something goes wrong

- **No device found:** unlock the phone, check Developer Mode, then unplug it and plug it back in. On Windows, check that iTunes is installed. Over Wi-Fi, check step 4 above.
- **The real location keeps coming back:** from iOS 18 the phone drops the place you set when the connection ends. Keep it plugged in, or connected over Wi-Fi.
- **The phone was unplugged for a moment, or stopped answering:** the app connects again by itself, once. If that does not work, press Connect. A route that was running stops, and the app says so. A phone that was away for less than 10 minutes gets its place back. After that it goes to its real location. The app never picks another phone for you.
- **Port 8080 is already in use:** another app is using it. Close that app and try again.

## Your data

Your places, profiles, routes, schedules and the last 100 places you set stay on your computer:

- Mac: `~/Library/Application Support/iPhone Spoofer/`
- Windows: `%APPDATA%/iPhone Spoofer/`

**Clear** under Recent deletes the history. To remove everything, quit the app and delete that folder. On a Mac the window keeps its theme and open panels in `~/Library/WebKit/com.iphonespoofer.app/`.

The app talks to a few free services. [OpenFreeMap](https://openfreemap.org) draws the map. [Photon](https://photon.komoot.io) gets what you type in search. [OSRM](https://project-osrm.org) gets the points of a route, but not of a recorded track. ipinfo.io or ipwho.is see your IP address, to open the map near you.

## Work on it

You need Python 3.10 or newer. Wi-Fi connections need 3.13 or newer. To build the Windows app, use 3.13 or 3.14: from 3.15 on the build leaves out a file.

```bash
sudo ./start.sh           # Mac
start.bat                 # Windows
```

To run the tests on a Mac:

```bash
"$(./find_python.sh)" -m venv .venv
.venv/bin/python3 -m pip install -r requirements.txt pytest
.venv/bin/python3 -m pytest
```

On Windows:

```bat
py -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pytest
.venv\Scripts\python -m pytest
```

```bash
./build.sh                # makes the .app and .dmg
build_windows.bat         # makes the .exe folder
```

The Mac build runs on the kind of Mac that made it, and `build.sh` ends by saying which macOS it needs. Homebrew's Python only makes apps for your own macOS version. For a release, use one from [python.org](https://www.python.org/downloads/): `PYTHON=/usr/local/bin/python3.13 ./build.sh`.

| File | What it does |
|---|---|
| `main_app.py` | Starts the app and its window |
| `app.py` | The local server the page talks to |
| `connection.py` | The phone in use: connecting, noticing it is gone, picking it up again |
| `link.py` | What the app knows about its connection, for the badge and the message |
| `device_manager.py` | Finds phones and connects to one |
| `location_service.py` | Moves the phone: places, routes, wander, joystick |
| `tunnel_service.py` | The admin connection to the phone |
| `outside.py` | Asks the free services on the web |
| `storage.py` | What is kept on disk |
| `geo.py`, `gpx.py` | Places, distances and GPX files |
| `errors.py` | What can go wrong, in words for the screen |
| `static/`, `templates/` | The page |

## Licence

The code in this repository is [MIT](LICENSE). The downloadable app also contains pymobiledevice3, which is GPL-3.0, so the app as a whole is shared under GPL-3.0. Map libraries and their licences are in `static/vendor`.
