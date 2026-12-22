"""Table definitions (SQLAlchemy Core). ``results`` is U1's only stored entity
(entities.md, Result). U2 adds ``results.missing_information`` (BR9.1) and the
``ledger_entries`` table (entities.md LedgerEntry; U1 declared the shape with
no storage). Mark exists only as a contract shape until U4 (BR5.2).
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

BANDS: tuple[str, ...] = ("Normal", "Borderline", "Abnormal", "Unbanded")

results = Table(
    "results",
    metadata,
    Column("result_id", Text, primary_key=True),  # UUID4 string, never from the file
    Column("row_number", Integer, nullable=False),  # header = row 1 (BR3.2)
    Column("patient_id", Text, nullable=False),
    *(Column(name, Text, nullable=True) for name in TEMPLATE_COLUMNS if name != "patient_id"),
    Column("band", Text, nullable=False),
    # U2: BR9.1's flag list, JSON-encoded (entities.md Result.missing_information).
    Column("missing_information", Text, nullable=False, server_default="[]"),
    CheckConstraint(
        "band IN ('Normal', 'Borderline', 'Abnormal', 'Unbanded')",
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

# U2: the Add-on-top match identity (entities.md Result.identity_for_matching;
# performance-design "Bulk match lookup"; infrastructure-specification Q1).
ix_results_match = Index(
    "ix_results_match",
    results.c.patient_id,
    results.c.test_type,
    results.c.date_ordered,
    results.c.lab,
)

# U2: the first stored use of LedgerEntry (entities.md LedgerEntry). Only
# file-seeded (`source: file`) entries are written here (BR7.5); U4 adds
# coordinator-made ones.
ledger_entries = Table(
    "ledger_entries",
    metadata,
    Column("entry_id", Text, primary_key=True),  # UUID4 string
    Column("patient_id", Text, nullable=False),
    Column("result_id", Text, nullable=True),
    Column("test_type", Text, nullable=True),
    Column("entry", Text, nullable=False),  # one of the 4 MarkValue literals
    Column("source", Text, nullable=False),  # "coordinator" or "file"
    Column("recorded_at", Text, nullable=False),  # ISO datetime
    CheckConstraint(
        "source IN ('coordinator', 'file')",
        name="ck_ledger_entries_source",
    ),
)

# U4: the patient-keyed reads (BR20.1 ledger view, BR20.4 unanswered count).
# `engine.open_storage` also runs this as CREATE INDEX IF NOT EXISTS, because
# `create_all` does not add an index to a table that already exists.
LEDGER_PATIENT_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS ix_ledger_patient ON ledger_entries (patient_id)"
)

# U2: BR7.5's "delete every file-seeded LedgerEntry for this Result" step.
ix_ledger_result_source = Index(
    "ix_ledger_result_source",
    ledger_entries.c.result_id,
    ledger_entries.c.source,
)

ix_ledger_patient = Index("ix_ledger_patient", ledger_entries.c.patient_id)
