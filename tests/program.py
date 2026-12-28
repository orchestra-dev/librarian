from dataclasses import field, replace
from enum import Enum
from typing import Final, final
lazy from collections.abc import Iterable
lazy from pathlib import Path

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSet,
)
from std.record import stateful

from librarian.core.agents import Named
from librarian.core.claims import ClaimRequest, ClaimResult, SymbolAspect
from librarian.core.digests import content_digest
from librarian.core.holds import AgentName, Aspect, Stated
from librarian.core.scip import decode_index, index_meta, indexable
from librarian.shell.application import Librarian
from librarian.shell.infrastructure.holds import HoldStore
from librarian.shell.infrastructure.index.store import IndexFiles, unwrapped
from librarian.shell.interfaces.rebuild.command import main
from tests.calls import CallLog
from tests.fakes import configured
from tests.indexer import EMPTY_INDEX
from tests.scip_fixtures import CALLER, billing_index
from tests.support import TESTS, stage
lazy from librarian.core.agents import Identity
lazy from librarian.core.holds import Intent
lazy from librarian.core.symbols import SymbolId
lazy from librarian.shell.infrastructure.index.commands import Indexer
lazy from librarian.shell.infrastructure.index.store import Detached
lazy from librarian.shell.process_environment import EnvironmentVariables

NO_COMMANDS: Final = FrozenList[str]()


@final
@stateful
class InProcessLaunch:
    indexer: Indexer
    commands: FrozenList[str] = NO_COMMANDS
    log: CallLog = field(default_factory=CallLog)

    def opened(
        self,
        start: Path,
        *,
        environment: EnvironmentVariables,
    ) -> Librarian | None:
        found = Librarian.at(start, environment=environment)
        return self.wired(found) if found is not None else None

    def wired(self, found: Librarian) -> Librarian:
        assert isinstance(found.index, IndexFiles)
        return replace(
            found,
            index=replace(found.index, launch=self),
            indexer=self.indexer,
            indexers=configured(self.commands),
        )

    def __call__(self, detached: Detached) -> None:
        self.log.add("launch", detached)
        _ = main(
            detached.arguments[2:],
            environment=FrozenOrderedDict[str, str](),
            open_application=self.opened,
        )


def claim_request(
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId],
    read_as: Aspect = Aspect.SIGNATURE,
    intent: Intent,
) -> ClaimRequest:
    return ClaimRequest(
        writes=FrozenList(
            SymbolAspect(symbol=symbol, aspect=aspect) for symbol in symbol_ids
        ),
        reads=FrozenList(
            SymbolAspect(symbol=symbol, aspect=read_as) for symbol in reads
        ),
        intent=intent,
    )


def claim(
    found: Librarian,
    agent: Identity | str,
    aspect: Aspect,
    *symbol_ids: SymbolId,
    reads: Iterable[SymbolId] = (),
    read_as: Aspect = Aspect.SIGNATURE,
) -> ClaimResult:
    request = claim_request(
        aspect,
        *symbol_ids,
        reads=reads,
        read_as=read_as,
        intent=Stated(text=""),
    )
    who = Named(name=AgentName(agent)) if isinstance(agent, str) else agent
    return found.claim(who, request=request)


def dependents(found: Librarian, symbol_id: SymbolId) -> OrderedSet[SymbolId]:
    return FrozenOrderedSet(edge.src for edge in found.dependents(symbol_id))


def librarian_at(repo: Path) -> Librarian:
    found = InProcessLaunch(indexer=EMPTY_INDEX).opened(
        repo, environment=FrozenOrderedDict[str, str]()
    )
    assert found is not None
    return found


def write_index(repo: Path, data: bytes) -> None:
    found = librarian_at(repo)
    index = found.index
    assert isinstance(index, IndexFiles)
    staging = index.store.path.with_suffix(".tmp")
    _ = staging.write_bytes(data)
    decoded = unwrapped(decode_index(data))
    input_indexable = indexable(decoded)
    meta = index_meta(
        None,
        commands=FrozenList(),
        sources=found.checkout.contents(input_indexable),
        data=data,
    )
    _ = index.store.publish(
        staging,
        identity=content_digest(data),
        dependencies=FrozenList(),
        meta=meta,
    )


class RepoIndex(Enum):
    INCLUDED = "included"
    OMITTED = "omitted"


def make_repo(repo: Path, *, index: RepoIndex = RepoIndex.INCLUDED) -> Path:
    _ = (repo / "caller.py").write_text(CALLER)
    (repo / "tests").mkdir()
    _ = (repo / "tests/test_billing.py").write_text(TESTS)
    stage(repo)
    if index is RepoIndex.INCLUDED:
        write_index(repo, billing_index())
    return repo


def holds_path(found: Librarian) -> Path:
    assert isinstance(found.holds, HoldStore)
    return found.holds.path
