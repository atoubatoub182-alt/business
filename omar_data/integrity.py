"""Data integrity & quality: validation, quarantine, financial types.

Built for financial data:

* :class:`Money` — Decimal-based, scale-aware, NEVER uses float for
  precise arithmetic (``Money.from_float`` exists only to *reject*
  floats with guidance).
* ``currency`` codes validated as ISO-4217-shaped uppercase.
* ``occurred_at`` vs ``recorded_at``: event time and ingestion time
  are distinct fields with distinct validation.
* Missing-data indicators: ``MISSING`` sentinel vs ``None`` (null).
* Source reliability metadata carried on every validated record.

Quality pipeline: ``validate`` -> OK records pass, invalid records go
to an in-memory/quarantine table with reasons, and
``quality_report`` summarises counts, duplicates and null rates.
"""

from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any, Callable, Iterable, Mapping, Sequence

from .database import DatabaseEngine
from .errors import DataValidationError, SchemaError
from .schema import json_safe, validate_row
from .types import TableSchema, validate_namespace

__all__ = [
    "Money",
    "MISSING",
    "SourceInfo",
    "ValidationIssue",
    "ValidationResult",
    "RecordValidator",
    "QuarantineStore",
    "quality_report",
    "validate_currency",
    "validate_event_time",
]

CURRENCY_RE = re.compile(r"^[A-Z]{3}$")

#: Distinct sentinel: field is knowingly absent (vs None = stored NULL).
class _Missing:
    __slots__ = ()

    def __repr__(self) -> str:
        return "MISSING"

    def __bool__(self) -> bool:
        return False


MISSING = _Missing()


def validate_currency(code: str) -> str:
    if not isinstance(code, str) or not CURRENCY_RE.match(code):
        raise DataValidationError(
            "currency must be a 3-letter uppercase ISO-4217 code",
            context={"currency": repr(code)},
        )
    return code


def validate_event_time(value: Any, *, field_name: str = "occurred_at") -> str:
    """Event time: timezone-aware ISO-8601 (or datetime)."""
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            raise DataValidationError(
                f"{field_name} must be ISO-8601",
                context={field_name: value[:40]},
            ) from None
    else:
        raise DataValidationError(
            f"{field_name} must be datetime or ISO-8601 string",
            context={field_name: type(value).__name__},
        )
    if dt.tzinfo is None:
        raise DataValidationError(
            f"{field_name} must be timezone-aware (attach a timezone; "
            "never assume UTC silently)",
            context={field_name: str(dt)[:40]},
        )
    return dt.astimezone(timezone.utc).isoformat()


