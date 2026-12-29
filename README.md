<p align="center">
  <img src="icon.svg" width="96" height="96" alt="" />
</p>

# iPhone Spoofer

Change where your iPhone thinks it is, from your Mac or PC. Click a spot on the map and the phone's GPS moves there. No jailbreak, no account, no fee.

[Download the latest version](../../releases/latest)

![The app with its map, location panel and movement panel](docs/screenshot.png)

It uses the same developer feature Xcode uses to test apps, through [pymobiledevice3](https://github.com/doronz88/pymobiledevice3). Nothing on the phone is modified. Press Reset and the real location comes back.

**Before you use it:** many games and services forbid changing your location and may ban your account. Do not use it to mislead people who rely on knowing where you are.

## What you need

- A Mac with Apple silicon (M1 or later) and macOS 11 or newer. On an Intel Mac, build the app yourself as shown below. Or a PC with Windows 10 or 11 and [iTunes](https://www.apple.com/itunes/).
- An iPhone with iOS 17 or newer, which means an iPhone XR, XS or later.
- A cable for the first connection. After that Wi-Fi works too.

## Set up the phone once

1. Plug it in, unlock it and tap **Trust**.
2. Go to **Settings > Privacy & Security > Developer Mode** and turn it on. The phone restarts.
3. Unlock it and tap **Turn On**.

If you cannot see Developer Mode, the phone has never been connected to a developer tool. Plug it into a Mac with Xcode open, or run this from the source folder after `start.sh` or `start.bat` has set it up once:

```bash
.venv/bin/python3 -m pymobiledevice3 amfi reveal-developer-mode       # Mac
.venv\Scripts\python -m pymobiledevice3 amfi reveal-developer-mode    # Windows
```

## Open it the first time

The app is not registered with Apple or Microsoft, so your computer stops it once.

- **Mac:** drag it to Applications and open it. When macOS refuses, go to **System Settings > Privacy & Security**, scroll down and click **Open Anyway**.
- **Windows:** click **More info**, then **Run anyway**.

## Use it

1. Open the app and accept the admin prompt. The connection to the phone needs it, and your password is not stored.
2. Click the map, then **Warp**. Or turn on **Teleport** to move with a single click.
3. Press **Reset** to go back to your real location. Do this before you unplug.

What happens if you unplug first depends on the phone. From iOS 18 the real location comes back by itself. On iOS 17 the place you set can stay until the phone restarts.

You can also:

- search for a place, or paste coordinates or a Google Maps link
- draw a route with Shift and click, then walk, bike or drive along real roads
- steer with W A S D or the arrow keys, or wander inside a circle
- save places, routes and profiles, and set a place for a time of day
- open and save GPX files. A recorded track is followed exactly, a few single points along roads
- switch between several iPhones from the badge at the top right

Press `?` in the app for all the shortcuts, and `G` for what is good to know.

## If something goes wrong

- **No device found:** unlock the phone, check Developer Mode, then unplug it and plug it back in.
- **The real location keeps coming back:** from iOS 18 the phone drops the place you set when the connection ends. Keep it plugged in, or connected over Wi-Fi.
- **The phone was unplugged for a moment:** the app connects again by itself, once, and gives the phone its place back. It never picks another phone for you.
- **Port 8080 is already in use:** another app is using it. Close that app and try again.

## Your data

Your places, profiles, routes, schedules and the last 100 places you set stay on your computer:

- Mac: `~/Library/Application Support/iPhone Spoofer/`
- Windows: `%APPDATA%/iPhone Spoofer/`

**Clear** under Recent deletes the history. To remove everything, quit the app and delete that folder. On a Mac the window keeps its theme and open panels in `~/Library/WebKit/com.iphonespoofer.app/`.

The app talks to a few free services. [OpenFreeMap](https://openfreemap.org) draws the map. [Photon](https://photon.komoot.io) and [Nominatim](https://nominatim.org) get what you type in search, Nominatim only when you press Enter. [OSRM](https://project-osrm.org) gets the points of a route, but not of a recorded track. ipinfo.io or ipwho.is see your IP address, to open the map near you.

## Work on it

You need Python 3.10 or newer. 3.13 is best, because Wi-Fi connections need it.

```bash
sudo ./start.sh           # Mac
start.bat                 # Windows
```

```bash
pip install -r requirements.txt pytest
python -m pytest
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
| `device_manager.py` | Finds phones and connects to one |
| `location_service.py` | Moves the phone: places, routes, wander, joystick |
| `tunnel_service.py` | The admin connection to the phone |
| `storage.py` | What is kept on disk |
| `geo.py`, `gpx.py` | Places, distances and GPX files |
| `errors.py` | What can go wrong, in words for the screen |
| `static/`, `templates/` | The page |

## Licence

The code in this repository is [MIT](LICENSE). The downloadable app also contains pymobiledevice3, which is GPL-3.0, so the app as a whole is shared under GPL-3.0. Map libraries and their licences are in `static/vendor`.
