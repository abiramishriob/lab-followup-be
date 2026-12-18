import sqlite3
import threading
import time
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import event

from resultloop.errors import StorageError
from resultloop.storage.engine import open_storage
from resultloop.storage.repository import LoadPlan, Repository
from resultloop.storage.tables import TEMPLATE_COLUMNS

# A fixed as-of date (tech-stack-decisions.md: the server's own clock, passed
# in explicitly, never read from the system clock in a test). Every row here
# has a date_resulted well in the past, so no overdue clock ever triggers.
AS_OF = date(2026, 12, 17)


def _patient_ids_open(repo: Repository, clinician: str | None = None) -> list[str]:
    return [r["patient_id"] for r in repo.read_open_items(AS_OF, clinician)]


def result_row(row_number: int, patient: str, **fields: str) -> dict:
    row = {column: None for column in TEMPLATE_COLUMNS}
    row.update(
        result_id=str(uuid.uuid4()),
        row_number=row_number,
        patient_id=patient,
        patient_name="Test Patient A",
        test_type="Haemoglobin",
        value="8.9",
        unit="g/dL",
        date_resulted="2026-12-02",
        band="Abnormal",
        missing_information="[]",
    )
    row.update(fields)
    return row


def ledger_row(result_id: str, patient: str, *, source: str = "file", **fields: str) -> dict:
    row = {
        "entry_id": str(uuid.uuid4()),
        "patient_id": patient,
        "result_id": result_id,
        "test_type": "Haemoglobin",
        "entry": "No response",
        "source": source,
        "recorded_at": "2026-12-16T00:00:00+00:00",
    }
    row.update(fields)
    return row


def clear_plan(rows: list[dict]) -> LoadPlan:
    """The U1-equivalent "replace everything" load, now via ``apply_load``."""
    return LoadPlan(clear=True, added_rows=rows)


@pytest.fixture
def storage(db_path: Path):
    opened = open_storage(db_path)
    yield opened
    opened.dispose()


@pytest.fixture
def repo(storage) -> Repository:
    return Repository(storage)


def _patients(rows):
    return [r["patient_id"] for r in rows]


# ---- Carried forward from U1, now exercised through apply_load/LoadPlan ----


def test_replace_stores_exactly_the_new_rows(repo: Repository):
    rows = [result_row(2, "SYN-0001"), result_row(3, "SYN-0002", band="Unbanded")]
    repo.apply_load(clear_plan(rows))
    assert repo.count_results() == 2
    open_items = repo.read_open_items(AS_OF)
    assert _patients(open_items) == ["SYN-0001"]
    assert open_items[0]["result_id"] == rows[0]["result_id"]


