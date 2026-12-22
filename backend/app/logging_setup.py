"""Logging-Vorgaben, die API, Celery-Worker und Beat gleichermassen laden.

httpx schreibt jeden Request auf INFO als `HTTP Request: POST <url> ...`.
python-telegram-bot und der Telegram-Test in den Settings rufen
`https://api.telegram.org/bot<TOKEN>/sendMessage` auf; der Token steht also im
Pfad und damit im Log, sobald der Root-Logger auf INFO steht. Genau das tut
`celery worker --loglevel=info`.

Das Level wird an den benannten Loggern gesetzt, nicht am Root: So bleibt es
bestehen, egal was Celery oder uvicorn spaeter am Root einstellen. Fehler
(WARNING und hoeher) kommen weiter durch.

Zusaetzlich schwaerzt `redact_text` jede Logzeile (#46), auf drei Wegen:
1. die Werte aller Felder in config.SECRET_FIELDS, egal in welchem Text,
2. Token-Formate (Telegram, eBay), auch wenn der Wert nicht konfiguriert ist,
3. was hinter einem Secret-Namen steht (`..._token=x`, `"password": "x"`,
   `Cookie: x`, `Authorization: x`, `://user:x@host`).
"""

from __future__ import annotations

import logging
import re

import structlog

from app.config import SECRET_FIELDS, settings

# httpcore loggt auf DEBUG Verbindungs- und Request-Details. Wer den Root auf
# DEBUG dreht, bekommt sie trotzdem nicht: Die Kinder-Logger erben WARNING.
QUIETED_LOGGERS = ("httpx", "httpcore")


# Bot-Token: <bot-id>:<35 Zeichen>. python-telegram-bot schreibt ihn bei 401
# woertlich in die Fehlermeldung ("The token `123:ABC` was rejected"), und die
# landet ueber `error=str(e)` im structlog-Event. Gesehen am 23.10.2026 im
# API-Log nach dem Deploy von PR #50.
# Kein \\b davor: in `.../bot<TOKEN>/getUpdates` haengt der Token direkt an
# "bot" (Wortzeichen an Wortzeichen). Nur eine fuehrende Ziffer schliesst aus.
_BOT_TOKEN = re.compile(r"(?<![0-9])\d{5,}:[A-Za-z0-9_-]{30,}")
REDACTED = "<telegram-token>"
# eBay-OAuth-Tokens (Access und Refresh) beginnen mit "v^1.1#". Sie werden nie
# absichtlich geloggt; das hier faengt sie ab, falls ein Fehlertext sie enthaelt.
_EBAY_TOKEN = re.compile(r"v\^1\.1#[^\s\"',]+")
EBAY_REDACTED = "<ebay-token>"
SECRET_REDACTED = "<redacted>"
# Kuerzere Werte wuerden normale Woerter in den Logs treffen; fuer sie bleibt
# die Schwaerzung ueber den Namen.
MIN_SECRET_LENGTH = 8
_PLAIN = (int, float, bool, type(None))

_SECRET_NAMES = r"(?:password|passwd|secret|token|api[-_]?key|cookie(?:_header)?)"
# (?!<): schon geschwaerzt. true/false/none: Angaben wie `is_secret=True`.
_SECRET_VALUE = r"""(?!<|(?:true|false|none|null)\b)(?:"[^"\r\n]*"|'[^'\r\n]*'|[^\s,;&)}\]]+)"""
_NAMED_SECRETS = (
    # token=x, TELEGRAM_BOT_TOKEN='x', {"password": "x"}
    re.compile(rf"""({_SECRET_NAMES}(?:["']?\s?=\s?|["']\s?:\s?)){_SECRET_VALUE}""", re.IGNORECASE),
    # bot_token: x. Nur mit Unterstrich, sonst trifft es Saetze ("Token: fehlt").
    re.compile(rf"(_{_SECRET_NAMES}\s?:\s?){_SECRET_VALUE}", re.IGNORECASE),
    # Header; ein Cookie enthaelt Leerzeichen und Semikolons, deshalb bis Zeilenende.
    re.compile(r"""(\b(?:set-)?cookie["']?\s?:\s?["']?)(?!<)[^\s"'][^\r\n]*""", re.IGNORECASE),
    re.compile(r"""(\bauthorization["']?\s?[:=]\s?["']?)(?!<)[^\s"'][^"'\r\n]*""", re.IGNORECASE),
    # Passwort in Verbindungs-URLs (DATABASE_URL, PROXY_URL).
    re.compile(r"(://[^/\s:@]{0,100}:)(?!<)[^@\s/]{1,200}(?=@)"),
)
_SECRET_KEY = re.compile(rf"(?:^|[_-])(?:{_SECRET_NAMES}|authorization)$", re.IGNORECASE)


