"""Google-Fotos-Picker: Auswahl in Google Fotos -> Eingang/neu (Ticket #42).

Alle schreibenden Routen sind POST/DELETE und laufen damit durch den
Origin-Guard der Auth-Middleware (app/main.py). Der OAuth-Callback ist ein GET,
weil Google per Browser-Weiterleitung zurueckkommt; er schuetzt sich ueber den
einmal verwendbaren `state`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from app.config import settings
from app.services.google_photos import (
    GooglePhotosError,
    OAuthConfig,
    PickerClient,
    PickerState,
    build_auth_url,
    import_items,
    parse_callback_url,
)

router = APIRouter()

STATE = PickerState()
_IMPORT_LOCK = asyncio.Lock()
# Optionaler Transport fuer Tests (httpx.MockTransport).
TRANSPORT = None


def ledger_path() -> Path:
    return Path(settings.media_root) / "google-fotos" / "importiert.json"


def _config() -> OAuthConfig | None:
    if not (settings.google_photos_client_id and settings.google_photos_client_secret):
        return None
    return OAuthConfig(
        client_id=settings.google_photos_client_id,
        client_secret=settings.google_photos_client_secret,
        redirect_uri=settings.google_photos_redirect_uri,
    )


def _require_client() -> PickerClient:
    config = _config()
    if config is None:
        raise HTTPException(
            status_code=503, detail="Google-Fotos ist nicht eingerichtet (siehe docs/google-fotos-picker.md)."
        )
    return PickerClient(config, transport=TRANSPORT)


def _require_token() -> str:
    if not STATE.has_valid_token():
        STATE.reset()
        # 409 statt 401: Ein 401 schickt das Frontend auf die Login-Seite der App.
        raise HTTPException(status_code=409, detail="Bitte zuerst mit Google Fotos verbinden.")
    return STATE.access_token  # type: ignore[return-value]


def _raise(exc: GooglePhotosError) -> None:
    if exc.status_code == 401:
        STATE.reset()
        # 409 statt 401: Ein 401 schickt das Frontend auf die Login-Seite der App.
        raise HTTPException(status_code=409, detail=exc.detail) from exc
    raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc


class StatusResponse(BaseModel):
    configured: bool
    eingang_ready: bool
    connected: bool
    session_id: str | None = None
    picker_uri: str | None = None
    redirect_uri: str


class AuthStartResponse(BaseModel):
    auth_url: str


class AuthCompleteRequest(BaseModel):
    callback_url: str = Field(min_length=10, max_length=4000)


class SessionResponse(BaseModel):
    session_id: str
    picker_uri: str
    media_items_set: bool
    poll_interval_seconds: float | None = None


class ImportResponse(BaseModel):
    downloaded: int
    files: list[str]
    duplicates: int
    skipped_videos: int
    failed: list[str]
    unsupported: list[str] = []


def _eingang_ready() -> bool:
    directory = settings.eingang_neu_dir
    return directory is not None and Path(directory).is_dir()


@router.get("/status", response_model=StatusResponse)
async def status():
    return StatusResponse(
        configured=_config() is not None,
        eingang_ready=_eingang_ready(),
        connected=STATE.has_valid_token(),
        session_id=STATE.session_id,
        picker_uri=STATE.picker_uri,
        redirect_uri=settings.google_photos_redirect_uri,
    )


@router.post("/auth/start", response_model=AuthStartResponse)
async def auth_start():
    client_config = _config()
    if client_config is None:
        raise HTTPException(
            status_code=503, detail="Google-Fotos ist nicht eingerichtet (siehe docs/google-fotos-picker.md)."
        )
    return AuthStartResponse(auth_url=build_auth_url(client_config, STATE.new_oauth_state()))


async def _finish_auth(code: str | None, state: str | None, error: str | None) -> None:
    if error:
        raise HTTPException(status_code=400, detail="Anmeldung bei Google abgebrochen.")
    if not code or not state or not STATE.consume_oauth_state(state):
        raise HTTPException(status_code=400, detail="Anmeldung ungueltig oder abgelaufen. Bitte neu verbinden.")
    client = _require_client()
    try:
        token, expires_in = await client.exchange_code(code)
    except GooglePhotosError as exc:
        _raise(exc)
    STATE.store_token(token, expires_in)


@router.get("/auth/callback")
async def auth_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    target = settings.google_photos_return_path
    try:
        await _finish_auth(code, state, error)
    except HTTPException:
        return RedirectResponse(f"{target}?gfotos=fehler", status_code=303)
    return RedirectResponse(f"{target}?gfotos=verbunden", status_code=303)


@router.post("/auth/complete", response_model=StatusResponse)
async def auth_complete(data: AuthCompleteRequest):
    """Fallback, wenn der Browser nicht auf victus laeuft: die gescheiterte
    localhost-Adresse aus der Adresszeile einfuegen."""
    await _finish_auth(*parse_callback_url(data.callback_url))
    return await status()


@router.post("/session", response_model=SessionResponse)
async def create_session():
    client = _require_client()
    token = _require_token()
    if not _eingang_ready():
        raise HTTPException(status_code=503, detail="Eingang-Ordner ist nicht eingebunden (EINGANG_NEU_DIR).")
    if STATE.session_id:
        # Alte Auswahl verwerfen, Google begrenzt die offenen Sessions je Nutzer.
        try:
            await client.delete_session(token, STATE.session_id)
        except GooglePhotosError:
            pass
        STATE.forget_session()
    try:
        session = await client.create_session(token)
    except GooglePhotosError as exc:
        _raise(exc)
    STATE.session_id = session["id"]
    # /autoclose: Der Picker-Tab schliesst sich nach "Fertig" selbst (Doku sessions).
    STATE.picker_uri = f"{session['pickerUri'].rstrip('/')}/autoclose"
    return SessionResponse(session_id=STATE.session_id, picker_uri=STATE.picker_uri, media_items_set=False)


@router.get("/session", response_model=SessionResponse)
async def poll_session():
    client = _require_client()
    token = _require_token()
    if not STATE.session_id:
        raise HTTPException(status_code=404, detail="Keine offene Auswahl.")
    try:
        session = await client.get_session(token, STATE.session_id)
    except GooglePhotosError as exc:
        _raise(exc)
    interval = (session.get("pollingConfig") or {}).get("pollInterval")
    return SessionResponse(
        session_id=STATE.session_id,
        picker_uri=STATE.picker_uri or session.get("pickerUri", ""),
        media_items_set=bool(session.get("mediaItemsSet")),
        poll_interval_seconds=_seconds(interval),
    )


def _seconds(duration: str | None) -> float | None:
    if not duration or not str(duration).endswith("s"):
        return None
    try:
        return float(str(duration)[:-1])
    except ValueError:
        return None


@router.post("/session/import", response_model=ImportResponse)
async def import_session():
    client = _require_client()
    token = _require_token()
    if not STATE.session_id:
        raise HTTPException(status_code=404, detail="Keine offene Auswahl.")
    if not _eingang_ready():
        raise HTTPException(status_code=503, detail="Eingang-Ordner ist nicht eingebunden (EINGANG_NEU_DIR).")
    if _IMPORT_LOCK.locked():
        raise HTTPException(status_code=409, detail="Import laeuft bereits.")
    async with _IMPORT_LOCK:
        session_id = STATE.session_id
        try:
            session = await client.get_session(token, session_id)
            if not session.get("mediaItemsSet"):
                raise HTTPException(status_code=409, detail="Auswahl in Google Fotos ist noch nicht abgeschlossen.")
            items = await client.list_media_items(token, session_id)
            summary = await import_items(client, token, items, Path(settings.eingang_neu_dir), ledger_path())
        except GooglePhotosError as exc:
            _raise(exc)
        if not summary.failed:
            # Doku: Session nach dem Download loeschen. Mit Fehlern bleibt sie
            # offen, damit "Erneut laden" den Rest holt (Ledger verhindert Doppelte).
            try:
                await client.delete_session(token, session_id)
            except GooglePhotosError:
                pass
            STATE.forget_session()
    return ImportResponse(**summary.as_dict())


@router.delete("/session")
async def cancel_session():
    if STATE.session_id and STATE.has_valid_token() and _config() is not None:
        try:
            await _require_client().delete_session(STATE.access_token, STATE.session_id)
        except GooglePhotosError:
            pass
    STATE.forget_session()
    return {"status": "cancelled"}


@router.post("/disconnect")
async def disconnect():
    STATE.reset()
    return {"status": "disconnected"}
