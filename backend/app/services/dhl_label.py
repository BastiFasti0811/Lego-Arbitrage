"""DHL-Versandschein per API, nur vorbereitet (#52, docs/versand.md).

Es gibt bewusst nur den Mock: Welche DHL-API Sebastian nutzt, ist offen, und
beide brauchen einen Zugang, den es noch nicht gibt. Nichts in der App ruft
den Adapter auf.

Die Schnittstelle bildet den Ablauf von „Parcel DE Private Shipping“ ab
(Privatkunde): Warenkorb anlegen, Sebastian bezahlt ihn auf der DHL-Seite
(`checkout_url`), danach ist der Schein abrufbar. „Parcel DE Shipping v2“
(Geschaeftskundenvertrag) passt ebenfalls hinein: dort ist der Auftrag sofort
bezahlt und `checkout_url` leer.
"""

from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from app.domain.shipping import Parcel


class LabelError(Exception):
    """Versandschein nicht verfuegbar; `detail` ist Text fuer die App."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


@dataclass(frozen=True)
class Address:
    name: str
    street: str
    house_number: str
    postal_code: str
    city: str


@dataclass(frozen=True)
class LabelRequest:
    reference: str  # eigene Kennung, z. B. die SKU
    tariff_name: str  # Klasse aus der Preistabelle, z. B. "Paket 2 kg"
    parcel: Parcel
    sender: Address
    recipient: Address


@dataclass(frozen=True)
class LabelOrder:
    order_id: str
    paid: bool
    checkout_url: str | None = None


class LabelProvider(Protocol):
    is_mock: bool

    async def create_order(self, request: LabelRequest) -> LabelOrder: ...

    async def get_label(self, order_id: str) -> bytes:
        """PDF des Versandscheins; LabelError, solange nicht bezahlt ist."""
        ...


class MockLabelProvider:
    """Kein Netz, kein Geld, kein gueltiger Schein."""

    is_mock = True

    def __init__(self) -> None:
        self._paid: dict[str, bool] = {}

    async def create_order(self, request: LabelRequest) -> LabelOrder:
        order_id = f"MOCK-{uuid4().hex[:12]}"
        self._paid[order_id] = False
        return LabelOrder(order_id=order_id, paid=False, checkout_url=f"https://example.invalid/checkout/{order_id}")

    def pay(self, order_id: str) -> None:
        """Ersetzt im Test die Zahlung auf der DHL-Seite."""
        self._paid[order_id] = True

    async def get_label(self, order_id: str) -> bytes:
        if order_id not in self._paid:
            raise LabelError("Diesen Auftrag gibt es nicht")
        if not self._paid[order_id]:
            raise LabelError("Der Versandschein ist noch nicht bezahlt")
        return b"%PDF-1.4\n% MOCK, kein gueltiger Versandschein\n%%EOF\n"


def get_label_provider() -> LabelProvider:
    return MockLabelProvider()
