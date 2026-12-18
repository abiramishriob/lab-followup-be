from datetime import date

import pytest

from resultloop.service.banding import CATALOGUE, band, missing_information


def row(test_type: str, value: str, unit: str, date_resulted: str = "2026-12-02", **extra):
    return {
        "test_type": test_type,
        "value": value,
        "unit": unit,
        "date_resulted": date_resulted,
        **extra,
    }


A, B, N = "Abnormal", "Borderline", "Normal"

# (test type, unit, [(value, expected)]) at and around each catalogue edge, inclusive as
# written (BR11.1). Borderline covers both the catalogue's own Borderline column and any
# gap between the Normal and Abnormal columns (FR1.2's "falls between two listed bands").
NUMERIC_EDGES = [
    (
        "Haemoglobin",
        "g/dL",
        [
            ("9.9", A),
            ("10.0", B),
            ("11.9", B),
            ("12.0", N),
            ("17.0", N),
            ("17.1", B),
            ("18.0", B),
            ("18.1", A),
        ],
    ),
    (
        "Fasting blood glucose",
        "mg/dL",
        [("69", A), ("70", N), ("99", N), ("100", B), ("125", B), ("126", A)],
    ),
    ("HbA1c", "%", [("5.69", N), ("5.7", B), ("6.4", B), ("6.5", A)]),
    ("LDL cholesterol", "mg/dL", [("129", N), ("130", B), ("159", B), ("160", A)]),
    (
        "TSH",
        "mIU/L",
        [
            ("0.09", A),
            ("0.1", B),
            ("0.39", B),
            ("0.4", N),
            ("4.0", N),
            ("4.1", B),
            ("10.0", B),
            ("10.01", A),
        ],
    ),
    (
        "Creatinine",
        "mg/dL",
        [("0.5", B), ("0.59", B), ("0.6", N), ("1.2", N), ("1.3", B), ("1.5", B), ("1.51", A)],
    ),
    ("ALT", "U/L", [("3", B), ("7", N), ("56", N), ("57", B), ("100", B), ("101", A)]),
    (
        "Potassium",
        "mmol/L",
        [
            ("2.9", A),
            ("3.0", B),
            ("3.4", B),
            ("3.5", N),
            ("5.0", N),
            ("5.1", B),
            ("5.5", B),
            ("5.6", A),
        ],
    ),
]


@pytest.mark.parametrize(
    ("test_type", "unit", "cases"), NUMERIC_EDGES, ids=[e[0] for e in NUMERIC_EDGES]
)
def test_numeric_catalogue_edges(test_type, unit, cases):
    for value, expected in cases:
        assert band(row(test_type, value, unit)) == expected, (test_type, value)


def test_catalogue_has_the_ten_test_types():
    assert [e.test_type for e in CATALOGUE] == [
        "Haemoglobin",
        "Fasting blood glucose",
        "HbA1c",
        "LDL cholesterol",
        "TSH",
        "Creatinine",
        "ALT",
        "Potassium",
        "Screening mammogram",
        "Chest CT scan",
    ]


def test_unknown_test_type_is_unbanded():
    assert band(row("Vitamin D", "5", "ng/mL")) == "Unbanded"
    assert band(row("", "5", "g/dL")) == "Unbanded"


def test_unit_mismatch_is_unbanded():
    assert band(row("Haemoglobin", "8.9", "g/L")) == "Unbanded"
    assert band(row("Potassium", "6.1", "")) == "Unbanded"


def test_blank_result_date_is_pending_and_unbanded():
    assert band(row("Haemoglobin", "8.9", "g/dL", date_resulted="")) == "Unbanded"
    assert band(row("Haemoglobin", "8.9", "g/dL", date_resulted="   ")) == "Unbanded"


def test_result_date_must_be_a_real_iso_date():
    assert band(row("Haemoglobin", "8.9", "g/dL", date_resulted="02/12/2026")) == "Unbanded"
    assert band(row("Haemoglobin", "8.9", "g/dL", date_resulted="2026-02-30")) == "Unbanded"


def test_unreadable_value_is_unbanded():
    for value in ("", "high", "-8.9", "8.9 g/dL", "1e1", ".9", "8.", "８.９"):
        assert band(row("Haemoglobin", value, "g/dL")) == "Unbanded", value


def test_mammogram_bands_one_two_normal_three_borderline_four_five_abnormal():
    assert band(row("Screening mammogram", "1", "category")) == "Normal"
    assert band(row("Screening mammogram", "2", "")) == "Normal"  # unit not checked
    assert band(row("Screening mammogram", "3", "category")) == "Borderline"
    assert band(row("Screening mammogram", "4", "category")) == "Abnormal"
    assert band(row("Screening mammogram", "5", "category")) == "Abnormal"
    for value in ("0", "6", "4.0"):
        assert band(row("Screening mammogram", value, "category")) == "Unbanded", value


