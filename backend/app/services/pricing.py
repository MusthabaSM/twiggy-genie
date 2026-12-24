"""All-inclusive simulated INR prices. Callers supply canonical catalogue prices."""

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import Decimal

PAISA = Decimal("0.01")
ZERO = Decimal("0.00")


def _money(amount: Decimal) -> Decimal:
    if not isinstance(amount, Decimal) or not amount.is_finite() or amount < ZERO:
        raise ValueError("Expected a finite nonnegative Decimal amount.")
    value = amount.quantize(PAISA)
    if value != amount:
        raise ValueError("Amounts must be exact to the paisa.")
    return value


def line_total(unit_price: Decimal, quantity: int = 1) -> Decimal:
    """Price one selection. No charges or discounts are applied."""
    if type(quantity) is not int or quantity < 1:
        raise ValueError("Quantity must be a positive integer.")
    return _money(unit_price) * quantity


@dataclass(frozen=True, slots=True)
class PricingTotals:
    subtotal: Decimal
    delivery_fee: Decimal = field(default=ZERO, init=False)
    platform_fee: Decimal = field(default=ZERO, init=False)
    tax: Decimal = field(default=ZERO, init=False)

    @property
    def payable_total(self) -> Decimal:
        return self.subtotal


def calculate_totals(lines: Iterable[tuple[Decimal, int]]) -> PricingTotals:
    """Aggregate (catalogue price, quantity) pairs without a cart or database dependency."""
    return PricingTotals(sum((line_total(price, qty) for price, qty in lines), ZERO))


def effective_budget(profile: Decimal | None, requested: Decimal | None) -> Decimal | None:
    """Both caps are inclusive. A zero cap must remain binding."""
    return min((_money(cap) for cap in (profile, requested) if cap is not None), default=None)


def strict_under(amount: Decimal) -> Decimal:
    """Translate an explicit 'under' amount into the largest permitted inclusive cap."""
    limit = _money(amount)
    if limit == ZERO:
        raise ValueError("No nonnegative price is strictly below zero.")
    return limit - PAISA
