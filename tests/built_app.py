"""Starts the tunnel of an app that was just built, as the app does it: with admin rights, in a process of its own.
A file the build left out only shows there. Nobody can type a password here, so this is for GitHub's computers."""

import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import tunnel_service  # noqa: E402

APP = ROOT / "dist" / ("iPhone Spoofer/iPhone Spoofer.exe" if tunnel_service.IS_WINDOWS else "iPhone Spoofer.app/Contents/MacOS/iPhone Spoofer")


def wait_until(running, seconds):
    give_up = time.monotonic() + seconds
    while tunnel_service.is_tunneld_running() != running:
        if time.monotonic() > give_up:
            return False
        time.sleep(0.5)
    return True


def main():
    owner = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
    with tempfile.TemporaryFile() as said:
        rights = [] if tunnel_service.IS_WINDOWS else ["sudo", "-n"]
        tunnel = subprocess.Popen([*rights, str(APP), "--tunneld", str(owner.pid), str(time.time())], stdout=said, stderr=subprocess.STDOUT)
        try:
            answers = wait_until(True, 90)
            owner.kill()
            owner.wait()
            ends = answers and wait_until(False, 30)
        finally:
            owner.kill()
            if tunnel.poll() is None:
                tunnel.kill()
        said.seek(0)
        print(said.read().decode(errors="replace")[-4000:])
    if not ends:
        sys.exit("The tunnel of the built app did not start." if not answers else "The tunnel went on without its app.")
    print("The built app's tunnel starts, answers, and ends with its app.")


if __name__ == "__main__":
    main()
