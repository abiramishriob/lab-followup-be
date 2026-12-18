"""Worklist rules (U3): which Results are open (BR12), both overdue clocks
(BR13), the priority score (BR14), stable ordering (BR15), reason/next-step
(BR16), and the one response-building chokepoint `build_worklist_item`
(security-design Q1, NFR6.12-NFR6.13).

Per the NFR design's Q2 decision this module is isolated: it shares no code
with `loader.py` (U1/U2) or U4's eventual marking service, and holds no state
between calls — every function takes the row and `as_of` it needs and computes
fresh (logical-components.md "Isolation and shared resources"). `as_of` is
always passed in explicitly, never read from the system clock here, so every
function stays deterministic for tests (tech-stack-decisions.md).

Bands, scores, reasons and steps are demo sorting rules from the team's own
catalogue, never a clinical judgement (project rules, NFR5). Reason and
next_step are drawn only from the fixed FR9 list (BR16.3); no wording is ever
built from free text (NFR5.2).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from resultloop.service.banding import catalogue_entry, parse_real_date

ScorePartName = Literal[
    "Test weight",
    "Band",
    "Retest ordered",
    "Days overdue",
    "Missing information",
    "Unanswered contacts",
]

_RETEST_ACTION = "repeat test"
_DAYS_OVERDUE_CAP = 7  # BR14.5: capped at 7 in the score only, uncapped on display.


@dataclass(frozen=True)
class ScorePart:
    """One line of a priority score's breakdown (entities.md ScorePart;
    FR8.3, "Why this rank"). A part with 0 points is never built (BR14.1).
    """

    part: ScorePartName
    points: int


def _missing_list(row: dict[str, Any]) -> list[str]:
    """Row's `missing_information` flags (BR9.1), stored as a JSON list."""
    raw = row.get("missing_information")
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    return [str(item) for item in parsed] if isinstance(parsed, list) else []


def _is_pending(row: dict[str, Any]) -> bool:
    """No real `date_resulted` yet (BR12.2, BR13.1)."""
    return parse_real_date(row.get("date_resulted")) is None


def _is_retest_ordered(row: dict[str, Any]) -> bool:
    """FR7.3: `followup_action` reads "repeat test", case-insensitive."""
    return (row.get("followup_action") or "").strip().casefold() == _RETEST_ACTION


def _is_reviewed_no_action(row: dict[str, Any]) -> bool:
    """BR12.5: reviewed, with neither a follow-up action nor note recorded."""
    reviewed = (row.get("date_reviewed") or "").strip()
    action = (row.get("followup_action") or "").strip()
    note = (row.get("followup_note") or "").strip()
    return bool(reviewed) and not action and not note


def _has_followup_note(row: dict[str, Any]) -> bool:
    return bool((row.get("followup_note") or "").strip())


def is_open_row(row: dict[str, Any], as_of: date) -> bool:
    """Whether a stored Result is an open item (BR12.1-BR12.6).

    U3 stores no closing mark itself (U4 owns marks): every row here is
    treated as having none, per the plan's note that BR12.6 is handed off to
    U4 as an N/A until the marking service exists.
    """
    if _missing_list(row):
        return True  # BR12.4: flagged is always open.
    band_value = row.get("band")
    if band_value in ("Borderline", "Abnormal"):
        return True  # BR12.1
    if _is_pending(row):
        return days_overdue(row, as_of) is not None  # BR12.2
    if band_value == "Normal":
        return True  # BR12.3
    return _is_reviewed_no_action(row)  # BR12.5


def days_overdue(row: dict[str, Any], as_of: date) -> int | None:
    """The shown `days_overdue` (BR13.1-BR13.3): the result-overdue count
    while pending, or the follow-up-overdue count once resulted and
    Borderline/Abnormal; `None` when neither clock applies. The first overdue
    day counts as 1 (Q5); uncapped (BR14.5 caps only the score contribution).
    """
    entry = catalogue_entry(row.get("test_type"))
    if entry is None:
        return None
    limit = entry.result_time_days + 1  # the one buffer day.
    if _is_pending(row):
        ordered = parse_real_date(row.get("date_ordered"))
        if ordered is None:
            return None
        elapsed = (as_of - ordered).days
        return elapsed - limit + 1 if elapsed >= limit else None
    if row.get("band") not in ("Borderline", "Abnormal"):
        return None
    resulted = parse_real_date(row.get("date_resulted"))
    if resulted is None:
        return None
    elapsed = (as_of - resulted).days
    return elapsed - limit + 1 if elapsed >= limit else None


def _qualifies_for_weight_and_retest(row: dict[str, Any], overdue: int | None) -> bool:
    """BR14.2's condition, also used to gate BR14.4 (retest ordered) so a
    Normal, complete, on-time item never earns points from a stray
    `followup_action` value (BR14.8's zero-score guarantee).
    """
    return row.get("band") in ("Borderline", "Abnormal") or overdue is not None