def _collect_secret_values() -> tuple[str, ...]:
    values: set[str] = set()
    for field in SECRET_FIELDS:
        value = (getattr(settings, field) or "").strip()
        if field.endswith("_cookie_header"):
            # Auch einzelne Cookies: Fehlertexte nennen selten den ganzen Header.
            values.update(part.partition("=")[2].strip() for part in value.split(";"))
        values.add(value)
    # Laengste zuerst, damit ein Teilwert nicht den Rest des ganzen stehen laesst.
    return tuple(sorted((v for v in values if len(v) >= MIN_SECRET_LENGTH), key=len, reverse=True))


_secret_values = _collect_secret_values()


def redact_text(text: str) -> str:
    for value in _secret_values:
        if value in text:
            text = text.replace(value, SECRET_REDACTED)
    if ":" in text:
        text = _BOT_TOKEN.sub(REDACTED, text)
    if "v^1.1#" in text:
        text = _EBAY_TOKEN.sub(EBAY_REDACTED, text)
    for pattern in _NAMED_SECRETS:
        text = pattern.sub(rf"\g<1>{SECRET_REDACTED}", text)
    return text


def _redact_value(value):
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, _PLAIN):
        return value
    # Exceptions, dicts, Listen: als Text pruefen; nur wenn ein Token drin
    # steht, wird der Wert durch seinen geschwaerzten Text ersetzt.
    text = str(value)
    redacted = redact_text(text)
    return value if redacted == text else redacted


def redact_secrets(_logger, _method, event_dict: dict) -> dict:
    """structlog-Prozessor: Secrets in allen Werten schwaerzen."""
    for key, value in event_dict.items():
        redacted = _redact_value(value)
        if redacted and not isinstance(value, _PLAIN) and _SECRET_KEY.search(str(key)):
            redacted = SECRET_REDACTED
        event_dict[key] = redacted
    return event_dict


def _install_token_redaction() -> None:
    processors = list(structlog.get_config()["processors"])
    if redact_secrets in processors:
        return
    # Vor dem Renderer: Tracebacks (exc_info, logger.exception) erst zu Text
    # machen, damit auch die Exception-Meldung geschwaerzt wird.
    at = max(len(processors) - 1, 0)
    head = [] if structlog.processors.format_exc_info in processors else [structlog.processors.format_exc_info]
    processors[at:at] = [*head, redact_secrets]
    structlog.configure(processors=processors)


def _install_stdlib_redaction() -> None:
    """Auch Records der stdlib-Logger (PTB, httpx, uvicorn, Celery)."""
    current = logging.getLogRecordFactory()
    if getattr(current, "_redacts_tokens", False):
        return

    def factory(*args, **kwargs):
        record = current(*args, **kwargs)
        if record.exc_info and record.exc_info[0] is not None:
            # Formatter uebernehmen einen gesetzten exc_text, statt den
            # Traceback (mit der Exception-Meldung) selbst zu bauen.
            trace = logging.Formatter().formatException(record.exc_info)
            redacted_trace = redact_text(trace)
            if redacted_trace != trace:
                record.exc_text = redacted_trace
        if isinstance(record.args, tuple):
            # Einzeln: uvicorn.access zerlegt record.args und braucht alle fuenf.
            record.args = tuple(redact_text(a) if isinstance(a, str) else a for a in record.args)
        if record.name == "uvicorn.access":
            # Nicht noch die fertige Zeile: bei `?token=` griffe das Muster ueber
            # die Argumentgrenze, args waere leer und der AccessFormatter wuerfe.
            return record
        try:
            message = record.getMessage()
        except Exception:
            return record
        redacted = redact_text(message)
        if redacted != message:
            record.msg, record.args = redacted, ()
        return record

    factory._redacts_tokens = True
    logging.setLogRecordFactory(factory)


def quiet_http_client_loggers() -> None:
    for name in QUIETED_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    _install_token_redaction()
    _install_stdlib_redaction()


class OAuthCallbackQueryFilter(logging.Filter):
    """Schwaerzt die Query des Google-Fotos-Callbacks (#42) im uvicorn-Access-Log.

    Dort stehen `code` und `state`. Der Code gilt einmal und ist ohne
    Client-Secret wertlos, gehoert aber trotzdem nicht ins Log."""

    PATH = "/google-photos/auth/callback?"

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if isinstance(args, tuple) and len(args) >= 3 and isinstance(args[2], str) and self.PATH in args[2]:
            path = args[2].split("?", 1)[0] + "?<redacted>"
            record.args = (*args[:2], path, *args[3:])
        return True


def redact_access_log() -> None:
    access = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, OAuthCallbackQueryFilter) for f in access.filters):
        access.addFilter(OAuthCallbackQueryFilter())
