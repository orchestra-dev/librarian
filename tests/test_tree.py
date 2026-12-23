from typing import Final
lazy from collections.abc import Iterable
lazy from pathlib import Path

import pytest
from hypothesis import given, strategies
from std.collections import FrozenList, FrozenOrderedDict
lazy from std.collections import OrderedSequence

from librarian.core.tree import (
    ROOT,
    Directory,
    Fault,
    File,
    FileTree,
    InvalidPath,
    InvalidSegment,
    Language,
    NotADirectory,
    NotAFile,
    RepoPath,
    Role,
    Segment,
    Untracked,
    classify,
    file_tree,
    normalized,
    parse_path,
    parse_paths,
    parse_segment,
)
from librarian.shell.infrastructure.checkout import Checkout
from tests.support import init, repo_path, stage


def _is_segment(text: str) -> bool:
    return "/" not in text and text not in {".", ".."}


TRACKED: Final = FrozenList((
    "checks/src/checks/cli.py",
    "packages/rust/src/lib.rs",
    "packages/rust/Cargo.toml",
    "README.md",
))
SEGMENTS: Final = strategies.text(min_size=1).filter(_is_segment)


def _path(text: str) -> RepoPath:
    parsed = parse_path(text)
    assert isinstance(parsed, RepoPath)
    return parsed


def _children(path: RepoPath) -> OrderedSequence[str]:
    found = _tree().directory(path)
    assert isinstance(found, Directory)
    return FrozenList(str(child.path) for child in found.children)


def _tree() -> FileTree:
    parsed = parse_paths(TRACKED)
    assert not isinstance(parsed, InvalidPath)
    return file_tree(parsed)


@given(strategies.lists(SEGMENTS, min_size=1))
def test_a_path_prints_and_parses_back(segments: Iterable[str]) -> None:
    path = RepoPath(parts=FrozenList(Segment(segment) for segment in segments))
    assert parse_path(str(path)) == path


@pytest.mark.parametrize(
    ("text", "fault"),
    FrozenList((
        ("", Fault.EMPTY),
        (".", Fault.CURRENT),
        ("..", Fault.PARENT),
        ("a/b", Fault.SEPARATOR),
    )),
)
def test_a_segment_rejects_what_is_not_one_name(
    text: str,
    fault: Fault,
) -> None:
    assert parse_segment(text) == InvalidSegment(text=text, fault=fault)


def test_a_path_names_its_invalid_segment() -> None:
    assert parse_path("a/../b") == InvalidPath(
        text="a/../b", segment=InvalidSegment(text="..", fault=Fault.PARENT)
    )


def test_an_invalid_path_names_its_text_and_fault() -> None:
    assert str(parse_path("a//b")) == "'a//b' has a bad segment '' (empty)"


@pytest.mark.parametrize(
    ("text", "path_text"),
    FrozenList((
        ("a/./b//c", "a/b/c"),
        ("a/b/../c", "a/c"),
        ("../a", "a"),
        ("a/..", ""),
    )),
)
def test_normalizing_drops_current_and_climbs_parent_segments(
    text: str,
    path_text: str,
) -> None:
    assert normalized(text) == path_text


def test_a_path_is_named_by_its_last_segment() -> None:
    assert repo_path("a/b.py").name == "b.py"
    assert ROOT.name is None


@pytest.mark.parametrize(
    ("text", "language", "role"),
    FrozenList((
        ("src/librarian/core/tree.py", Language.PYTHON, Role.SOURCE),
        ("tools/build.py", Language.PYTHON, Role.SOURCE),
        ("tests/test_tree.py", Language.PYTHON, Role.TEST),
        ("pkg/test_unit.py", Language.PYTHON, Role.TEST),
        ("tests/conftest.py", Language.PYTHON, Role.TEST),
        ("crates/core/src/lib.rs", Language.RUST, Role.SOURCE),
        ("crates/core/tests/round.rs", Language.RUST, Role.TEST),
        ("crates/core/src/parse_test.rs", Language.RUST, Role.TEST),
        ("web/src/app.ts", Language.TYPESCRIPT, Role.SOURCE),
        ("web/src/app.test.ts", Language.TYPESCRIPT, Role.TEST),
        ("web/__tests__/app.tsx", Language.TYPESCRIPT, Role.TEST),
        ("crates/core/src/tests.rs", Language.RUST, Role.TEST),
        ("crates/core/src/parse_tests.rs", Language.RUST, Role.TEST),
        ("web/src/app.js", Language.JAVASCRIPT, Role.SOURCE),
        ("web/src/view.jsx", Language.JAVASCRIPT, Role.SOURCE),
        ("tools/build.mjs", Language.JAVASCRIPT, Role.SOURCE),
        ("tools/build.cjs", Language.JAVASCRIPT, Role.SOURCE),
        ("web/src/app.test.js", Language.JAVASCRIPT, Role.TEST),
        ("web/src/app.spec.js", Language.JAVASCRIPT, Role.TEST),
        (
            "tests/data/repos/billing/tests/test_billing.py",
            Language.PYTHON,
            Role.DATA,
        ),
        ("web/__tests__/fixtures/page.html", Language.OTHER, Role.DATA),
        ("src/data/table.py", Language.PYTHON, Role.SOURCE),
        ("tests/data.py", Language.PYTHON, Role.TEST),
        ("README.md", Language.MARKDOWN, Role.DOC),
        ("docs/guide.txt", Language.OTHER, Role.DOC),
        ("src/librarian/py.typed", Language.OTHER, Role.SOURCE),
        ("pyproject.toml", Language.TOML, Role.CONFIG),
        ("crates/core/Cargo.toml", Language.TOML, Role.CONFIG),
        (".gitignore", Language.OTHER, Role.CONFIG),
    )),
)
def test_the_classifier_assigns_each_role(
    text: str,
    language: Language,
    role: Role,
) -> None:
    path = _path(text)
    assert classify(path) == File(path=path, language=language, role=role)


def test_directory_finds_a_tracked_directory() -> None:
    assert _children(_path("packages/rust")) == (
        "packages/rust/Cargo.toml",
        "packages/rust/src",
    )


def test_file_finds_a_tracked_file() -> None:
    path = _path("checks/src/checks/cli.py")
    assert _tree().file(path) == classify(path)


def test_the_root_holds_the_top_level() -> None:
    assert _children(ROOT) == ("README.md", "checks", "packages")


def test_lookups_name_an_untracked_path() -> None:
    path = _path("packages/python")
    tree = _tree()
    assert (tree.directory(path), tree.file(path)) == (
        Untracked(path=path),
        Untracked(path=path),
    )


def test_lookups_name_a_path_of_the_wrong_kind() -> None:
    directory = _path("packages/rust")
    file = _path("README.md")
    tree = _tree()
    assert (tree.file(directory), tree.directory(file)) == (
        NotAFile(path=directory),
        NotADirectory(path=file),
    )


def test_a_checkout_builds_the_tree_of_its_tracked_files(
    tmp_path: Path,
) -> None:
    init(tmp_path)
    for text in (*TRACKED, "untracked.py"):
        target = tmp_path / text
        target.parent.mkdir(parents=True, exist_ok=True)
        _ = target.write_text(text, encoding="utf-8")
    stage(tmp_path, *TRACKED)
    checkout = Checkout.at(tmp_path, environment=FrozenOrderedDict[str, str]())
    assert checkout is not None
    assert checkout.tree() == _tree()