class Money:
    """Decimal money value with explicit currency and scale.

    ``Money("12.34")`` / ``Money(Decimal("12.34"))`` are exact.
    Construction from float RAISES — binary floats cannot represent
    decimal fractions exactly, and silently rounding money is a bug.
    """

    __slots__ = ("_amount", "_currency", "_scale")

    def __init__(
        self,
        amount: Any,
        currency: str = "USD",
        *,
        scale: int = 2,
    ) -> None:
        if isinstance(amount, float):
            raise DataValidationError(
                "Money does not accept float — pass str or Decimal "
                "(e.g. Money('12.34'))",
                context={"got": "float"},
            )
        if isinstance(amount, int):
            dec = Decimal(amount)
        elif isinstance(amount, Decimal):
            dec = amount
        elif isinstance(amount, str):
            try:
                dec = Decimal(amount)
            except InvalidOperation as exc:
                raise DataValidationError(
                    "invalid decimal amount",
                    context={"amount": amount[:32]},
                ) from exc
        else:
            raise DataValidationError(
                "Money amount must be str, int or Decimal",
                context={"got": type(amount).__name__},
            )
        if scale < 0 or scale > 10:
            raise DataValidationError(
                "money scale must be between 0 and 10",
                context={"scale": scale},
            )
        self._scale = scale
        self._amount = dec.quantize(Decimal(1).scaleb(-scale))
        self._currency = validate_currency(currency)

    # -- accessors --------------------------------------------------------
    @property
    def amount(self) -> Decimal:
        return self._amount

    @property
    def currency(self) -> str:
        return self._currency

    @property
    def scale(self) -> int:
        return self._scale

    def quantize(self, scale: int) -> "Money":
        return Money(self._amount, self._currency, scale=scale)

    # -- arithmetic (same-currency only) ----------------------------------
    def _check_currency(self, other: "Money") -> None:
        if not isinstance(other, Money):
            raise DataValidationError(
                "Money arithmetic requires another Money",
                context={"got": type(other).__name__},
            )
        if other.currency != self.currency:
            raise DataValidationError(
                "currency mismatch in Money arithmetic",
                context={"left": self.currency, "right": other.currency},
            )

    def __add__(self, other: "Money") -> "Money":
        self._check_currency(other)
        return Money(
            self._amount + other.amount, self.currency,
            scale=max(self.scale, other.scale),
        )

    def __sub__(self, other: "Money") -> "Money":
        self._check_currency(other)
        return Money(
            self._amount - other.amount, self.currency,
            scale=max(self.scale, other.scale),
        )

    def __mul__(self, factor: Any) -> "Money":
        if isinstance(factor, float):
            raise DataValidationError(
                "Money multiplication does not accept float"
            )
        return Money(
            self._amount * Decimal(str(factor)), self.currency,
            scale=self.scale,
        )

    def __neg__(self) -> "Money":
        return Money(-self._amount, self.currency, scale=self.scale)

    def __abs__(self) -> "Money":
        return Money(abs(self._amount), self.currency, scale=self.scale)

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Money):
            return NotImplemented
        return (
            self.currency == other.currency
            and self._amount == other.amount
        )

    def __lt__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self._amount < other.amount

    def __le__(self, other: "Money") -> bool:
        self._check_currency(other)
        return self._amount <= other.amount

    def __hash__(self) -> int:
        return hash((self._amount, self._currency))

    def __repr__(self) -> str:
        return f"Money('{self._amount}', '{self._currency}')"

    def __str__(self) -> str:
        return f"{self._amount} {self._currency}"

    def as_dict(self) -> dict[str, Any]:
        return {
            "amount": str(self._amount),
            "currency": self._currency,
            "scale": self._scale,
        }

    @classmethod
    def zero(cls, currency: str = "USD", *, scale: int = 2) -> "Money":
        return cls(Decimal(0), currency, scale=scale)


@dataclass(frozen=True)
class SourceInfo:
    """Provenance/reliability metadata for an ingested record."""

    source_id: str
    reliability: float = 1.0  # 0.0..1.0
    collected_at: str | None = None

    def __post_init__(self) -> None:
        if not self.source_id:
            raise DataValidationError("source_id is required")
        if not 0.0 <= float(self.reliability) <= 1.0:
            raise DataValidationError(
                "source reliability must be within [0, 1]",
                context={"reliability": self.reliability},
            )
        if self.collected_at is not None:
            validate_event_time(self.collected_at,
                                field_name="collected_at")

    def as_dict(self) -> dict[str, Any]:
        return {
            "source_id": self.source_id,
            "reliability": float(self.reliability),
            "collected_at": self.collected_at,
        }


@dataclass(frozen=True)
class ValidationIssue:
    field: str
    code: str
    message: str

    def as_dict(self) -> dict[str, Any]:
        return {"field": self.field, "code": self.code,
                "message": self.message}


@dataclass
class ValidationResult:
    """Outcome of validating one record."""

    ok: bool
    record: dict[str, Any] = field(default_factory=dict)
    issues: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    missing_fields: list[str] = field(default_factory=list)
    duplicate_of: str | None = None

    @property
    def errors(self) -> list[ValidationIssue]:
        return [i for i in self.issues if True]

    def raise_for_issues(self) -> "ValidationResult":
        if not self.ok:
            raise DataValidationError(
                "record validation failed: "
                + "; ".join(f"{i.field}: {i.message}" for i in self.issues[:5]),
                context={
                    "codes": [i.code for i in self.issues[:10]],
                    "fields": [i.field for i in self.issues[:10]],
                },
            )
        return self

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "issues": [i.as_dict() for i in self.issues],
            "warnings": [w.as_dict() for w in self.warnings],
            "missing_fields": list(self.missing_fields),
            "duplicate_of": self.duplicate_of,
        }


