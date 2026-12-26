"""Verkaufsmodus privat/gewerblich (#51): Gebuehren, Textbaustein und Kennzeichnung.

Welcher Modus gilt, entscheidet Sebastian mit dem Steuerberater. Hier steht nur,
was die App je Modus rechnet und schreibt, keine Rechtsberatung: Der private Satz
ist der aus den bisherigen Anzeigen, gewerbliche Rechtstexte sind Platzhalter.
Quellen und Luecken: docs/verkaufsmodus.md.
"""

import re
from dataclasses import dataclass
from datetime import date
from enum import StrEnum

from app.models.listing import ListingPlatform

SETTING_SALES_MODE = "sales_mode"


class SalesMode(StrEnum):
    PRIVATE = "private"
    COMMERCIAL = "commercial"


# ── Gebuehren ───────────────────────────────────────────────────────


@dataclass(frozen=True)
class PlatformFee:
    """Verkaufsgebuehr einer Plattform: `rate` bis `limit`, darueber `rate_above`, plus `fixed`."""

    summary: str
    source: str
    read_on: date
    rate: float = 0.0
    fixed: float = 0.0
    limit: float | None = None
    rate_above: float = 0.0
    not_included: str | None = None  # was die Untergrenze nicht abdeckt

    def price_covering(self, costs: float) -> float:
        """Verkaufspreis, von dem nach Gebuehren genau `costs` uebrig bleibt."""
        price = (costs + self.fixed) / (1 - self.rate)
        if self.limit is not None and price > self.limit:
            price = (costs + self.fixed + self.limit * (self.rate - self.rate_above)) / (1 - self.rate_above)
        return price


_READ_ON = date(2026, 12, 26)
_KA_SOURCE = "https://themen.kleinanzeigen.de/gebuehren-kleinanzeigen-gewerbliche-nutzer/"

FEES: dict[tuple[SalesMode, str], PlatformFee] = {
    (SalesMode.PRIVATE, ListingPlatform.EBAY.value): PlatformFee(
        summary="kostenlos beim Verkauf innerhalb Deutschlands",
        source="https://www.ebay.de/help/selling/fees-credits-invoices/gebuhren-fur-private-verkaufer?id=4822",
        read_on=_READ_ON,
        not_included="Extras, Werbung, selbst organisierter Auslandsversand (5 %), ab 321 Angeboten im Monat je 0,50 €",
    ),
    (SalesMode.PRIVATE, ListingPlatform.KLEINANZEIGEN.value): PlatformFee(
        summary="grundsätzlich kostenlos",
        source=_KA_SOURCE,
        read_on=_READ_ON,
        not_included="Anzeigen über dem Freikontingent, Hochschieben und andere Extras",
    ),
    (SalesMode.COMMERCIAL, ListingPlatform.EBAY.value): PlatformFee(
        summary="Spielzeug: 12 % bis 990 €, darüber 3 %, plus 0,45 € je Bestellung",
        source="https://www.ebay.de/help/selling/fees-credits-invoices/gebuhren-fur-gewerbliche-verkaufer?id=4809",
        read_on=_READ_ON,
        rate=0.12,
        fixed=0.45,  # bis 10 € Bestellwert nur 0,35 €; die Untergrenze rechnet vorsichtig
        limit=990.0,
        rate_above=0.03,
        not_included="Mehrwertsteuer auf die Gebühren, Shop-Abo, Aufschlag bei schlechtem Servicestatus",
    ),
    (SalesMode.COMMERCIAL, ListingPlatform.KLEINANZEIGEN.value): PlatformFee(
        summary="Waren: 2 Anzeigen in 30 Tagen frei, danach 3,49 bis 4,49 € je Anzeige; gerechnet wird mit 4,49 €",
        source=_KA_SOURCE,
        read_on=_READ_ON,
        fixed=4.49,
        not_included="Verlängerung nach 30 Tagen (kostet erneut) und PRO-Paket (ab 39 € im Monat zzgl. MwSt.)",
    ),
}


# ── Text und Kennzeichnung ──────────────────────────────────────────

