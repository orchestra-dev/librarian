from typing import Final

from tools.recordings import ROOT, RecordingFiles

BILLING_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/billing",
    metadata=ROOT / "tests/data/indexes/billing.json",
    index=ROOT / "tests/data/indexes/billing.scip",
)
CALLS_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/calls",
    metadata=ROOT / "tests/data/indexes/calls.json",
    index=ROOT / "tests/data/indexes/calls.scip",
)
FIXTURES_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/fixtures",
    metadata=ROOT / "tests/data/indexes/fixtures.json",
    index=ROOT / "tests/data/indexes/fixtures.scip",
)
IMPORTS_PY_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/imports-py",
    metadata=ROOT / "tests/data/indexes/imports-py.json",
    index=ROOT / "tests/data/indexes/imports-py.scip",
)
IMPORTS_RS_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/imports-rs",
    metadata=ROOT / "tests/data/indexes/imports-rs.json",
    index=ROOT / "tests/data/indexes/imports-rs.scip",
)
IMPORTS_TS_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/imports-ts",
    metadata=ROOT / "tests/data/indexes/imports-ts.json",
    index=ROOT / "tests/data/indexes/imports-ts.scip",
)
NAMES_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/names",
    metadata=ROOT / "tests/data/indexes/names.json",
    index=ROOT / "tests/data/indexes/names.scip",
)
NARROWED_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/narrowed",
    metadata=ROOT / "tests/data/indexes/narrowed.json",
    index=ROOT / "tests/data/indexes/narrowed.scip",
)
PACKAGE_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/package",
    metadata=ROOT / "tests/data/indexes/package.json",
    index=ROOT / "tests/data/indexes/package.scip",
)
SHOP_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/shop",
    metadata=ROOT / "tests/data/indexes/shop.json",
    index=ROOT / "tests/data/indexes/shop.scip",
)
WORKSPACE_FILES: Final = RecordingFiles(
    repo=ROOT / "tests/data/repos/workspace",
    metadata=ROOT / "tests/data/indexes/workspace.json",
    index=ROOT / "tests/data/indexes/workspace.scip",
)