class RecordValidator:
    """Schema + type + constraint validation for one table.

    Extra financial checks: Money/currency columns, occurred_at
    timezone, required fields, and MISSING-vs-null accounting.
    """

    def __init__(
        self,
        schema: TableSchema,
        *,
        money_columns: Mapping[str, str] | None = None,
        #: column -> currency column name (or fixed code)
        event_time_columns: Sequence[str] = ("occurred_at",),
        required_extra: Sequence[str] = (),
    ) -> None:
        self._schema = schema
        self._money_cols = dict(money_columns or {})
        self._event_cols = tuple(event_time_columns)
        self._required_extra = tuple(required_extra)
        for col in self._money_cols:
            if not schema.has_column(col):
                raise SchemaError(
                    f"money column {col!r} not in schema",
                    context={"table": schema.name, "column": col},
                )
        for col in self._event_cols:
            if col in schema.column_names and not schema.has_column(col):
                raise SchemaError(
                    f"event time column {col!r} not in schema",
                    context={"table": schema.name, "column": col},
                )

    @property
    def schema(self) -> TableSchema:
        return self._schema

    def validate(
        self, row: Mapping[str, Any], *, partial: bool = False
    ) -> ValidationResult:
        issues: list[ValidationIssue] = []
        warnings: list[ValidationIssue] = []
        missing: list[str] = []

        # 0. extract MISSING sentinels BEFORE structural validation —
        #    they are "knowingly absent", not type errors.
        pre = dict(row)
        for col, value in list(pre.items()):
            if value is MISSING:
                pre[col] = None
                missing.append(col)
                warnings.append(
                    ValidationIssue(col, "MISSING",
                                    "field marked MISSING; stored as NULL")
                )

        # 1. structural/type validation (schema-driven)
        try:
            if partial:
                known = set(self._schema.column_names)
                unknown = sorted(set(pre) - known)
                if unknown:
                    raise DataValidationError(
                        "unknown column(s)",
                        context={"unknown": unknown},
                    )
                clean = dict(pre)
            else:
                clean = validate_row(self._schema, pre)
        except DataValidationError as exc:
            ctx = exc.context or {}
            field = str(ctx.get("column", "*"))
            code = str(getattr(exc, "code", "") or "SCHEMA")
            issues.append(
                ValidationIssue(field, code, str(exc))
            )
            # enumerate ALL missing required columns, not just the
            # first one the structural pass tripped on
            if not partial:
                for col_def in self._schema.columns:
                    if col_def.nullable or col_def.primary_key:
                        continue
                    if pre.get(col_def.name, None) is None and (
                        col_def.default is None
                    ):
                        if col_def.name not in missing:
                            missing.append(col_def.name)
            if field != "*" and field not in missing:
                missing.append(field)
            return ValidationResult(
                ok=False, issues=issues,
                missing_fields=sorted(set(missing)),
            )

        # 2. required-extra fields (absent fields in partial mode are
        #    expected — the caller is only sending some columns)
        for col in self._required_extra:
            if col not in clean:
                if partial:
                    continue
                missing.append(col)
                issues.append(
                    ValidationIssue(col, "REQUIRED",
                                    "required field missing")
                )
            elif clean[col] in (None, ""):
                missing.append(col)
                issues.append(
                    ValidationIssue(col, "REQUIRED",
                                    "required field is empty")
                )

        # 3. (MISSING sentinels already extracted in step 0)

        # 4. money columns
        for col, cur_col in self._money_cols.items():
            if col not in clean or clean[col] is None:
                continue
            value = clean[col]
            currency = (
                clean.get(cur_col, "USD")
                if isinstance(cur_col, str) and cur_col in clean
                else (cur_col if isinstance(cur_col, str) else "USD")
            )
            try:
                money = (
                    value if isinstance(value, Money)
                    else Money(value, str(currency or "USD"))
                )
                clean[col] = str(money.amount)
                if cur_col in self._schema.column_names:
                    clean[cur_col] = money.currency
            except DataValidationError as exc:
                issues.append(
                    ValidationIssue(col, "MONEY", str(exc))
                )

        # 5. event-time columns
        for col in self._event_cols:
            if col not in clean or clean[col] in (None, ""):
                continue
            try:
                clean[col] = validate_event_time(clean[col], field_name=col)
            except DataValidationError as exc:
                issues.append(
                    ValidationIssue(col, "EVENT_TIME", str(exc))
                )

        # 6. nullability check for PRESENT columns only (partial mode
        #    must not flag columns the caller simply did not send)
        for col_def in self._schema.columns:
            if col_def.nullable or col_def.primary_key:
                continue
            if col_def.name not in clean:
                continue
            if clean.get(col_def.name) is None:
                if col_def.name not in missing:
                    missing.append(col_def.name)
                issues.append(
                    ValidationIssue(col_def.name, "NOT_NULL",
                                    "null not allowed")
                )

        return ValidationResult(
            ok=not issues,
            record=clean,
            issues=issues,
            warnings=warnings,
            missing_fields=sorted(set(missing)),
        )


