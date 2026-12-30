"""Preistabelle DHL, Hermes, DPD, GLS (#52) und Kleinanzeigen-Versand (#38).

Alle Preise am 25.12.2026 von den Anbieterseiten abgelesen: Inland, Privatkunde,
online bezahlt, Abgabe im Shop (keine Abholung, Ausnahme: Hermes XL). Einzelheiten und Annahmen:
docs/versand.md. Geaendert wird die Tabelle in der App unter „Versand“, ohne
Deploy; der bearbeitete Stand liegt als JSON in `app_settings` und ersetzt die
Vorgabe hier vollstaendig.
"""

import json
from datetime import date

import structlog
from pydantic import TypeAdapter, ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.shipping import Carrier, Channel, Delivery, Tariff
from app.models.settings import AppSetting

logger = structlog.get_logger()

SETTING_KEY = "shipping_tariffs"
CHECKED_ON = date(2026, 12, 25)

DHL_URL = "https://www.dhl.de/de/privatkunden/pakete-versenden/deutschlandweit-versenden/preise-national.html"
DHL_2027_URL = "https://www.deutschepost.de/de/a/aenderungen2027.html"
HERMES_URL = "https://www.myhermes.de/preise/paeckchen-paket/"
DPD_URL = "https://www.dpd.com/de/de/versenden/preise/"
GLS_URL = "https://www.gls-pakete.de/privat-versenden/preisuebersicht"
KLEINANZEIGEN_URL = (
    "https://hilfe.kleinanzeigen.de/hc/de/articles/"
    "17212925050780-Wie-viel-kostet-die-Lieferung-und-was-sind-die-Lieferzeiten-bei-Sicher-bezahlen"
)
KLEINANZEIGEN_CHECKED_ON = date(2026, 12, 30)

_START_UNKNOWN = "Die Anbieterseite nennt keinen Gültigkeitsbeginn; eingetragen ist der Abruftag."
_BNETZA = "Laut Deutscher Post vorbehaltlich der Genehmigung durch die Bundesnetzagentur."
_PACKSTATION = f"Adressiert an Packstation, 20 Cent Rabatt. {_BNETZA}"

_SMALL = {"max_length_cm": 35, "max_width_cm": 25, "max_height_cm": 10}
_SMALL_2027 = {"max_length_cm": 35, "max_width_cm": 25, "max_height_cm": 5}
_MEDIUM = {"max_length_cm": 60, "max_width_cm": 30, "max_height_cm": 15}
_LARGE = {"max_length_cm": 120, "max_width_cm": 60, "max_height_cm": 60, "max_girth_cm": 300}
# Fuer 31,5 kg steht die Gurtmass-Fussnote nicht auf der Seite.
_HEAVY = {"max_length_cm": 120, "max_width_cm": 60, "max_height_cm": 60}


def _dhl_2026(name: str, price: float, weight: float, size: dict, *, parcel: bool = True) -> Tariff:
    return Tariff(
        carrier=Carrier.DHL, name=name, delivery=Delivery.HOME, price_eur=price, max_weight_kg=weight, **size,
        tracked=parcel, liability_eur=500 if parcel else 0,
        valid_from=date(2025, 7, 1), valid_to=date(2026, 12, 31), source_url=DHL_URL, checked_on=CHECKED_ON,
    )


def _dhl_2027(
    name: str, price: float, weight: float, size: dict, *, liability: float = 500, delivery: Delivery = Delivery.HOME
) -> Tariff:
    return Tariff(
        carrier=Carrier.DHL, name=name, delivery=delivery, price_eur=price, max_weight_kg=weight, **size,
        tracked=True, liability_eur=liability,
        valid_from=date(2027, 1, 1), source_url=DHL_2027_URL, checked_on=CHECKED_ON,
        note=_PACKSTATION if delivery == Delivery.SHOP else _BNETZA,
    )


def _hermes(name: str, delivery: Delivery, price: float, size_sum: float, *, liability: float = 500,
            weight: float = 25, note: str | None = None) -> Tariff:
    return Tariff(
        carrier=Carrier.HERMES, name=name, delivery=delivery, price_eur=price, max_weight_kg=weight,
        max_longest_plus_shortest_cm=size_sum, tracked=True, liability_eur=liability,
        valid_from=date(2026, 3, 2), source_url=HERMES_URL, checked_on=CHECKED_ON, note=note,
    )


