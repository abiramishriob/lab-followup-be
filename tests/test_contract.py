import importlib.util
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SNAKE = re.compile(r"^[a-z][a-z0-9_]*$")


def _export_module():
    spec = importlib.util.spec_from_file_location(
        "export_openapi", ROOT / "scripts" / "export_openapi.py"
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_every_endpoint_is_declared_with_its_fields(client):
    schema = client.app.openapi()
    paths = schema["paths"]
    expected = {
        ("/health", "get"),
        ("/results/load", "post"),
        ("/worklist", "get"),
        ("/results/clear", "post"),
        ("/results/{result_id}", "get"),
        ("/marks", "post"),
        ("/marks/{mark_id}", "delete"),
        ("/done", "get"),
        ("/patients/{patient_id}/ledger", "get"),
    }
    assert {(p, m) for p, ops in paths.items() for m in ops} == expected
    components = schema["components"]["schemas"]
    assert set(components["LoadReport"]["properties"]) == {
        "rows_read",
        "rows_stored",
        "rows_skipped",
        "results_added",
        "results_updated",
        "rows_rejected",
        "rows_flagged",
    }
    assert set(components["RejectedRow"]["properties"]) == {"row_number", "reason"}
    assert set(components["WorklistResponse"]["properties"]) == {"items", "results_stored"}
    assert set(components["WorklistItem"]["properties"]) == {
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
        "unanswered_contacts",
    }
    assert set(components["ScorePartSchema"]["properties"]) == {"part", "points"}
    assert set(components["MarkRequest"]["properties"]) == {"result_id", "mark"}
    assert set(components["Mark"]["properties"]) == {"mark_id", "result_id", "mark", "marked_at"}
    assert set(components["DoneResponse"]["properties"]) == {"items"}
    assert set(components["DoneItem"]["properties"]) == {
        "result_id", "mark_id", "mark", "marked_at", "patient_name", "test_type", "band",
        "lab", "lab_range", "ordering_clinician",
    }  # fmt: skip
    assert set(components["LedgerResponse"]["properties"]) == {"patient_id", "entries"}
    assert set(components["LedgerEntry"]["properties"]) == {
        "entry_id", "patient_id", "result_id", "test_type", "entry", "source", "recorded_at",
    }  # fmt: skip
    upload_schema = paths["/results/load"]["post"]["requestBody"]["content"]["multipart/form-data"]
    assert upload_schema["schema"]["properties"]["file"]["format"] == "binary"
    assert upload_schema["schema"]["properties"]["mode"]["enum"] == ["clear_existing", "add_on_top"]
    assert upload_schema["schema"]["required"] == ["file", "mode"]
    assert paths["/marks"]["post"]["requestBody"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/MarkRequest"
    }
    # Only Clear is still declared and not built (U2 builds Clear as a load mode).
    for operation in paths["/results/clear"].values():
        assert "501" in operation["responses"]
    for path in ("/marks", "/marks/{mark_id}", "/done", "/patients/{patient_id}/ledger"):
        for operation in paths[path].values():
            assert "501" not in operation["responses"]


def test_committed_openapi_json_equals_the_generated_one():
    committed = (ROOT / "openapi.json").read_text(encoding="utf-8")
    assert committed == _export_module().render(), "regenerate openapi.json and commit it"


def test_field_names_are_snake_case():
    schema = json.loads((ROOT / "openapi.json").read_text(encoding="utf-8"))
    names: list[str] = []
    for component in schema["components"]["schemas"].values():
        names.extend(component.get("properties", {}))
    for operations in schema["paths"].values():
        for operation in operations.values():
            names.extend(p["name"] for p in operation.get("parameters", []))
    assert names
    assert [n for n in names if not SNAKE.match(n)] == []