def test_mammogram_bi_rads_and_category_prefixes_read_as_the_bare_number():
    # BR9.2: a case-insensitive leading "BI-RADS " or "Category " is stripped
    # before the 1-5 check; both forms below read as category 4 (Abnormal).
    for value in ("BI-RADS 4", "bi-rads 4", "Category 4", "CATEGORY 4"):
        assert band(row("Screening mammogram", value, "category")) == "Abnormal", value
    for value in ("BI-RADS4", "Category", "BI-RADS 6"):  # no space, no number, out of range
        assert band(row("Screening mammogram", value, "category")) == "Unbanded", value


def test_ct_suspicious_is_abnormal_indeterminate_is_borderline_no_finding_is_normal():
    assert band(row("Chest CT scan", "Suspicious", "finding")) == "Abnormal"
    assert band(row("Chest CT scan", "suspicious", "")) == "Abnormal"
    assert band(row("Chest CT scan", "Indeterminate", "finding")) == "Borderline"
    assert band(row("Chest CT scan", "No finding", "finding")) == "Normal"
    assert band(row("Chest CT scan", "Nodule", "finding")) == "Unbanded"


def test_case_and_space_insensitive_test_type_and_unit():
    assert band(row("  haemoglobin ", "8.9", " G/DL ")) == "Abnormal"
    assert band(row("POTASSIUM", " 6.1 ", "MMOL/L")) == "Abnormal"


def test_lab_range_is_ignored():
    # The lab's printed range would call 11.0 low; the catalogue does not (BR11.2).
    assert band(row("Haemoglobin", "11.0", "g/dL", lab_range="12.0-17.0")) == "Borderline"
    assert band(row("Haemoglobin", "9.0", "g/dL", lab_range="5.0-9.5")) == "Abnormal"


def test_missing_keys_are_unbanded():
    assert band({}) == "Unbanded"
    assert (
        band({"test_type": None, "value": None, "unit": None, "date_resulted": None}) == "Unbanded"
    )


# ---- U2: missing_information (BR9.1-BR9.4) ----

AS_OF = date(2026, 12, 16)


def test_missing_information_is_empty_for_a_clean_row():
    clean = row(
        "Haemoglobin", "13.5", "g/dL", date_resulted="2026-12-02", date_ordered="2026-12-01"
    )
    assert missing_information(clean, AS_OF) == []


def test_missing_information_flags_unknown_test_type():
    # date_resulted blank => BR9.1's value check does not run at all.
    unknown = row("Vitamin D", "5", "ng/mL", date_ordered="2026-12-01", date_resulted="")
    assert missing_information(unknown, AS_OF) == ["Unknown test type"]
    # date_resulted present => "value" also applies ("test_type itself is unreadable").
    with_result = row(
        "Vitamin D", "5", "ng/mL", date_ordered="2026-12-01", date_resulted="2026-12-02"
    )
    assert missing_information(with_result, AS_OF) == ["Unknown test type", "value"]


def test_missing_information_flags_date_ordered_blank_unreadable_or_future():
    base = row(
        "Haemoglobin", "13.5", "g/dL", date_resulted=""
    )  # no date_resulted => no value check
    for bad_date_ordered in ("", "not-a-date", "2026-02-30", "2027-01-01"):
        reasons = missing_information({**base, "date_ordered": bad_date_ordered}, AS_OF)
        assert reasons == ["date_ordered"], bad_date_ordered


def test_missing_information_flags_unreadable_value_only_when_date_resulted_present():
    base = row("Haemoglobin", "not-a-number", "g/dL", date_ordered="2026-12-01")
    assert missing_information({**base, "date_resulted": "2026-12-02"}, AS_OF) == ["value"]
    assert missing_information({**base, "date_resulted": ""}, AS_OF) == []  # BR9.1: no check at all
    ct = row(
        "Chest CT scan", "Nodule", "finding", date_ordered="2026-12-01", date_resulted="2026-12-02"
    )
    assert missing_information(ct, AS_OF) == ["value"]
    mammogram = row(
        "Screening mammogram",
        "9",
        "category",
        date_ordered="2026-12-01",
        date_resulted="2026-12-02",
    )
    assert missing_information(mammogram, AS_OF) == ["value"]


def test_missing_information_bi_rads_and_category_prefixes_read_cleanly():
    for value in ("BI-RADS 4", "Category 4"):
        clean = row(
            "Screening mammogram",
            value,
            "category",
            date_ordered="2026-12-01",
            date_resulted="2026-12-02",
        )
        assert missing_information(clean, AS_OF) == [], value


# ---- U3: the extended CatalogueEntry fields (BR11.1, entities.md) ----


def test_catalogue_entries_carry_result_time_and_weight():
    by_type = {e.test_type: e for e in CATALOGUE}
    assert by_type["Creatinine"].result_time_days == 1
    assert by_type["Creatinine"].weight == 4
    assert by_type["Screening mammogram"].result_time_days == 5
    assert by_type["Screening mammogram"].weight == 5
    for entry in CATALOGUE:
        assert 1 <= entry.result_time_days <= 5
        assert 2 <= entry.weight <= 5
        assert entry.normal_range
        assert entry.borderline_range


def test_missing_information_lists_all_three_reasons_in_order():
    worst = row(
        "Unknown Thing", "garbage", "", date_ordered="2027-06-01", date_resulted="2026-12-02"
    )
    assert missing_information(worst, AS_OF) == ["Unknown test type", "date_ordered", "value"]
