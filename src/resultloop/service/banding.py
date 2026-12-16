"""The team catalogue and the U1 band (BR2.1-BR2.3).

These are demo sorting rules from the team's own catalogue (FR1), never a
clinical judgement. The lab's printed range is never used (BR2.1). Pure
functions with no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Band = Literal["Abnormal", "NotAbnormal", "Unbanded"]
ValueKind = Literal["number", "category", "finding"]

ABNORMAL: Band = "Abnormal"
NOT_ABNORMAL: Band = "NotAbnormal"
UNBANDED: Band = "Unbanded"


@dataclass(frozen=True)
class CatalogueEntry:
    test_type: str
    unit: str
    value_kind: ValueKind
    # Takes the value already read for this kind; True when it meets the
    # catalogue's Abnormal column, edges inclusive as written (FR1.2).
    is_abnormal: Callable[[Decimal | int | str], bool]


def _d(text: str) -> Decimal:
    return Decimal(text)


# FR1 / BR2.1 Abnormal column, one place in the back end (FR1.1).
CATALOGUE: tuple[CatalogueEntry, ...] = (
    CatalogueEntry("Haemoglobin", "g/dL", "number", lambda v: v < _d("10.0") or v > _d("18.0")),
    CatalogueEntry(
        "Fasting blood glucose", "mg/dL", "number", lambda v: v < _d("70") or v >= _d("126")
    ),
    CatalogueEntry("HbA1c", "%", "number", lambda v: v >= _d("6.5")),
    CatalogueEntry("LDL cholesterol", "mg/dL", "number", lambda v: v >= _d("160")),
    CatalogueEntry("TSH", "mIU/L", "number", lambda v: v < _d("0.1") or v > _d("10.0")),
    CatalogueEntry("Creatinine", "mg/dL", "number", lambda v: v > _d("1.5")),
    CatalogueEntry("ALT", "U/L", "number", lambda v: v > _d("100")),
    CatalogueEntry("Potassium", "mmol/L", "number", lambda v: v < _d("3.0") or v > _d("5.5")),
    CatalogueEntry("Screening mammogram", "category", "category", lambda v: v in (4, 5)),
    CatalogueEntry("Chest CT scan", "finding", "finding", lambda v: v == "suspicious"),
)


def _key(text: str) -> str:
    """Case- and surrounding-space-insensitive match key (BR2.2)."""
    return text.strip().casefold()


_BY_TEST_TYPE: Mapping[str, CatalogueEntry] = {_key(e.test_type): e for e in CATALOGUE}

_PLAIN_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MAMMOGRAM = re.compile(r"[1-5]")
_CT_FINDINGS = frozenset({"no finding", "indeterminate", "suspicious"})


def _is_real_date(text: str) -> bool:
    """A year-month-day date that exists (functional-spec assumption)."""
    candidate = text.strip()
    if not _ISO_DATE.fullmatch(candidate):
        return False
    try:
        date.fromisoformat(candidate)
    except ValueError:
        return False
    return True


def _read_value(entry: CatalogueEntry, raw: str) -> Decimal | int | str | None:
    """The value read for its kind, or None when it does not read (BR2.2)."""
    text = raw.strip()
    if entry.value_kind == "number":
        return Decimal(text) if _PLAIN_DECIMAL.fullmatch(text) else None
    if entry.value_kind == "category":
        return int(text) if _MAMMOGRAM.fullmatch(text) else None
    finding = _key(text)
    return finding if finding in _CT_FINDINGS else None


def band(row: Mapping[str, str | None]) -> Band:
    """The U1 band of one row.

    BR2.2: bandable only when the test type is in the catalogue, the result
    date is a real date, the value reads for that test, and a number test's
    unit is the catalogue unit. BR2.3: no result date means Unbanded.
    """
    entry = _BY_TEST_TYPE.get(_key(row.get("test_type") or ""))
    if entry is None:
        return UNBANDED
    if not _is_real_date(row.get("date_resulted") or ""):
        return UNBANDED
    if entry.value_kind == "number" and _key(row.get("unit") or "") != _key(entry.unit):
        return UNBANDED
    value = _read_value(entry, row.get("value") or "")
    if value is None:
        return UNBANDED
    return ABNORMAL if entry.is_abnormal(value) else NOT_ABNORMAL
