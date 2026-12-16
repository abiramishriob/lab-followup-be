"""Write the shared contract to openapi.json (or check it with --check).

    uv run python scripts/export_openapi.py          # regenerate openapi.json
    uv run python scripts/export_openapi.py --check  # CI drift check

The app is built on a throwaway database, so nothing local is touched.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from resultloop.config import Settings  # noqa: E402
from resultloop.main import create_app  # noqa: E402

OPENAPI_PATH = ROOT / "openapi.json"


def render() -> str:
    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(Settings(db_path=str(Path(tmp) / "contract.db"), log_level="warning"))
        try:
            schema = app.openapi()
        finally:
            app.state.storage.dispose()
    return json.dumps(schema, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="fail if openapi.json is stale")
    args = parser.parse_args(argv)
    rendered = render()
    if args.check:
        current = OPENAPI_PATH.read_text(encoding="utf-8") if OPENAPI_PATH.exists() else ""
        if current != rendered:
            print("openapi.json is out of date: regenerate openapi.json and commit it.")
            return 1
        print("openapi.json is up to date.")
        return 0
    OPENAPI_PATH.write_text(rendered, encoding="utf-8")
    print(f"Wrote {OPENAPI_PATH.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
