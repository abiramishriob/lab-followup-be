import pytest

from resultloop.service.banding import CATALOGUE, band


def row(test_type: str, value: str, unit: str, date_resulted: str = "2026-12-02", **extra):
    return {
        "test_type": test_type,
        "value": value,
        "unit": unit,
        "date_resulted": date_resulted,
        **extra,
    }


A, N = "Abnormal", "NotAbnormal"

# (test type, unit, [(value, expected)]) at and around each catalogue edge, inclusive as written.
NUMERIC_EDGES = [
    ("Haemoglobin", "g/dL", [("9.9", A), ("10.0", N), ("18.0", N), ("18.1", A)]),
    ("Fasting blood glucose", "mg/dL", [("69", A), ("70", N), ("125", N), ("126", A)]),
    ("HbA1c", "%", [("6.4", N), ("6.5", A)]),
    ("LDL cholesterol", "mg/dL", [("159", N), ("160", A)]),
    ("TSH", "mIU/L", [("0.09", A), ("0.1", N), ("10.0", N), ("10.01", A)]),
    ("Creatinine", "mg/dL", [("1.5", N), ("1.51", A)]),
    ("ALT", "U/L", [("100", N), ("101", A)]),
    ("Potassium", "mmol/L", [("2.9", A), ("3.0", N), ("5.5", N), ("5.6", A)]),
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


def test_mammogram_four_and_five_are_abnormal_three_is_not():
    assert band(row("Screening mammogram", "4", "category")) == "Abnormal"
    assert band(row("Screening mammogram", "5", "category")) == "Abnormal"
    assert band(row("Screening mammogram", "3", "category")) == "NotAbnormal"
    assert band(row("Screening mammogram", "1", "")) == "NotAbnormal"  # unit not checked
    for value in ("0", "6", "4.0", "Category 4", "BI-RADS 4"):
        assert band(row("Screening mammogram", value, "category")) == "Unbanded", value


def test_ct_suspicious_is_abnormal_no_finding_is_not():
    assert band(row("Chest CT scan", "Suspicious", "finding")) == "Abnormal"
    assert band(row("Chest CT scan", "suspicious", "")) == "Abnormal"
    assert band(row("Chest CT scan", "No finding", "finding")) == "NotAbnormal"
    assert band(row("Chest CT scan", "Indeterminate", "finding")) == "NotAbnormal"
    assert band(row("Chest CT scan", "Nodule", "finding")) == "Unbanded"


def test_case_and_space_insensitive_test_type_and_unit():
    assert band(row("  haemoglobin ", "8.9", " G/DL ")) == "Abnormal"
    assert band(row("POTASSIUM", " 6.1 ", "MMOL/L")) == "Abnormal"


def test_lab_range_is_ignored():
    # The lab's printed range would call 11.0 low; the catalogue does not.
    assert band(row("Haemoglobin", "11.0", "g/dL", lab_range="12.0-17.0")) == "NotAbnormal"
    assert band(row("Haemoglobin", "9.0", "g/dL", lab_range="5.0-9.5")) == "Abnormal"


def test_missing_keys_are_unbanded():
    assert band({}) == "Unbanded"
    assert (
        band({"test_type": None, "value": None, "unit": None, "date_resulted": None}) == "Unbanded"
    )
