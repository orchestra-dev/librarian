from dataclasses import replace
from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet

from librarian.core.collection import Miscollected
from librarian.core.hermetic import EnvironmentFailed, PreparationFailure
from librarian.core.indexers import Commands, Disabled
from librarian.core.keys import (
    IndexBehind,
    Interpreter,
    InterpreterLags,
    NoIndex,
    Snapshot,
    Threading,
    Unlocked,
    Version,
)
from librarian.core.resync import IndexPolicy
from librarian.core.scip import NO_CONTENTS, index_meta
from librarian.shell.application import Librarian
from librarian.shell.interfaces.library import CommandGraph, Keys
from tests import configured_workspace
from tests.configured_workspace import (
    LOCKED,
    RESOLVED,
    TOML_CHECKS,
)
from tests.fakes import TREE_ROOT, FakeTree
from tests.settings_inputs import PYPROJECT
from tests.stores import FakeIndex, FakeWorktree, IndexPresence
from tests.support import commit, init, repo_path, stage, write_file


def test_keying_ignores_untracked_librarian_settings_until_staged() -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict((("a.py", "x = 1\n"),))
    )
    librarian = configured_workspace.librarian(worktree)
    before = configured_workspace.opened(librarian)
    worktree.write(PYPROJECT, b'[tool.librarian]\ndata = ["a.py"]\n')
    assert (
        configured_workspace.opened(librarian).declarations
        == before.declarations
    )
    worktree.stage()
    assert (
        configured_workspace.opened(librarian).declarations
        != before.declarations
    )


def test_a_leftover_tree_interpreter_without_a_tracked_lock_cannot_change_keys() -> (
    None
):
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict(((".python-version", "3.15.2\n"), ("a.md", ""))),
    )
    fresh = configured_workspace.librarian(worktree)
    before = configured_workspace.opened(fresh)
    warm = replace(fresh, tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED))
    worktree.write("uv.lock", b"")
    assert configured_workspace.opened(warm).pins == before.pins
    worktree.stage()
    assert configured_workspace.opened(warm).pins.interpreter == RESOLVED


def test_a_tree_whose_interpreter_lags_the_python_pin_refuses_to_key() -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            (".python-version", "3.15\n"),
            ("uv.lock", ""),
            ("a.md", ""),
        )),
    )
    commands = FrozenList(("scip-python index",))
    built = replace(
        NO_CONTENTS, meta=replace(NO_CONTENTS.meta, commands=commands)
    )
    resolved = Interpreter(
        implementation="cpython",
        version=Version("3.14.1"),
        build="3.14.1 (main) [Clang]",
        machine="x86_64",
        threading=Threading.GIL,
    )
    lagging = replace(
        configured_workspace.librarian(worktree),
        index=FakeIndex(stored=built),
        tree=FakeTree(root=TREE_ROOT, resolved=resolved),
        indexers=Commands(steps=commands),
    )
    assert lagging.keys() == InterpreterLags(
        requested=Version("3.15"), resolved=resolved
    )


def test_an_unchanged_lock_cannot_conceal_an_interpreter_change() -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict(((".python-version", "3.15\n"), ("uv.lock", ""))),
    )
    app = configured_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    current = replace(app, tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED))
    before = Keys.opened(current, command=command)
    assert isinstance(before, Keys)
    assert before.session.pins.interpreter == RESOLVED
    lagging = replace(RESOLVED, version=Version("3.14.1"))
    changed = replace(app, tree=FakeTree(root=TREE_ROOT, resolved=lagging))
    assert Keys.opened(changed, command=command) == InterpreterLags(
        requested=Version("3.15"), resolved=lagging
    )


def test_a_checkout_without_an_index_refuses_to_key() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.md", ""),)))
    unindexed = replace(
        configured_workspace.librarian(worktree),
        index=FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING),
    )
    assert unindexed.keys() == NoIndex()


