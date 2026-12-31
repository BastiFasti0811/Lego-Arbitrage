"""Versandtarife: Paketmasse -> passende Klassen -> Empfehlung (#52).

Reine Rechenregeln ohne DB und Netz. Die Preistabelle selbst steht in
`app.services.shipping_tariffs` (Vorgabe) und in `app_settings` (bearbeitet).
"""

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from app.security.link_url import LinkUrl

# So viel Haftung haben die normalen Pakete aller vier Anbieter mindestens. Ist
# ein Artikel mehr wert, waere eine hoehere Forderung kaum erfuellbar; die App
# warnt dann, statt alle Tarife zu verwerfen.
STANDARD_LIABILITY_EUR = 500.0
CHEAPEST_OTHERS = 2  # Empfehlung: DHL plus die zwei guenstigsten anderen
# Umkarton um die Set-Schachtel: 2 cm Polster je Seite und Karton plus Fuellung.
PACKAGING_CM = 4.0
PACKAGING_KG = 0.4


class Carrier(StrEnum):
    DHL = "DHL"
    HERMES = "HERMES"
    DPD = "DPD"
    GLS = "GLS"


class Channel(StrEnum):
    """Wo das Label entsteht. Ueber Kleinanzeigen („Sicher bezahlen“) zahlt der
    Kaeufer den Versand, der Preis gehoert in den Anzeigentext, nicht in die Marge."""

    DIRECT = "DIRECT"  # beim Anbieter selbst
    KLEINANZEIGEN = "KLEINANZEIGEN"  # Versandlabel ueber Kleinanzeigen


class Delivery(StrEnum):
    HOME = "HOME"  # an die Haustuer
    SHOP = "SHOP"  # an Paketshop oder Packstation


