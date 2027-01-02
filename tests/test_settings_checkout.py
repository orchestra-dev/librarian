from pathlib import Path

import pytest
from std.collections import FrozenList, FrozenOrderedDict
from std.record import amend, to

from librarian.core.collection import Miscollected
from librarian.core.hermetic import EnvironmentFailed
from librarian.core.indexers import Commands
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
from librarian.core.scip import (
    NO_CONTENTS,
    IndexContents,
    IndexMeta,
    index_meta,
)
from librarian.shell.application import Librarian
from tests import configured_workspace, settings_inputs
from tests.configured_workspace import (
    LOCKED,
    RESOLVED,
    TOML_CHECKS,
)
from tests.fakes import TREE_ROOT, FakeTree
from tests.settings_inputs import PYPROJECT
from tests.stores import FakeIndex, FakeWorktree, IndexPresence
from tests.support import repo_path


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
    warm = amend(
        fresh, to(Librarian, tree=FakeTree(root=TREE_ROOT, resolved=RESOLVED))
    )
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
    built = amend(
        NO_CONTENTS,
        to(
            IndexContents,
            meta=amend(NO_CONTENTS.meta, to(IndexMeta, commands=commands)),
        ),
    )
    resolved = Interpreter(
        implementation="cpython",
        version=Version("3.14.1"),
        build="3.14.1 (main) [Clang]",
        machine="x86_64",
        threading=Threading.GIL,
    )
    lagging = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            index=FakeIndex(stored=built),
            tree=FakeTree(root=TREE_ROOT, resolved=resolved),
            indexers=Commands(steps=commands),
        ),
    )
    assert lagging.keys() == InterpreterLags(
        requested=Version("3.15"), resolved=resolved
    )


def test_a_checkout_without_an_index_refuses_to_key() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.md", ""),)))
    unindexed = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            index=FakeIndex(stored=NO_CONTENTS, presence=IndexPresence.MISSING),
        ),
    )
    assert unindexed.keys() == NoIndex()


def test_keying_refuses_an_installed_package_the_lock_doesnt_list(
    tmp_path: Path,
) -> None:
    _ = settings_inputs.installed(tmp_path, "ruff", top_level="ruff\n")
    _ = settings_inputs.installed(tmp_path, "extra", top_level="extra\n")
    worktree = FakeWorktree(
        tmp_path,
        FrozenOrderedDict((("a.py", "import ruff\n"), ("uv.lock", LOCKED))),
    )
    refused = configured_workspace.librarian(worktree).keys()
    assert isinstance(refused, Unlocked)
    assert str(refused) == "extra 1.0 is installed but the lock doesn't list it"


def test_a_second_snapshot_rechecks_the_installation_in_the_same_view(
    tmp_path: Path,
) -> None:
    info = settings_inputs.installed(tmp_path, "six", top_level="six\n")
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


def test_keying_refuses_an_index_built_from_older_files() -> None:
    worktree = FakeWorktree(Path("/repo"), FrozenOrderedDict((("a.py", ""),)))
    meta = index_meta(
        None,
        commands=FrozenList(("scip-python index",)),
        sources=FrozenOrderedDict((("a.py", b"old = 1\n"),)),
    )
    built = amend(
        NO_CONTENTS,
        to(
            IndexContents,
            meta=meta,
        ),
    )
    librarian = amend(
        configured_workspace.librarian(worktree),
        to(
            Librarian,
            index=FakeIndex(stored=built),
            indexers=Commands(steps=built.meta.commands),
        ),
    )
    assert librarian.keys() == IndexBehind(
        paths=FrozenList((repo_path("a.py"),))
    )
    new_meta = index_meta(
        None,
        commands=FrozenList(("scip-python index",)),
        sources=FrozenOrderedDict((("a.py", b""),)),
    )
    current = amend(
        built,
        to(
            IndexContents,
            meta=new_meta,
        ),
    )
    assert isinstance(
        amend(librarian, to(Librarian, index=FakeIndex(stored=current))).keys(),
        Snapshot,
    )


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