# Wortlaut aus Sebastians bisherigen Entwuerfen, nicht vom Agenten formuliert.
PRIVATE_NOTE = "Privatverkauf, keine Garantie/Rücknahme."
COMMERCIAL_LABEL = "Gewerblicher Anbieter"
_PLACEHOLDER = "[PLATZHALTER"
COMMERCIAL_NOTE = (
    f"{COMMERCIAL_LABEL}\n"
    f"{_PLACEHOLDER} Widerrufsbelehrung: geprüften Text einsetzen]\n"
    f"{_PLACEHOLDER} Impressum: geprüfte Angaben einsetzen]"
)
NOTES = {SalesMode.PRIVATE: PRIVATE_NOTE, SalesMode.COMMERCIAL: COMMERCIAL_NOTE}

_WARRANTY = r"(?:garantie|gew(?:ä|ae)hrleistung|r(?:ü|ue)cknahme)"
# Ein Satz, der beides nennt, in beliebiger Reihenfolge.
_HAS_PRIVATE_NOTE = re.compile(rf"(?=[^.\n]*privatverkauf)(?=[^.\n]*{_WARRANTY})", re.IGNORECASE)
# Was der Wechsel auf gewerblich entfernt: nur Saetze, die damit anfangen ("Privatverkauf, daher
# keine Garantie …", "Keine Ruecknahme, da Privatverkauf"). Steckt der Hinweis mitten in einem
# anderen Satz, bleibt der Text ganz und `text_problem` sperrt ihn.
_PRIVATE_SENTENCE = re.compile(
    rf"(?<![^.\n])[ \t]*(?=(?:privatverkauf|keine?)\b)(?=[^.\n]*privatverkauf)(?=[^.\n]*{_WARRANTY})[^.\n]+\.?",
    re.IGNORECASE,
)
# Was in einer gewerblichen Anzeige nicht stehen bleiben darf, auch ausserhalb des Satzes.
_PRIVATE_HINT = re.compile(rf"privat(?:verk(?:auf|äufer)|anbieter|person)|(?:keine?|ohne)\s+{_WARRANTY}", re.IGNORECASE)
_COMMERCIAL_LINE = re.compile(rf"^{COMMERCIAL_LABEL}\b", re.MULTILINE)


def _is_commercial(body: str | None) -> bool:
    return bool(_COMMERCIAL_LINE.search(body or ""))


def with_sales_note(body: str | None, mode: SalesMode) -> str | None:
    """Anzeigentext mit dem Baustein des Modus. Mehrfach anwendbar.

    Hat jemand die gewerblichen Platzhalter schon ersetzt, bleibt der Text beim
    Wechsel auf privat unveraendert: Die App loescht keinen von Hand eingesetzten
    Rechtstext. `text_problem` meldet ihn dann vor dem Einstellen."""
    if not body or not body.strip():
        return body
    if mode is SalesMode.COMMERCIAL:
        text = re.sub(r"^[ \t]+", "", _PRIVATE_SENTENCE.sub("", body), flags=re.MULTILINE)
        if _is_commercial(text):
            return text
    else:
        text = body.replace(COMMERCIAL_NOTE, "")
        if _is_commercial(text) or _HAS_PRIVATE_NOTE.search(text):
            return text
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return f"{text}\n\n{NOTES[mode]}" if text else NOTES[mode]


def split_sales_note(body: str) -> tuple[str, str]:
    """Text und der angehaengte Baustein samt Leerzeile (leer, wenn er nicht am Ende steht)."""
    for note in NOTES.values():
        if body.endswith(f"\n\n{note}"):
            cut = len(body) - len(note) - 2
            return body[:cut], body[cut:]
    return body, ""


def text_problem(body: str | None, mode: SalesMode) -> str | None:
    """Warum dieser Text im Modus nicht online gehen darf, sonst None."""
    text = body or ""
    if _PLACEHOLDER in text:
        return "Im Text stehen noch Platzhalter für Widerrufsbelehrung und Impressum — erst geprüfte Texte einsetzen"
    if mode is SalesMode.PRIVATE:
        if _is_commercial(text):
            return "Der Text ist als gewerblich gekennzeichnet, der Verkaufsmodus steht auf privat — Text anpassen"
        return None
    if not _is_commercial(text):
        return f"Im Verkaufsmodus gewerblich fehlt die Zeile „{COMMERCIAL_LABEL}“ — „Inserat vorbereiten“ ergänzt sie"
    if _PRIVATE_HINT.search(text):
        return "Der Text spricht noch von Privatverkauf oder schließt Garantie/Rücknahme aus — Text anpassen"
    return None
