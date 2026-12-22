"""Google-Fotos-Picker (Ticket #42): OAuth, Session-Ablauf und Download gegen
einen simulierten Google-Server (httpx.MockTransport), dazu die Routen."""

from __future__ import annotations

import json
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi import HTTPException

from app.api.routes import google_photos as routes
from app.config import settings
from app.services.google_photos import (
    SCOPE,
    STATE_TTL_SECONDS,
    GooglePhotosError,
    OAuthConfig,
    PickerClient,
    PickerState,
    build_auth_url,
    import_items,
    load_ledger,
    parse_callback_url,
    target_stem,
)

CONFIG = OAuthConfig(
    client_id="cid.apps.googleusercontent.com",
    client_secret="test-secret",
    redirect_uri="http://localhost/lego/api/google-photos/auth/callback",
)
TOKEN = "ya29.test-token"


def _photo(item_id: str, filename: str = "PXL_20261222_101500.jpg", base: str | None = None) -> dict:
    return {
        "id": item_id,
        "createTime": "2026-12-22T10:15:00Z",
        "type": "PHOTO",
        "mediaFile": {
            "baseUrl": base or f"https://lh3.googleusercontent.com/{item_id}",
            "mimeType": "image/jpeg",
            "filename": filename,
            "mediaFileMetadata": {"width": 4000, "height": 3000},
        },
    }


class FakeGoogle:
    """Token-Endpunkt, Picker-API und Foto-Server in einem."""

    def __init__(self, items: list[dict] | None = None, *, page_size: int = 100):
        self.items = items or []
        self.page_size = page_size
        self.media_items_set = False
        self.sessions_deleted: list[str] = []
        self.downloads: list[str] = []
        self.fail_download: set[str] = set()
        # Content-Type je Foto-ID (Standard image/jpeg) und Netzwerkfehler je Endpunkt.
        self.content_types: dict[str, str] = {}
        self.timeout_on: set[str] = set()
        self.token_scope = SCOPE
        self.token_status = 200
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = request.url
        if f"{request.method} {url.path}" in self.timeout_on or url.host in self.timeout_on:
            raise httpx.ReadTimeout("simuliert", request=request)
        if url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            assert form["grant_type"] == ["authorization_code"]
            assert form["redirect_uri"] == [CONFIG.redirect_uri]
            if self.token_status != 200:
                return httpx.Response(self.token_status, json={"error": "invalid_grant"})
            return httpx.Response(
                200, json={"access_token": TOKEN, "expires_in": 3599, "scope": self.token_scope, "token_type": "Bearer"}
            )
        if url.host == "photospicker.googleapis.com":
            if request.headers.get("authorization") != f"Bearer {TOKEN}":
                return httpx.Response(401, json={"error": {"code": 401}})
            if request.method == "POST" and url.path == "/v1/sessions":
                return httpx.Response(
                    200,
                    json={
                        "id": "sess-1",
                        "pickerUri": "https://photos.google.com/picker/sess-1",
                        "mediaItemsSet": False,
                        "pollingConfig": {"pollInterval": "3.5s", "timeoutIn": "1800s"},
                    },
                )
            if request.method == "GET" and url.path == "/v1/sessions/sess-1":
                body = {"id": "sess-1", "mediaItemsSet": self.media_items_set}
                if not self.media_items_set:
                    body["pollingConfig"] = {"pollInterval": "5s", "timeoutIn": "1700s"}
                return httpx.Response(200, json=body)
            if request.method == "DELETE" and url.path.startswith("/v1/sessions/"):
                self.sessions_deleted.append(url.path.rsplit("/", 1)[-1])
                return httpx.Response(200, json={})
            if request.method == "GET" and url.path == "/v1/mediaItems":
                if not self.media_items_set:
                    return httpx.Response(400, json={"error": {"status": "FAILED_PRECONDITION"}})
                start = int(url.params.get("pageToken") or 0)
                page = self.items[start : start + self.page_size]
                body = {"mediaItems": page}
                if start + self.page_size < len(self.items):
                    body["nextPageToken"] = str(start + self.page_size)
                return httpx.Response(200, json=body)
        if url.host == "lh3.googleusercontent.com":
            if request.headers.get("authorization") != f"Bearer {TOKEN}":
                return httpx.Response(403)
            path = url.path.lstrip("/")
            assert path.endswith("=d"), "Original nur mit =d"
            item_id = path[: -len("=d")]
            if item_id in self.fail_download:
                return httpx.Response(500)
            self.downloads.append(item_id)
            mime = self.content_types.get(item_id, "image/jpeg")
            return httpx.Response(200, content=f"JPEG-{item_id}".encode(), headers={"content-type": mime})
        return httpx.Response(404)

    def client(self) -> PickerClient:
        return PickerClient(CONFIG, transport=httpx.MockTransport(self.handler))


