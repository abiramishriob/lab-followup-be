"""U3's worklist rules: overdue clocks (BR13), priority score (BR14),
reason/next-step (BR16), stable ordering (BR15) and the one response-building
chokepoint `build_worklist_item` (security-design Q1).
"""

import json
from datetime import date

from resultloop.service.worklist_rules import (
    ScorePart,
    build_worklist_item,
    days_overdue,
    is_open_row,
    reason_and_next_step,
    score_item,
    sort_items,
    unanswered_contacts,
)

AS_OF = date(2026, 12, 17)


def row(**overrides) -> dict:
    """A resulted, Abnormal Haemoglobin row with no missing information or
    follow-up, as a baseline; override any field.
    """
    base = {
        "result_id": "r-1",
        "patient_id": "SYN-0001",
        "patient_name": "Test Patient A",
        "test_type": "Haemoglobin",
        "value": "8.9",
        "unit": "g/dL",
        "lab": "Synthetic Lab",
        "lab_range": "12.0-17.0",
        "ordering_clinician": "Dr Example",
        "date_ordered": "2026-12-01",
        "date_resulted": "2026-12-02",
        "date_reviewed": None,
        "followup_action": None,
        "followup_note": None,
        "band": "Abnormal",
        "missing_information": "[]",
    }
    base.update(overrides)
    return base


# ---- BR13: overdue clocks ----


def test_days_overdue_pending_result_overdue_counts_first_day_as_one():
    # Haemoglobin: result_time_days=1, limit=2.
    pending = row(date_resulted=None, band="Unbanded", date_ordered="2026-12-15")  # 2 days ago
    assert days_overdue(pending, AS_OF) == 1
    not_yet = row(date_resulted=None, band="Unbanded", date_ordered="2026-12-16")  # 1 day ago
    assert days_overdue(not_yet, AS_OF) is None
    exactly_at_limit = row(date_resulted=None, band="Unbanded", date_ordered="2026-12-13")
    assert days_overdue(exactly_at_limit, AS_OF) == 3


def test_days_overdue_follow_up_overdue_counts_first_day_as_one():
    overdue = row(band="Abnormal", date_resulted="2026-12-15")  # 2 days ago, limit 2
    assert days_overdue(overdue, AS_OF) == 1
    not_yet = row(band="Abnormal", date_resulted="2026-12-16")
    assert days_overdue(not_yet, AS_OF) is None


def test_days_overdue_only_one_clock_ever_applies():
    # A pending item has no date_resulted, so only BR13.1 can apply.
    pending = row(date_resulted=None, band="Unbanded", date_ordered="2026-12-01")
    assert days_overdue(pending, AS_OF) is not None
    # A resulted, Normal item is neither pending nor Borderline/Abnormal: no clock.
    normal = row(band="Normal", date_resulted="2026-11-01")
    assert days_overdue(normal, AS_OF) is None


def test_days_overdue_is_none_for_an_unknown_test_type():
    unknown = row(test_type="Not A Real Test", band="Unbanded", date_resulted=None)
    assert days_overdue(unknown, AS_OF) is None


def test_days_overdue_follow_up_clock_needs_borderline_or_abnormal_band():
    reviewed_unbanded = row(band="Unbanded", date_resulted="2026-12-01", date_reviewed="2026-12-05")
    assert days_overdue(reviewed_unbanded, AS_OF) is None


# ---- BR14: priority score ----


def test_score_item_each_part_in_isolation():
    # Borderline, no overdue, no retest, no missing info, no contacts:
    # Test weight (qualifies via band) + Band(1).
    borderline = row(band="Borderline", date_resulted="2026-12-16")
    score, parts, _reason, _step = score_item(borderline, AS_OF, 0)
    assert ScorePart("Test weight", 4) in parts  # Haemoglobin weight 2 * 2
    assert ScorePart("Band", 1) in parts
    assert score == 5


def test_score_item_abnormal_band_points_and_retest():
    retest = row(band="Abnormal", date_resulted="2026-12-16", followup_action="repeat test")
    score, parts, _reason, _step = score_item(retest, AS_OF, 0)
    assert ScorePart("Band", 4) in parts
    assert ScorePart("Retest ordered", 3) in parts
    assert score == 4 + 4 + 3  # weight(4) + band(4) + retest(3)


def test_score_item_days_overdue_capped_at_seven():
    very_overdue = row(band="Abnormal", date_resulted="2026-12-01")  # well over 7 days overdue
    overdue_days = days_overdue(very_overdue, AS_OF)
    assert overdue_days is not None and overdue_days > 7
    _score, parts, _reason, _step = score_item(very_overdue, AS_OF, 0)
    assert ScorePart("Days overdue", 7) in parts


