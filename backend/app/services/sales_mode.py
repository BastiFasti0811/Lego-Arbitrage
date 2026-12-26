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

# Was der Wechsel auf gewerblich entfernt: nur ein vollstaendig bekannter Satz am Anfang eines
# Absatzes. Ein Punkt allein beweist kein Satzende ("z.B.", "6.19 €"), deshalb wird nicht bis zum
# naechsten Punkt geschnitten. Ein Satz mit "Gewaehrleistung" gilt nicht als bekannt: PRIVATE_NOTE
# nennt sie nicht, beim Weg zurueck ginge sie verloren.
_NOTE_WORD = r"(?:garantie|r(?:ü|ue)cknahme)"
_NO_WARRANTY = (
    rf"(?:keine|ohne)[ \t]+{_NOTE_WORD}"
    rf"(?:(?:[ \t]*[/,][ \t]*|[ \t]+(?:und|oder|sowie)[ \t]+)(?:(?:keine|ohne)[ \t]+)?{_NOTE_WORD})*"
)
_PRIVATE_SENTENCE = re.compile(
    r"(?P<gap>\A|\n[ \t\r]*\n)[ \t]*"
    rf"(?:privatverkauf(?:[ \t]*[,:–-])?[ \t]+(?:(?:daher|deshalb|also)[ \t]+)?{_NO_WARRANTY}"
    rf"|{_NO_WARRANTY},?[ \t]+(?:(?:da|weil|wegen)[ \t]+)?privatverkauf)"
    r"(?:[.!](?=\s|\Z)|(?=[ \t]*(?:\n[ \t\r]*\n|\Z)))"
    r"(?P<more>[ \t]*\n?[ \t]*(?=\S))?",
    re.IGNORECASE,
)

# Was in einer gewerblichen Anzeige nicht stehen bleiben darf. Eine Wortliste, keine Rechtspruefung:
# Sie erkennt gaengige Formulierungen, nicht jede.
_EXCLUDABLE = (
    r"(?:garantie(?!karte|schein)|gew(?:ä|ae)hrleistung|(?:sach)?m(?:ä|ae)ngelhaftung"
    r"|r(?:ü|ue)cknahme|r(?:ü|ue)ckgabe|umtausch)"
)
# Bis zum Satzende. Ein Punkt ohne Leerzeichen danach und ein Einschub in Kommas zaehlen zum Satz.
_GAP = r"(?:[^.,;!?\n]|\.(?!\s)|,[^.,;!?\n]*,){0,60}?"
# Zwischen "keine" und dem Wort stehen nur kleingeschriebene Woerter ("gesetzliche", "Haftung und"),
# sonst schluege "Keine Raucherwohnung, Rücknahme möglich" an.
_FILLER = r"(?:(?-i:[a-zäöüß]+)\s+|(?:haftung|anspruch|art)\s*[\s,/]\s*){0,3}"
_PRIVATE_HINT = re.compile(
    "|".join(
        (
            r"\bprivat(?:e[rnms]?\s+)?(?:verk(?:auf|äuf|aeuf)|anbieter|person)",
            r"\bverk(?:auf|äuf|aeuf)\w*\s+(?:(?:erfolgt|ist|nur|rein)\s+){0,2}(?:(?:von|aus|als)\s+)?privat(?:er\s+hand)?\b",
            r"\bvon\s+privat\s+an\b",
            rf"\b(?:kein\w*|ohne|weder)\s+{_FILLER}{_EXCLUDABLE}",
            rf"\bausschlu(?:ss|ß){_GAP}{_EXCLUDABLE}",
            rf"\bausgeschlossen\s*(?:ist|sind|:){_GAP}{_EXCLUDABLE}",
            rf"{_EXCLUDABLE}s?ausschlu(?:ss|ß)",
            rf"{_EXCLUDABLE}{_GAP}(?<!nicht )\b(?:ausgeschlossen|ausgenommen|entf(?:ä|ae)llt|entfallen)\b",
            rf"{_EXCLUDABLE}{_GAP}\bnicht\s+(?:m(?:ö|oe)glich|gew(?:ä|ae)hrt|(?:ü|ue)bernommen|gegeben|angeboten)\b",
            rf"\bschlie(?:ß|ss)e\w*\b{_GAP}{_EXCLUDABLE}{_GAP}\baus\b",
            rf"{_EXCLUDABLE}{_GAP}\bschlie(?:ß|ss)e\w*\b{_GAP}\baus\b",
        )
    ),
    re.IGNORECASE,
)
_COMMERCIAL_LINE = re.compile(rf"^{COMMERCIAL_LABEL}\b", re.MULTILINE)


def _is_commercial(body: str | None) -> bool:
    return bool(_COMMERCIAL_LINE.search(body or ""))


def _without_private_sentence(body: str) -> str:
    """Text ohne den privaten Satz, oder unveraendert, wenn danach noch ein Hinweis uebrig waere.

    Dann laesst sich der Text nicht sicher umstellen: Er bleibt ganz, und `text_problem` sperrt ihn."""
    text = _PRIVATE_SENTENCE.sub(lambda match: match["gap"] if match["more"] is not None else "", body)
    return body if _PRIVATE_HINT.search(text) else text


def with_sales_note(body: str | None, mode: SalesMode) -> str | None:
    """Anzeigentext mit dem Baustein des Modus. Mehrfach anwendbar.

    Hat jemand die gewerblichen Platzhalter schon ersetzt, bleibt der Text beim
    Wechsel auf privat unveraendert: Die App loescht keinen von Hand eingesetzten
    Rechtstext. `text_problem` meldet ihn dann vor dem Einstellen."""
    if not body or not body.strip():
        return body
    if mode is SalesMode.COMMERCIAL:
        text = _without_private_sentence(body)
        complete = _is_commercial(text)
    else:
        text = body.replace(f"\n\n{COMMERCIAL_NOTE}", "").replace(COMMERCIAL_NOTE, "")
        complete = _is_commercial(text) or bool(_HAS_PRIVATE_NOTE.search(text))
    if text != body:
        text = text.strip("\n")
    if complete:
        return text
    text = text.rstrip()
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