# ── OAuth ───────────────────────────────────────────────────────


def test_auth_url_requests_only_the_readonly_picker_scope_without_refresh_token():
    url = build_auth_url(CONFIG, "st-1")
    query = parse_qs(urlsplit(url).query)
    assert query["scope"] == [SCOPE]
    assert query["access_type"] == ["online"]
    assert query["redirect_uri"] == [CONFIG.redirect_uri]
    assert query["state"] == ["st-1"]
    assert "client_secret" not in url


def test_oauth_state_is_single_use_and_expires():
    state = PickerState()
    first = state.new_oauth_state(now=1000.0)
    assert state.consume_oauth_state(first, now=1001.0) is True
    assert state.consume_oauth_state(first, now=1002.0) is False
    late = state.new_oauth_state(now=1000.0)
    assert state.consume_oauth_state(late, now=1000.0 + STATE_TTL_SECONDS + 1) is False
    assert state.consume_oauth_state("erfunden", now=1000.0) is False


def test_token_counts_as_expired_shortly_before_its_end():
    state = PickerState()
    state.store_token(TOKEN, 3599, now=0.0)
    assert state.has_valid_token(now=3000.0)
    assert not state.has_valid_token(now=3500.0)


def test_parse_callback_url_from_the_address_bar():
    code, st, err = parse_callback_url(
        " http://localhost/lego/api/google-photos/auth/callback?state=abc&code=4%2F0Ab&scope=x "
    )
    assert (code, st, err) == ("4/0Ab", "abc", None)
    assert parse_callback_url("http://localhost/cb?error=access_denied&state=abc") == (None, "abc", "access_denied")


async def test_exchange_code_returns_the_access_token():
    fake = FakeGoogle()
    assert await fake.client().exchange_code("code-1") == (TOKEN, 3599)


async def test_exchange_code_rejects_a_grant_without_the_picker_scope():
    fake = FakeGoogle()
    fake.token_scope = "openid email"
    with pytest.raises(GooglePhotosError):
        await fake.client().exchange_code("code-1")


async def test_exchange_code_error_does_not_leak_google_body():
    fake = FakeGoogle()
    fake.token_status = 400
    with pytest.raises(GooglePhotosError) as info:
        await fake.client().exchange_code("code-1")
    assert "invalid_grant" not in info.value.detail


# ── Session-Ablauf ──────────────────────────────────────────────


async def test_session_lifecycle_and_paginated_listing():
    items = [_photo(f"id-{n}", f"IMG_{n}.jpg") for n in range(5)]
    fake = FakeGoogle(items, page_size=2)
    client = fake.client()
    session = await client.create_session(TOKEN)
    assert session["pickerUri"].startswith("https://photos.google.com/")
    assert (await client.get_session(TOKEN, "sess-1"))["mediaItemsSet"] is False
    fake.media_items_set = True
    assert (await client.get_session(TOKEN, "sess-1"))["mediaItemsSet"] is True
    listed = await client.list_media_items(TOKEN, "sess-1")
    assert [i["id"] for i in listed] == [f"id-{n}" for n in range(5)]
    await client.delete_session(TOKEN, "sess-1")
    assert fake.sessions_deleted == ["sess-1"]


