"""Google Photos Picker API: ausgewaehlte Fotos in den Eingang laden (Ticket #42).

Ablauf (Doku Stand 22.12.2026, https://developers.google.com/photos/picker):

1. OAuth 2.0 Web-Server-Flow, einziger Scope `photospicker.mediaitems.readonly`.
   `access_type=online`: kein Refresh-Token. Das Access-Token lebt eine Stunde
   nur im Speicher des API-Prozesses -- auf der Platte liegt kein Token, und
   die 7-Tage-Grenze fuer Refresh-Tokens von Apps im Testmodus greift nicht.
2. `POST /v1/sessions` liefert `pickerUri`; der Nutzer waehlt dort aus.
3. `GET /v1/sessions/{id}` pollen, bis `mediaItemsSet` true ist.
4. `GET /v1/mediaItems?sessionId=...` (paginiert, max. 100 je Seite).
5. Jede `baseUrl` mit `=d` laden (Originalaufloesung, EXIF ohne Ortsangaben),
   mit Bearer-Token; die URL gilt 60 Minuten.
6. Session loeschen.

Duplikate: Die `id` eines PickedMediaItem bleibt ueber Sessions gleich. Ein
Ledger (JSON, ausserhalb des Eingangs) merkt sich jede geladene ID; eine zweite
Auswahl desselben Fotos laedt nichts nach, auch wenn das erste Exemplar laengst
nach Eingang/verarbeitet gewandert ist.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import structlog

logger = structlog.get_logger()

SCOPE = "https://www.googleapis.com/auth/photospicker.mediaitems.readonly"
AUTH_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
PICKER_API = "https://photospicker.googleapis.com/v1"

STATE_TTL_SECONDS = 10 * 60
# Puffer, damit ein Token nicht mitten im Download ablaeuft.
TOKEN_SAFETY_SECONDS = 120
PAGE_SIZE = 100
DOWNLOAD_TIMEOUT = httpx.Timeout(60.0, connect=10.0)

_MIME_SUFFIX = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/heic": ".heic",
    "image/heif": ".heif",
}
# eingang_prepare (PHOTO_SUFFIXES) liest diese Formate nicht.
_NOT_PREPARABLE = {".heic", ".heif"}
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


class GooglePhotosError(Exception):
    """Fehler mit einer Meldung, die in die UI darf (keine Tokens, keine URLs)."""

    def __init__(self, detail: str, *, status_code: int = 502):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code


@dataclass
class OAuthConfig:
    client_id: str
    client_secret: str
    redirect_uri: str


@dataclass
class PickerState:
    """Zustand im Speicher des API-Prozesses (ein Nutzer, ein uvicorn-Prozess).

    Ein Neustart verwirft ihn: Dann meldet sich Sebastian einmal neu an, mehr
    geht nicht verloren -- Fotos liegen erst nach dem Download im Eingang."""

    pending_states: dict[str, float] = field(default_factory=dict)
    access_token: str | None = None
    token_expires_at: float = 0.0
    session_id: str | None = None
    picker_uri: str | None = None

    def new_oauth_state(self, now: float | None = None) -> str:
        now = time.time() if now is None else now
        self.pending_states = {s: t for s, t in self.pending_states.items() if t > now}
        state = secrets.token_urlsafe(24)
        self.pending_states[state] = now + STATE_TTL_SECONDS
        return state

    def consume_oauth_state(self, state: str, now: float | None = None) -> bool:
        """Einmal verwendbar; abgelaufen oder unbekannt -> False."""
        now = time.time() if now is None else now
        expires = self.pending_states.pop(state, None)
        return expires is not None and expires > now

    def has_valid_token(self, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return self.access_token is not None and now < self.token_expires_at - TOKEN_SAFETY_SECONDS

    def store_token(self, token: str, expires_in: int, now: float | None = None) -> None:
        now = time.time() if now is None else now
        self.access_token = token
        self.token_expires_at = now + max(int(expires_in), 0)

    def forget_session(self) -> None:
        self.session_id = None
        self.picker_uri = None

    def reset(self) -> None:
        self.access_token = None
        self.token_expires_at = 0.0
        self.forget_session()


def build_auth_url(config: OAuthConfig, state: str) -> str:
    params = {
        "client_id": config.client_id,
        "redirect_uri": config.redirect_uri,
        "response_type": "code",
        "scope": SCOPE,
        "access_type": "online",
        "include_granted_scopes": "false",
        "state": state,
        "prompt": "select_account",
    }
    return f"{AUTH_ENDPOINT}?{urlencode(params)}"


def parse_callback_url(callback_url: str) -> tuple[str | None, str | None, str | None]:
    """(code, state, error) aus der Adresse, auf die Google zurueckgeleitet hat.

    Fuer den Fall, dass der Browser nicht auf victus laeuft: Die Weiterleitung
    auf `http://localhost/...` scheitert dann, die Adresse steht aber in der
    Adresszeile und wird in der App eingefuegt."""
    query = parse_qs(urlsplit(callback_url.strip()).query)

    def first(key: str) -> str | None:
        values = query.get(key)
        return values[0] if values else None

    return first("code"), first("state"), first("error")


class PickerClient:
    """Duenner Client fuer OAuth-Token und Picker-API. `transport` fuer Tests."""

    def __init__(self, config: OAuthConfig, *, transport: httpx.AsyncBaseTransport | None = None):
        self._config = config
        self._transport = transport

    def _client(self, **kwargs) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=self._transport, timeout=kwargs.pop("timeout", 20.0), **kwargs)

    async def exchange_code(self, code: str) -> tuple[str, int]:
        data = {
            "code": code,
            "client_id": self._config.client_id,
            "client_secret": self._config.client_secret,
            "redirect_uri": self._config.redirect_uri,
            "grant_type": "authorization_code",
        }
        try:
            async with self._client() as client:
                response = await client.post(TOKEN_ENDPOINT, data=data)
        except httpx.HTTPError as exc:
            logger.warning("google_photos.token_exchange_unreachable", error=type(exc).__name__)
            raise GooglePhotosError("Google ist gerade nicht erreichbar. Bitte erneut verbinden.") from exc
        if response.status_code != 200:
            # Den Body nicht loggen: Er kann bei Fehlkonfiguration Details zum Client enthalten.
            logger.warning("google_photos.token_exchange_failed", status=response.status_code)
            raise GooglePhotosError("Google hat die Anmeldung abgelehnt. Bitte erneut verbinden.", status_code=400)
        try:
            payload = response.json()
        except ValueError as exc:
            raise GooglePhotosError("Google hat eine unlesbare Antwort geliefert.") from exc
        granted = set(str(payload.get("scope", "")).split())
        if SCOPE not in granted:
            raise GooglePhotosError("Zugriff auf die Google-Fotos-Auswahl wurde nicht erteilt.", status_code=400)
        token = payload.get("access_token")
        if not token:
            raise GooglePhotosError("Google hat kein Zugriffstoken geliefert.")
        return token, int(payload.get("expires_in", 3600))

    async def _api(self, method: str, path: str, token: str, **kwargs) -> dict:
        try:
            async with self._client() as client:
                response = await client.request(
                    method, f"{PICKER_API}{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
                )
        except httpx.HTTPError as exc:
            logger.warning("google_photos.api_unreachable", path=path.split("?")[0], error=type(exc).__name__)
            raise GooglePhotosError("Google Fotos ist gerade nicht erreichbar. Bitte erneut versuchen.") from exc
        if response.status_code == 401:
            raise GooglePhotosError("Google-Anmeldung abgelaufen. Bitte neu verbinden.", status_code=401)
        if response.status_code == 429:
            raise GooglePhotosError("Google meldet zu viele Anfragen. Bitte kurz warten.", status_code=429)
        if response.status_code >= 400:
            logger.warning("google_photos.api_error", path=path.split("?")[0], status=response.status_code)
            raise GooglePhotosError(f"Google-Fotos-API antwortet mit {response.status_code}.")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError as exc:
            raise GooglePhotosError("Google Fotos hat eine unlesbare Antwort geliefert.") from exc

    async def create_session(self, token: str) -> dict:
        return await self._api("POST", "/sessions", token, json={})

    async def get_session(self, token: str, session_id: str) -> dict:
        return await self._api("GET", f"/sessions/{session_id}", token)

    async def delete_session(self, token: str, session_id: str) -> None:
        await self._api("DELETE", f"/sessions/{session_id}", token)

    async def list_media_items(self, token: str, session_id: str) -> list[dict]:
        items: list[dict] = []
        page_token: str | None = None
        while True:
            params = {"sessionId": session_id, "pageSize": PAGE_SIZE}
            if page_token:
                params["pageToken"] = page_token
            payload = await self._api("GET", "/mediaItems", token, params=params)
            items.extend(payload.get("mediaItems", []))
            page_token = payload.get("nextPageToken")
            if not page_token:
                return items

    async def download(self, token: str, base_url: str, target_dir: Path, stem: str) -> Path:
        """Original (`=d`) nach `target_dir/<stem><Endung>` laden.

        Die Endung kommt aus dem Content-Type der Antwort, nicht aus dem
        Originalnamen: Liefert Google zu `IMG.HEIC` JPEG-Bytes, wird es `.jpg`.
        Nur `image/*` wird angenommen (eine HTML-Fehlerseite mit 200 nicht).
        Atomar ueber eine Temp-Datei; ein Netzwerkfehler wird GooglePhotosError."""
        partial = target_dir / f".{stem}.part"
        written = 0
        try:
            async with self._client(timeout=DOWNLOAD_TIMEOUT, follow_redirects=True) as client:
                async with client.stream(
                    "GET", f"{base_url}=d", headers={"Authorization": f"Bearer {token}"}
                ) as response:
                    if response.status_code != 200:
                        raise GooglePhotosError(f"Download abgelehnt ({response.status_code}).")
                    mime = response.headers.get("content-type", "").split(";")[0].strip().lower()
                    suffix = _MIME_SUFFIX.get(mime)
                    if suffix is None:
                        raise GooglePhotosError(f"Kein Foto geliefert ({mime or 'ohne Typ'}).")
                    with open(partial, "wb") as handle:
                        async for chunk in response.aiter_bytes():
                            handle.write(chunk)
                            written += len(chunk)
            if written == 0:
                raise GooglePhotosError("Google hat eine leere Datei geliefert.")
            os.chmod(partial, 0o644)
            target = _free_path(target_dir / f"{stem}{suffix}")
            partial.replace(target)
        except httpx.HTTPError as exc:
            raise GooglePhotosError(f"Download unterbrochen ({type(exc).__name__}).") from exc
        finally:
            partial.unlink(missing_ok=True)
        return target


# ── Import in den Eingang ───────────────────────────────────


@dataclass
class ImportSummary:
    downloaded: list[str] = field(default_factory=list)
    duplicates: int = 0
    skipped_videos: int = 0
    failed: list[str] = field(default_factory=list)
    # Geladen, aber von eingang_prepare nicht lesbar (HEIC/HEIF).
    unsupported: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "downloaded": len(self.downloaded),
            "files": self.downloaded,
            "duplicates": self.duplicates,
            "skipped_videos": self.skipped_videos,
            "failed": self.failed,
            "unsupported": self.unsupported,
        }


def load_ledger(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _write_ledger(path: Path, ledger: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(json.dumps(ledger, indent=1, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def target_stem(item: dict) -> str:
    """`gfotos_<Aufnahmezeit>_<Originalname ohne Endung>`: sortiert nach
    Aufnahmezeit, so wie `eingang_prepare` gruppiert, und bleibt als
    Google-Fotos-Import erkennbar. Die Endung haengt `download` an."""
    media_file = item.get("mediaFile") or {}
    original = Path(str(media_file.get("filename") or "foto")).name
    stem = _UNSAFE_NAME.sub("_", Path(original).stem).strip("._") or "foto"
    stamp = re.sub(r"[^0-9]", "", str(item.get("createTime", "")))[:14] or "00000000000000"
    return f"gfotos_{stamp[:8]}_{stamp[8:14]}_{stem[:80]}"


def _free_path(target: Path) -> Path:
    if not target.exists():
        return target
    for n in range(2, 1000):
        candidate = target.with_name(f"{target.stem}_{n}{target.suffix}")
        if not candidate.exists():
            return candidate
    raise GooglePhotosError("Kein freier Dateiname im Eingang.")


async def import_items(
    client: PickerClient,
    token: str,
    items: list[dict],
    target_dir: Path,
    ledger_path: Path,
) -> ImportSummary:
    """Fotos laden, Videos auslassen, schon geladene IDs ueberspringen.

    Der Ledger wird nach jedem Foto geschrieben: Bricht der Lauf ab, laedt eine
    Wiederholung nur den Rest."""
    if not target_dir.is_dir():
        raise GooglePhotosError("Eingang-Ordner ist nicht eingebunden (EINGANG_NEU_DIR).", status_code=503)
    ledger = load_ledger(ledger_path)
    summary = ImportSummary()
    for item in items:
        item_id = str(item.get("id") or "")
        media_file = item.get("mediaFile") or {}
        if item.get("type") != "PHOTO":
            summary.skipped_videos += 1
            continue
        if not item_id or not media_file.get("baseUrl"):
            summary.failed.append(str(media_file.get("filename") or item_id or "?"))
            continue
        if item_id in ledger:
            summary.duplicates += 1
            continue
        try:
            target = await client.download(token, media_file["baseUrl"], target_dir, target_stem(item))
        except GooglePhotosError as exc:
            logger.warning("google_photos.download_failed", item=item_id[:12], error=type(exc).__name__)
            summary.failed.append(str(media_file.get("filename") or item_id))
            continue
        ledger[item_id] = target.name
        _write_ledger(ledger_path, ledger)
        summary.downloaded.append(target.name)
        if target.suffix in _NOT_PREPARABLE:
            summary.unsupported.append(target.name)
    return summary
