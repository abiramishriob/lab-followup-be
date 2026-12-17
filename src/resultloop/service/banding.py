"""The team catalogue and the band decision (BR2.1-BR2.3, U1; BR11.1-BR11.2, U3).

These are demo sorting rules from the team's own catalogue (FR1), never a
clinical judgement. The lab's printed range is never used (BR2.1, BR11.2).
Pure functions with no I/O.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

Band = Literal["Normal", "Borderline", "Abnormal", "Unbanded"]
ValueKind = Literal["number", "category", "finding"]

NORMAL: Band = "Normal"
BORDERLINE: Band = "Borderline"
ABNORMAL: Band = "Abnormal"
UNBANDED: Band = "Unbanded"


@dataclass(frozen=True)
class CatalogueEntry:
    test_type: str
    unit: str
    value_kind: ValueKind
    # Takes the value already read for this kind; True when it meets the
    # catalogue's Normal/Abnormal column, edges inclusive as written (FR1.2).
    is_normal: Callable[[Decimal | int | str], bool]
    is_abnormal: Callable[[Decimal | int | str], bool]
    # BR11.1/entities.md added_attributes: the catalogue's own printed ranges,
    # for documentation and display, not read by band() itself (band() derives
    # Borderline as "neither Normal nor Abnormal", which is exactly FR1.2's
    # "falls between two listed bands" rule for every entry below).
    normal_range: str
    borderline_range: str
    result_time_days: int
    weight: int


def _d(text: str) -> Decimal:
    return Decimal(text)


# FR1, one place in the back end (FR1.1). Columns: Normal, Abnormal (the
# catalogue's own two explicit columns); Borderline is never tested directly
# because FR1.2 defines it as "the rest" (either the table's own Borderline
# range or a value that falls between two listed bands) — see band() below.
CATALOGUE: tuple[CatalogueEntry, ...] = (
    CatalogueEntry(
        "Haemoglobin",
        "g/dL",
        "number",
        lambda v: _d("12.0") <= v <= _d("17.0"),
        lambda v: v < _d("10.0") or v > _d("18.0"),
        "12.0-17.0",
        "10.0-11.9 or 17.1-18.0",
        1,
        2,
    ),
    CatalogueEntry(
        "Fasting blood glucose",
        "mg/dL",
        "number",
        lambda v: _d("70") <= v <= _d("99"),
        lambda v: v < _d("70") or v >= _d("126"),
        "70-99",
        "100-125",
        1,
        3,
    ),
    CatalogueEntry(
        "HbA1c",
        "%",
        "number",
        lambda v: v < _d("5.7"),
        lambda v: v >= _d("6.5"),
        "< 5.7",
        "5.7-6.4",
        2,
        3,
    ),
    CatalogueEntry(
        "LDL cholesterol",
        "mg/dL",
        "number",
        lambda v: v < _d("130"),
        lambda v: v >= _d("160"),
        "< 130",
        "130-159",
        1,
        2,
    ),
    CatalogueEntry(
        "TSH",
        "mIU/L",
        "number",
        lambda v: _d("0.4") <= v <= _d("4.0"),
        lambda v: v < _d("0.1") or v > _d("10.0"),
        "0.4-4.0",
        "0.1-0.39 or 4.1-10.0",
        2,
        2,
    ),
    CatalogueEntry(
        "Creatinine",
        "mg/dL",
        "number",
        lambda v: _d("0.6") <= v <= _d("1.2"),
        lambda v: v > _d("1.5"),
        "0.6-1.2",
        "1.3-1.5",
        1,
        4,
    ),
    CatalogueEntry(
        "ALT",
        "U/L",
        "number",
        lambda v: _d("7") <= v <= _d("56"),
        lambda v: v > _d("100"),
        "7-56",
        "57-100",
        1,
        3,
    ),
    CatalogueEntry(
        "Potassium",
        "mmol/L",
        "number",
        lambda v: _d("3.5") <= v <= _d("5.0"),
        lambda v: v < _d("3.0") or v > _d("5.5"),
        "3.5-5.0",
        "3.0-3.4 or 5.1-5.5",
        1,
        5,
    ),
    CatalogueEntry(
        "Screening mammogram",
        "category",
        "category",
        lambda v: v in (1, 2),
        lambda v: v in (4, 5),
        "1-2",
        "3",
        5,
        5,
    ),
    CatalogueEntry(
        "Chest CT scan",
        "finding",
        "finding",
        lambda v: v == "no finding",
        lambda v: v == "suspicious",
        "No finding",
        "Indeterminate",
        3,
        5,
    ),
)


def _key(text: str) -> str:
    """Case- and surrounding-space-insensitive match key (BR2.2)."""
    return text.strip().casefold()


_BY_TEST_TYPE: Mapping[str, CatalogueEntry] = {_key(e.test_type): e for e in CATALOGUE}


def catalogue_entry(test_type: str | None) -> CatalogueEntry | None:
    """The catalogue entry for a test type (case/space-insensitive, BR2.2), or
    ``None`` when it is not one of the 10 (FR1.3). Used by U3's
    ``worklist_rules`` for the overdue limit (BR13) and score weight (BR14.2).
    """
    return _BY_TEST_TYPE.get(_key(test_type or ""))


_PLAIN_DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")
_MAMMOGRAM = re.compile(r"[1-5]")
# BR9.2: a case-insensitive leading "BI-RADS " or "Category " is stripped
# before the 1-5 check; the bare number alone (U1) still reads too.
_MAMMOGRAM_PREFIX = re.compile(r"^(?:bi-rads|category) ", re.IGNORECASE)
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


def parse_real_date(text: str | None) -> date | None:
    """The real year-month-day date ``text`` names, or ``None`` when it is
    blank, unreadable, or not a real date. Shared with U3's ``worklist_rules``
    so both modules read a date field the same way (BR9.4's date check).
    """
    value = text or ""
    return date.fromisoformat(value.strip()) if _is_real_date(value) else None


def _read_value(entry: CatalogueEntry, raw: str) -> Decimal | int | str | None:
    """The value read for its kind, or None when it does not read (BR2.2,
    extended by BR9.2 for the mammogram prefix).
    """
    text = raw.strip()
    if entry.value_kind == "number":
        return Decimal(text) if _PLAIN_DECIMAL.fullmatch(text) else None
    if entry.value_kind == "category":
        candidate = _MAMMOGRAM_PREFIX.sub("", text)
        return int(candidate) if _MAMMOGRAM.fullmatch(candidate) else None
    finding = _key(text)
    return finding if finding in _CT_FINDINGS else None


def _date_ordered_fails(text: str, as_of: date) -> bool:
    """BR9.4: date_ordered fails when it is not a real date, or lies after
    the as-of date.
    """
    if not _is_real_date(text):
        return True
    return date.fromisoformat(text.strip()) > as_of


def missing_information(row: Mapping[str, str | None], as_of: date) -> list[str]:
    """U2's human-readable flag list (BR9.1), independent of banding.

    In order: "Unknown test type" (test_type not one of the 10 catalogue
    names); "date_ordered" (empty, unreadable, or after ``as_of``, BR9.4);
    "value" (date_resulted present but the value fails to read for its test
    type per BR9.2/BR9.3, or test_type itself is unreadable). Empty when none
    apply.
    """
    reasons: list[str] = []
    entry = _BY_TEST_TYPE.get(_key(row.get("test_type") or ""))
    if entry is None:
        reasons.append("Unknown test type")
    if _date_ordered_fails(row.get("date_ordered") or "", as_of):
        reasons.append("date_ordered")
    date_resulted = (row.get("date_resulted") or "").strip()
    if date_resulted and (entry is None or _value_fails(entry, row)):
        reasons.append("value")
    return reasons


def _value_fails(entry: CatalogueEntry, row: Mapping[str, str | None]) -> bool:
    if entry.value_kind == "number" and _key(row.get("unit") or "") != _key(entry.unit):
        return True
    return _read_value(entry, row.get("value") or "") is None


def band(row: Mapping[str, str | None]) -> Band:
    """The full three-way band of one row (BR11.1), replacing U1's two-way split.

    BR2.2: bandable only when the test type is in the catalogue, the result
    date is a real date, the value reads for that test, and a number test's
    unit is the catalogue unit. BR2.3: no result date means Unbanded. Once
    bandable: Normal when the catalogue's own Normal column contains the
    value, Abnormal when its Abnormal column does, else Borderline — which is
    exactly FR1.2's "a value between two listed bands is Borderline" (the
    catalogue's own Borderline column and every gap between Normal and
    Abnormal are the same "neither Normal nor Abnormal" case).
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
    if entry.is_normal(value):
        return NORMAL
    if entry.is_abnormal(value):
        return ABNORMAL
    return BORDERLINE