async def test_expired_token_maps_to_401_error():
    fake = FakeGoogle()
    with pytest.raises(GooglePhotosError) as info:
        await fake.client().create_session("abgelaufen")
    assert info.value.status_code == 401


# ── Download ────────────────────────────────────────────────────


def test_target_stem_is_safe_and_sorted_by_capture_time():
    item = _photo("x", "../../etc/pass wd.JPG")
    assert target_stem(item) == "gfotos_20261222_101500_pass_wd"
    no_name = _photo("y")
    no_name["mediaFile"]["filename"] = ""
    assert target_stem(no_name).endswith("_foto")


async def test_suffix_comes_from_content_type_not_from_original_name(tmp_path: Path):
    items = [_photo("a", "IMG_1.HEIC"), _photo("b", "IMG_2.jpg")]
    fake = FakeGoogle(items)
    fake.content_types = {"b": "image/heic"}
    summary = await import_items(fake.client(), TOKEN, items, tmp_path, tmp_path / "l.json")
    assert summary.downloaded == ["gfotos_20261222_101500_IMG_1.jpg", "gfotos_20261222_101500_IMG_2.heic"]
    assert summary.unsupported == ["gfotos_20261222_101500_IMG_2.heic"]


async def test_html_with_status_200_is_not_stored_as_photo(tmp_path: Path):
    items = [_photo("a")]
    fake = FakeGoogle(items)
    fake.content_types = {"a": "text/html; charset=utf-8"}
    summary = await import_items(fake.client(), TOKEN, items, tmp_path, tmp_path / "l.json")
    assert summary.downloaded == [] and summary.failed == ["PXL_20261222_101500.jpg"]
    assert list(tmp_path.glob("gfotos_*")) == [] and not list(tmp_path.glob(".*.part"))
    assert load_ledger(tmp_path / "l.json") == {}


async def test_network_error_during_download_counts_as_failed(tmp_path: Path):
    items = [_photo("a")]
    fake = FakeGoogle(items)
    fake.timeout_on = {"lh3.googleusercontent.com"}
    summary = await import_items(fake.client(), TOKEN, items, tmp_path, tmp_path / "l.json")
    assert summary.failed and summary.downloaded == []


async def test_network_errors_become_google_photos_errors():
    fake = FakeGoogle()
    fake.timeout_on = {"oauth2.googleapis.com", "photospicker.googleapis.com"}
    with pytest.raises(GooglePhotosError) as token_error:
        await fake.client().exchange_code("code-1")
    assert token_error.value.status_code == 502
    with pytest.raises(GooglePhotosError) as api_error:
        await fake.client().create_session(TOKEN)
    assert api_error.value.status_code == 502


async def test_import_downloads_originals_once_and_skips_videos(tmp_path: Path):
    target = tmp_path / "neu"
    target.mkdir()
    ledger = tmp_path / "ledger" / "importiert.json"
    video = {
        "id": "vid-1",
        "type": "VIDEO",
        "mediaFile": {"baseUrl": "https://lh3.googleusercontent.com/vid-1", "filename": "VID.mp4"},
    }
    items = [_photo("a", "vorn.jpg"), _photo("b", "hinten.jpg"), _photo("c", "ean.jpg"), video]
    fake = FakeGoogle(items)

    first = await import_items(fake.client(), TOKEN, items, target, ledger)
    assert len(first.downloaded) == 3 and first.skipped_videos == 1 and first.duplicates == 0
    assert sorted(p.name for p in target.iterdir()) == sorted(first.downloaded)
    assert (target / first.downloaded[0]).read_bytes() == b"JPEG-a"
    assert oct((target / first.downloaded[0]).stat().st_mode & 0o777) == "0o644"

    # Zweite Auswahl derselben Fotos, das erste Exemplar ist schon weggeraeumt.
    for path in target.iterdir():
        path.unlink()
    second = await import_items(fake.client(), TOKEN, items, target, ledger)
    assert second.downloaded == [] and second.duplicates == 3
    assert list(target.iterdir()) == []
    assert fake.downloads == ["a", "b", "c"]
    assert set(load_ledger(ledger)) == {"a", "b", "c"}


