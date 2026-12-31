import json
from pathlib import Path

import pytest

import storage
from errors import StorageError
from tunnel_service import IS_WINDOWS

LISTS = [storage.places, storage.profiles, storage.schedules, storage.routes, storage.history]


def test_a_failed_save_keeps_the_old_file(tmp_path):
    path = tmp_path / "saved.json"
    storage._write_json(path, [{"name": "Home"}])
    with pytest.raises(TypeError):
        storage._write_json(path, [object()])
    assert json.loads(path.read_text(encoding="utf-8")) == [{"name": "Home"}]
    assert [p.name for p in tmp_path.iterdir()] == ["saved.json"]


def test_a_missing_file_is_an_empty_list():
    assert [saved.read() for saved in LISTS] == [[]] * len(LISTS)


@pytest.mark.parametrize("saved", LISTS, ids=lambda s: s.name)
@pytest.mark.parametrize("content", ["[{", '{"name": "Home"}', "[1]", "\x00"])
def test_a_file_it_cannot_understand_is_never_replaced(saved, content):
    Path(saved.path).write_text(content, encoding="utf-8")
    for change in (saved.read, lambda: saved.save({"name": "New", "id": "1"}), lambda: saved.delete_shown({"name": "New"})):
        with pytest.raises(StorageError, match="Nothing was changed"):
            change()
    assert Path(saved.path).read_text(encoding="utf-8") == content


def test_a_file_that_will_not_open_is_never_replaced(monkeypatch):
    storage.places.save({"name": "Home", "lat": 1, "lon": 2})

    def refuse(*args, **kwargs):
        raise PermissionError("busy")

    with monkeypatch.context() as m:
        m.setattr("builtins.open", refuse)
        with pytest.raises(StorageError):
            storage.places.save({"name": "Work", "lat": 3, "lon": 4})
    assert [p["name"] for p in storage.places.read()] == ["Home"]


def test_saving_the_same_name_updates_it_in_place():
    for name, lat in (("Home", 1), ("Work", 2), ("Home", 3)):
        storage.places.save({"name": name, "lat": lat})
    assert storage.places.read() == [{"name": "Home", "lat": 3}, {"name": "Work", "lat": 2}]


def test_named_routes_stay_until_deleted():
    for n in range(60):
        storage.routes.save({"id": str(n), "name": f"Route {n}"}, first=True)
    assert len(storage.routes.read()) == 60
    storage.routes.delete_shown({"id": "7", "name": "Route 7"})
    assert len(storage.routes.read()) == 59 and "7" not in [r["id"] for r in storage.routes.read()]


def test_an_item_from_an_older_version_can_be_deleted():
    """It can hold more than this version knows, and there can be two of one name."""
    old = [{"name": "Home", "lat": 1, "lon": 2, "category": "work"}, {"name": "Home", "lat": 3, "lon": 4}, {"lat": 5, "lon": 6}]
    Path(storage.places.path).write_text(json.dumps(old), encoding="utf-8")
    storage.places.delete_shown(old[1])
    assert storage.places.read() == [old[0], old[2]]
    storage.places.delete_shown(old[2])
    storage.places.delete_shown(old[0])
    assert storage.places.read() == []


def test_clearing_deletes_the_file():
    storage.history.save({"lat": 1, "lon": 2})
    storage.history.clear()
    assert not Path(storage.history.path).exists()
    storage.history.clear()


def test_numbers_that_are_not_numbers_do_not_break_the_list():
    Path(storage.places.path).write_text('[{"name": "Odd", "lat": NaN, "lon": Infinity}]', encoding="utf-8")
    assert storage.places.read() == [{"name": "Odd", "lat": False, "lon": False}], "null would mean something, such as any iPhone"


@pytest.mark.skipif(IS_WINDOWS, reason="Windows has no such rights")
def test_what_the_app_keeps_is_for_the_person_alone():
    storage.places.save({"name": "Home", "lat": 1, "lon": 2})
    assert Path(storage.places.path).stat().st_mode & 0o777 == 0o600
    Path(storage.places.path).chmod(0o644)
    storage.places.save({"name": "Work", "lat": 1, "lon": 2})
    assert Path(storage.places.path).stat().st_mode & 0o777 == 0o600
