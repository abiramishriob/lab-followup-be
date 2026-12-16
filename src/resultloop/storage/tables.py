"""Table definitions (SQLAlchemy Core). The ``results`` table is the only stored
entity in U1 (entities.md, Result). Mark and LedgerEntry exist only as contract
shapes until U4 (BR5.2).
"""

from __future__ import annotations

from sqlalchemy import CheckConstraint, Column, Index, Integer, MetaData, Table, Text

metadata = MetaData()

# The 16 template columns (FR2.1), kept as text exactly as read (BR1.4).
TEMPLATE_COLUMNS: tuple[str, ...] = (
    "patient_id",
    "patient_name",
    "test_type",
    "value",
    "unit",
    "lab_range",
    "lab",
    "ordering_clinician",
    "date_ordered",
    "date_resulted",
    "date_reviewed",
    "followup_action",
    "followup_note",
    "urgency_note",
    "contact_attempts",
    "contact_outcome",
)

BANDS: tuple[str, ...] = ("Abnormal", "NotAbnormal", "Unbanded")

results = Table(
    "results",
    metadata,
    Column("result_id", Text, primary_key=True),  # UUID4 string, never from the file
    Column("row_number", Integer, nullable=False),  # header = row 1 (BR3.2)
    Column("patient_id", Text, nullable=False),
    *(Column(name, Text, nullable=True) for name in TEMPLATE_COLUMNS if name != "patient_id"),
    Column("band", Text, nullable=False),
    CheckConstraint(
        "band IN ('Abnormal', 'NotAbnormal', 'Unbanded')",
        name="ck_results_band",
    ),
)

# Ordering index for the worklist (performance-design; BR3.2): filter on band,
# then walk date_resulted, patient_id, test_type, row_number in order.
ix_results_worklist = Index(
    "ix_results_worklist",
    results.c.band,
    results.c.date_resulted,
    results.c.patient_id,
    results.c.test_type,
    results.c.row_number,
)