async def test_same_filename_from_two_photos_does_not_overwrite(tmp_path: Path):
    items = [_photo("a", "IMG.jpg"), _photo("b", "IMG.jpg")]
    summary = await import_items(FakeGoogle(items).client(), TOKEN, items, tmp_path, tmp_path / "l.json")
    assert len(set(summary.downloaded)) == 2
    assert {p.read_bytes() for p in tmp_path.glob("gfotos_*")} == {b"JPEG-a", b"JPEG-b"}


async def test_failed_download_leaves_no_partial_file_and_is_retried(tmp_path: Path):
    items = [_photo("a"), _photo("b", "zwei.jpg")]
    fake = FakeGoogle(items)
    fake.fail_download = {"a"}
    ledger = tmp_path / "l.json"
    summary = await import_items(fake.client(), TOKEN, items, tmp_path, ledger)
    assert summary.failed == ["PXL_20261222_101500.jpg"] and len(summary.downloaded) == 1
    assert not list(tmp_path.glob(".*.part"))
    assert set(load_ledger(ledger)) == {"b"}
    fake.fail_download = set()
    retry = await import_items(fake.client(), TOKEN, items, tmp_path, ledger)
    assert len(retry.downloaded) == 1 and retry.duplicates == 1


async def test_import_refuses_missing_eingang(tmp_path: Path):
    with pytest.raises(GooglePhotosError):
        await import_items(FakeGoogle().client(), TOKEN, [], tmp_path / "fehlt", tmp_path / "l.json")


# ── Routen ──────────────────────────────────────────────────────


@pytest.fixture
def wired(tmp_path, monkeypatch):
    neu = tmp_path / "Eingang" / "neu"
    neu.mkdir(parents=True)
    monkeypatch.setattr(settings, "google_photos_client_id", CONFIG.client_id)
    monkeypatch.setattr(settings, "google_photos_client_secret", CONFIG.client_secret)
    monkeypatch.setattr(settings, "google_photos_redirect_uri", CONFIG.redirect_uri)
    monkeypatch.setattr(settings, "eingang_neu_dir", neu)
    monkeypatch.setattr(settings, "media_root", tmp_path / "media")
    fake = FakeGoogle([_photo("a", "vorn.jpg"), _photo("b", "hinten.jpg"), _photo("c", "ean.jpg")])
    monkeypatch.setattr(routes, "TRANSPORT", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(routes, "STATE", PickerState())
    return fake, neu


async def _connect() -> None:
    start = await routes.auth_start()
    state = parse_qs(urlsplit(start.auth_url).query)["state"][0]
    response = await routes.auth_callback(code="code-1", state=state)
    assert response.status_code == 303
    assert response.headers["location"] == "/lego/inventar?gfotos=verbunden"


async def test_status_reports_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "google_photos_client_id", None)
    monkeypatch.setattr(settings, "eingang_neu_dir", None)
    status = await routes.status()
    assert status.configured is False and status.eingang_ready is False and status.connected is False
    with pytest.raises(HTTPException) as info:
        await routes.auth_start()
    assert info.value.status_code == 503


async def test_full_picker_flow_lands_in_eingang_and_repeat_is_duplicate_free(wired):
    fake, neu = wired
    await _connect()
    assert (await routes.status()).connected is True

    session = await routes.create_session()
    assert session.picker_uri == "https://photos.google.com/picker/sess-1/autoclose"
    poll = await routes.poll_session()
    assert poll.media_items_set is False and poll.poll_interval_seconds == 5.0
    with pytest.raises(HTTPException) as info:
        await routes.import_session()
    assert info.value.status_code == 409

    fake.media_items_set = True
    result = await routes.import_session()
    assert result.downloaded == 3 and result.duplicates == 0
    assert len(list(neu.iterdir())) == 3
    assert fake.sessions_deleted == ["sess-1"]
    assert (await routes.status()).session_id is None

    fake.media_items_set = False
    await routes.create_session()
    fake.media_items_set = True
    again = await routes.import_session()
    assert again.downloaded == 0 and again.duplicates == 3
    assert len(list(neu.iterdir())) == 3