def test_keying_refuses_an_installed_package_the_lock_doesnt_list(
    tmp_path: Path,
) -> None:
    _ = configured_workspace.installed(tmp_path, "ruff", top_level="ruff\n")
    _ = configured_workspace.installed(tmp_path, "extra", top_level="extra\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    refused = configured_workspace.librarian(worktree).keys()
    assert isinstance(refused, Unlocked)
    assert str(refused) == "extra 1.0 is installed but the lock doesn't list it"


@pytest.mark.parametrize(
    "name",
    FrozenList((
        "METADATA",
        "RECORD",
        "direct_url.json",
        "entry_points.txt",
        "top_level.txt",
    )),
)
def test_unreadable_installation_evidence_cannot_authorize_a_snapshot(
    tmp_path: Path,
    name: str,
) -> None:
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    path = info / name
    original = path.read_bytes() if path.exists() else None
    if path.exists():
        path.unlink()
    path.mkdir()
    for observed in (before.refreshed(), Keys.opened(app), app.keys()):
        assert isinstance(observed, EnvironmentFailed)
        assert observed.reason is PreparationFailure.INVALID_INSTALLATION
    path.rmdir()
    if original is not None:
        _ = path.write_bytes(original)
    assert configured_workspace.opened(app) == before.session


@pytest.mark.parametrize(
    ("name", "text"),
    FrozenList((
        ("METADATA", "Version: 1.0\n"),
        ("METADATA", "Name: six\nName: other\nVersion: 1.0\n"),
        ("RECORD", "six.py,,size\n"),
        ("RECORD", ""),
        ("RECORD", '"six.py,,\n'),
        ("direct_url.json", "{"),
        ("direct_url.json", "{}"),
        (
            "direct_url.json",
            '{"url":"https://example.com","archive_info":{},"dir_info":{}}',
        ),
        ("direct_url.json", '{"url":"https://example.com","vcs_info":{}}'),
        (
            "direct_url.json",
            '{"url":"https://example.com","vcs_info":{"vcs":"hg","commit_id":"1"}}',
        ),
        ("entry_points.txt", "[pytest11]\nbroken\n"),
    )),
)
def test_malformed_package_inputs_refuse_the_previous_keys(
    tmp_path: Path,
    name: str,
    text: str,
) -> None:
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app, command=CommandGraph(policy=IndexPolicy.LOCAL))
    assert isinstance(before, Keys)
    _ = (info / name).write_text(text)
    assert isinstance(before.refreshed(), EnvironmentFailed)


@pytest.mark.parametrize(
    ("source", "python_input"),
    FrozenList((
        ("src/main.rs", "tasks.py"),
        ("src/index.ts", "support/stub.pyi"),
        ("src/index.js", "uv.lock"),
        ("src/lib.rs", "tools/pyproject.toml"),
        ("src/index.ts", "tests/pytest.ini"),
        ("src/lib.rs", "pyrightconfig.json"),
    )),
)
def test_only_tracked_python_inputs_require_the_checkout_installation(
    tmp_path: Path,
    source: str,
    python_input: str,
) -> None:
    worktree = FakeWorktree(tmp_path, FrozenOrderedDict(((source, ""),)))
    app = configured_workspace.librarian(worktree)
    command = CommandGraph(policy=IndexPolicy.LOCAL)
    before = Keys.opened(app, command=command)
    assert isinstance(before, Keys)
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    assert configured_workspace.opened(app) == before.session
    (info / "RECORD").unlink()
    worktree.write(python_input, b"")
    assert isinstance(before.refreshed(), Keys)
    worktree.stage()
    assert isinstance(before.refreshed(), EnvironmentFailed)
    assert isinstance(Keys.opened(app), EnvironmentFailed)
    worktree.write(python_input, None)
    worktree.stage()
    restored = before.refreshed()
    assert isinstance(restored, Keys)
    assert restored.session == before.session
    assert configured_workspace.opened(app) == restored.session


def test_duplicate_installations_cannot_choose_a_provider_by_directory_order(
    tmp_path: Path,
) -> None:
    _ = configured_workspace.installed(tmp_path, "six", top_level="shared\n")
    _ = configured_workspace.installed(tmp_path, "ruff", top_level="shared\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import shared\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    modules = before.session.graph.configs.environment.modules
    assert modules.get("shared") == FrozenOrderedSet(("six", "ruff"))
    duplicate = configured_workspace.installed(
        tmp_path, "SIX", top_level="other\n"
    )
    for observed in (before.refreshed(), Keys.opened(app), app.keys()):
        assert isinstance(observed, EnvironmentFailed)
        assert observed.reason is PreparationFailure.INVALID_INSTALLATION
    _ = duplicate.rename(tmp_path / "unused")
    assert configured_workspace.opened(app) == before.session


def test_a_second_snapshot_rechecks_the_installation_in_the_same_view(
    tmp_path: Path,
) -> None:
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    path = info / "RECORD"
    with app.verification() as view:
        before = view.snapshot(None)
        assert isinstance(before, Snapshot)
        content = path.read_bytes()
        path.unlink()
        assert isinstance(view.snapshot(None), EnvironmentFailed)
        _ = path.write_bytes(content)
        assert view.snapshot(None) == before


def test_a_link_to_moved_metadata_cannot_confirm_ownership(
    tmp_path: Path,
) -> None:
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    before = Keys.opened(configured_workspace.librarian(worktree))
    assert isinstance(before, Keys)
    moved = info.rename(tmp_path / "metadata")
    info.symlink_to(moved, target_is_directory=True)
    assert isinstance(before.refreshed(), EnvironmentFailed)


def test_an_unresolvable_record_entry_cannot_prove_a_file_absent(
    tmp_path: Path,
) -> None:
    info = configured_workspace.installed(tmp_path, "six", top_level="six\n")
    _ = (info / "RECORD").write_text("six.py,,\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import six\n"), ("uv.lock", LOCKED))),
    )
    app = configured_workspace.librarian(worktree)
    before = Keys.opened(app)
    assert isinstance(before, Keys)
    path = info.parent / "six.py"
    path.symlink_to(path)
    assert isinstance(before.refreshed(), EnvironmentFailed)
    path.unlink()
    path.mkdir()
    assert isinstance(before.refreshed(), EnvironmentFailed)


