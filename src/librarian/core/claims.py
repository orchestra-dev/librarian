from typing import Final, assert_never, final, override
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.record import change, field, record, to
from std.result import Err, Ok, Result, Steps, collected, do
lazy from std.collections import OrderedSet

from librarian.core.agents import (
    AgentName,
    Named,
    Session,
    Subagent,
    name_of,
    session_of,
)
from librarian.core.holds import (
    Agent,
    Aspect,
    Auto,
    BothWrite,
    Hold,
    Read,
    Stated,
    Write,
    WriteUnderRead,
    agent_claim,
    claim_subjects,
    conflicts,
    fingerprint,
    overlaps,
    widened,
)
from librarian.core.selection import Defines, Exactly, One, Settings, Union
from librarian.core.settings import (
    InvalidKeyPath,
    Setting,
    config_format,
    key_path,
)
from librarian.core.symbols import (
    ID_SEPARATOR,
    MODULE,
    TOPLEVEL,
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    SymbolId,
    TopLevel,
    kind_of,
    module_id,
    parse_symbol_id,
)
from librarian.core.tree import RepoPath, Role, classify, parse_path
lazy from librarian.core.agents import Identity, SessionId
lazy from librarian.core.holds import (
    Claim,
    ClaimSubjects,
    Commit,
    Conflict,
    HoldId,
    Intent,
    ReadScope,
    Subject,
    WorktreeRoot,
    Written,
)
lazy from librarian.core.index_view import IndexPending
lazy from librarian.core.keys import Key, Snapshot
lazy from librarian.core.packages import DuplicatePackage
lazy from librarian.core.selection import Graph, Selection
lazy from librarian.core.symbols import InvalidSymbolId, Symbol
lazy from librarian.core.tree import FileTree, InvalidPath

DEFAULT_TTL: Final = 15 * 60
DEFAULT_MAX_PER_AGENT: Final = 200


@final
@record
class Module:
    path: RepoPath


type Target = Symbol | Module | Setting


@final
@record
class Edit:
    target: Target
    aspect: Aspect

    @property
    def lexical_scope(self) -> SymbolId | None:
        match self.target:
            case Contract(id=key, parent=parent) if key.rust_macro:
                return parent or SymbolId(path=key.path, qualname=TOPLEVEL)
            case _:
                return None


def _scopes(edits: Iterable[Edit]) -> Iterator[SymbolId]:
    return (
        scope for edit in edits if (scope := edit.lexical_scope) is not None
    )


@final
@record
class Reading:
    target: Target
    aspect: Aspect


@final
@record
class Terms:
    edits: FrozenOrderedSet[Edit]
    reads: FrozenList[Reading]
    intent: Intent

    @property
    def size(self) -> int:
        return len(self.edits) + len(self.reads)


@final
@record
class Held:
    id: HoldId
    holder: Identity
    terms: Terms
    fingerprint: Key
    base: Commit | None
    worktree: WorktreeRoot
    expires_at: float
    warning: str | None = None

    @property
    def agent(self) -> AgentName:
        return name_of(self.holder)


@final
@record
class EditSources:
    symbols: FrozenOrderedSet[SymbolId]
    modules: FrozenOrderedSet[RepoPath]


def edit_sources(terms: Terms, *, live: Iterable[Held]) -> EditSources:
    edits = FrozenList((
        *terms.edits,
        *(edit for held in live for edit in held.terms.edits),
    ))
    return EditSources(
        symbols=FrozenOrderedSet(
            edit.target.id
            for edit in edits
            if not isinstance(edit.target, Module | Setting)
        ),
        modules=FrozenOrderedSet(
            edit.target.path
            for edit in edits
            if isinstance(edit.target, Module)
            and edit.aspect in {Aspect.BODY, Aspect.SIGNATURE}
        ),
    )


@final
@record
class ByName:
    agent: AgentName


@final
@record
class InSession:
    session: SessionId
    worktree: WorktreeRoot


