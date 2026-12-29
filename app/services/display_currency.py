"""The Display Currency: how amounts are shown and sent (#916, ADR-0059).

AWS prices and bills in US dollars before tax. The catalog, the API and every
comparison keep those amounts; they are converted, and VAT is added, only when
the Owner reads them: by the SPA (``frontend/src/money``) and by ``shown`` here
for notifications, emails and the Restore Approval threshold.

One installation-wide setting (``display_currency``, one row) holds the currency
and the VAT percentage. The rates are the daily reference rates of the European
Central Bank, as units per euro. They are read only while the Display Currency
is not the dollar: once a day by a worker, and when the setting is saved. A
failed read keeps the last rates. Without a rate an amount stays in its own
currency and is labelled with it, never with the wrong one.
"""
from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Literal, Mapping, get_args
from xml.etree import ElementTree

import httpx
from psycopg.types.json import Jsonb


LIST_PRICE_CURRENCY = "USD"
EURO = "EUR"
# What the European Central Bank publishes a daily rate for, and the euro.
CurrencyCode = Literal[
    "AUD", "BRL", "CAD", "CHF", "CNY", "CZK", "DKK", "EUR", "GBP", "HKD", "HUF",
    "IDR", "ILS", "INR", "ISK", "JPY", "KRW", "MXN", "MYR", "NOK", "NZD", "PHP",
    "PLN", "RON", "SEK", "SGD", "THB", "TRY", "USD", "ZAR",
]
CURRENCIES: tuple[str, ...] = get_args(CurrencyCode)

RATES_URL = "https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml"
READ_INTERVAL = timedelta(days=1)
RETRY_INTERVAL = timedelta(hours=1)
# The ECB publishes nothing at weekends and on holidays, but still answers: only
# reads that keep failing make the rates stale.
STALE_AFTER = timedelta(days=4)
POLL_SECONDS = 15 * 60
_TIMEOUT_SECONDS = 5.0
_MAX_BYTES = 64 * 1024
_CODE = re.compile(r"[A-Z]{3}")

_logger = logging.getLogger(__name__)


class RatesUnreadable(Exception):
    """The ECB did not answer with a usable list of rates."""


@dataclass(frozen=True)
class Rates:
    """Units of each currency per euro, on the day they are for."""

    day: date
    per_euro: Mapping[str, float]


@dataclass(frozen=True)
class DisplayCurrency:
    """The setting and the last rates; the default shows AWS list prices as they are."""

    currency: str = LIST_PRICE_CURRENCY
    vat_percent: float = 0.0
    per_euro: Mapping[str, float] = field(default_factory=dict)
    rates_date: date | None = None
    read_at: datetime | None = None
    checked_at: datetime | None = None

    def _rate(self, source: str) -> float | None:
        if source == self.currency:
            return 1.0
        have, want = self.per_euro.get(source), self.per_euro.get(self.currency)
        return want / have if have and want else None

    def shown_currency(self, source: str = LIST_PRICE_CURRENCY) -> str:
        """The currency an amount in ``source`` is shown in: its own without a rate."""
        return self.currency if self._rate(source) is not None else source

    def shown(self, amount: float, source: str = LIST_PRICE_CURRENCY) -> float:
        """``amount`` as the Owner reads it, in ``shown_currency``, VAT included."""
        return float(amount) * (self._rate(source) or 1.0) * (1 + self.vat_percent / 100)

    @property
    def needs_rates(self) -> bool:
        return self.currency != LIST_PRICE_CURRENCY

    def state(self, now: datetime | None = None) -> str:
        if not self.needs_rates:
            return "not_needed"
        if self._rate(LIST_PRICE_CURRENCY) is None or self.read_at is None:
            return "missing"
        moment = now or datetime.now(timezone.utc)
        return "stale" if moment - self.read_at > STALE_AFTER else "ok"

    def due(self, now: datetime) -> bool:
        """Whether the ECB is to be asked now: a day after a read, an hour after a failure."""
        if not self.needs_rates:
            return False
        if self.checked_at is None:
            return True
        waited = READ_INTERVAL if self.read_at == self.checked_at else RETRY_INTERVAL
        return now - self.checked_at >= waited


