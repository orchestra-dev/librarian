from tools.recordings import ROOT, RecordingFiles


def billing_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/billing",
        metadata=ROOT / "tests/data/indexes/billing.json",
        index=ROOT / "tests/data/indexes/billing.scip",
    )


def calls_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/calls",
        metadata=ROOT / "tests/data/indexes/calls.json",
        index=ROOT / "tests/data/indexes/calls.scip",
    )


def fixtures_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/fixtures",
        metadata=ROOT / "tests/data/indexes/fixtures.json",
        index=ROOT / "tests/data/indexes/fixtures.scip",
    )


def imports_py_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/imports-py",
        metadata=ROOT / "tests/data/indexes/imports-py.json",
        index=ROOT / "tests/data/indexes/imports-py.scip",
    )


def imports_rs_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/imports-rs",
        metadata=ROOT / "tests/data/indexes/imports-rs.json",
        index=ROOT / "tests/data/indexes/imports-rs.scip",
    )


def imports_ts_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/imports-ts",
        metadata=ROOT / "tests/data/indexes/imports-ts.json",
        index=ROOT / "tests/data/indexes/imports-ts.scip",
    )


def library_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/library",
        metadata=ROOT / "tests/data/indexes/library.json",
        index=ROOT / "tests/data/indexes/library.scip",
    )


def reach_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/reach",
        metadata=ROOT / "tests/data/indexes/reach.json",
        index=ROOT / "tests/data/indexes/reach.scip",
    )


def reach_after_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/reach-after",
        metadata=ROOT / "tests/data/indexes/reach-after.json",
        index=ROOT / "tests/data/indexes/reach-after.scip",
    )


def names_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/names",
        metadata=ROOT / "tests/data/indexes/names.json",
        index=ROOT / "tests/data/indexes/names.scip",
    )


def narrowed_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/narrowed",
        metadata=ROOT / "tests/data/indexes/narrowed.json",
        index=ROOT / "tests/data/indexes/narrowed.scip",
    )


def package_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/package",
        metadata=ROOT / "tests/data/indexes/package.json",
        index=ROOT / "tests/data/indexes/package.scip",
    )


def shop_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/shop",
        metadata=ROOT / "tests/data/indexes/shop.json",
        index=ROOT / "tests/data/indexes/shop.scip",
    )


def workspace_files() -> RecordingFiles:
    return RecordingFiles(
        repo=ROOT / "tests/data/repos/workspace",
        metadata=ROOT / "tests/data/indexes/workspace.json",
        index=ROOT / "tests/data/indexes/workspace.scip",
    )