type Owner = ByName | InSession


def owner_of(committer: Identity, *, worktree: WorktreeRoot) -> Owner:
    match committer:
        case Named(name=name):
            return ByName(agent=name)
        case Session(id=session) | Subagent(session=session):
            return InSession(session=session, worktree=worktree)
        case _:
            assert_never(committer)


def owns(owner: Owner, *, held: Held) -> bool:
    match owner:
        case ByName(agent=agent):
            return held.agent == agent
        case InSession(session=session, worktree=worktree):
            return (
                held.worktree == worktree and session_of(held.holder) == session
            )
        case _:
            assert_never(owner)


@final
@record
class UnknownSymbol:
    symbol: SymbolId

    @override
    def __str__(self) -> str:
        return f"{self.symbol} is not a symbol; to add it, claim the members of its scope"


@final
@record
class MissingAspect:
    symbol: Symbol
    aspect: Aspect

    @override
    def __str__(self) -> str:
        return f"{self.symbol.id} is a {kind_of(self.symbol)} and has no {self.aspect} to write"


@final
@record
class ReadOnly:
    path: RepoPath

    @override
    def __str__(self) -> str:
        return f"{self.path} is installed dependency code and is read-only; change it in its own repository"


@final
@record
class Grant:
    terms: Terms
    fingerprint: Key


@final
@record
class ClaimPlan:
    grant: Grant | None
    conflicts: FrozenList[Conflict]
    error: str | None
    warning: str | None = None


@final
@record
class ClaimResult:
    granted: FrozenList[Held]
    conflicts: FrozenList[Conflict]
    error: str | None
    tests: FrozenList[RepoPath] = field(default_factory=FrozenList)
    unlinked: DuplicatePackage | None = None
    warning: str | None = None
    pending: IndexPending | None = None

    @property
    def ok(self) -> bool:
        return (
            not self.conflicts and self.error is None and self.pending is None
        )


def target_subject(target: Target) -> Subject:
    match target:
        case Module(path=path):
            return module_id(path)
        case Setting():
            return target
        case _:
            return target.id


def subject_of(symbol: SymbolId) -> Subject:
    match config_format(symbol.path), key_path(str(symbol.qualname)):
        case (None, _) | (_, InvalidKeyPath()):
            return symbol
        case _, path:
            return Setting(file=classify(symbol.path), path=path)


def resolve(symbol: SymbolId, *, graph: Graph) -> Result[Target, UnknownSymbol]:
    match subject_of(symbol):
        case Setting() as setting:
            return Ok(setting)
        case _ if symbol.qualname == MODULE:
            return Ok(Module(path=symbol.path))
        case _:
            match graph.by_id.get(symbol):
                case None:
                    return Err(UnknownSymbol(symbol=symbol))
                case target:
                    return Ok(target)


@final
@record
class SymbolAspect:
    symbol: SymbolId
    aspect: Aspect

    @do
    def edit(self, graph: Graph) -> Steps[Edit, UnknownSymbol]:
        target = yield from resolve(self.symbol, graph=graph)
        return Edit(target=target, aspect=self.aspect)

    @do
    def reading(self, graph: Graph) -> Steps[Reading, UnknownSymbol]:
        target = yield from resolve(self.symbol, graph=graph)
        return Reading(target=target, aspect=self.aspect)