def load(connection: Any) -> DisplayCurrency:
    row = connection.execute(
        "SELECT currency, vat_percent, rates, rates_date, read_at, checked_at "
        "FROM display_currency WHERE id = 1").fetchone()
    if row is None:
        return DisplayCurrency()
    return DisplayCurrency(
        currency=row["currency"], vat_percent=float(row["vat_percent"]),
        per_euro={EURO: 1.0, **row["rates"]} if row["rates"] else {},
        rates_date=row["rates_date"], read_at=row["read_at"], checked_at=row["checked_at"])


def save(connection: Any, *, currency: str, vat_percent: Any) -> None:
    if currency not in CURRENCIES:
        raise ValueError("Unsupported Display Currency")
    connection.execute(
        "INSERT INTO display_currency(id, currency, vat_percent) VALUES (1, %s, %s) "
        "ON CONFLICT (id) DO UPDATE SET currency = EXCLUDED.currency, "
        "vat_percent = EXCLUDED.vat_percent", (currency, vat_percent))


def view(setting: DisplayCurrency, now: datetime | None = None) -> dict[str, Any]:
    """The answer of ``/api/display-currency``."""
    return {
        "currency": setting.currency, "vat_percent": setting.vat_percent,
        "state": setting.state(now), "rates": dict(setting.per_euro),
        "rates_date": setting.rates_date.isoformat() if setting.rates_date else None,
        "currencies": list(CURRENCIES),
    }


def parse_rates(content: bytes) -> Rates:
    """The ECB's daily list: ``<Cube time="2026-12-28"><Cube currency="USD" rate="1.0677"/>…``."""
    if len(content) > _MAX_BYTES or b"<!DOCTYPE" in content or b"<!ENTITY" in content:
        raise RatesUnreadable("unexpected document")
    try:
        root = ElementTree.fromstring(content)
        day = next(node for node in root.iter() if node.get("time"))
        rates = {node.get("currency", ""): float(node.get("rate", ""))
                 for node in day.iter() if node.get("currency")}
        published = date.fromisoformat(day.get("time", ""))
    except (ElementTree.ParseError, StopIteration, ValueError) as exc:
        raise RatesUnreadable("not a list of rates") from exc
    if LIST_PRICE_CURRENCY not in rates or not all(
            _CODE.fullmatch(code) and math.isfinite(rate) and rate > 0
            for code, rate in rates.items()):
        raise RatesUnreadable("not a list of rates")
    return Rates(published, rates)


def fetch_rates() -> Rates:
    """Read today's list. The request says nothing about this installation."""
    try:
        with httpx.Client(timeout=_TIMEOUT_SECONDS, follow_redirects=False) as client, \
                client.stream("GET", RATES_URL) as response:
            if response.status_code != 200:
                raise RatesUnreadable(f"HTTP {response.status_code}")
            content = b""
            for chunk in response.iter_bytes():
                content += chunk
                if len(content) > _MAX_BYTES:
                    raise RatesUnreadable("unexpected document")
    except httpx.HTTPError as exc:
        raise RatesUnreadable(type(exc).__name__) from exc
    return parse_rates(content)


def run_due(database: Callable[[], Any], *, now: datetime | None = None) -> bool:
    """Read the rates when they are due; True when the ECB was asked.

    No connection is held while it answers. A failure is only logged: the last
    rates stay, and the System page says when there are none or they are old.
    """
    moment = now or datetime.now(timezone.utc)
    with database() as connection:
        if not load(connection).due(moment):
            return False
    try:
        rates = fetch_rates()
    except RatesUnreadable as exc:
        _logger.warning("ECB reference rates not read (%s): the last ones stay", exc)
        with database() as connection:
            connection.execute("UPDATE display_currency SET checked_at = %s WHERE id = 1", (moment,))
        return True
    with database() as connection:
        connection.execute(
            "UPDATE display_currency SET rates = %s, rates_date = %s, read_at = %s, "
            "checked_at = %s WHERE id = 1",
            (Jsonb(dict(rates.per_euro)), rates.day, moment, moment))
    return True
