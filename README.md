<p align="center">
  <img src="icon.svg" width="96" height="96" alt="" />
</p>

# iPhone Spoofer

Change where your iPhone thinks it is, from your Mac or PC. Click a spot on the map and the phone's GPS moves there. No jailbreak, no account, no fee.

[Download the latest version](../../releases/latest)

![The app with its map, location panel and movement panel](docs/screenshot.png)

It uses the same developer feature Xcode uses to test apps, through [pymobiledevice3](https://github.com/doronz88/pymobiledevice3). Nothing on the phone is modified. Unplug it or press Reset and the real location comes back.

**Before you use it:** many games and services forbid changing your location and may ban your account. Do not use it to mislead people who rely on knowing where you are.

## What you need

- A Mac with macOS 10.15 or newer, or a PC with Windows 10 or 11 and [iTunes](https://www.apple.com/itunes/).
- An iPhone with iOS 17 or newer, which means an iPhone XR, XS or later.
- A cable for the first connection. After that Wi-Fi works too.

## Set up the phone once

1. Plug it in, unlock it and tap **Trust**.
2. Go to **Settings > Privacy & Security > Developer Mode** and turn it on. The phone restarts.
3. Unlock it and tap **Turn On**.

If you cannot see Developer Mode, plug the phone in, open the app once and look again.

## Use it

1. Open the app and accept the admin prompt. The connection to the phone needs it, and your password is not stored.
2. Click the map, then **Warp**. Or turn on **Teleport** to move with a single click.
3. Press **Reset** to go back to your real location.

You can also:

- search for a place, or paste coordinates or a Google Maps link
- draw a route with Shift and click, then walk, bike or drive along real roads
- steer with W A S D or the arrow keys, or wander inside a circle
- save places, routes and profiles, and set a place for a time of day
- open and save GPX files
- switch between several iPhones from the badge at the top right

Press `?` in the app for all the shortcuts.

## If something goes wrong

- **No device found:** unlock the phone, check Developer Mode, then unplug it and plug it back in.
- **The location keeps coming back:** from iOS 18 the phone drops the fake location when the connection ends. Keep it plugged in, or connected over Wi-Fi.
- **Port 8080 is already in use:** another app is using it. Close that app and try again.

## Your data

Places, routes and history stay on your computer:

- Mac: `~/Library/Application Support/iPhone Spoofer/`
- Windows: `%APPDATA%/iPhone Spoofer/`

The app talks to a few free services. [OpenFreeMap](https://openfreemap.org) draws the map. [Photon](https://photon.komoot.io) and [Nominatim](https://nominatim.org) get what you type in search. [OSRM](https://project-osrm.org) gets the points of a route. ipinfo.io or ipwho.is see your IP address, to open the map near you and to warn when your internet address is far from the chosen place.

## Work on it

You need Python 3.10 or newer. 3.13 is best, because Wi-Fi connections need it.

```bash
sudo ./start.sh           # Mac
start.bat                 # Windows, as administrator
```

```bash
pip install -r requirements.txt pytest
python -m pytest
```

```bash
./build.sh                # makes the .app and .dmg
build_windows.bat         # makes the .exe folder
```

| File | What it does |
|---|---|
| `main_app.py` | Starts the app and its window |
| `app.py` | The local server the page talks to |
| `device_manager.py` | Finds and connects to phones |
| `location_service.py` | Moves the phone: routes, joystick, schedules |
| `tunnel_service.py` | The admin connection to the phone |
| `static/`, `templates/` | The page |

## Licence

The code in this repository is [MIT](LICENSE). The downloadable app also contains pymobiledevice3, which is GPL-3.0, so the app as a whole is shared under GPL-3.0. Map libraries and their licences are in `static/vendor`.
