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
# Ein Satz, der beides nennt, in beliebiger Reihenfolge. Nur am Satzanfang suchen: sonst liefe der
# Vergleich an jeder Stelle erneut bis zum Satzende.
_HAS_PRIVATE_NOTE = re.compile(rf"(?<![^.\n])(?=[^.\n]*privatverkauf)(?=[^.\n]*{_WARRANTY})", re.IGNORECASE)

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
    r"(?:garantie(?!karte|schein)|gew(?:ä|ae)hrl(?:eistung|\b)|(?:sach)?m(?:ä|ae)ngelhaftung"
    r"|r(?:ü|ue)cknahme|r(?:ü|ue)ckgabe|umtausch)"
)
# Bis zum Satzende. Ein Punkt ohne Leerzeichen danach und ein Einschub in Kommas zaehlen zum Satz.
_GAP_STEP = r"(?:[^.,;!?\n]|\.(?!\s)|,[^.,;!?\n]*,)"
_GAP = rf"{_GAP_STEP}{{0,60}}?"
# "Garantie inkl. Versand ins Ausland ausgeschlossen" schliesst den Versand aus, nicht die Garantie.
# Bewusst eng: Mit Verb ("ist ausgeschlossen"), ohne Zielort ("Versand nach Zahlungseingang") oder mit
# anderem Zusatz ("inkl. Versandkosten") bleibt es gesperrt. Ein fehlendes Land sperrt nur.
_ABROAD = (
    r"(?:(?:\w+-)?ausland|(?:ö|oe)sterreich|frankreich|italien|spanien|polen|belgien|d(?:ä|ae)nemark|(?:ü|ue)bersee)"
)
# Eine Liste fuer die Ausnahme und fuer den Umbruch in `_unwrapped`.
_VERB = (
    r"\b(?:ist|sind|sei|seien|war|waren|wird|werden|wurde|wurden|worden|bleibt|bleiben|gilt|gelten"
    r"|hab|habe|haben|habt|hat|hatte|hatten)\b"
)
# "entfällt" schliesst selbst aus und hebt die Ausnahme deshalb auch ohne anderes Verb auf (#100).
_DROPPED = r"entf(?:ä|ae)llt|entfallen"
_DELIVERY = (
    rf"\b(?:inkl|einschl|zzgl)\.?\s*(?:versand\s+(?:ins|nach)\s+{_ABROAD}|auslandsversand|selbstabholung)\b"
    rf"(?![^.,;!?\n]{{0,60}}(?:{_VERB}|\b(?:{_DROPPED})\b))"
)
_EXCLUDED = rf"(?<!nicht )\b(?:ausgeschlossen|ausgenommen|{_DROPPED})\b"
_REFUSED = r"\bnicht\s+(?:m(?:ö|oe)glich|gew(?:ä|ae)hrt|(?:ü|ue)bernommen|gegeben|angeboten)\b"
_GAP_TO_EXCLUSION = rf"(?:(?!{_DELIVERY}){_GAP_STEP}){{0,60}}?"
# Woerter, nach denen der Satz weitergeht, in jeder Schreibweise ("Gesetzliche", "ODER").
_LINK = (
    r"(?:\w+(?:lich|ig)e[mnrs]?|(?:jed|weiter|ander|solch|irgendein|irgendwelch)e[mnrs]?"
    r"|d(?:er|ie|as|es|em|en)|vo[nm]|und|oder|sowie)"
)
# Zwischen "keine" und dem Wort stehen nur solche und kleingeschriebene Woerter. Ein beliebiges
# grossgeschriebenes ist meist ein Hauptwort: "Ohne Versandkosten Rückgabe möglich" ist kein Ausschluss.
_FILLER = (
    rf"(?:(?:(?-i:(?!(?:inkl|zzgl)\b)[a-zäöüß]+)|{_LINK})\s+|(?:haftung|anspruch|art)\s*[\s,/]\s*){{0,3}}"
)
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
            rf"{_EXCLUDABLE}{_GAP_TO_EXCLUSION}{_EXCLUDED}",
            rf"{_EXCLUDABLE}{_GAP_TO_EXCLUSION}{_REFUSED}",
            # Mit Verb im Satz zaehlt der Lieferzusatz nicht, ob das Verb vor oder hinter ihm steht (#97).
            rf"{_EXCLUDABLE}{_GAP}{_VERB}{_GAP}(?:{_EXCLUDED}|{_REFUSED})",
            rf"{_VERB}{_GAP}{_EXCLUDABLE}{_GAP}(?:{_EXCLUDED}|{_REFUSED})",
            rf"\bschlie(?:ß|ss)e\w*\b{_GAP}{_EXCLUDABLE}{_GAP}\baus\b",
            rf"{_EXCLUDABLE}{_GAP}\bschlie(?:ß|ss)e\w*\b{_GAP}\baus\b",
        )
    ),
    re.IGNORECASE,
)
# Abkuerzungen, mit denen kein Satz endet. "usw." kann einen beenden, dann geht es gross weiter.
_ABBREVIATION = (
    r"\b((?:jegl|gesetzl|ges|gew(?:ä|ae)hrl|s(?:ä|ae)mtl|vertragl|freiw|evtl|ggf|bzw|inkl|einschl|zzgl|ca|gem|lt"
    r"|nr|abs|[^\W\d_])|(?:usw|etc)(?=\.\s+(?-i:[a-zäöüß])))\.(?=\s|\Z)"
)
_ABBREVIATION_DOT = re.compile(_ABBREVIATION, re.IGNORECASE)
_STARTS_WITH_VERB = re.compile(rf"{_VERB}\s", re.IGNORECASE)
_OPEN_END = re.compile(rf"(?:\b(?:{_LINK}|ist|sind)|{_ABBREVIATION})\Z", re.IGNORECASE)
_COMMERCIAL_LINE = re.compile(rf"^{COMMERCIAL_LABEL}\b", re.MULTILINE)


