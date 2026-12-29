import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Keep tests away from the real saved places. The app picks its folder when it is
# imported, so this has to happen before any test file loads.
os.environ["HOME"] = os.environ["APPDATA"] = tempfile.mkdtemp(prefix="iphonespoofer-tests-")

import location_service  # noqa: E402

assert location_service.DATA_DIR.startswith(os.environ["HOME"]), "tests would touch real data"


class Phone:
    """Stands in for the connected iPhone and remembers where it was sent."""

    def __init__(self):
        self.sent = []
        self.cleared = 0

    async def set(self, lat, lon):
        self.sent.append((lat, lon))

    async def clear(self):
        self.cleared += 1


@pytest.fixture
def phone():
    return Phone()


@pytest.fixture
def bridge():
    from device_manager import AsyncBridge

    return AsyncBridge()
