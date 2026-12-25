"""Katalog-Adapter (#53): Mock mit drei Sets, Rebrickable gegen einen
simulierten Server (httpx.MockTransport), Rate-Limit und Fehlerfaelle."""

import re

import httpx
import pytest

from app.config import settings
from app.services import catalog_fixtures
from app.services.catalog import (
    CatalogError,
    CatalogImage,
    CatalogNotConfiguredError,
    CatalogNotFoundError,
    CatalogRateLimitedError,
    MockCatalog,
    RebrickableCatalog,
    Throttle,
    catalog_set_number,
    get_catalog,
)

KEY = "test-key-4f8a1c"
# Setnummer -> (Name, Thema, Unterthema, Jahr, Teile, Minifiguren)
EXPECTED = {
    "42055": ("Bucket Wheel Excavator", "Technic", None, 2016, 3929, 0),
    "75192": ("Millennium Falcon", "Star Wars", "Ultimate Collector Series", 2017, 7541, 10),
    "75251": ("Darth Vader's Castle", "Star Wars", None, 2018, 1060, 6),
}


class Clock:
    """Uhr, die nur beim Schlafen vorrueckt."""

    def __init__(self):
        self.now = 100.0
        self.slept: list[float] = []

    async def sleep(self, seconds: float) -> None:
        self.slept.append(seconds)
        self.now += seconds


class FakeRebrickable:
    """Antwortet im Format der API v3 aus denselben Fixtures wie der Mock."""

    def __init__(self, clock: Clock):
        self.clock = clock
        self.requests: list[httpx.Request] = []
        self.times: list[float] = []
        self.queued: list[httpx.Response | Exception] = []  # kommt vor der normalen Antwort
        self.image = httpx.Response(200, content=b"bild")

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        self.times.append(self.clock.now)
        if self.queued:
            answer = self.queued.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if request.url.host == "cdn.rebrickable.com":
            return self.image
        path = request.url.path.removeprefix("/api/v3/lego")
        if match := re.fullmatch(r"/themes/(\d+)/", path):
            return httpx.Response(200, json=catalog_fixtures.THEMES[int(match[1])])
        if match := re.fullmatch(r"/sets/([^/]+)/minifigs/", path):
            figs = catalog_fixtures.MINIFIGS[match[1]]
            return httpx.Response(200, json={"count": len(figs), "next": None, "previous": None, "results": figs})
        payload = catalog_fixtures.SETS.get(path.split("/")[2])
        return httpx.Response(200, json=payload) if payload else httpx.Response(404, json={"detail": "Not found."})


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def server(clock):
    return FakeRebrickable(clock)


@pytest.fixture
def catalog(server, clock):
    return RebrickableCatalog(
        KEY,
        throttle=Throttle(clock=lambda: clock.now, sleep=clock.sleep),
        transport=httpx.MockTransport(server.handler),
    )


def _facts(found):
    return (found.name, found.theme, found.subtheme, found.year, found.piece_count, found.minifigure_count)


# ── Mock ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("set_number", EXPECTED)
async def test_mock_knows_three_sets(set_number):
    found = await MockCatalog().get_set(set_number)

    assert _facts(found) == EXPECTED[set_number]
    assert found.set_number == f"{set_number}-1"
    assert found.weight_kg is None  # Rebrickable liefert kein Gewicht
    assert [image.source for image in found.images] == ["Rebrickable"]


async def test_mock_never_delivers_an_image_and_names_the_missing_key():
    with pytest.raises(CatalogNotFoundError, match="REBRICKABLE_API_KEY"):
        await MockCatalog().get_set("10497")
    with pytest.raises(CatalogNotConfiguredError, match="REBRICKABLE_API_KEY"):
        await MockCatalog().download_image(CatalogImage("https://cdn.rebrickable.com/x.jpg", "Rebrickable"))


@pytest.mark.parametrize(("key", "is_mock"), [(None, True), ("", True), ("  ", True), (KEY, False)])
def test_the_key_decides_between_mock_and_rebrickable(monkeypatch, key, is_mock):
    monkeypatch.setattr(settings, "rebrickable_api_key", key)
    assert get_catalog().is_mock is is_mock


# ── Rebrickable ──────────────────────────────────────────────────────


@pytest.mark.parametrize("set_number", EXPECTED)
async def test_rebrickable_answers_like_the_mock(catalog, set_number):
    assert await catalog.get_set(set_number) == await MockCatalog().get_set(set_number)


async def test_key_goes_into_the_header_never_into_the_url_or_to_the_image_host(catalog, server):
    found = await catalog.get_set("75192")
    await catalog.download_image(found.images[0])

    *api, image = server.requests
    assert {r.headers["Authorization"] for r in api} == {f"key {KEY}"}
    assert all(KEY not in str(r.url) for r in server.requests)
    assert image.url.host == "cdn.rebrickable.com" and "Authorization" not in image.headers


