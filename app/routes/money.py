"""The Display Currency (#916, ADR-0059): read and change how amounts are shown."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from ..api_models import ResponseModel, passthrough
from ..database import db
from ..services import display_currency
from ..services.audit_events import audit_log
from ..services.display_currency import CurrencyCode
from .deps import _actor, current_user


router = APIRouter()

class DisplayCurrencyUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    currency: CurrencyCode
    vat_percent: Decimal = Field(ge=0, le=100, max_digits=5, decimal_places=2)


class DisplayCurrencyStatus(ResponseModel):
    """How amounts are shown. Every other answer keeps AWS's own amounts: US
    dollars before tax for Cost Estimates, the billing currency for Billed Costs."""

    model_config = ConfigDict(extra="forbid")
    currency: CurrencyCode
    vat_percent: float
    state: Literal["not_needed", "ok", "stale", "missing"] = Field(description="The exchange rates: not needed for US dollars, read, not read for days, or never read (amounts then stay in their own currency).")
    rates: dict[str, float] = Field(description="Units per euro, European Central Bank reference rates; empty until read.")
    rates_date: str | None = Field(description="The day the rates are for.")
    currencies: list[CurrencyCode] = Field(description="The currencies that can be chosen.")


@router.get("/api/display-currency", response_model=passthrough(DisplayCurrencyStatus))
def display_currency_status(_: dict[str, Any] = Depends(current_user)):
    with db() as connection:
        return display_currency.view(display_currency.load(connection))


@router.put("/api/display-currency", response_model=passthrough(DisplayCurrencyStatus))
def update_display_currency(action: DisplayCurrencyUpdate, request: Request,
                            _: dict[str, Any] = Depends(current_user)):
    """Save the setting, then read the rates at once when they are due.

    Without an answer from the ECB the setting is saved all the same: the state
    says that the rates are missing, and the worker tries again.
    """
    with db() as connection:
        display_currency.save(connection, currency=action.currency, vat_percent=action.vat_percent)
        audit_log("display_currency_updated", connection=connection, actor=_actor(request),
                  currency=action.currency, vat_percent=str(action.vat_percent))
    display_currency.run_due(db)
    with db() as connection:
        return display_currency.view(display_currency.load(connection))
