from typing import Final
lazy from collections.abc import Iterable

from pygit2 import Oid, Repository, Signature
from std.collections import FrozenList
from std.result import raised

from librarian.core import holds
from librarian.core.keys import Key
from librarian.core.outcomes import Failed, Finding, Observed, Passed
from librarian.core.tree import RepoPath

NEW: Final = Key("new")


CONFLICT: Final = Key("conflict")


PASSED: Final = Observed(outcome=Passed(), commit=holds.Commit("old"))


FAILED: Final = Observed(
    outcome=Failed(
        first=Finding(
            path=raised(RepoPath.from_text("check.py")),
            span=None,
            rule="check",
            message="failed",
        ),
        rest=FrozenList(),
    ),
    commit=holds.Commit("new"),
)


def revision(repository: Repository, *, parents: Iterable[Oid]) -> Oid:
    author = Signature("test", "test@example.com")
    return repository.create_commit(
        "HEAD",
        author,
        author,
        "tree",
        repository.TreeBuilder().write(),
        list[Oid](parents),
    )