def _is_commercial(body: str | None) -> bool:
    return bool(_COMMERCIAL_LINE.search(body or ""))


def _unwrapped(text: str) -> str:
    """Text zum Pruefen: umbrochene Saetze wieder in einer Zeile, Abkuerzungen ohne Punkt.

    Ein Umbruch trennt nur dann keinen Satz, wenn die Zeile davor offen endet ("jeglicher") oder
    die naechste klein weitergeht. Wer alles klein schreibt, beginnt auch neue Saetze klein; dort
    zaehlt nur ein Verb aus `_VERB`. Manche davon koennen auch einen Satz beginnen ("Habe ..."):
    Dann wird zu viel verbunden, was eher sperrt als freigibt."""
    lines: list[str] = []
    previous, capitalized = "", False
    for line in map(str.strip, text.splitlines()):
        continues = bool(_STARTS_WITH_VERB.match(line)) or (capitalized and line[:1].islower())
        if previous and line and (continues or _OPEN_END.search(previous)):
            lines[-1] += f" {line}"
        else:
            lines.append(line)
            capitalized = False
        # Auch eine angehaengte Zeile zaehlt: Sonst bliebe nach "Habe ..." die naechste Zeile getrennt.
        capitalized = capitalized or next((char for char in line if char.isalpha()), "").isupper()
        previous = line
    return _ABBREVIATION_DOT.sub(r"\1", "\n".join(lines))


def _has_private_hint(text: str) -> bool:
    return bool(_PRIVATE_HINT.search(_unwrapped(text)))


def _without_private_sentence(body: str) -> str:
    """Text ohne den privaten Satz, oder unveraendert, wenn danach noch ein Hinweis uebrig waere.

    Dann laesst sich der Text nicht sicher umstellen: Er bleibt ganz, und `text_problem` sperrt ihn."""
    text = _PRIVATE_SENTENCE.sub(lambda match: match["gap"] if match["more"] is not None else "", body)
    return body if _has_private_hint(text) else text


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
    if _has_private_hint(text):
        return "Der Text spricht noch von Privatverkauf oder schließt Garantie/Rücknahme aus — Text anpassen"
    return None
