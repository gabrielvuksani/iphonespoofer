"""What the app keeps on disk: places, profiles, schedules, routes and history."""

import json
import os
import platform
import shutil
import threading
import uuid

from errors import OutOfDate, StorageError


def _get_data_dir():
    """Get the user-writable data directory (platform-aware)."""
    if platform.system() == "Windows":
        base = os.environ.get("APPDATA", os.path.expanduser("~"))
        d = os.path.join(base, "iPhone Spoofer")
    else:
        d = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "iPhone Spoofer")
    os.makedirs(d, exist_ok=True)
    return d


def replace_file(path, content, private=True):
    """Write beside the file, then put it in place in one step, so a failure halfway never loses what was there.
    Only the person themselves can open a private one. Any other keeps its rights, and a new one gets the usual ones."""
    tmp = os.path.join(os.path.dirname(path), uuid.uuid4().hex + ".tmp")
    keep = not private and os.path.exists(path)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600 if private or keep else 0o666)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(content)
        if keep:
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def _write_json(path, data):
    replace_file(path, json.dumps(data, indent=2).encode("utf-8"))


DATA_DIR = _get_data_dir()


class SavedList:
    """One file of saved things. Only a missing file counts as empty."""

    def __init__(self, filename, name, key=None):
        self.path = os.path.join(DATA_DIR, filename)
        self.name = name
        self._key = key
        self._lock = threading.Lock()

    def read(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                items = json.load(f, parse_constant=lambda _: False)    # and not None, which says that there is none
            if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
                raise ValueError("not a list of saved things")
        except FileNotFoundError:
            return []
        except (OSError, ValueError, TypeError) as e:
            raise StorageError(f"Could not read your saved {self.name}. Nothing was changed.") from e
        return items

    def _write(self, items):
        try:
            _write_json(self.path, items)
        except OSError as e:
            raise StorageError(f"Could not save your {self.name}. Check that the disk is not full.") from e

    def save(self, item, first=False, limit=None):
        """Add an item, or update the one with the same key. What this version does not know about that one stays."""
        with self._lock:
            items = self.read()
            same = [n for n, old in enumerate(items) if self._key and old.get(self._key) == item[self._key]]
            if same:
                items[same[0]] = {**items[same[0]], **item}
            else:
                items.insert(0 if first else len(items), item)
            self._write(items[:limit])

    def delete_shown(self, item, as_shown=lambda row: row):
        """Delete exactly this one, as a page shows it. By now its name can stand for something else, and two old ones
        can have the same number."""
        with self._lock:
            items = self.read()
            rows = [as_shown(row) for row in items]
            if item in rows:
                del items[rows.index(item)]
                self._write(items)
            elif any(row.get(self._key) == item.get(self._key) and row.get("name") == item.get("name") for row in rows):
                raise OutOfDate(f"Another window changed \"{item.get('name')}\", so it was not deleted. "
                                "The list shows it as it is now.")

    def clear(self):
        with self._lock:
            try:
                os.remove(self.path)
            except FileNotFoundError:
                pass
            except OSError as e:
                raise StorageError(f"Could not delete your {self.name}.") from e


places = SavedList("saved_locations.json", "places", key="name")
profiles = SavedList("profiles.json", "profiles", key="name")
schedules = SavedList("schedules.json", "schedules", key="id")
routes = SavedList("routes.json", "routes", key="id")
history = SavedList("history.json", "history")
