"""Decimal money — no float arithmetic on monetary values."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from .errors import CurrencyError, CurrencyMismatchError

#: ISO-4217 minor-unit exponents for currencies we accept; unknown
#: but well-formed codes default to 2 and are flagged by ``exponent``
#: returning None (callers decide rounding policy).
_MINOR_UNITS: dict[str, int] = {
    "USD": 2, "EUR": 2, "GBP": 2, "CHF": 2, "CAD": 2, "AUD": 2,
    "CNY": 2, "INR": 2, "BRL": 2, "ZAR": 2, "TRY": 2, "TND": 3,
    "JPY": 0, "KRW": 0, "VND": 0, "CLP": 0, "ISK": 0,
    "KWD": 3, "BHD": 3, "OMR": 3, "JOD": 3,
}

_CURRENCY_RE = __import__("re").compile(r"^[A-Z]{3}$")


def validate_currency(code: str) -> str:
    if not isinstance(code, str):
        raise CurrencyError("currency must be a string",
                            context={"type": type(code).__name__})
    c = code.strip().upper()
    if not _CURRENCY_RE.match(c):
        raise CurrencyError(f"invalid currency code {code!r}",
                            context={"code": c[:8]})
    return c


def minor_units(currency: str) -> int | None:
    """Known minor-unit exponent, else None (caller decides)."""
    return _MINOR_UNITS.get(validate_currency(currency))


def to_decimal(value: Any, *, field: str = "amount") -> Decimal:
    """Strict conversion: str/int/Decimal/float (via str, documented)."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        raise CurrencyError(f"{field} must be numeric, got bool",
                            context={"field": field})
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # floats reach us only from JSON/indicators — convert via str
        # to avoid binary-float artifacts, and note the boundary.
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except (InvalidOperation, ValueError) as exc:
            raise CurrencyError(f"{field} is not a decimal number",
                                context={"field": field,
                                         "value": value[:32]}) from exc
    raise CurrencyError(f"{field} has unsupported type",
                        context={"field": field,
                                 "type": type(value).__name__})


@dataclass(frozen=True)
class Money:
    """Amount + currency. Arithmetic requires identical currencies."""

    amount: Decimal
    currency: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "amount", to_decimal(self.amount))
        object.__setattr__(self, "currency", validate_currency(self.currency))

    # -- constructors -----------------------------------------------------
    @classmethod
    def of(cls, value: Any, currency: str) -> "Money":
        return cls(to_decimal(value), validate_currency(currency))

    @classmethod
    def zero(cls, currency: str) -> "Money":
        return cls(Decimal(0), validate_currency(currency))

    # -- guards -----------------------------------------------------------
    def _check(self, other: "Money") -> None:
        if not isinstance(other, Money):
            raise CurrencyError("operand must be Money",
                                context={"type": type(other).__name__})
        if other.currency != self.currency:
            raise CurrencyMismatchError(
                f"cannot combine {self.currency} with {other.currency}",
                context={"left": self.currency, "right": other.currency})

    # -- arithmetic -------------------------------------------------------
    def __add__(self, other: "Money") -> "Money":
        self._check(other)
        return Money(self.amount + other.amount, self.currency)

    def __sub__(self, other: "Money") -> "Money":
        self._check(other)
        return Money(self.amount - other.amount, self.currency)

    def __mul__(self, factor: Any) -> "Money":
        if isinstance(factor, Money):
            raise CurrencyError("Money × Money is not defined")
        return Money(self.amount * to_decimal(factor, field="factor"),
                     self.currency)

    def __truediv__(self, divisor: Any) -> "Money":
        if isinstance(divisor, Money):
            self._check(divisor)
            if divisor.amount == 0:
                raise CurrencyError("division by zero Money")
            return Money(self.amount / divisor.amount, "XXX")  # ratio
        d = to_decimal(divisor, field="divisor")
        if d == 0:
            raise CurrencyError("division by zero")
        return Money(self.amount / d, self.currency)

    def __neg__(self) -> "Money":
        return Money(-self.amount, self.currency)

    def __abs__(self) -> "Money":
        return Money(abs(self.amount), self.currency)

    def __lt__(self, other: "Money") -> bool:
        self._check(other)
        return self.amount < other.amount

    def __le__(self, other: "Money") -> bool:
        self._check(other)
        return self.amount <= other.amount

    def __gt__(self, other: "Money") -> bool:
        self._check(other)
        return self.amount > other.amount

    def __ge__(self, other: "Money") -> bool:
        self._check(other)
        return self.amount >= other.amount

    # -- output -----------------------------------------------------------
    def quantized(self) -> "Money":
        mu = minor_units(self.currency)
        if mu is None:
            return self
        q = Decimal(1).scaleb(-mu)
        return Money(self.amount.quantize(q, rounding=ROUND_HALF_UP),
                     self.currency)

    def as_str(self) -> str:
        mu = minor_units(self.currency)
        if mu is None:
            return f"{self.amount} {self.currency}"
        q = Decimal(1).scaleb(-mu)
        return f"{self.amount.quantize(q, rounding=ROUND_HALF_UP)} {self.currency}"

    def as_dict(self) -> dict[str, Any]:
        return {"amount": str(self.amount), "currency": self.currency}