@final
@record
class ClaimRequest:
    writes: FrozenList[SymbolAspect]
    reads: FrozenList[SymbolAspect]
    intent: Intent

    @property
    def targets(self) -> EditSources:
        modules = (
            item.symbol.path
            for item in self.writes
            if item.symbol.qualname == MODULE
            and item.aspect in {Aspect.BODY, Aspect.SIGNATURE}
        )
        members = (
            item.symbol.path
            for item in self.reads
            if item.aspect is Aspect.MEMBERS
        )
        macro_files = (
            item.symbol.path for item in self.writes if item.symbol.rust_macro
        )
        return EditSources(
            symbols=FrozenOrderedSet(
                item.symbol for item in (*self.writes, *self.reads)
            ),
            modules=FrozenOrderedSet((*modules, *members, *macro_files)),
        )

    @do
    def terms(self, graph: Graph) -> Steps[Terms, UnknownSymbol]:
        edits = yield from collected(item.edit(graph) for item in self.writes)
        reads = yield from collected(item.reading(graph) for item in self.reads)
        scopes = yield from collected(
            resolve(scope, graph=graph) for scope in _scopes(edits)
        )
        bodies = (Edit(target=scope, aspect=Aspect.BODY) for scope in scopes)
        return Terms(
            edits=FrozenOrderedSet((*edits, *bodies)),
            reads=reads,
            intent=self.intent,
        )


def _selection(target: Target) -> Selection:
    match target:
        case Module(path=path):
            return Exactly(file=classify(path))
        case Setting(file=file, path=path):
            return Settings(of=Exactly(file=file), under=path)
        case _:
            return One(symbol=target)


def _written(edit: Edit) -> Selection:
    match edit.target, edit.aspect:
        case Module(), Aspect.BODY | Aspect.SIGNATURE:
            module = _selection(edit.target)
            return Union(parts=FrozenList((module, Defines(of=module))))
        case _:
            return _selection(edit.target)


def claim_of(agent: AgentName, *, terms: Terms, tree: FileTree) -> Claim:
    writes = FrozenList(
        Write(selection=_written(edit), aspect=edit.aspect)
        for edit in terms.edits
    )
    claim = agent_claim(
        Agent(name=agent), writes=writes, intent=terms.intent, tree=tree
    )
    aspects = FrozenOrderedSet(reading.aspect for reading in terms.reads)
    reads = FrozenList(
        Read(
            selection=Union(
                parts=FrozenList(
                    _selection(reading.target)
                    for reading in terms.reads
                    if reading.aspect is aspect
                )
            ),
            aspect=aspect,
        )
        for aspect in aspects
    )
    return widened(claim, wider=reads)


def hold_of(held: Held, *, tree: FileTree) -> Hold:
    return Hold(
        id=held.id,
        claim=claim_of(held.agent, terms=held.terms, tree=tree),
        fingerprint=held.fingerprint,
        base=held.base,
    )


def _aspects(symbol: Symbol) -> FrozenOrderedSet[Aspect]:
    match symbol:
        case Class():
            return FrozenOrderedSet((
                Aspect.BODY,
                Aspect.SIGNATURE,
                Aspect.MEMBERS,
            ))
        case Function() | Constant():
            return FrozenOrderedSet((Aspect.BODY, Aspect.SIGNATURE))
        case Contract() | Alias():
            return FrozenOrderedSet((Aspect.SIGNATURE,))
        case TopLevel() | File():
            return FrozenOrderedSet((Aspect.BODY,))
        case _:
            assert_never(symbol)


def _missing(edit: Edit) -> MissingAspect | None:
    match edit.target:
        case Module() | Setting():
            return None
        case symbol if edit.aspect in _aspects(symbol):
            return None
        case symbol:
            return MissingAspect(symbol=symbol, aspect=edit.aspect)


def _read_only(edit: Edit) -> ReadOnly | None:
    path = _file_of(target_subject(edit.target))
    match classify(path).role:
        case Role.DEPENDENCY:
            return ReadOnly(path=path)
        case _:
            return None


def _refused(edit: Edit) -> ReadOnly | MissingAspect | None:
    return _read_only(edit) or _missing(edit)


def _covers(held: Aspect, *, wanted: Aspect) -> bool:
    return held is Aspect.SIGNATURE or held is wanted


def _within(subject: Subject, *, held: Subject) -> bool:
    match held, subject:
        case Setting(), Setting():
            return held.file.path == subject.file.path and held.path.encloses(
                subject.path
            )
        case _:
            return held == subject