def score_item(
    row: dict[str, Any], as_of: date, unanswered_count: int
) -> tuple[int, list[ScorePart], str, str]:
    """The priority score, its breakdown, reason and next step (BR14.1-BR14.8,
    BR16.1-BR16.3) for one open item. ``unanswered_count`` is the patient's
    count from U4's stubbed interface (0 until U4 ships, BR14.7).
    """
    overdue = days_overdue(row, as_of)
    band_value = row.get("band")
    missing = _missing_list(row)
    qualifies = _qualifies_for_weight_and_retest(row, overdue)

    parts: list[ScorePart] = []
    entry = catalogue_entry(row.get("test_type"))
    if qualifies and entry is not None:
        parts.append(ScorePart("Test weight", entry.weight * 2))  # BR14.2
    if band_value == "Borderline":
        parts.append(ScorePart("Band", 1))  # BR14.3
    elif band_value == "Abnormal":
        parts.append(ScorePart("Band", 4))  # BR14.3
    if qualifies and _is_retest_ordered(row):
        parts.append(ScorePart("Retest ordered", 3))  # BR14.4
    if overdue is not None:
        parts.append(ScorePart("Days overdue", min(overdue, _DAYS_OVERDUE_CAP)))  # BR14.5
    if missing:
        parts.append(ScorePart("Missing information", 3))  # BR14.6
    qualifies_for_contacts = qualifies or bool(missing)  # BR14.7's narrowing (Q3)
    if qualifies_for_contacts and unanswered_count > 0:
        parts.append(ScorePart("Unanswered contacts", unanswered_count * 2))  # BR14.7

    score = sum(part.points for part in parts)
    reason, next_step = reason_and_next_step(row, as_of, unanswered_count, overdue=overdue)
    return score, parts, reason, next_step


def unanswered_contacts(patient_ids: list[str]) -> dict[str, int]:
    """U4's eventual interface (entities.md, BR14.7): always 0 until U4
    ships. Called once per worklist query with the full, batched patient-id
    set (functional-spec Q3), never once per item.
    """
    return {}


def reason_and_next_step(
    row: dict[str, Any], as_of: date, unanswered_count: int, *, overdue: int | None = None
) -> tuple[str, str]:
    """BR16.1: the reason joins every matching FR9 phrase, in FR9's table
    order; the step is that of the first match, unless BR16.2's unanswered-
    calls override applies. No wording outside FR9 is ever built (BR16.3).
    """
    if overdue is None:
        overdue = days_overdue(row, as_of)
    band_value = row.get("band")
    missing = _missing_list(row)
    pending = _is_pending(row)
    retest = _is_retest_ordered(row)

    # (matched, reason phrase, next_step or None when the condition adds to
    # the reason only), in FR9's table order.
    conditions: list[tuple[bool, str, str | None]] = [
        (
            bool(missing),
            f"Missing information: {', '.join(missing)}",
            "Check with lab",
        ),
        (
            pending and overdue is not None,
            f"Result overdue by {overdue} days",
            "Rebook test",
        ),
        (
            band_value == "Abnormal" and retest,
            "Abnormal result, retest ordered",
            "Call patient to rebook",
        ),
        (
            band_value == "Abnormal" and not retest,
            "Abnormal result, no follow-up recorded",
            "Ask clinician",
        ),
        (
            band_value == "Borderline",
            "Borderline result, no follow-up recorded",
            "Ask clinician",
        ),
        (
            _is_reviewed_no_action(row),
            "Reviewed by clinician, no action recorded",
            "Inform patient of the clinician's review",
        ),
        (
            unanswered_count > 0,
            f"Patient not reached {unanswered_count} times",
            "Call patient again",
        ),
        (
            _has_followup_note(row) and band_value in ("Borderline", "Abnormal"),
            "Follow-up note needs checking",
            None,
        ),
        (
            band_value == "Normal" and not missing and overdue is None,
            "Normal result",
            "Mark No Action Needed",
        ),
    ]
    reason = "; ".join(text for matched, text, _step in conditions if matched)
    next_step = next((step for matched, _text, step in conditions if matched and step), "")
    if unanswered_count > 0:
        next_step = "Call patient again"  # BR16.2: overrides every other condition's step.
    return reason, next_step


def sort_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """BR15.1-BR15.2: score descending, then the older date first, then the
    lower patient ID — a total, stable order given a unique patient_id per
    result row. Each item needs `score`, `patient_id`, and `date_resulted`
    and/or `date_ordered`.
    """

    def sort_key(item: dict[str, Any]) -> tuple[int, str, str]:
        date_key = item.get("date_resulted") or item.get("date_ordered") or ""
        return (-int(item["score"]), date_key, str(item["patient_id"]))

    return sorted(items, key=sort_key)


# BR17.4/entities.md: the declared WorklistItem text fields `build_worklist_item`
# reads straight off the stored row and returns as plain string fields
# (security-design NFR6.12); there is no `notes` field, and `followup_note` /
# `urgency_note` are never read or returned here.
_PLAIN_TEXT_FIELDS = ("patient_name", "lab", "lab_range", "ordering_clinician")


def build_worklist_item(row: dict[str, Any], as_of: date, unanswered_count: int) -> dict[str, Any]:
    """The one function both `GET /worklist` and `GET /results/{id}` call to
    build a WorklistItem (security-design Q1): reads the declared plain-text
    fields, composes the computed fields from the fixed vocab in BR14/BR16,
    and carries `date_resulted` along only for `sort_items`'s own use (it is
    not part of the published shape and Pydantic drops it, extra="ignore").
    """
    score, parts, reason, next_step = score_item(row, as_of, unanswered_count)
    band_value = row.get("band")
    item: dict[str, Any] = {
        "result_id": row["result_id"],
        "patient_id": row["patient_id"],
        "test_type": row.get("test_type"),
        "value": row.get("value"),
        "unit": row.get("unit"),
        "band": band_value if band_value in ("Normal", "Borderline", "Abnormal") else None,
        "date_ordered": row.get("date_ordered"),
        "date_resulted": row.get("date_resulted"),  # sort_items only; not published.
        "days_overdue": days_overdue(row, as_of),
        "score": score,
        "score_parts": [{"part": p.part, "points": p.points} for p in parts],
        "reason": reason,
        "next_step": next_step,
        "unanswered_contacts": unanswered_count if unanswered_count > 0 else None,
    }
    for field in _PLAIN_TEXT_FIELDS:
        item[field] = row.get(field)
    return item
