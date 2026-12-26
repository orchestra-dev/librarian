from dataclasses import replace
from pathlib import Path, PurePosixPath
from typing import Final

import pytest
from pygit2 import init_repository
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.result import raised

from librarian.core.digests import Digest, FileDigest, Mode, content_digest
from librarian.core.process_inputs import (
    CallOutcome,
    ExternalResult,
    FileQueries,
    ProcessEvidence,
)
from librarian.core.verification import LocalCheck
from librarian.shell.external import ExternalAdapter, ExternalCall

TOOL: Final = PurePosixPath("/compiler")
PROGRAM: Final = ProcessEvidence(
    invocation=content_digest(b"check"),
    files=FrozenOrderedDict((
        (
            TOOL,
            FileDigest(
                mode=Mode.EXECUTABLE, content=content_digest(b"program")
            ),
        ),
    )),
    directories=FrozenOrderedSet((TOOL.parent,)),
)


def prepared(root: Path, *, policy: str = "strict") -> ExternalCall:
    adapter = ExternalAdapter(
        command=FrozenList(("check", str(root))),
        environment=FrozenOrderedDict.of({"TZ": "UTC"}),
        policy=policy,
        sources=FrozenList((root / "adapter",)),
        roots=FrozenOrderedSet((root,)),
        required=FrozenOrderedSet((root / "config",)),
    )
    call = raised(adapter.call(PROGRAM))
    assert call is not None
    return call


@pytest.fixture
def clean(tmp_path: Path) -> ExternalResult:
    _ = (tmp_path / "adapter").write_bytes(b"v1")
    _ = (tmp_path / "config").write_bytes(b"settings")
    source = tmp_path / "src"
    source.mkdir()
    _ = (source / "entry").write_bytes(b"entry")
    root = PurePosixPath(tmp_path)
    files = FrozenOrderedDict[PurePosixPath, Digest]((
        (root / "config", content_digest(b"settings")),
        (root / "src/entry", content_digest(b"entry")),
    ))
    queries = FileQueries(
        files=files,
        directories=FrozenOrderedDict((
            (root, None),
            (root / "src", content_digest(b'[["entry","file"]]')),
        )),
        missing=FrozenList((root / "preferred/module",)),
    )
    return ExternalResult(
        invocation=prepared(tmp_path).invocation,
        queries=queries,
        outcome=CallOutcome.CLEAN,
        output="advisory\n",
    )


def test_client_and_policy_changes_require_execution(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    assert not prepared(tmp_path, policy="relaxed").matches(clean)
    _ = (tmp_path / "adapter").write_bytes(b"v2")
    assert not prepared(tmp_path).matches(clean)


def test_a_checkout_only_records_complete_matching_proofs(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    check = LocalCheck("types")
    _ = init_repository(tmp_path)
    call = prepared(tmp_path)
    assert call.local(tmp_path, check=None) is None
    local = call.local(tmp_path, check=check)
    assert local is not None
    assert local.prior() is None
    binding = local.record(clean)
    assert binding is not None
    assert local.prior() == (clean, binding)
    assert local.record(replace(clean, outcome=CallOutcome.FINDINGS)) is None
    assert local.prior() == (clean, binding)
    _ = (tmp_path / "config").write_bytes(b"different")
    assert local.record(clean) is None
    assert local.prior() is None


def test_a_clean_result_only_depends_on_the_answers_the_tool_observed(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    operation = prepared(tmp_path)
    _ = (tmp_path / "unrelated").write_bytes(b"unrelated")
    assert operation.matches(clean)
    earlier = tmp_path / "preferred"
    earlier.mkdir()
    _ = (earlier / "module").write_bytes(b"shadowed")
    assert not operation.matches(clean)
    (earlier / "module").unlink()
    assert operation.matches(clean)
    _ = (tmp_path / "src/added").write_bytes(b"extra")
    assert not operation.matches(clean)
    (tmp_path / "src/added").unlink()
    _ = (tmp_path / "src/entry").write_bytes(b"other")
    assert not operation.matches(clean)


def test_links_and_incomplete_answers_never_authorize_a_skip(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    call = prepared(tmp_path)
    missing = replace(clean.queries, files=FrozenOrderedDict())
    assert not call.matches(replace(clean, queries=missing))
    other = replace(
        clean.queries,
        missing=FrozenList((PurePosixPath(tmp_path.parent) / "out",)),
    )
    assert not call.matches(replace(clean, queries=other))
    original = tmp_path / "config"
    _ = original.rename(tmp_path / "real")
    original.symlink_to(tmp_path / "real")
    assert not call.matches(clean)
    original.unlink()
    _ = (tmp_path / "real").rename(original)
    (tmp_path / "preferred").symlink_to(tmp_path / "absent")
    assert not call.matches(clean)


def test_every_listed_directory_can_change_resolution(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    operation = prepared(tmp_path)
    other = tmp_path / "stubs"
    other.mkdir()
    queries = clean.queries
    folders = queries.directories | FrozenOrderedDict((
        (PurePosixPath(other), content_digest(b"[]")),
    ))
    observed = replace(queries, directories=folders)
    assert operation.confirmed(observed)
    _ = (other / "entry.pyi").write_bytes(b"entry: int")
    assert not operation.confirmed(observed)
    assert operation.confirmed(queries)