def test_keying_refuses_an_index_built_from_older_files() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.py", ""),)))
    meta = index_meta(
        None,
        commands=FrozenList(("scip-python index",)),
        sources=FrozenOrderedDict((("a.py", b"old = 1\n"),)),
    )
    built = replace(
        NO_CONTENTS,
        meta=meta,
    )
    librarian = replace(
        configured_workspace.librarian(worktree),
        index=FakeIndex(stored=built),
        indexers=Commands(steps=built.meta.commands),
    )
    assert librarian.keys() == IndexBehind(
        paths=FrozenList((repo_path("a.py"),))
    )
    new_meta = index_meta(
        None,
        commands=FrozenList(("scip-python index",)),
        sources=FrozenOrderedDict((("a.py", b""),)),
    )
    current = replace(
        built,
        meta=new_meta,
    )
    assert isinstance(
        replace(librarian, index=FakeIndex(stored=current)).keys(), Snapshot
    )


def _with_pytest_options(root: Path, *, source: str) -> Librarian:
    init(root)
    write_file(root, source, "")
    stage(root)
    commit(root, "Track the non-Python project")
    instance = Librarian.at(
        root,
        environment=FrozenOrderedDict[str, str]((
            ("PYTEST_ADDOPTS", "--ignore=spec"),
        )),
    )
    assert instance is not None
    return replace(instance, indexers=Disabled())


@pytest.mark.parametrize("source", FrozenList(("main.ts", "main.rs")))
def test_pytest_options_only_refuse_keys_while_python_inputs_are_tracked(
    tmp_path: Path,
    source: str,
) -> None:
    app = _with_pytest_options(tmp_path, source=source)
    before = Keys.opened(app, command=CommandGraph(policy=IndexPolicy.LOCAL))
    assert isinstance(before, Keys)
    path = "test_one.py"
    write_file(tmp_path, path, "")
    assert isinstance(before.refreshed(), Keys)
    stage(tmp_path, path)
    refused = before.refreshed()
    assert isinstance(refused, Miscollected)
    assert "PYTEST_ADDOPTS" in refused.reason
    assert app.keys() == refused
    (tmp_path / path).unlink()
    stage(tmp_path)
    restored = before.refreshed()
    assert isinstance(restored, Keys)
    assert restored.session == before.session


@pytest.mark.parametrize(
    ("file", "contents"),
    FrozenList((
        ("pytest.ini", "[section\n"),
        ("pytest.ini", "[pytest]\npythonpath = ../outside\n"),
        ("pytest.ini", "[pytest]\naddopts = -o pythonpath=vendor\n"),
        ("pytest.toml", '[pytest]\npythonpath = ["/outside"]\n'),
        (PYPROJECT, '[tool.pytest]\npythonpath = "src"\n'),
        (PYPROJECT, '[tool.pytest]\npythonpath = ["untracked"]\n'),
        ("setup.cfg", "[pytest]\n"),
        ("pytest.toml", "[pytest]\npython_files = 4\n"),
        ("pytest.toml", TOML_CHECKS),
        (
            PYPROJECT,
            '[tool.pytest]\naddopts = "-q"\n[tool.pytest.ini_options]\ntestpaths = ["tests"]\n',
        ),
        ("spec/pyproject.toml", "[tool.pytest]\naddopts = 2\n"),
    )),
)
def test_invalid_collection_sources_refuse_keying(
    file: str,
    contents: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"), FrozenOrderedDict(((file, contents),))
    )
    assert isinstance(
        configured_workspace.librarian(worktree).keys(), Miscollected
    )


@pytest.mark.parametrize(
    "path_text",
    FrozenList((
        "../../shared",
        "/shared",
        "D:/shared",
        "../missing",
        "missing/../../shared",
        "pytest.ini/../../shared",
        "../shared/basket.py/..",
    )),
)
def test_a_package_cannot_name_an_outside_or_untracked_python_root(
    path_text: str,
) -> None:
    worktree = FakeWorktree(
        Path("/repo"),
        FrozenOrderedDict((
            ("part/pytest.ini", f"[pytest]\npythonpath = {path_text}\n"),
            ("shared/basket.py", ""),
        )),
    )
    assert isinstance(
        configured_workspace.librarian(worktree).keys(), Miscollected
    )