@pytest.mark.parametrize(("given", "expected"), [("75192", "75192-1"), (" 10331-2 ", "10331-2")])
def test_set_number_gets_the_variant(given, expected):
    assert catalog_set_number(given) == expected


@pytest.mark.parametrize("bad", ["", "../users", "75192/minifigs", "75192-1?key=x"])
async def test_a_malformed_set_number_never_reaches_the_api(catalog, server, bad):
    with pytest.raises(CatalogNotFoundError):
        await catalog.get_set(bad)
    assert server.requests == []


# ── Rate-Limit ───────────────────────────────────────────────────────


async def test_requests_are_at_least_one_second_apart(catalog, server):
    await catalog.get_set("75192")  # Set, zwei Themen, Minifiguren

    assert len(server.times) == 4
    assert all(b - a >= 1.0 for a, b in zip(server.times, server.times[1:], strict=False))


@pytest.mark.parametrize(
    ("response", "pause"),
    [
        (httpx.Response(429, json={"detail": "Request was throttled. Expected available in 7 seconds."}), 7.0),
        (httpx.Response(429, headers={"Retry-After": "5"}, json={}), 5.0),
        (httpx.Response(429, json={}), 2.0),
    ],
)
async def test_429_waits_as_long_as_asked_and_tries_again(catalog, server, response, pause):
    server.queued = [response]

    assert (await catalog.get_set("42055")).name == "Bucket Wheel Excavator"
    assert server.times[1] - server.times[0] >= pause


async def test_persistent_429_backs_off_and_gives_up(catalog, server):
    server.queued = [httpx.Response(429, json={}) for _ in range(9)]

    with pytest.raises(CatalogRateLimitedError):
        await catalog.get_set("42055")
    gaps = [b - a for a, b in zip(server.times, server.times[1:], strict=False)]
    assert gaps == [2.0, 4.0, 8.0]


async def test_a_long_pause_fails_at_once_and_keeps_failing_until_it_is_nearly_over(catalog, server, clock):
    server.queued = [httpx.Response(429, headers={"Retry-After": "3600"}, json={})]

    for _ in range(3):  # auch weitere Klicks warten nicht und fragen nicht an
        with pytest.raises(CatalogRateLimitedError, match="später erneut"):
            await catalog.get_set("42055")
    assert clock.slept == [] and len(server.requests) == 1

    clock.now += 3590  # Rest 10 s: das laesst sich abwarten
    assert (await catalog.get_set("42055")).name == "Bucket Wheel Excavator"
    assert clock.slept[0] == 10
    assert server.times[1] - server.times[0] == 3600


async def test_a_long_pause_ends_a_wait_that_is_already_running(clock):
    async def sleep(seconds):
        await clock.sleep(seconds)
        throttle.pause(3600)  # Antwort 429 einer parallelen Anfrage

    throttle = Throttle(clock=lambda: clock.now, sleep=sleep)
    await throttle.wait()

    with pytest.raises(CatalogRateLimitedError):
        await throttle.wait()
    assert clock.slept == [1.0]


# ── Fehler ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        (httpx.Response(401, json={"detail": "Invalid key."}), "API-Key"),
        (httpx.Response(500), "500"),
        (httpx.Response(200, text="<html>"), "unerwarteten Format"),
        (httpx.Response(200, json={"set_num": "75192-1"}), "unerwarteten Format"),
        (httpx.ConnectTimeout("zu"), "nicht erreichbar"),
        (httpx.Response(302, headers={"Location": "http://169.254.169.254/"}), "nicht erreichbar"),
    ],
)
async def test_api_errors_become_readable_messages_without_the_key(catalog, server, answer, message):
    server.queued = [answer]
    with pytest.raises(CatalogError, match=message) as caught:
        await catalog.get_set("75192")
    assert KEY not in caught.value.detail


async def test_unknown_set_is_not_found(catalog):
    with pytest.raises(CatalogNotFoundError):
        await catalog.get_set("99999")


async def test_image_download_is_limited_to_rebrickable_and_to_a_size(catalog, server, monkeypatch):
    with pytest.raises(CatalogError):
        await catalog.download_image(CatalogImage("https://example.org/x.jpg", "Rebrickable"))
    assert server.requests == []

    monkeypatch.setattr("app.services.catalog.MAX_IMAGE_BYTES", 3)
    with pytest.raises(CatalogError, match="größer"):
        await catalog.download_image(CatalogImage("https://cdn.rebrickable.com/x.jpg", "Rebrickable"))