def _dpd(name: str, delivery: Delivery, price: float, size_sum: float | None) -> Tariff:
    # Fussnoten 1 und 2 der Preisseite: Abgabe im Paketshop hoechstens 20 kg, 100 cm, Gurtmass 250 cm.
    return Tariff(
        carrier=Carrier.DPD, name=name, delivery=delivery, price_eur=price, max_weight_kg=20, max_length_cm=100,
        max_girth_cm=250, max_longest_plus_shortest_cm=size_sum, tracked=True, liability_eur=520,
        valid_from=CHECKED_ON, source_url=DPD_URL, checked_on=CHECKED_ON,
        note=f"Haftung 520 € laut my.dpd.de. {_START_UNKNOWN}",
    )


def _gls(name: str, delivery: Delivery, price: float, size_sum: float | None) -> Tariff:
    return Tariff(
        carrier=Carrier.GLS, name=name, delivery=delivery, price_eur=price, max_weight_kg=40, max_length_cm=200,
        max_width_cm=80, max_height_cm=60, max_girth_cm=300, max_longest_plus_shortest_cm=size_sum,
        tracked=True, liability_eur=750, valid_from=CHECKED_ON, source_url=GLS_URL, checked_on=CHECKED_ON,
        note=f"Haftung 750 € laut GLS-Versandleitfaden für Privatversender (Stand 01/2025). {_START_UNKNOWN}",
    )


_KA_NOTE = (
    "Label über Kleinanzeigen („Sicher bezahlen“), Versand zahlt der Käufer. Haftung wie beim Direktversand "
    f"angenommen, die Hilfe-Seite nennt sie nicht. {_START_UNKNOWN}"
)


def _ka_dhl(name: str, price: float, weight: float, size: dict) -> Tariff:
    return Tariff(
        carrier=Carrier.DHL, channel=Channel.KLEINANZEIGEN, name=name, delivery=Delivery.HOME, price_eur=price,
        max_weight_kg=weight, **size, tracked=True, liability_eur=500, valid_from=KLEINANZEIGEN_CHECKED_ON,
        source_url=KLEINANZEIGEN_URL, checked_on=KLEINANZEIGEN_CHECKED_ON, note=_KA_NOTE,
    )


def _ka_hermes(name: str, delivery: Delivery, price: float, size_sum: float, *, liability: float = 500) -> Tariff:
    return Tariff(
        carrier=Carrier.HERMES, channel=Channel.KLEINANZEIGEN, name=name, delivery=delivery, price_eur=price,
        max_weight_kg=25, max_longest_plus_shortest_cm=size_sum, tracked=True, liability_eur=liability,
        valid_from=KLEINANZEIGEN_CHECKED_ON, source_url=KLEINANZEIGEN_URL, checked_on=KLEINANZEIGEN_CHECKED_ON,
        note=_KA_NOTE,
    )


_HOME, _SHOP = Delivery.HOME, Delivery.SHOP

