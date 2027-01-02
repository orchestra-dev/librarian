from collections.abc import Iterable
from os import environ
from pathlib import Path
from shlex import split
from sys import addaudithook
from typing import Final

import pytest
from hypothesis import settings
from std.collections import FrozenList, FrozenOrderedSet, OrderedSequence

from librarian.core.hermetic import NO_CACHE, PYTEST
from librarian.core.indexers import (
    SCIP_PYTHON,
    UV_RUN,
    UV_SYNC,
)
from librarian.core.keys import INTERPRETER_PROBE
from librarian.shell.infrastructure.callers import CallerStore
from librarian.shell.infrastructure.index.commands import (
    NPM_CI,
    WEBPACK,
    indexer_cache,
)
from tests import support
from tests.fakes import FakeCallers
from tests.note_repositories import Clones, repositories
from tests.support import BILLING, FakeClock, commit, init, stage

SPAWNS: Final = FrozenOrderedSet(
    "subprocess.Popen", "os.posix_spawn", "os.exec"
)
CURRENT: Final = "PYTEST_CURRENT_TEST"
PR_AUTHORIZATION: Final = (
    "tests/test_outcome_publication.py::test_github_state_authorizes"
)
BACKUPS: Final = "tests/test_outcome_transport.py::test_fresh_backups"
INDEXING: Final = "tests/test_own_key_determinism.py::"
PROFILE_RUN: Final = "tests/test_key_determinism.py::test_shop_quotes_use_the_tracked_tree_in_both_caller_environments"
QUOTE_RUN: Final = FrozenList(
    support.PYTHON, *PYTEST, *NO_CACHE, "tests/test_billing.py::test_quote"
)
INDEXER_COMMANDS: Final = (UV_SYNC, UV_RUN)
PYTHON_BUILD: Final = (
    FrozenList.of(split(NPM_CI)),
    FrozenList.of(split(WEBPACK)),
)


def _records(arguments: OrderedSequence[object]) -> bool:
    match arguments:
        case (
            _,
            [
                support.PYTHON,
                "-m",
                "pytest",
                "-p",
                support.RECORDER | support.PYTEST_READS,
            ],
            *_,
        ):
            return True
        case (_, command, *_) if isinstance(command, Iterable) and environ.get(
            CURRENT, ""
        ).startswith(PROFILE_RUN):
            return FrozenList.of(command) == QUOTE_RUN
        case _:
            return False


def _launches(command: Iterable[object]) -> bool:
    words = FrozenList.of(map(str, command))
    first = next(iter(words), "")
    program = Path(first).resolve()
    pinned = program.is_relative_to(indexer_cache(environ).resolve())
    return (
        pinned
        or " ".join(words).startswith(INDEXER_COMMANDS)
        or INTERPRETER_PROBE in words
    )


def _installs(command: Iterable[object], *, cwd: Path) -> bool:
    words = FrozenList.of(map(str, command))
    cache = indexer_cache(environ).resolve()
    folder = cwd.resolve()
    return words in PYTHON_BUILD and folder.is_relative_to(
        cache / SCIP_PYTHON.name
    )


def _indexes(arguments: OrderedSequence[object]) -> bool:
    current = environ.get(CURRENT, "")
    match arguments:
        case (_, command, (str() | Path()) as cwd, *_) if isinstance(
            command, Iterable
        ):
            return current.startswith(INDEXING) and (
                _launches(command) or _installs(command, cwd=Path(cwd))
            )
        case (_, command, *_) if isinstance(command, Iterable):
            return current.startswith(INDEXING) and _launches(command)
        case _:
            return False


def _allows_remote(current: str, words: OrderedSequence[str]) -> bool:
    return (
        (
            current.startswith((
                "tests/test_notes.py::",
                "tests/test_note_store.py::",
            ))
            and any(name in words for name in ("origin", "nowhere"))
        )
        or (
            current.startswith("tests/test_key_determinism.py::")
            and "origin" in words
        )
        or (
            current.startswith("tests/test_shared_recordings.py::")
            and "shared" in words
        )
        or current.startswith((
            "tests/test_outcome_transport.py::",
            "tests/test_outcome_snapshots.py::",
            "tests/test_staged_outcomes.py::",
            "tests/test_outcome_publication.py::test_publication_keeps_only_staged_keys_in_the_attested_plan",
            PR_AUTHORIZATION,
        ))
    )


def _transports_outcomes(arguments: OrderedSequence[object]) -> bool:
    current = environ.get(CURRENT, "")
    match arguments:
        case (str(program), command, *_) if isinstance(command, Iterable):
            words = FrozenList.of(map(str, command))
        case _:
            return False
    executable = Path(program).name
    match words:
        case [_, git_dir, "ls-remote" | "fetch" | "push", *_]:
            return (
                executable in {"git", "git.exe"}
                and git_dir.startswith("--git-dir=")
                and _allows_remote(current, words)
            )
        case [_, git_dir, "repack", "-ad"] | [
            _,
            git_dir,
            "rev-list",
            "--count",
            "--all",
        ]:
            return (
                current.startswith(BACKUPS)
                and executable in {"git", "git.exe"}
                and git_dir.startswith("--git-dir=")
            )
        case [_, "api", "--hostname", "github.com", "--jq", _, path]:
            return (
                current.startswith(PR_AUTHORIZATION)
                and executable == "gh"
                and path.startswith("repos/example/repo/pulls/")
            )
        case _:
            return False


def _refuse(event: str, arguments: Iterable[object]) -> None:
    if event not in SPAWNS:
        return
    args = FrozenList.of(arguments)
    if not (_records(args) or _indexes(args) or _transports_outcomes(args)):
        pytest.fail(f"a test started a process: {event}", pytrace=False)


settings.register_profile("fast", max_examples=50)
settings.register_profile("full", max_examples=1000)
settings.register_profile(
    "mutation", max_examples=10, deadline=None, derandomize=True
)


def pytest_collection() -> None:
    addaudithook(_refuse)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    init(root)
    _ = (root / "billing.py").write_text(BILLING)
    stage(root)
    commit(root, "init")
    return root


@pytest.fixture
def callers(tmp_path: Path, clock: FakeClock) -> CallerStore:
    return CallerStore(path=tmp_path / "state" / "callers.db", clock=clock)


@pytest.fixture
def mcp_callers() -> FakeCallers:
    return FakeCallers()


@pytest.fixture
def clones(tmp_path: Path) -> Clones:
    return repositories(tmp_path)
