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
from librarian.shell.process_inputs import process_store

CHECK: Final = LocalCheck("example types")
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
    _ = init_repository(tmp_path)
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


def test_a_clean_result_only_depends_on_the_answers_the_tool_observed(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    operation = prepared(tmp_path)
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    evidence = FrozenList((clean,))
    binding = raised(store.save(evidence))
    assert binding is not None
    _ = (tmp_path / "unrelated").write_bytes(b"unrelated")
    assert operation.prior(store) == (clean, binding)
    earlier = tmp_path / "preferred"
    earlier.mkdir()
    _ = (earlier / "module").write_bytes(b"shadowed")
    assert operation.prior(store) is None
    (earlier / "module").unlink()
    assert operation.prior(store) == (clean, binding)
    _ = (tmp_path / "src/added").write_bytes(b"extra")
    assert operation.prior(store) is None
    (tmp_path / "src/added").unlink()
    _ = (tmp_path / "src/entry").write_bytes(b"other")
    assert operation.prior(store) is None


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


def test_a_process_or_unsuccessful_result_cannot_authorize_reuse(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    call = prepared(tmp_path)
    for outcome in (CallOutcome.FINDINGS, CallOutcome.INCOMPLETE):
        failed = replace(clean, outcome=outcome)
        evidence = FrozenList((failed,))
        assert raised(store.save(evidence)) is None
        assert call.prior(store) is None
    raw = FrozenList((PROGRAM,))
    assert raised(store.save(raw)) is not None
    assert call.prior(store) is None


def test_the_local_binding_covers_the_tool_output_and_checkout(
    tmp_path: Path,
    clean: ExternalResult,
) -> None:
    store = process_store(tmp_path, check=CHECK)
    assert store is not None
    call = prepared(tmp_path)
    evidence = FrozenList((clean,))
    assert raised(store.save(evidence)) is not None
    path = store.location.path
    text = path.read_text(encoding="utf-8")
    second = tmp_path / "other"
    _ = init_repository(second)
    other = process_store(second, check=CHECK)
    assert other is not None
    other.location.path.parent.mkdir(parents=True)
    _ = other.location.path.write_text(text, encoding="utf-8")
    assert call.prior(other) is None
    _ = path.write_text(text.replace("advisory", "altered"), encoding="utf-8")
    assert call.prior(store) is None
