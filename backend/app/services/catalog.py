"""Katalogdaten zu Lego-Sets: Name, Thema, Jahr, Teile, Minifiguren, Bilder (#53).

`CatalogProvider` ist die Schnittstelle. Mit `REBRICKABLE_API_KEY` antwortet
Rebrickable v3, ohne Key der Mock mit drei festen Sets. Der Mock liefert nie
ein Bild, damit Testdaten nicht an echten Posten landen.

Rate-Limit laut https://rebrickable.com/api/v3/docs/ (gelesen 24.12.2026):
"on average one request/sec, with some small allowance for burst traffic".
Darueber kommt 429 mit "Expected available in N seconds"; wer das ignoriert,
riskiert eine IP-Sperre von 1-2 Tagen. Darum hoechstens eine Anfrage pro
Sekunde je Prozess und nach 429 die genannte Pause.

Der Key geht nur als Header an rebrickable.com, nie in die URL (Logs).
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

import httpx
import structlog

from app.config import settings
from app.security.http_guard import guarded_async_client
from app.security.url_policy import UnsafeUrlError, validate_marketplace_url
from app.services import catalog_fixtures

logger = structlog.get_logger()

REBRICKABLE = "Rebrickable"
API_BASE = "https://rebrickable.com/api/v3/lego"
TIMEOUT = httpx.Timeout(20.0, connect=10.0)
MIN_INTERVAL_SECONDS = 1.0
MAX_ATTEMPTS = 4
# Laenger laesst sich der Klick in der App nicht aufhalten; dann lieber spaeter erneut.
MAX_BACKOFF_SECONDS = 15.0
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_THEME_DEPTH = 5
_RATE_LIMITED = "Rebrickable meldet zu viele Anfragen, bitte später erneut versuchen"

_SET_NUMBER = re.compile(r"[A-Za-z0-9.]+(-\d+)?")
_AVAILABLE_IN = re.compile(r"available in (\d+(?:\.\d+)?) second")


class CatalogError(Exception):
    """Katalog nicht nutzbar; `detail` ist Text fuer die App."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


class CatalogNotConfiguredError(CatalogError):
    pass


class CatalogNotFoundError(CatalogError):
    pass


class CatalogRateLimitedError(CatalogError):
    pass


@dataclass(frozen=True)
class CatalogImage:
    url: str
    source: str


@dataclass(frozen=True)
class CatalogSet:
    set_number: str  # mit Variante, z. B. "75192-1"
    name: str
    theme: str | None  # oberstes Thema, z. B. "Star Wars"
    subtheme: str | None
    year: int | None
    piece_count: int | None
    minifigure_count: int | None
    weight_kg: float | None  # Rebrickable kennt kein Gewicht, dort immer None
    images: tuple[CatalogImage, ...]
    source: str


class CatalogProvider(Protocol):
    is_mock: bool

    async def get_set(self, set_number: str) -> CatalogSet: ...

    async def download_image(self, image: CatalogImage) -> bytes: ...


def catalog_set_number(set_number: str) -> str:
    """Rebrickable fuehrt Varianten: 75192 heisst dort 75192-1."""
    value = (set_number or "").strip()
    if not _SET_NUMBER.fullmatch(value):
        raise CatalogNotFoundError(f"„{value}“ ist keine Setnummer")
    return value if "-" in value else f"{value}-1"


def _build_set(payload: dict, theme_path: list[str], minifigs: list[dict]) -> CatalogSet:
    """`theme_path`: vom Thema des Sets nach oben, z. B. [UCS, Star Wars]."""
    image_url = payload.get("set_img_url")
    return CatalogSet(
        set_number=payload["set_num"],
        name=payload["name"],
        theme=theme_path[-1] if theme_path else None,
        subtheme=theme_path[0] if len(theme_path) > 1 else None,
        year=payload.get("year"),
        piece_count=payload.get("num_parts"),
        minifigure_count=sum(fig["quantity"] for fig in minifigs),
        weight_kg=None,
        images=(CatalogImage(url=image_url, source=REBRICKABLE),) if image_url else (),
        source=REBRICKABLE,
    )


# ── Rebrickable ─────────────────────────────────────────────────────


