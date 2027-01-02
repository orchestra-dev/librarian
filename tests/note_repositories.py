from typing import Final, final
lazy from pathlib import Path

from pygit2 import Commit, Oid, Repository, Signature, Tree, init_repository
from std.codec import Json, Tags
from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import amend, to

from librarian.core import holds
from librarian.core.digests import Digest
from librarian.core.keys import Key
from librarian.core.outcomes import Failed, Finding, Noted, Observed, Passed
from librarian.core.recordings import CaseRecording, Recording
from librarian.core.symbols import Position, Span
from librarian.shell.infrastructure.notes.store import RUNS, Log, Outcomes
from tests.support import module_ran, repo_path, symbol, symbols

WRITER: Final = Signature("t", "t@example.com")


RUNS_REF: Final = "refs/notes/librarian-runs"


NUMBERS: Final = Json(int, tags=Tags.OMITTED)


RUN_NOTES: Final = FrozenList((RUNS,))


TWO: Final = 2


LOCAL_ENVIRONMENT: Final = FrozenOrderedDict[str, str]((
    ("GH_TOKEN", ""),
    ("GITHUB_TOKEN", ""),
    ("GIT_CONFIG_COUNT", "0"),
))


UNIT: Final = Key("9f" * 32)


FOUND: Final = Finding(
    path=repo_path("billing.py"),
    span=Span(start=Position(line=3, column=4), end=Position(line=3, column=9)),
    rule="no-print",
    message="print is a side effect",
)


FAILED: Final = Observed(
    outcome=Failed(
        first=FOUND,
        rest=FrozenList((
            Finding(
                path=repo_path("rates.json"),
                span=None,
                rule="schema",
                message="rates is not an object",
            ),
        )),
    ),
    commit=holds.Commit("c1"),
)


PASSED: Final = Observed(outcome=Passed(), commit=holds.Commit("c2"))


@final
class Clones:
    def __init__(
        self,
        *,
        remote: Repository,
        ours: Repository,
        theirs: Repository,
    ) -> None:
        self.remote = remote
        self.ours = ours
        self.theirs = theirs


def repositories(tmp_path: Path) -> Clones:
    remote = tmp_path / "remote.git"
    _ = init_repository(remote, bare=True)

    def cloned(name: str) -> Repository:
        found = init_repository(tmp_path / name)
        _ = found.remotes.create("origin", str(remote))
        return found

    return Clones(
        remote=Repository(remote), ours=cloned("ours"), theirs=cloned("theirs")
    )


def about(repository: Repository, text: str) -> Digest:
    blob = repository.create_blob(text.encode())
    return Digest(str(blob))


def runs(repository: Repository) -> Log[int]:
    return Log(repository=repository, ref=RUNS_REF, wire=NUMBERS)


def tip(repository: Repository) -> Oid | None:
    found = repository.references.get(RUNS_REF)
    return found.peel(Commit).id if found is not None else None


TEST_FILE: Final = "tests/test_billing.py"


def case(test: str, *, case: str | None, body: str) -> CaseRecording:
    return CaseRecording(
        test=symbol(f"{TEST_FILE}::{test}"),
        case=case,
        body=Digest(body),
        symbols=FrozenOrderedSet(symbols("billing.py::total")),
        opened=FrozenOrderedSet((repo_path("rates.json"),)),
    )


CENTS: Final = case("test_total", case="cents", body="2b")


PLAIN: Final = case("test_amount", case=None, body="3c")


NOTED_RECORDING: Final = Recording(
    test=repo_path(TEST_FILE),
    content=Digest("1a"),
    commit=holds.Commit("abc"),
    module=module_ran(
        TEST_FILE, ran=symbols("billing.py::<toplevel>"), body=Digest("4d")
    ),
    cases=FrozenList((CENTS, PLAIN)),
)


def history(repository: Repository) -> int:
    head = tip(repository)
    return sum(1 for _ in repository.walk(head)) if head is not None else 0


SHOP: Final = symbols("shop.py::price", "shop.py::fee", "b.py::rate")


DATA: Final = (repo_path("z.csv"), repo_path("a.csv"))


SHOP_CASE: Final = amend(
    CENTS,
    to(
        CaseRecording,
        symbols=FrozenOrderedSet(SHOP),
        opened=FrozenOrderedSet(DATA),
    ),
)


SHOP_RECORDING: Final = amend(
    NOTED_RECORDING, to(Recording, cases=FrozenList((SHOP_CASE,)))
)


def notes_tree(repository: Repository) -> Tree:
    reference = repository.references.get(RUNS_REF)
    assert reference is not None
    return reference.peel(Tree)


def detached(repository: Repository, tree: Oid, *, message: str) -> Oid:
    return repository.create_commit(None, WRITER, WRITER, message, tree, [])


def outcome(repository: Repository) -> Noted | None:
    return Outcomes(repository=repository).noted((UNIT,)).get(UNIT)