DEFAULT_TARIFFS: tuple[Tariff, ...] = (
    _dhl_2026("Päckchen S", 4.19, 2, _SMALL, parcel=False),
    _dhl_2026("Päckchen M", 5.19, 2, _MEDIUM, parcel=False),
    _dhl_2026("Paket 2 kg", 6.19, 2, _MEDIUM),
    _dhl_2026("Paket 5 kg", 7.69, 5, _LARGE),
    _dhl_2026("Paket 10 kg", 10.49, 10, _LARGE),
    _dhl_2026("Paket 20 kg", 18.99, 20, _LARGE),
    _dhl_2026("Paket 31,5 kg", 23.99, 31.5, _HEAVY),
    _dhl_2027("Päckchen S", 4.49, 1, _SMALL_2027, liability=20),
    _dhl_2027("Päckchen M", 5.19, 1, _MEDIUM, liability=20),
    _dhl_2027("Paket 2 kg", 6.19, 2, _MEDIUM),
    _dhl_2027("Paket 5 kg", 7.69, 5, _LARGE),
    _dhl_2027("Paket 10 kg", 11.49, 10, _LARGE),
    _dhl_2027("Paket 20 kg", 19.99, 20, _LARGE),
    _dhl_2027("Paket 31,5 kg", 24.99, 31.5, _HEAVY),
    _dhl_2027("Päckchen S", 4.29, 1, _SMALL_2027, liability=20, delivery=_SHOP),
    _dhl_2027("Päckchen M", 4.99, 1, _MEDIUM, liability=20, delivery=_SHOP),
    _dhl_2027("Paket 2 kg", 5.99, 2, _MEDIUM, delivery=_SHOP),
    _dhl_2027("Paket 5 kg", 7.49, 5, _LARGE, delivery=_SHOP),
    _dhl_2027("Paket 10 kg", 11.29, 10, _LARGE, delivery=_SHOP),
    _hermes("Päckchen", _HOME, 5.19, 37, liability=50),
    _hermes("S-Paket", _HOME, 5.79, 50),
    _hermes("M-Paket", _HOME, 6.99, 80),
    _hermes("L-Paket", _HOME, 10.99, 120),
    _hermes("XL-Paket", _HOME, 28.99, 150, weight=31.5,
            note="Nur mit Abholung, im Preis enthalten. Sperrgutzuschlag inklusive."),
    _hermes("Päckchen", _SHOP, 3.99, 37, liability=50),
    _hermes("S-Paket", _SHOP, 4.89, 50),
    _hermes("M-Paket", _SHOP, 5.90, 80),
    _hermes("L-Paket", _SHOP, 9.90, 120),
    _dpd("Classic XS", _HOME, 5.15, 35),
    _dpd("Classic S", _HOME, 5.45, 50),
    _dpd("Classic M", _HOME, 6.95, 70),
    _dpd("Classic L", _HOME, 10.95, 90),
    _dpd("Classic XL", _HOME, 18.69, None),
    _dpd("Shop2Shop XS", _SHOP, 3.59, 35),
    _dpd("Shop2Shop S", _SHOP, 4.09, 50),
    _dpd("Shop2Shop M", _SHOP, 5.78, 70),
    _dpd("Shop2Shop L", _SHOP, 10.79, 90),
    _gls("XS", _HOME, 4.59, 35),
    _gls("S", _HOME, 5.49, 50),
    _gls("M", _HOME, 6.89, 70),
    _gls("L", _HOME, 10.99, 90),
    _gls("XL", _HOME, 25.99, None),
    _gls("XS", _SHOP, 3.29, 35),
    _gls("S", _SHOP, 3.89, 50),
    _gls("M", _SHOP, 5.59, 70),
    _gls("L", _SHOP, 10.00, 90),
    _gls("XL", _SHOP, 25.99, None),
    # Kleinanzeigen: DHL nur Pakete; die Sternchen-Fussnote bei M und L lesen wir
    # wie bei DHL selbst als Gurtmass 300 cm. Hermes an die Haustuer: Online-Preis,
    # denn das Label entsteht online in Kleinanzeigen.
    _ka_dhl("Paket S", 6.19, 2, _MEDIUM),
    _ka_dhl("Paket M", 7.69, 5, _LARGE),
    _ka_dhl("Paket L", 10.49, 10, _LARGE),
    _ka_dhl("Paket XL", 18.99, 31.5, _HEAVY),
    _ka_hermes("Päckchen", _SHOP, 3.70, 37, liability=50),
    _ka_hermes("S-Paket", _SHOP, 4.50, 50),
    _ka_hermes("M-Paket", _SHOP, 5.90, 80),
    _ka_hermes("L-Paket", _SHOP, 9.90, 120),
    _ka_hermes("Päckchen", _HOME, 4.89, 37, liability=50),
    _ka_hermes("S-Paket", _HOME, 5.49, 50),
    _ka_hermes("M-Paket", _HOME, 6.99, 80),
    _ka_hermes("L-Paket", _HOME, 10.99, 120),
)

_TABLE = TypeAdapter(list[Tariff])


async def _row(session: AsyncSession) -> AppSetting | None:
    return (await session.execute(select(AppSetting).where(AppSetting.key == SETTING_KEY))).scalar_one_or_none()


async def load_tariffs(session: AsyncSession) -> tuple[list[Tariff], bool]:
    """Aktuelle Preistabelle und ob sie in der App bearbeitet wurde."""
    row = await _row(session)
    if row is None or not row.value:
        return list(DEFAULT_TARIFFS), False
    try:
        return _TABLE.validate_json(row.value), True
    except ValidationError as exc:
        # Nur nach einer Schemaaenderung denkbar: PUT prueft jede Zeile vorher.
        logger.error("shipping.tariffs_unreadable", errors=exc.error_count())
        return list(DEFAULT_TARIFFS), False


async def save_tariffs(session: AsyncSession, tariffs: list[Tariff]) -> None:
    """Tabelle ersetzen. Committet nicht."""
    value = json.dumps(_TABLE.dump_python(tariffs, mode="json"), ensure_ascii=False)
    row = await _row(session)
    if row is None:
        # "internal": taucht nicht in der allgemeinen Einstellungsliste auf.
        session.add(AppSetting(key=SETTING_KEY, value=value, category="internal", label="Versandtarife"))
    else:
        row.value = value


async def reset_tariffs(session: AsyncSession) -> None:
    """Zurueck zur Vorgabe aus dem Code. Committet nicht."""
    row = await _row(session)
    if row is not None:
        await session.delete(row)