def _covered(edit: Edit, *, mine: OrderedSet[Written]) -> bool:
    subject = target_subject(edit.target)
    return any(
        _within(subject, held=write.subject)
        and _covers(write.aspect, wanted=edit.aspect)
        for write in mine
    )


def _subjects(
    live: Iterable[Held],
    *,
    snapshot: ReadScope,
) -> OrderedMapping[Hold, ClaimSubjects]:
    tree, graph = snapshot.tree, snapshot.graph
    return FrozenOrderedDict(
        (hold, claim_subjects(hold.claim, tree=tree, graph=graph))
        for hold in (hold_of(held, tree=tree) for held in live)
    )


def _against(
    claim: Claim,
    *,
    snapshot: ReadScope,
    holds: OrderedMapping[Hold, ClaimSubjects],
) -> FrozenList[Conflict]:
    input_conflicts = conflicts(
        claim,
        subjects=claim_subjects(
            claim, tree=snapshot.tree, graph=snapshot.graph
        ),
        holds=holds,
    )
    return FrozenList(input_conflicts)


def check_commit(
    agent: AgentName,
    *,
    owner: Owner,
    terms: Terms,
    snapshot: Snapshot,
    live: OrderedSequence[Held],
) -> ClaimResult:
    matching = filter(None, map(_refused, terms.edits))
    refused = next(matching, None)
    if refused is not None:
        return ClaimResult(
            granted=FrozenList(), conflicts=FrozenList(), error=str(refused)
        )
    found = _against(
        claim_of(agent, terms=terms, tree=snapshot.tree),
        snapshot=snapshot,
        holds=_subjects(
            (held for held in live if not owns(owner, held=held)),
            snapshot=snapshot,
        ),
    )
    return ClaimResult(granted=FrozenList(), conflicts=found, error=None)


def _granted(
    agent: AgentName,
    *,
    terms: Terms,
    snapshot: ReadScope,
    live: OrderedSequence[Held],
) -> ClaimPlan:
    matching = filter(None, map(_refused, terms.edits))
    refused = next(matching, None)
    if refused is not None:
        return ClaimPlan(grant=None, conflicts=FrozenList(), error=str(refused))
    holds = _subjects(live, snapshot=snapshot)
    mine = FrozenOrderedSet(
        write
        for hold, subjects in holds.items()
        if hold.claim.holder.name == agent
        for write in subjects.writes
    )
    pending = FrozenOrderedSet(
        edit for edit in terms.edits if not _covered(edit, mine=mine)
    )
    protected = _protected(terms.edits, pending=pending)
    asked = change(terms, to(Terms, edits=FrozenOrderedSet(protected)))
    if not asked.size:
        return ClaimPlan(grant=None, conflicts=FrozenList(), error=None)
    claim = claim_of(agent, terms=asked, tree=snapshot.tree)
    if found := _against(claim, snapshot=snapshot, holds=holds):
        return ClaimPlan(grant=None, conflicts=found, error=None)
    return ClaimPlan(
        grant=Grant(
            terms=asked, fingerprint=fingerprint(claim, snapshot=snapshot)
        ),
        conflicts=FrozenList(),
        error=None,
    )


def plan_claim(
    agent: AgentName,
    *,
    terms: Terms,
    snapshot: ReadScope,
    live: OrderedSequence[Held],
    cap: int,
) -> ClaimPlan:
    planned = _granted(agent, terms=terms, snapshot=snapshot, live=live)
    match planned.grant:
        case None:
            return planned
        case grant:
            held = sum(hold.terms.size for hold in live if hold.agent == agent)
            if held + grant.terms.size <= cap:
                return planned
            error = f"hold cap reached: {held} held + {grant.terms.size} asked > {cap}"
            return ClaimPlan(grant=None, conflicts=FrozenList(), error=error)