def _not_blank(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("darf nicht leer sein")
    return value


_Positive = Annotated[float, Field(gt=0, le=1000, allow_inf_nan=False)]


class Tariff(BaseModel):
    """Eine Zeile der Preistabelle. Grenzen, die der Anbieter nicht nennt, bleiben leer."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    carrier: Carrier
    channel: Channel = Channel.DIRECT
    name: Annotated[str, Field(max_length=60), AfterValidator(_not_blank)]
    delivery: Delivery
    price_eur: _Positive
    max_weight_kg: _Positive
    max_length_cm: _Positive | None = None
    max_width_cm: _Positive | None = None
    max_height_cm: _Positive | None = None
    max_longest_plus_shortest_cm: _Positive | None = None
    max_girth_cm: _Positive | None = None  # laengste Seite + 2 x Breite + 2 x Hoehe
    tracked: bool
    liability_eur: Annotated[float, Field(ge=0, le=100_000, allow_inf_nan=False)]
    valid_from: date
    valid_to: date | None = None
    source_url: Annotated[LinkUrl, AfterValidator(_not_blank)]
    checked_on: date  # Stand: wann der Preis an der Quelle abgelesen wurde
    note: str | None = Field(default=None, max_length=300)

    @model_validator(mode="after")
    def _check(self):
        if self.valid_to is not None and self.valid_to < self.valid_from:
            raise ValueError("Gültig bis liegt vor Gültig ab")
        limits = (self.max_length_cm, self.max_longest_plus_shortest_cm, self.max_girth_cm)
        if all(limit is None for limit in limits):
            raise ValueError("Mindestens eine Maßgrenze ist nötig")
        return self

    def valid_on(self, day: date) -> bool:
        return self.valid_from <= day and (self.valid_to is None or day <= self.valid_to)

    def fits(self, parcel: "Parcel") -> bool:
        longest, middle, shortest = parcel.sides
        checks = (
            (parcel.weight_kg, self.max_weight_kg),
            (longest, self.max_length_cm),
            (middle, self.max_width_cm),
            (shortest, self.max_height_cm),
            (longest + shortest, self.max_longest_plus_shortest_cm),
            (longest + 2 * middle + 2 * shortest, self.max_girth_cm),
        )
        # Runden: 35.1 + 1.9 ist als float knapp ueber 37.
        return all(limit is None or round(value, 3) <= limit for value, limit in checks)


@dataclass(frozen=True)
class Parcel:
    """Aussenmasse und Gewicht des fertigen Pakets."""

    length_cm: float
    width_cm: float
    height_cm: float
    weight_kg: float

    @property
    def sides(self) -> tuple[float, float, float]:
        longest, middle, shortest = sorted((self.length_cm, self.width_cm, self.height_cm), reverse=True)
        return longest, middle, shortest


def packed(box: Parcel) -> Parcel:
    """Paket zu einer Set-Schachtel aus dem Katalog: Umkarton und Polster dazu."""
    return Parcel(
        length_cm=round(box.length_cm + PACKAGING_CM, 1),
        width_cm=round(box.width_cm + PACKAGING_CM, 1),
        height_cm=round(box.height_cm + PACKAGING_CM, 1),
        weight_kg=round(box.weight_kg + PACKAGING_KG, 3),
    )


_NUMBER = r"(\d+(?:[.,]\d+)?)"
_DIMENSIONS = re.compile(rf"{_NUMBER}\s*[x×]\s*{_NUMBER}\s*[x×]\s*{_NUMBER}\s*(?:cm)?", re.IGNORECASE)


def parse_dimensions(text: str | None) -> tuple[float, float, float] | None:
    """`lego_sets.box_dimensions`, Format „LxWxH cm“."""
    match = _DIMENSIONS.fullmatch((text or "").strip())
    if match is None:
        return None
    length, width, height = (float(group.replace(",", ".")) for group in match.groups())
    return (length, width, height) if min(length, width, height) > 0 else None


@dataclass(frozen=True)
class Comparison:
    options: list[Tariff]  # passend, guenstigste zuerst, nur Direktversand
    recommended: list[Tariff]  # DHL plus die zwei guenstigsten anderen, guenstigste zuerst
    unavailable: dict[Carrier, str] = field(default_factory=dict)  # Anbieter ohne passende Klasse, mit Grund
    # Der Artikel ist mehr wert als die Haftung jeder Empfehlung.
    liability_short: bool = False
    # Passende Klassen ueber Kleinanzeigen, guenstigste zuerst. Zahlt der Kaeufer,
    # deshalb weder in der Empfehlung noch in `cost`.
    kleinanzeigen: list[Tariff] = field(default_factory=list)
    # Fuer den Anzeigentext: die guenstigste davon mit Verfolgung und genug Haftung.
    kleinanzeigen_pick: Tariff | None = None

    @property
    def cost(self) -> float | None:
        """Versandpreis fuer die Preisregel: die guenstigste Empfehlung."""
        return self.recommended[0].price_eur if self.recommended else None


def _price_order(tariff: Tariff) -> tuple:
    return (tariff.price_eur, tariff.carrier, tariff.max_weight_kg, tariff.name)


def _without_dominated(tariffs: list[Tariff]) -> list[Tariff]:
    """Teurere Klassen desselben Anbieters weglassen, die nichts zusaetzlich bieten:
    zu einem 1-kg-Paket muss niemand den 31,5-kg-Tarif sehen."""
    kept: list[Tariff] = []
    for tariff in sorted(tariffs, key=_price_order):
        dominated = any(
            other.carrier == tariff.carrier
            and other.channel == tariff.channel
            and other.delivery == tariff.delivery
            and other.tracked >= tariff.tracked
            and other.liability_eur >= tariff.liability_eur
            for other in kept
        )
        if not dominated:
            kept.append(tariff)
    return kept


def compare(tariffs: Iterable[Tariff], parcel: Parcel, day: date, value_eur: float | None = None) -> Comparison:
    """Alle passenden Klassen und die Empfehlung fuer ein Paket.

    Empfohlen wird nur mit Zustellung an die Haustuer, Sendungsverfolgung und
    genug Haftung fuer den Artikelwert (hoechstens STANDARD_LIABILITY_EUR):
    ein verschwundenes Paeckchen kostet mehr als der Preisunterschied.
    """
    current = [tariff for tariff in tariffs if tariff.valid_on(day)]
    valid = [tariff for tariff in current if tariff.channel == Channel.DIRECT]
    options = _without_dominated([tariff for tariff in valid if tariff.fits(parcel)])
    kleinanzeigen = _without_dominated(
        [tariff for tariff in current if tariff.channel == Channel.KLEINANZEIGEN and tariff.fits(parcel)]
    )

    unavailable: dict[Carrier, str] = {}
    for carrier in Carrier:
        if any(tariff.carrier == carrier for tariff in options):
            continue
        known = any(tariff.carrier == carrier for tariff in valid)
        unavailable[carrier] = "Paket zu groß oder zu schwer" if known else f"kein gültiger Tarif am {day:%d.%m.%Y}"

    needed = min(value_eur or 0.0, STANDARD_LIABILITY_EUR)
    cheapest: dict[Carrier, Tariff] = {}
    for tariff in options:  # guenstigste zuerst, der erste Treffer je Anbieter zaehlt
        if tariff.delivery == Delivery.HOME and tariff.tracked and tariff.liability_eur >= needed:
            cheapest.setdefault(tariff.carrier, tariff)
    kleinanzeigen_pick = next(
        (tariff for tariff in kleinanzeigen if tariff.tracked and tariff.liability_eur >= needed), None
    )
    dhl = cheapest.pop(Carrier.DHL, None)
    recommended = list(cheapest.values())[:CHEAPEST_OTHERS]
    if dhl is not None:
        recommended.append(dhl)
    recommended.sort(key=_price_order)
    return Comparison(
        options=options,
        recommended=recommended,
        unavailable=unavailable,
        liability_short=bool(recommended)
        and value_eur is not None
        and all(tariff.liability_eur < value_eur for tariff in recommended),
        kleinanzeigen=kleinanzeigen,
        kleinanzeigen_pick=kleinanzeigen_pick,
    )


def check_table(tariffs: list[Tariff]) -> None:
    """Zwei gleichzeitig gueltige Preise fuer dieselbe Klasse sind ein Tippfehler."""
    seen: dict[tuple, list[Tariff]] = {}
    for tariff in tariffs:
        others = seen.setdefault((tariff.carrier, tariff.channel, tariff.name.casefold(), tariff.delivery), [])
        for other in others:
            if tariff.valid_from <= (other.valid_to or date.max) and other.valid_from <= (tariff.valid_to or date.max):
                raise ValueError(
                    f"{tariff.name}: zwei Zeilen gelten gleichzeitig, bitte „Gültig bis“ setzen"
                )
        others.append(tariff)
