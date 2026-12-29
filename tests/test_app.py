import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def client():
    import app

    return app.app.test_client()


OWN = {"Host": "127.0.0.1:8080"}


def test_the_app_can_use_its_own_server(client):
    assert client.get("/", headers=OWN).status_code == 200
    assert client.get("/api/history", headers={"Host": "localhost:8080", "Sec-Fetch-Site": "same-origin"}).status_code == 200


@pytest.mark.parametrize("headers", [
    {"Host": "evil.example"},
    {"Host": "evil.example:8080"},
    {"Host": "127.0.0.1.evil.example"},
    {**OWN, "Origin": "https://evil.example"},
    {**OWN, "Origin": "null"},
    {**OWN, "Sec-Fetch-Site": "cross-site"},
])
def test_other_websites_are_refused(client, headers):
    assert client.get("/api/history", headers=headers).status_code == 403
    assert client.post("/api/location/clear", headers=headers).status_code == 403


def test_every_address_the_page_calls_exists(client):
    import app

    script = (ROOT / "static/js/app.js").read_text()
    called = {re.split(r"[?\"]", path)[0].rstrip("/") for path in re.findall(r'fetch\("(/api/[^"]*"?)', script)}
    rules = [re.sub(r"/<[^>]+>.*$", "", rule.rule) for rule in app.app.url_map.iter_rules()]
    assert called, "no calls found, so this test is checking nothing"
    assert sorted(called - set(rules)) == []


def test_nothing_is_loaded_from_another_site():
    page = (ROOT / "templates/index.html").read_text() + (ROOT / "static/css/style.css").read_text()
    assert re.findall(r'(?:src|href)="https?://[^"]+"|@import[^;]+', page) == []