class QuarantineStore:
    """Holds invalid records with their issues (never mixed with data)."""

    def __init__(self, engine: DatabaseEngine | None = None) -> None:
        self._engine = engine
        self._lock = threading.RLock()
        self._rows: list[dict[str, Any]] = []
        if engine is not None:
            engine.execute(
                "CREATE TABLE IF NOT EXISTS _data_quarantine ("
                " id INTEGER PRIMARY KEY AUTOINCREMENT,"
                " namespace TEXT NOT NULL,"
                " table_name TEXT NOT NULL,"
                " recorded_at TEXT NOT NULL,"
                " issues TEXT NOT NULL,"
                " payload TEXT NOT NULL"
                ")"
            )

    def quarantine(
        self,
        table: str,
        payload: Mapping[str, Any],
        issues: Sequence[ValidationIssue],
        *,
        namespace: str = "default",
    ) -> int:
        validate_namespace(namespace)
        from .versioning import utcnow_iso

        entry = {
            "namespace": namespace,
            "table": table,
            "recorded_at": utcnow_iso(),
            "issues": [i.as_dict() for i in issues],
            "payload": json_safe(dict(payload)),
        }
        with self._lock:
            if self._engine is not None:
                cur = self._engine.execute(
                    "INSERT INTO _data_quarantine "
                    "(namespace, table_name, recorded_at, issues, payload) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (
                        namespace, table, entry["recorded_at"],
                        json.dumps(entry["issues"], sort_keys=True),
                        json.dumps(entry["payload"], sort_keys=True,
                                   default=str),
                    ),
                )
                return int(cur.lastrowid or 0)
            self._rows.append(entry)
            return len(self._rows)

    def entries(
        self, *, namespace: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self._lock:
            if self._engine is None:
                rows = list(self._rows)
            else:
                sql = (
                    "SELECT * FROM _data_quarantine WHERE 1=1"
                )
                params: list[Any] = []
                if namespace is not None:
                    sql += " AND namespace = ?"
                    params.append(namespace)
                sql += " ORDER BY id DESC LIMIT ?"
                params.append(limit)
                rows = [
                    {
                        "id": r["id"],
                        "namespace": r["namespace"],
                        "table": r["table_name"],
                        "recorded_at": r["recorded_at"],
                        "issues": json.loads(r["issues"]),
                        "payload": json.loads(r["payload"]),
                    }
                    for r in self._engine.query(sql, params)
                ]
                return rows
        if namespace is not None:
            rows = [r for r in rows if r["namespace"] == namespace]
        return rows[:limit]

    def count(self) -> int:
        with self._lock:
            if self._engine is None:
                return len(self._rows)
            row = self._engine.query_one(
                "SELECT COUNT(*) AS n FROM _data_quarantine"
            )
            return int(row["n"]) if row else 0

    def clear(self) -> int:
        with self._lock:
            if self._engine is None:
                n = len(self._rows)
                self._rows.clear()
                return n
            cur = self._engine.execute(
                "DELETE FROM _data_quarantine"
            )
            return cur.rowcount


def quality_report(
    rows: Iterable[Mapping[str, Any]],
    schema: TableSchema,
    *,
    key_columns: Sequence[str] = (),
) -> dict[str, Any]:
    """Summarise a batch: counts, null rates, duplicates, validity."""
    total = 0
    null_counts: dict[str, int] = {c: 0 for c in schema.column_names}
    seen_keys: dict[tuple, int] = {}
    duplicates = 0
    empty_rows = 0

    for row in rows:
        total += 1
        if not row:
            empty_rows += 1
            continue
        for col in schema.column_names:
            if row.get(col) is None:
                null_counts[col] += 1
        if key_columns:
            key = tuple(row.get(c) for c in key_columns)
            if key in seen_keys:
                duplicates += 1
            else:
                seen_keys[key] = total

    null_rates = {
        c: round(null_counts[c] / total, 4) if total else 0.0
        for c in null_counts
    }
    return {
        "total": total,
        "duplicates": duplicates,
        "unique_keys": len(seen_keys),
        "empty_rows": empty_rows,
        "null_counts": null_counts,
        "null_rates": null_rates,
        "columns": list(schema.column_names),
        "key_columns": list(key_columns),
    }