def test_second_clear_load_removes_first_load(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001"), result_row(3, "SYN-0002")]))
    repo.apply_load(clear_plan([result_row(2, "SYN-0100")]))
    assert repo.count_results() == 1
    assert _patient_ids_open(repo) == ["SYN-0100"]


def test_failure_mid_insert_rolls_back_and_keeps_earlier_rows(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001")]))
    bad = [result_row(2, "SYN-0200"), result_row(3, None)]  # NOT NULL violation on row 2
    with pytest.raises(StorageError):
        repo.apply_load(clear_plan(bad))
    assert _patient_ids_open(repo) == ["SYN-0001"]
    assert repo.count_results() == 1


def test_open_items_read_is_total_and_stable(repo: Repository):
    """BR15.2: the repository's own read is a stable set across repeated
    calls (the ranked order itself is `worklist_rules.sort_items`'s job,
    tested separately in `tests/test_worklist_rules.py`).
    """
    rows = [
        result_row(6, "SYN-0002", date_resulted="2026-12-01", test_type="TSH"),
        result_row(5, "SYN-0001", date_resulted="2026-12-02", test_type="Potassium"),
        result_row(4, "SYN-0001", date_resulted="2026-12-02", test_type="Haemoglobin"),
        result_row(3, "SYN-0001", date_resulted="2026-12-02", test_type="Haemoglobin"),
        result_row(2, "SYN-0003", date_resulted="2026-11-30", test_type="ALT"),
    ]
    repo.apply_load(clear_plan(rows))

    def _ids(open_items):
        return {(r["patient_id"], r["test_type"], r["row_number"]) for r in open_items}

    first = _ids(repo.read_open_items(AS_OF))
    assert first == {
        ("SYN-0003", "ALT", 2),
        ("SYN-0002", "TSH", 6),
        ("SYN-0001", "Haemoglobin", 3),
        ("SYN-0001", "Haemoglobin", 4),
        ("SYN-0001", "Potassium", 5),
    }
    second = _ids(repo.read_open_items(AS_OF))
    assert second == first


def test_count_results_on_empty_and_loaded_store(repo: Repository):
    assert repo.count_results() == 0
    assert repo.read_open_items(AS_OF) == []
    repo.apply_load(
        clear_plan([result_row(2, "SYN-0001"), result_row(3, "SYN-0002", band="Unbanded")])
    )
    assert repo.count_results() == 2
    assert _patient_ids_open(repo) == ["SYN-0001"]


def test_data_survives_disposing_engines_and_reopening(db_path: Path):
    first = open_storage(db_path)
    Repository(first).apply_load(clear_plan([result_row(2, "SYN-0001"), result_row(3, "SYN-0002")]))
    first.dispose()
    second = open_storage(db_path)
    try:
        assert _patient_ids_open(Repository(second)) == ["SYN-0001", "SYN-0002"]
    finally:
        second.dispose()


def test_read_after_load_issues_plain_begin(storage, repo: Repository):
    statements: list[str] = []

    @event.listens_for(storage.read, "before_cursor_execute")
    def _capture(_conn, _cursor, statement, *_args):
        statements.append(statement.strip().upper())

    repo.apply_load(clear_plan([result_row(2, "SYN-0001")]))
    repo.read_open_items(AS_OF)
    assert "BEGIN" in statements
    assert "BEGIN IMMEDIATE" not in statements


def test_second_load_waits_for_the_first(storage, repo: Repository):
    """Extended for U2: one ``add_on_top`` load paired with one
    ``clear_existing`` load, each still waiting on the write lock in turn.
    """
    release = threading.Event()
    first_holds_lock = threading.Event()
    first_rows = [result_row(2, "SYN-0001")]
    second_rows = [result_row(2, "SYN-0002"), result_row(3, "SYN-0003")]
    errors: list[BaseException] = []

    def hook():
        if threading.current_thread().name == "first-load":
            first_holds_lock.set()
            assert release.wait(10)

    repo.after_begin_hook = hook

    def run(plan: LoadPlan):
        try:
            repo.apply_load(plan)
        except BaseException as exc:  # recorded and asserted below
            errors.append(exc)

    first = threading.Thread(
        target=run, args=(LoadPlan(clear=False, added_rows=first_rows),), name="first-load"
    )
    second = threading.Thread(target=run, args=(clear_plan(second_rows),), name="second-load")
    first.start()
    assert first_holds_lock.wait(5)
    second.start()
    time.sleep(1.0)
    assert second.is_alive(), "the second load should be waiting on the write lock"
    assert errors == []
    release.set()
    first.join(10)
    second.join(10)
    assert not first.is_alive() and not second.is_alive()
    assert errors == []
    # add_on_top kept SYN-0001, then clear_existing wiped it and stored its own rows.
    assert _patient_ids_open(repo) == ["SYN-0002", "SYN-0003"]


def test_busy_timeout_raises_storage_error_and_leaves_data(db_path: Path):
    storage = open_storage(db_path, busy_ms=200)
    repo = Repository(storage)
    repo.apply_load(clear_plan([result_row(2, "SYN-0001")]))
    blocker = sqlite3.connect(db_path, isolation_level=None, timeout=0)
    try:
        blocker.execute("BEGIN IMMEDIATE")
        started = time.perf_counter()
        with pytest.raises(StorageError):
            repo.apply_load(clear_plan([result_row(2, "SYN-0999")]))
        assert time.perf_counter() - started < 3
        blocker.execute("ROLLBACK")
        assert _patient_ids_open(repo) == ["SYN-0001"]
    finally:
        blocker.close()
        storage.dispose()


# ---- U2: find_matches ----


def test_find_matches_returns_the_right_subset_across_a_chunk_boundary(repo: Repository):
    rows = [
        result_row(
            i + 2, f"SYN-{i:04d}", test_type="Haemoglobin", date_ordered="2026-12-01", lab="Lab A"
        )
        for i in range(250)
    ]
    repo.apply_load(clear_plan(rows))
    keys = [(r["patient_id"], r["test_type"], r["date_ordered"], r["lab"]) for r in rows]
    matches = repo.find_matches(keys)
    assert len(matches) == 250
    for row in rows:
        key = (row["patient_id"], row["test_type"], row["date_ordered"], row["lab"])
        assert matches[key]["result_id"] == row["result_id"]


def test_find_matches_returns_nothing_for_an_absent_tuple(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001", test_type="Haemoglobin")]))
    assert repo.find_matches([("SYN-9999", "Haemoglobin", "2026-12-01", "Synthetic Lab")]) == {}
    assert repo.find_matches([]) == {}


# ---- U2: apply_load / LoadPlan ----


def test_apply_load_clear_wipes_results_and_ledger_entries(repo: Repository):
    repo.apply_load(
        LoadPlan(
            clear=True,
            added_rows=[result_row(2, "SYN-0001")],
            ledger_insert_rows=[ledger_row("r1", "SYN-0001")],
        )
    )
    new_row = result_row(2, "SYN-0100")
    repo.apply_load(LoadPlan(clear=True, added_rows=[new_row]))
    assert repo.count_results() == 1
    assert _patient_ids_open(repo) == ["SYN-0100"]
    with repo._storage.read.begin() as conn:
        from sqlalchemy import func, select

        from resultloop.storage.tables import ledger_entries

        count = conn.execute(select(func.count()).select_from(ledger_entries)).scalar_one()
    assert count == 0


def test_apply_load_with_only_added_rows_behaves_like_a_plain_insert(repo: Repository):
    rows = [result_row(2, "SYN-0001"), result_row(3, "SYN-0002")]
    repo.apply_load(LoadPlan(clear=False, added_rows=rows))
    assert repo.count_results() == 2
    assert sorted(_patient_ids_open(repo)) == ["SYN-0001", "SYN-0002"]


def test_apply_load_updates_only_the_named_rows(repo: Repository):
    kept = result_row(2, "SYN-0001", band="Unbanded")
    to_update = result_row(3, "SYN-0002", band="Unbanded")
    repo.apply_load(LoadPlan(clear=True, added_rows=[kept, to_update]))
    merged = {**to_update, "value": "99.0", "band": "Abnormal"}
    repo.apply_load(LoadPlan(clear=False, updated_rows=[merged]))
    stored = {r["result_id"]: r for r in repo.read_open_items(AS_OF)}
    assert stored[to_update["result_id"]]["value"] == "99.0"
    assert repo.count_results() == 2
    assert kept["result_id"] not in stored  # kept row untouched, still Unbanded (not open)


def test_apply_load_ledger_replace_is_scoped_to_the_named_results(repo: Repository):
    row_a = result_row(2, "SYN-0001")
    row_b = result_row(3, "SYN-0002")
    repo.apply_load(
        LoadPlan(
            clear=True,
            added_rows=[row_a, row_b],
            ledger_insert_rows=[
                ledger_row(row_a["result_id"], "SYN-0001", source="file"),
                ledger_row(row_a["result_id"], "SYN-0001", source="coordinator"),
                ledger_row(row_b["result_id"], "SYN-0002", source="file"),
            ],
        )
    )
    repo.apply_load(
        LoadPlan(
            clear=False,
            ledger_delete_result_ids=[row_a["result_id"]],
            ledger_insert_rows=[ledger_row(row_a["result_id"], "SYN-0001", source="file")],
        )
    )
    from sqlalchemy import select

    from resultloop.storage.tables import ledger_entries

    with repo._storage.read.begin() as conn:
        rows = [dict(r) for r in conn.execute(select(ledger_entries)).mappings()]
    by_result = {}
    for row in rows:
        by_result.setdefault(row["result_id"], []).append(row["source"])
    assert sorted(by_result[row_a["result_id"]]) == ["coordinator", "file"]  # one of each kept
    assert by_result[row_b["result_id"]] == ["file"]  # untouched, other result's row


def test_failure_mid_apply_load_rolls_back_every_table(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001")]))
    existing = result_row(3, "SYN-0001")
    bad_added = result_row(4, None)  # NOT NULL violation on patient_id
    with pytest.raises(StorageError):
        repo.apply_load(
            LoadPlan(
                clear=False,
                added_rows=[bad_added],
                updated_rows=[{**existing, "value": "99.0"}],
                ledger_insert_rows=[ledger_row("some-id", "SYN-0300")],
            )
        )
    assert repo.count_results() == 1
    assert _patient_ids_open(repo) == ["SYN-0001"]
    from sqlalchemy import func, select

    from resultloop.storage.tables import ledger_entries

    with repo._storage.read.begin() as conn:
        count = conn.execute(select(func.count()).select_from(ledger_entries)).scalar_one()
    assert count == 0


# ---- U3: read_open_items (BR12) and find_by_id (BR17.3) ----


def test_read_open_items_br12_1_borderline_and_abnormal_are_open(repo: Repository):
    repo.apply_load(
        clear_plan(
            [
                result_row(2, "SYN-0001", band="Borderline"),
                result_row(3, "SYN-0002", band="Abnormal"),
            ]
        )
    )
    assert sorted(_patient_ids_open(repo)) == ["SYN-0001", "SYN-0002"]


def test_read_open_items_br12_2_pending_is_open_only_once_overdue(repo: Repository):
    overdue = result_row(
        2,
        "SYN-0001",
        band="Unbanded",
        date_resulted=None,
        date_ordered="2026-12-01",  # Haemoglobin, limit 2 days; well past by AS_OF.
        test_type="Haemoglobin",
    )
    not_yet = result_row(
        3,
        "SYN-0002",
        band="Unbanded",
        date_resulted=None,
        date_ordered="2026-12-17",  # same day as AS_OF: not overdue yet.
        test_type="Haemoglobin",
    )
    repo.apply_load(clear_plan([overdue, not_yet]))
    assert _patient_ids_open(repo) == ["SYN-0001"]


def test_read_open_items_br12_3_normal_complete_is_open(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001", band="Normal")]))
    assert _patient_ids_open(repo) == ["SYN-0001"]


def test_read_open_items_br12_4_flagged_is_always_open(repo: Repository):
    repo.apply_load(
        clear_plan([result_row(2, "SYN-0001", band="Unbanded", missing_information='["value"]')])
    )
    assert _patient_ids_open(repo) == ["SYN-0001"]


def test_read_open_items_br12_5_reviewed_no_action_stays_open(repo: Repository):
    repo.apply_load(
        clear_plan(
            [
                result_row(
                    2,
                    "SYN-0001",
                    band="Unbanded",
                    date_reviewed="2026-12-10",
                    followup_action=None,
                    followup_note=None,
                )
            ]
        )
    )
    assert _patient_ids_open(repo) == ["SYN-0001"]


def test_read_open_items_excludes_unbanded_complete_unflagged_rows(repo: Repository):
    repo.apply_load(clear_plan([result_row(2, "SYN-0001", band="Unbanded")]))
    assert _patient_ids_open(repo) == []


def test_read_open_items_clinician_filter_keeps_only_that_clinician(repo: Repository):
    repo.apply_load(
        clear_plan(
            [
                result_row(2, "SYN-0001", ordering_clinician="Dr Example"),
                result_row(3, "SYN-0002", ordering_clinician="Dr Other"),
            ]
        )
    )
    assert _patient_ids_open(repo, "Dr Example") == ["SYN-0001"]
    assert sorted(_patient_ids_open(repo, "All")) == ["SYN-0001", "SYN-0002"]
    assert sorted(_patient_ids_open(repo, None)) == ["SYN-0001", "SYN-0002"]


def test_read_open_items_clinician_filter_is_parameterised_not_concatenated(repo: Repository):
    """NFR6.11: a value with SQL metacharacters is bound as a literal and
    matches nothing, never alters the query or raises.
    """
    repo.apply_load(clear_plan([result_row(2, "SYN-0001", ordering_clinician="Dr Example")]))
    for crafted in ("' OR '1'='1", "Dr Example'; DROP TABLE results; --", "Dr Example--"):
        assert repo.read_open_items(AS_OF, crafted) == []
    assert _patient_ids_open(repo, "Dr Example") == ["SYN-0001"]


def test_find_by_id_returns_the_stored_row_or_none(repo: Repository):
    rows = [result_row(2, "SYN-0001")]
    repo.apply_load(clear_plan(rows))
    found = repo.find_by_id(rows[0]["result_id"])
    assert found is not None
    assert found["patient_id"] == "SYN-0001"
    assert repo.find_by_id("not-a-real-id") is None


def test_find_by_id_also_returns_a_non_open_row(repo: Repository):
    """Item detail resolves a Done/closed-shaped row too (Q1): find_by_id
    does not apply BR12's open-item filter at all.
    """
    rows = [result_row(2, "SYN-0001", band="Unbanded")]
    repo.apply_load(clear_plan(rows))
    assert repo.find_by_id(rows[0]["result_id"]) is not None
    assert _patient_ids_open(repo) == []  # confirms this row is not an open item