def test_score_item_missing_information_adds_three():
    flagged = row(band="Unbanded", missing_information='["value"]', date_resulted="2026-12-16")
    _score, parts, _reason, _step = score_item(flagged, AS_OF, 0)
    assert ScorePart("Missing information", 3) in parts


def test_score_item_unanswered_contacts_two_each_narrowed_br14_7():
    abnormal = row(band="Abnormal", date_resulted="2026-12-16")
    _score, parts, _reason, _step = score_item(abnormal, AS_OF, 3)
    assert ScorePart("Unanswered contacts", 6) in parts
    # BR14.8/Q3: a plain Normal, complete, on-time item never gets this part,
    # even with unanswered contacts.
    normal = row(band="Normal", date_resulted="2026-12-16")
    _score, parts, _reason, _step = score_item(normal, AS_OF, 3)
    assert all(p.part != "Unanswered contacts" for p in parts)


def test_score_item_br14_8_normal_complete_on_time_scores_exactly_zero():
    normal = row(band="Normal", date_resulted="2026-12-16")
    score, parts, _reason, _step = score_item(normal, AS_OF, 0)
    assert score == 0
    assert parts == []


def test_score_item_sum_matches_br14_1():
    abnormal_retest_overdue = row(
        band="Abnormal", date_resulted="2026-12-01", followup_action="repeat test"
    )
    score, parts, _reason, _step = score_item(abnormal_retest_overdue, AS_OF, 2)
    assert score == sum(p.points for p in parts)
    assert score > 0


# ---- BR16: reason and next step ----


def test_reason_and_next_step_joins_matches_in_fr9_table_order():
    reviewed = row(
        band="Unbanded",
        date_resulted="2026-12-16",
        date_reviewed="2026-12-16",
        followup_action=None,
        followup_note=None,
    )
    reason, step = reason_and_next_step(reviewed, AS_OF, 0)
    assert reason == "Reviewed by clinician, no action recorded"
    assert step == "Inform patient of the clinician's review"


def test_reason_and_next_step_normal_result():
    normal = row(band="Normal", date_resulted="2026-12-16")
    reason, step = reason_and_next_step(normal, AS_OF, 0)
    assert (reason, step) == ("Normal result", "Mark No Action Needed")


def test_reason_and_next_step_abnormal_with_and_without_retest():
    with_retest = row(band="Abnormal", date_resulted="2026-12-16", followup_action="repeat test")
    assert reason_and_next_step(with_retest, AS_OF, 0) == (
        "Abnormal result, retest ordered",
        "Call patient to rebook",
    )
    without_retest = row(band="Abnormal", date_resulted="2026-12-16")
    assert reason_and_next_step(without_retest, AS_OF, 0) == (
        "Abnormal result, no follow-up recorded",
        "Ask clinician",
    )


def test_reason_and_next_step_pending_past_limit():
    pending = row(date_resulted=None, band="Unbanded", date_ordered="2026-12-13")
    reason, step = reason_and_next_step(pending, AS_OF, 0)
    assert reason == "Result overdue by 3 days"
    assert step == "Rebook test"


def test_reason_and_next_step_missing_information_lists_the_fields():
    flagged = row(band="Unbanded", missing_information='["value", "date_ordered"]')
    reason, step = reason_and_next_step(flagged, AS_OF, 0)
    assert reason == "Missing information: value, date_ordered"
    assert step == "Check with lab"


def test_reason_and_next_step_br16_2_unanswered_calls_overrides_every_step():
    # The override applies whatever the band (Q4), and the reason still
    # includes the "Patient not reached" phrase via BR16.1's join.
    normal = row(band="Normal", date_resulted="2026-12-16")
    reason, step = reason_and_next_step(normal, AS_OF, 2)
    assert "Patient not reached 2 times" in reason
    assert step == "Call patient again"

    abnormal = row(band="Abnormal", date_resulted="2026-12-16")
    _reason, step = reason_and_next_step(abnormal, AS_OF, 1)
    assert step == "Call patient again"


def test_unanswered_contacts_stub_always_returns_empty():
    assert unanswered_contacts(["SYN-0001", "SYN-0002"]) == {}


# ---- BR15: stable ordering ----