class Throttle:
    """Mindestabstand zwischen zwei Anfragen, gemeinsam fuer den ganzen Prozess."""

    def __init__(
        self,
        interval: float = MIN_INTERVAL_SECONDS,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        self._interval = interval
        self._clock = clock
        self._sleep = sleep
        self._next_at = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        """Bis zur naechsten freien Anfrage warten, bei zu langer Pause sofort abbrechen."""
        async with self._lock:
            # Schleife: waehrend des Wartens kann `pause` den Zeitpunkt verschieben.
            while (delay := self._next_at - self._clock()) > 0:
                if delay > MAX_BACKOFF_SECONDS:
                    raise CatalogRateLimitedError(_RATE_LIMITED)
                await self._sleep(delay)
            self._next_at = self._clock() + self._interval

    def pause(self, seconds: float) -> None:
        self._next_at = max(self._next_at, self._clock() + seconds)


_throttle = Throttle()


def _requested_pause(response: httpx.Response) -> float | None:
    """Wartezeit aus einer 429-Antwort: Retry-After oder der Text im Body."""
    header = response.headers.get("Retry-After", "")
    if header.isdigit():
        return float(header)
    match = _AVAILABLE_IN.search(response.text)
    return float(match.group(1)) if match else None


def _validate_url(url: str) -> str:
    return validate_marketplace_url(url, "REBRICKABLE")


class RebrickableCatalog:
    is_mock = False

    def __init__(
        self,
        api_key: str,
        *,
        throttle: Throttle | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        self._api_key = api_key
        self._throttle = throttle or _throttle
        self._transport = transport

    def _client(self, **kwargs) -> httpx.AsyncClient:
        return guarded_async_client(_validate_url, timeout=TIMEOUT, transport=self._transport, **kwargs)

    async def get_set(self, set_number: str) -> CatalogSet:
        number = catalog_set_number(set_number)
        async with self._client(headers={"Authorization": f"key {self._api_key}"}) as client:
            payload = await self._get(client, f"/sets/{number}/")
            try:
                theme_path = await self._theme_path(client, payload.get("theme_id"))
                minifigs = await self._get(client, f"/sets/{number}/minifigs/", page_size=1000)
                return _build_set(payload, theme_path, minifigs["results"])
            except (KeyError, TypeError) as exc:
                raise CatalogError("Rebrickable antwortet in einem unerwarteten Format") from exc

    async def _theme_path(self, client: httpx.AsyncClient, theme_id: int | None) -> list[str]:
        names: list[str] = []
        while theme_id and len(names) < MAX_THEME_DEPTH:
            theme = await self._get(client, f"/themes/{theme_id}/")
            names.append(theme["name"])
            theme_id = theme.get("parent_id")
        return names

    async def _get(self, client: httpx.AsyncClient, path: str, **params) -> dict:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            await self._throttle.wait()
            try:
                response = await client.get(f"{API_BASE}{path}", params=params or None)
            except (httpx.HTTPError, UnsafeUrlError) as exc:
                logger.warning("catalog.unreachable", path=path, error=type(exc).__name__)
                raise CatalogError("Rebrickable ist gerade nicht erreichbar") from exc
            if response.status_code != 429:
                return self._parse(response, path)
            pause = _requested_pause(response) or float(2**attempt)
            # Auch vor dem Aufgeben: die naechste Anfrage soll die Pause einhalten.
            self._throttle.pause(pause)
            logger.warning("catalog.throttled", path=path, attempt=attempt, pause=pause)
        raise CatalogRateLimitedError(_RATE_LIMITED)

    @staticmethod
    def _parse(response: httpx.Response, path: str) -> dict:
        if response.status_code == 404:
            raise CatalogNotFoundError("Rebrickable kennt dieses Set nicht")
        if response.status_code in (401, 403):
            logger.warning("catalog.rejected", path=path, status=response.status_code)
            raise CatalogError(f"Rebrickable lehnt den API-Key ab ({response.status_code}), REBRICKABLE_API_KEY prüfen")
        if response.status_code != 200:
            logger.warning("catalog.api_error", path=path, status=response.status_code)
            raise CatalogError(f"Rebrickable antwortet mit {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise CatalogError("Rebrickable antwortet in einem unerwarteten Format") from exc
        if not isinstance(payload, dict):
            raise CatalogError("Rebrickable antwortet in einem unerwarteten Format")
        return payload

    async def download_image(self, image: CatalogImage) -> bytes:
        """Bild vom Rebrickable-CDN, ohne Key im Header und mit Groessendeckel."""
        content = bytearray()
        try:
            async with self._client() as client, client.stream("GET", image.url) as response:
                if response.status_code != 200:
                    raise CatalogError(f"Bild nicht abrufbar ({response.status_code})")
                async for chunk in response.aiter_bytes():
                    content += chunk
                    if len(content) > MAX_IMAGE_BYTES:
                        raise CatalogError(f"Bild ist größer als {MAX_IMAGE_BYTES // (1024 * 1024)} MB")
        except (httpx.HTTPError, UnsafeUrlError) as exc:
            logger.warning("catalog.image_unreachable", error=type(exc).__name__)
            raise CatalogError("Bild ist gerade nicht abrufbar") from exc
        return bytes(content)


# ── Mock ────────────────────────────────────────────────────────────


class MockCatalog:
    """Ohne Key: drei feste Sets, kein Netz, kein Bild."""

    is_mock = True

    async def get_set(self, set_number: str) -> CatalogSet:
        number = catalog_set_number(set_number)
        payload = catalog_fixtures.SETS.get(number)
        if payload is None:
            raise CatalogNotFoundError(f"Der Katalog-Mock kennt {number} nicht (REBRICKABLE_API_KEY fehlt)")
        names: list[str] = []
        theme_id = payload["theme_id"]
        while theme_id:
            theme = catalog_fixtures.THEMES[theme_id]
            names.append(theme["name"])
            theme_id = theme["parent_id"]
        return _build_set(payload, names, catalog_fixtures.MINIFIGS[number])

    async def download_image(self, image: CatalogImage) -> bytes:
        raise CatalogNotConfiguredError("Katalog nicht eingerichtet: REBRICKABLE_API_KEY fehlt (docs/rebrickable.md)")


def get_catalog() -> CatalogProvider:
    key = (settings.rebrickable_api_key or "").strip()
    return RebrickableCatalog(key) if key else MockCatalog()