def _protected(
    edits: OrderedSet[Edit],
    *,
    pending: OrderedSet[Edit],
) -> Iterator[Edit]:
    if edits == pending or not pending:
        return iter(pending)
    scopes = FrozenOrderedSet(_scopes(edits))
    if not scopes:
        return iter(pending)
    needed = FrozenOrderedSet(_scopes(pending))

    def keep(edit: Edit) -> bool:
        subject = target_subject(edit.target)
        if edit.aspect is Aspect.BODY and subject in scopes:
            return subject in needed
        return edit in pending

    return filter(keep, edits)


def released(
    held: Held,
    *,
    symbols: OrderedSet[SymbolId],
    snapshot: Snapshot,
) -> Held | None:
    subjects = FrozenOrderedSet(map(subject_of, symbols))
    edits = held.terms.edits
    pending = FrozenOrderedSet(
        edit for edit in edits if target_subject(edit.target) not in subjects
    )
    protected = _protected(edits, pending=pending)
    terms = change(
        held.terms,
        to(
            Terms,
            edits=FrozenOrderedSet(protected),
            reads=FrozenList(
                reading
                for reading in held.terms.reads
                if target_subject(reading.target) not in subjects
            ),
        ),
    )
    if not terms.size:
        return None
    if terms == held.terms:
        return held
    claim = claim_of(held.agent, terms=terms, tree=snapshot.tree)
    return change(
        held,
        to(
            Held, terms=terms, fingerprint=fingerprint(claim, snapshot=snapshot)
        ),
    )


def dropped(_held: Held) -> None:
    return None


type Owned = SymbolId | RepoPath


def parse_owned(text: str) -> Owned | InvalidSymbolId | InvalidPath:
    if ID_SEPARATOR in text:
        return parse_symbol_id(text)
    return parse_path(text)


def _file_of(subject: Subject) -> RepoPath:
    match subject:
        case Setting(file=file):
            return file.path
        case _:
            return subject.path


def _concerns(owned: Owned, *, subject: Subject) -> bool:
    match owned:
        case RepoPath():
            return _file_of(subject) == owned
        case _:
            return overlaps(subject_of(owned), other=subject)


def _touches(owned: Owned, *, claim: Claim, snapshot: Snapshot) -> bool:
    found = claim_subjects(claim, tree=snapshot.tree, graph=snapshot.graph)
    return any(
        _concerns(owned, subject=subject)
        for subject in (
            *found.reads,
            *(write.subject for write in found.writes),
        )
    )


def touching(
    owned: Owned,
    *,
    live: OrderedSequence[Held],
    snapshot: Snapshot,
) -> OrderedSequence[Held]:
    return FrozenList(
        held
        for held in live
        if _touches(
            owned,
            claim=hold_of(held, tree=snapshot.tree).claim,
            snapshot=snapshot,
        )
    )


def part_of(subject: Subject, *, aspect: Aspect) -> str:
    match subject:
        case Setting():
            return "value"
        case _:
            return aspect


def _why(intent: Intent) -> str:
    match intent:
        case Auto():
            return " (taken by the write hook)"
        case Stated(text=""):
            return ""
        case Stated(text=text):
            return f" (intent: {text!r})"
        case _:
            assert_never(intent)


def describe(conflict: Conflict) -> str:
    claim = conflict.hold.claim
    holder = claim.holder.name
    why = _why(claim.intent)
    match conflict:
        case BothWrite(subject=subject, wanted=wanted, held=held):
            return f"{subject}: you write its {part_of(subject, aspect=wanted)}, {holder} writes its {part_of(subject, aspect=held)}{why}"
        case WriteUnderRead(subject=subject) if conflict.writer == claim.holder:
            return f"{subject}: {holder} changes its {part_of(subject, aspect=Aspect.SIGNATURE)}, which you read{why}"
        case WriteUnderRead(subject=subject):
            return f"{subject}: you change its {part_of(subject, aspect=Aspect.SIGNATURE)}, which {holder} reads{why}"
        case _:
            assert_never(conflict)
