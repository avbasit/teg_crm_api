"""Daily exchange rates to AED (decision D9, P5): a free rates service, no key needed.

``open.er-api.com`` publishes one set of rates a day for every currency, quoted per 1 AED;
we store the inverse (AED per unit), which is how Finance reads them. Tests and local runs
use :class:`FakeFx`.
"""

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol

import httpx

FOREIGN = ("USD", "GBP", "EUR", "PKR", "CAD")
URL = "https://open.er-api.com/v6/latest/AED"
PLACES = Decimal("0.00000001")


class FxError(Exception):
    """The rates service failed or answered something unexpected."""


class FxApi(Protocol):
    """What the CRM needs from a rates service."""

    async def latest(self) -> dict[str, Decimal]: ...  # noqa: D102


class OpenErApi:
    """Rates from open.er-api.com (free, daily)."""

    async def latest(self) -> dict[str, Decimal]:
        """AED per unit for each foreign currency the CRM uses."""
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(URL)
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise FxError(str(exc)) from exc
        rates = data.get("rates") if isinstance(data, dict) else None
        if data.get("result") != "success" or not isinstance(rates, dict):
            raise FxError("unexpected answer from the rates service")
        out: dict[str, Decimal] = {}
        for currency in FOREIGN:
            per_aed = rates.get(currency)
            if isinstance(per_aed, int | float) and per_aed > 0:
                out[currency] = (Decimal(1) / Decimal(str(per_aed))).quantize(PLACES)
        if not out:
            raise FxError("no rates for the CRM's currencies")
        return out


@dataclass
class FakeFx:
    """Fixed rates (tests); ``fail`` makes the next calls raise."""

    rates: dict[str, Decimal] = field(
        default_factory=lambda: {
            "USD": Decimal("3.6725"),
            "GBP": Decimal("4.6"),
            "EUR": Decimal("4.0"),
            "PKR": Decimal("0.0132"),
            "CAD": Decimal("2.7"),
        }
    )
    fail: bool = False
    calls: int = 0

    async def latest(self) -> dict[str, Decimal]:
        """The fixed rates."""
        self.calls += 1
        if self.fail:
            raise FxError("down")
        return dict(self.rates)


_client: FxApi | None = None


def get_fx() -> FxApi:
    """The rates service (or the fake in tests)."""
    global _client  # noqa: PLW0603 - process-wide singleton, swapped only in tests
    if _client is None:
        _client = OpenErApi()
    return _client


def use_fx(client: FxApi | None) -> None:
    """Swap the client (tests)."""
    global _client  # noqa: PLW0603
    _client = client