def test_sort_items_orders_by_score_then_date_then_patient_id():
    items = [
        {"score": 1, "date_resulted": "2026-12-05", "patient_id": "SYN-0003"},
        {"score": 5, "date_resulted": "2026-12-05", "patient_id": "SYN-0001"},
        {"score": 5, "date_resulted": "2026-12-01", "patient_id": "SYN-0002"},
        {"score": 5, "date_resulted": "2026-12-01", "patient_id": "SYN-0001"},
    ]
    ordered = sort_items(items)
    assert [i["patient_id"] for i in ordered] == ["SYN-0001", "SYN-0002", "SYN-0001", "SYN-0003"]


def test_sort_items_is_stable_across_repeated_calls():
    items = [
        {"score": 2, "date_ordered": "2026-12-01", "patient_id": "SYN-0002"},
        {"score": 2, "date_ordered": "2026-12-01", "patient_id": "SYN-0001"},
    ]
    first = [i["patient_id"] for i in sort_items(items)]
    second = [i["patient_id"] for i in sort_items(items)]
    assert first == second == ["SYN-0001", "SYN-0002"]


def test_sort_items_falls_back_to_date_ordered_for_a_pending_item():
    items = [
        {"score": 3, "date_resulted": None, "date_ordered": "2026-12-10", "patient_id": "SYN-0001"},
        {"score": 3, "date_resulted": "2026-12-01", "date_ordered": None, "patient_id": "SYN-0002"},
    ]
    ordered = sort_items(items)
    assert [i["patient_id"] for i in ordered] == ["SYN-0002", "SYN-0001"]


# ---- build_worklist_item: the one response-building chokepoint ----


def test_build_worklist_item_has_every_br17_4_field():
    item = build_worklist_item(row(), AS_OF, 0)
    for field in (
        "result_id",
        "patient_id",
        "patient_name",
        "test_type",
        "value",
        "unit",
        "band",
        "lab",
        "lab_range",
        "ordering_clinician",
        "date_ordered",
        "days_overdue",
        "score",
        "score_parts",
        "reason",
        "next_step",
    ):
        assert field in item, field


def test_build_worklist_item_plain_text_round_trip_nfr6_12():
    crafted = "<script>alert('x')</script>"
    item = build_worklist_item(
        row(patient_name=crafted, lab=crafted, lab_range=crafted, ordering_clinician=crafted),
        AS_OF,
        0,
    )
    assert item["patient_name"] == crafted
    assert item["lab"] == crafted
    assert item["lab_range"] == crafted
    assert item["ordering_clinician"] == crafted


def test_build_worklist_item_never_reads_followup_note_or_urgency_note():
    item = build_worklist_item(
        row(followup_note="secret note text", urgency_note="also secret"), AS_OF, 0
    )
    assert "followup_note" not in item
    assert "urgency_note" not in item
    assert "notes" not in item


def test_build_worklist_item_omits_band_for_a_flagged_unbanded_item():
    flagged = row(band="Unbanded", missing_information='["value"]')
    item = build_worklist_item(flagged, AS_OF, 0)
    assert item["band"] is None


def test_build_worklist_item_score_parts_are_plain_dicts_with_fixed_vocab():
    item = build_worklist_item(row(band="Abnormal", date_resulted="2026-12-16"), AS_OF, 0)
    for part in item["score_parts"]:
        assert set(part) == {"part", "points"}
        assert part["part"] in (
            "Test weight",
            "Band",
            "Retest ordered",
            "Days overdue",
            "Missing information",
            "Unanswered contacts",
        )


def test_build_worklist_item_unanswered_contacts_omitted_while_zero():
    assert build_worklist_item(row(), AS_OF, 0)["unanswered_contacts"] is None
    assert build_worklist_item(row(), AS_OF, 2)["unanswered_contacts"] == 2


# ---- is_open_row: sanity-checked again here against the same rows score_item uses ----


def test_is_open_row_matches_the_br12_cases_used_above():
    assert is_open_row(row(band="Borderline"), AS_OF) is True
    assert is_open_row(row(band="Normal"), AS_OF) is True
    assert is_open_row(row(band="Unbanded", missing_information='["value"]'), AS_OF) is True
    assert is_open_row(row(band="Unbanded"), AS_OF) is False


def test_missing_information_parsing_tolerates_bad_json():
    broken = row(band="Unbanded", missing_information="not json")
    assert is_open_row(broken, AS_OF) is False
    reason, _step = reason_and_next_step(broken, AS_OF, 0)
    assert "Missing information" not in reason


def test_score_part_round_trips_through_json():
    # score_parts must serialize cleanly for the API layer (dict, not a dataclass).
    item = build_worklist_item(row(band="Abnormal", date_resulted="2026-12-16"), AS_OF, 0)
    json.dumps(item["score_parts"])  # must not raise