async def test_callback_with_forged_state_does_not_connect(wired):
    await routes.auth_start()
    response = await routes.auth_callback(code="code-1", state="gefaelscht")
    assert response.headers["location"] == "/lego/inventar?gfotos=fehler"
    assert (await routes.status()).connected is False


async def test_callback_with_google_error_redirects_with_error(wired):
    response = await routes.auth_callback(error="access_denied", state="x")
    assert response.headers["location"].endswith("gfotos=fehler")


async def test_pasted_callback_url_connects(wired):
    start = await routes.auth_start()
    state = parse_qs(urlsplit(start.auth_url).query)["state"][0]
    pasted = f"http://localhost/lego/api/google-photos/auth/callback?state={state}&code=code-1&scope={SCOPE}"
    status = await routes.auth_complete(routes.AuthCompleteRequest(callback_url=pasted))
    assert status.connected is True
    with pytest.raises(HTTPException):
        await routes.auth_complete(routes.AuthCompleteRequest(callback_url=pasted))


async def test_session_needs_connection_and_never_answers_401(wired):
    with pytest.raises(HTTPException) as info:
        await routes.create_session()
    assert info.value.status_code == 409


async def test_expired_google_token_resets_connection(wired):
    fake, _ = wired
    await _connect()
    await routes.create_session()
    routes.STATE.access_token = "abgelaufen"
    with pytest.raises(HTTPException) as info:
        await routes.poll_session()
    assert info.value.status_code == 409
    assert (await routes.status()).connected is False


def test_google_routes_are_behind_auth_and_origin_guard():
    from fastapi.testclient import TestClient

    from app.main import app

    client = TestClient(app)
    assert client.get("/api/google-photos/status").status_code == 401
    # Callback ohne Cookie erreichbar, aber ohne gueltigen state wirkungslos.
    callback = client.get("/api/google-photos/auth/callback?code=x&state=y", follow_redirects=False)
    assert callback.status_code == 303
    assert callback.headers["location"].endswith("gfotos=fehler")
    cross = client.post(
        "/api/google-photos/session/import",
        headers={"sec-fetch-site": "cross-site", "origin": "https://evil.example"},
    )
    assert cross.status_code == 403


async def test_ledger_is_json_outside_eingang(wired):
    fake, neu = wired
    await _connect()
    await routes.create_session()
    fake.media_items_set = True
    await routes.import_session()
    ledger = routes.ledger_path()
    assert ledger.parent.name == "google-fotos" and not ledger.is_relative_to(neu.parent)
    assert set(json.loads(ledger.read_text(encoding="utf-8"))) == {"a", "b", "c"}


async def test_timeout_on_session_delete_after_import_still_reports_success(wired):
    fake, neu = wired
    await _connect()
    await routes.create_session()
    fake.media_items_set = True
    fake.timeout_on = {"DELETE /v1/sessions/sess-1"}
    result = await routes.import_session()
    assert result.downloaded == 3 and len(list(neu.iterdir())) == 3
    assert (await routes.status()).session_id is None


async def test_timeout_on_token_exchange_redirects_with_error(wired):
    fake, _ = wired
    start = await routes.auth_start()
    state = parse_qs(urlsplit(start.auth_url).query)["state"][0]
    fake.timeout_on = {"oauth2.googleapis.com"}
    response = await routes.auth_callback(code="code-1", state=state)
    assert response.status_code == 303 and response.headers["location"].endswith("gfotos=fehler")


def test_access_log_hides_callback_query():
    import logging

    from app.logging_setup import OAuthCallbackQueryFilter

    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("1.2.3.4:5", "GET", "/api/google-photos/auth/callback?state=s&code=geheim", "1.1", 303), None,
    )
    OAuthCallbackQueryFilter().filter(record)
    assert "geheim" not in record.getMessage() and "/auth/callback?<redacted>" in record.getMessage()
