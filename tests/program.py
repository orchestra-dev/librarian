from dataclasses import field, replace
from typing import Final, final
lazy from collections.abc import Mapping, Sequence
lazy from pathlib import Path

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record

from librarian.core.agents import Named
from librarian.core.claims import ClaimResult, Edit, Reading, Terms
from librarian.core.holds import AgentName, Aspect, Stated
from librarian.core.scip import indexable
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.holds import HoldStore
from librarian.shell.infrastructure.index import IndexFiles
from librarian.shell.interfaces.rebuild import main
from tests.fakes import EMPTY_INDEX, CallLog
from tests.scip_fixtures import CALLER, billing_index
from tests.support import TESTS, stage
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.infrastructure.index import Detached, Indexer

NO_COMMANDS: Final = FrozenList[str]()


@final
@record
class InProcessLaunch:
    indexer: Indexer
    commands: FrozenList[str] = NO_COMMANDS
    log: CallLog = field(default_factory=CallLog)

    def opened(
        self, start: Path, *, environment: Mapping[str, str]
    ) -> Librarian | None:
        found = Librarian.at(start, environment=environment)
        return self.wired(found) if found is not None else None

    def wired(self, found: Librarian) -> Librarian:
        assert isinstance(found.index, IndexFiles)
        return replace(
            found,
            index=replace(found.index, launch=self),
            indexer=self.indexer,
            index_commands=self.commands,
        )

    def __call__(self, detached: Detached) -> None:
        self.log.add("launch", detached)
        _ = main(
            detached.arguments[2:],
            environment=FrozenOrderedDict(),
            open_application=self.opened,
        )


def claim(
    found: Librarian,
    agent: str,
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Sequence[SymbolId] = (),
    read_as: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    targets = found.resolve(FrozenList(symbol_ids))
    widening = found.resolve(FrozenList(reads))
    assert isinstance(targets, FrozenOrderedDict)
    assert isinstance(widening, FrozenOrderedDict)
    edits = FrozenList(
        Edit(target=target, aspect=aspect) for target in targets.values()
    )
    terms = Terms(
        edits=edits,
        reads=FrozenList(
            Reading(target=target, aspect=read_as)
            for target in widening.values()
        ),
        intent=Stated(text=""),
    )
    return found.claim(Named(name=AgentName(agent)), terms=terms)


def dependents(
    found: Librarian, symbol_id: SymbolId
) -> FrozenOrderedSet[SymbolId]:
    return FrozenOrderedSet(edge.src for edge in found.dependents(symbol_id))


def librarian_at(repo: Path) -> Librarian:
    found = InProcessLaunch(indexer=EMPTY_INDEX).opened(
        repo, environment=FrozenOrderedDict()
    )
    assert found is not None
    return found


def write_index(repo: Path, data: bytes) -> None:
    found = librarian_at(repo)
    index = found.index
    assert isinstance(index, IndexFiles)
    _ = index.path.write_bytes(data)
    _ = index.write_meta(
        None,
        commands=(),
        sources=found.checkout.contents(indexable(index.documents())),
    )


def make_repo(repo: Path, *, with_index: bool = True) -> Path:
    _ = (repo / "caller.py").write_text(CALLER)
    (repo / "tests").mkdir()
    _ = (repo / "tests/test_billing.py").write_text(TESTS)
    stage(repo)
    if with_index:
        write_index(repo, billing_index())
    return repo


def holds_path(found: Librarian) -> Path:
    assert isinstance(found.holds, HoldStore)
    return found.holds.path
