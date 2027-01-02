from enum import StrEnum, auto
from functools import cache, partial
from hashlib import sha256
from json import dumps
from typing import Final, NewType, Protocol, assert_never, final
lazy from collections.abc import Iterable, Iterator

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import related
from std.record import amend, asdict, record, to
lazy from std.collections import OrderedSet

from librarian.core.agents import AgentName
from librarian.core.closures import (
    Closures,
    SymbolOrder,
    closure,
    members,
    reachable,
)
from librarian.core.digests import Digest, FileDigest
from librarian.core.edges import ALL_KINDS
from librarian.core.hermetic import (
    ProcessProfile,
    RunnerProfile,
    VersionedInput,
)
from librarian.core.keys import NO_READERS, AnalyzerInputs, Invocation, Key
from librarian.core.selection import (
    Direction,
    Exactly,
    One,
    Settings,
    Union,
    Uses,
    all_symbols,
    digest_links,
    files_of,
    locked_settings,
    rooted,
    rooted_starts,
    select,
    settings_of,
    symbols_of,
)
from librarian.core.settings import Setting
from librarian.core.symbols import (
    TOPLEVEL,
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    TopLevel,
)
lazy from librarian.core import units
lazy from librarian.core.components import Versions, callers_of, versions
lazy from librarian.core.hermetic import ExecutionProfile
lazy from librarian.core.keys import Pins, Snapshot
lazy from librarian.core.selection import (
    Graph,
    Links,
    Node,
    Selection,
)
lazy from librarian.core.symbols import (
    Symbol,
    SymbolId,
    module_id,
    scope_of,
    signature_of,
)
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import (
    Check,
    Composed,
    EveryMutation,
    Included,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    Mutation,
    NamedTest,
    Projection,
    Reach,
    Recorded,
    Rule,
    RuleCode,
    RuleFile,
    RuleGroup,
    RuleTool,
    TestCase,
    Unit,
    Unstated,
    Whole,
)

HoldId = NewType("HoldId", int)
Commit = NewType("Commit", str)
WorktreeRoot = NewType("WorktreeRoot", str)
SettingFile = NewType("SettingFile", str)
SettingPath = NewType("SettingPath", str)

EVERY_MUTATION: Final = "*"


@final
@record
class EditScope:
    tree: FileTree
    graph: Graph
    files: FrozenOrderedDict[RepoPath, FileDigest] = FrozenOrderedDict()
    position_readers: FrozenOrderedSet[SymbolId] = NO_READERS

    def with_uses(self, uses: Graph) -> EditScope:
        defines = uses.defines.including(
            (symbol.id.path, symbol) for symbol in self.graph.symbols
        )
        return amend(
            self,
            to(
                EditScope,
                graph=amend(
                    uses,
                    to(
                        Graph,
                        symbols=uses.symbols | self.graph.symbols,
                        by_id=uses.by_id | self.graph.by_id,
                        defines=defines,
                        configs=self.graph.configs,
                    ),
                ),
            ),
        )


type ReadScope = Snapshot | EditScope


class Aspect(StrEnum):
    BODY = auto()
    SIGNATURE = auto()
    MEMBERS = auto()
    PRESENCE = auto()

    def clashes(self, other: Aspect) -> bool:
        return (self, other) in CLASHES


CLASHES: Final = FrozenOrderedSet(
    (Aspect.BODY, Aspect.BODY),
    (Aspect.BODY, Aspect.SIGNATURE),
    (Aspect.SIGNATURE, Aspect.BODY),
    (Aspect.SIGNATURE, Aspect.SIGNATURE),
    (Aspect.SIGNATURE, Aspect.MEMBERS),
    (Aspect.MEMBERS, Aspect.SIGNATURE),
    (Aspect.PRESENCE, Aspect.MEMBERS),
    (Aspect.MEMBERS, Aspect.PRESENCE),
)


@final
@record
class Write:
    selection: Selection
    aspect: Aspect


@final
@record
class Read:
    selection: Selection
    aspect: Aspect


@final
@record
class Auto:
    pass


@final
@record
class Stated:
    text: str


type Intent = Auto | Stated


@final
@record
class Agent:
    name: AgentName


@final
@record
class Claim:
    holder: Agent
    writes: FrozenList[Write]
    reads: FrozenList[Read]
    intent: Intent


@final
@record
class Hold:
    id: HoldId
    claim: Claim
    fingerprint: Key
    base: Commit | None


type Subject = SymbolId | Setting


@final
@record
class BothWrite:
    hold: Hold
    subject: Subject
    wanted: Aspect
    held: Aspect


@final
@record
class WriteUnderRead:
    hold: Hold
    subject: Subject
    writer: Agent


type Conflict = BothWrite | WriteUnderRead


@final
@record
class Written:
    subject: Subject
    aspect: Aspect


def agent_claim(
    agent: Agent,
    *,
    writes: OrderedSequence[Write],
    intent: Intent,
    tree: FileTree,
) -> Claim:
    written = Union(parts=FrozenList.of(write.selection for write in writes))
    uses = Uses(kinds=ALL_KINDS, of=written, within=all_symbols(tree))
    reads = FrozenList(Read(selection=uses, aspect=Aspect.SIGNATURE))
    return Claim(
        holder=agent, writes=FrozenList.of(writes), reads=reads, intent=intent
    )


def widened(claim: Claim, *, wider: OrderedSequence[Read]) -> Claim:
    return amend(claim, to(Claim, reads=FrozenList(*claim.reads, *wider)))


def overlaps(subject: Subject, *, other: Subject) -> bool:
    match subject, other:
        case Setting(), Setting():
            return (
                subject.file.path == other.file.path
                and subject.path.overlaps(other.path)
            )
        case _:
            return subject == other


def _found(
    selection: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Node]:
    match selection:
        case One(symbol=symbol):
            return FrozenOrderedSet(symbol)
        case Settings(of=Exactly(file=file), under=under):
            return FrozenOrderedSet(Setting(file=file, path=under))
        case Union(parts=parts):
            return FrozenOrderedSet.of(
                node
                for part in parts
                for node in _found(part, tree=tree, graph=graph)
            )
        case _:
            return select(selection, tree=tree, graph=graph)


def _subjects(nodes: OrderedSet[Node]) -> FrozenOrderedSet[Subject]:
    return FrozenOrderedSet(
        *(symbol.id for symbol in symbols_of(nodes)), *settings_of(nodes)
    )


def _written(write: Write, *, subject: Subject) -> Written:
    match subject:
        case Setting():
            return Written(subject=subject, aspect=Aspect.SIGNATURE)
        case _:
            return Written(subject=subject, aspect=write.aspect)


def _targets(
    selection: Selection,
    *,
    tree: FileTree,
    graph: Graph,
) -> FrozenOrderedSet[Subject]:
    nodes = _found(selection, tree=tree, graph=graph)
    return FrozenOrderedSet(
        *(module_id(file.path) for file in files_of(nodes)), *_subjects(nodes)
    )


def written(
    claim: Claim,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Written]:
    return FrozenOrderedSet.of(
        _written(write, subject=subject)
        for write in claim.writes
        for subject in _targets(write.selection, tree=tree, graph=graph)
    )


def _path_of(subject: Subject) -> RepoPath:
    match subject:
        case Setting(file=file):
            return file.path
        case _:
            return subject.path


def touched(
    claim: Claim,
    *,
    writes: OrderedSet[Written],
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Written]:
    return FrozenOrderedSet.of(
        write
        for read in claim.reads
        for write in _touching(
            writes=FrozenOrderedSet.of(
                write
                for write in writes
                if _reaches(write.aspect, read=read.aspect)
            ),
            nodes=_found(read.selection, tree=tree, graph=graph),
        )
    )


def _reaches(written: Aspect, *, read: Aspect) -> bool:
    return written is Aspect.SIGNATURE or written is read


def _touching(
    *,
    writes: OrderedSet[Written],
    nodes: OrderedSet[Node],
) -> OrderedSet[Written]:
    files = FrozenOrderedSet.of(file.path for file in files_of(nodes))
    subjects = _subjects(nodes)
    return FrozenOrderedSet.of(
        write
        for write in writes
        if _path_of(write.subject) in files
        or any(overlaps(write.subject, other=other) for other in subjects)
    )


def read_subjects(
    claim: Claim,
    *,
    tree: FileTree,
    graph: Graph,
) -> OrderedSet[Subject]:
    return FrozenOrderedSet.of(
        subject
        for read in claim.reads
        for subject in _subjects(_found(read.selection, tree=tree, graph=graph))
    )


def _under_reads(
    writes: OrderedSet[Written],
    *,
    reads: OrderedSet[Subject],
) -> OrderedSet[Subject]:
    return FrozenOrderedSet.of(
        write.subject
        for write in writes
        if write.aspect is Aspect.SIGNATURE
        and any(overlaps(write.subject, other=read) for read in reads)
    )


@final
@record
class ClaimSubjects:
    writes: FrozenOrderedSet[Written]
    reads: FrozenOrderedSet[Subject]


def claim_subjects(
    claim: Claim,
    *,
    tree: FileTree,
    graph: Graph,
) -> ClaimSubjects:
    return ClaimSubjects(
        writes=FrozenOrderedSet.of(written(claim, tree=tree, graph=graph)),
        reads=FrozenOrderedSet.of(read_subjects(claim, tree=tree, graph=graph)),
    )


def _against(
    claim: Claim,
    *,
    mine: ClaimSubjects,
    hold: Hold,
    theirs: ClaimSubjects,
) -> FrozenList[Conflict]:
    both = (
        BothWrite(
            hold=hold,
            subject=wanted.subject,
            wanted=wanted.aspect,
            held=held.aspect,
        )
        for wanted in mine.writes
        for held in theirs.writes
        if overlaps(wanted.subject, other=held.subject)
        and wanted.aspect.clashes(held.aspect)
    )
    under_their_reads = (
        WriteUnderRead(hold=hold, subject=subject, writer=claim.holder)
        for subject in _under_reads(mine.writes, reads=theirs.reads)
    )
    under_my_reads = (
        WriteUnderRead(hold=hold, subject=subject, writer=hold.claim.holder)
        for subject in _under_reads(theirs.writes, reads=mine.reads)
    )
    return FrozenList(*both, *under_their_reads, *under_my_reads)


def conflicts(
    claim: Claim,
    *,
    subjects: ClaimSubjects,
    holds: OrderedMapping[Hold, ClaimSubjects],
) -> OrderedSequence[Conflict]:
    return FrozenList.of(
        conflict
        for hold, theirs in holds.items()
        if hold.claim.holder != claim.holder
        for conflict in _against(claim, mine=subjects, hold=hold, theirs=theirs)
    )


@final
@record
class _AgentDocument:
    agent: AgentName


@final
@record
class _RunnerDocument:
    recipe: str
    inputs: FrozenList[tuple[str, FrozenList[str] | None]]


@final
@record
class _UnitCheckDocument:
    tool: str
    version: str
    rule: FrozenList[str]
    reach: str | _UnitCheckDocument
    invocation: Invocation | None
    execution: str | _RunnerDocument | None


@final
@record
class _SettingDocument:
    file: SettingFile
    path: SettingPath
    digest: Digest | None


@final
@record
class _ReadDocument:
    symbols: FrozenList[FrozenList[str]]
    files: FrozenList[tuple[str, FileDigest]]
    present: FrozenList[str]
    settings: FrozenList[_SettingDocument]


@final
@record
class _Document:
    holder: _AgentDocument
    reads: FrozenList[Key]


def _setting_order(document: _SettingDocument) -> tuple[str, str]:
    return document.file, document.path


def _rule(rule: Rule) -> FrozenList[str]:
    match rule:
        case RuleFile(file=file):
            return FrozenList("file", str(file.path))
        case RuleCode(symbol=symbol):
            return FrozenList("code", str(symbol.id))
        case RuleTool(id=rule_id, arguments=arguments) if arguments:
            return FrozenList("configured", rule_id, _json(arguments))
        case RuleTool(id=rule_id):
            return FrozenList("tool", rule_id)
        case RuleGroup(rules=rules):
            return FrozenList(
                "group", *(entry for each in rules for entry in _rule(each))
            )
        case _:
            assert_never(rule)


def _reach(reach: Reach) -> str | _UnitCheckDocument:
    match reach:
        case Local(inputs=Included(paths=paths)):
            return _json(("included", FrozenList.of(map(str, paths))))
        case Local(inputs=Projection(digest=digest)):
            return _json(("projection", digest))
        case Local():
            return "local"
        case Interface():
            return "interface"
        case Recorded():
            return "recorded"
        case Composed(by=by):
            return _unit_check(by)
        case _:
            assert_never(reach)


def _invocation(invocation: Invocation | Unstated) -> Invocation | None:
    match invocation:
        case Invocation():
            return invocation
        case _:
            return None


def _execution(
    profile: ExecutionProfile | None,
) -> str | _RunnerDocument | None:
    match profile:
        case None:
            return None
        case ProcessProfile(isolation=isolation):
            return isolation
        case RunnerProfile(recipe=recipe, inputs=inputs):
            return _RunnerDocument(
                recipe=str(recipe),
                inputs=FrozenList.of(
                    (
                        name,
                        FrozenList.of(
                            sorted(str(file) for file in input_.files)
                        )
                        if isinstance(input_, VersionedInput)
                        else None,
                    )
                    for name, input_ in sorted(inputs.items())
                ),
            )
        case _:
            assert_never(profile)


def _unit_check(check: Check) -> _UnitCheckDocument:
    return _UnitCheckDocument(
        tool=check.tool.name,
        version=check.tool.version,
        rule=_rule(check.rule),
        reach=_reach(check.reach),
        invocation=_invocation(check.invocation),
        execution=_execution(check.execution),
    )


def _unit_subject(subject: units.Subject) -> FrozenList[str]:
    match subject:
        case Whole():
            return FrozenList("whole")
        case InPart(part=part):
            return FrozenList("part", str(part.path))
        case InFile(file=file):
            return FrozenList("file", str(file.path))
        case TestCase(test=test):
            return FrozenList("test", str(test.id))
        case NamedTest(file=file, name=name):
            return FrozenList("named", str(file.path), name)
        case Mutant(symbol=symbol, mutation=mutation):
            return FrozenList("mutant", str(symbol.id), *_mutation(mutation))
        case _:
            assert_never(subject)


def _mutation(mutation: Mutation | EveryMutation) -> FrozenList[str]:
    match mutation:
        case EveryMutation():
            return FrozenList(EVERY_MUTATION)
        case Mutation(change=change, occurrence=occurrence):
            return FrozenList(
                change.replaced, change.replacement, str(occurrence)
            )
        case _:
            assert_never(mutation)


def _members(symbol: Symbol, *, graph: Graph) -> FrozenList[str]:
    return FrozenList.of(
        sorted(
            str(member.id)
            for member in graph.defines.get(symbol.id.path, ())
            if member.id != symbol.id and scope_of(member) == symbol.id
        )
    )


def _bodied(symbol: Symbol) -> FrozenList[Digest]:
    match symbol:
        case (
            Function(signature=signature, body=body)
            | Class(signature=signature, body=body)
            | Constant(signature=signature, body=body)
        ):
            return FrozenList(signature, body)
        case Contract(signature=signature) | Alias(signature=signature):
            return FrozenList(signature)
        case TopLevel(body=body):
            return FrozenList(body)
        case File(content=content):
            return FrozenList(content)
        case _:
            assert_never(symbol)


def _hashed(symbol: Symbol, *, aspect: Aspect, graph: Graph) -> FrozenList[str]:
    name = str(symbol.id)
    match aspect:
        case Aspect.SIGNATURE:
            return FrozenList(name, signature_of(symbol))
        case Aspect.BODY:
            return FrozenList(name, aspect, *_bodied(symbol))
        case Aspect.MEMBERS:
            return FrozenList(name, aspect, *_members(symbol, graph=graph))
        case Aspect.PRESENCE:
            return FrozenList(name, aspect)
        case _:
            assert_never(aspect)


def _json(document: object) -> str:
    return dumps(document, separators=(",", ":"))


def _sha(document: object) -> Key:
    return Key(sha256(_json(document).encode()).hexdigest())


def _digest(document: _ReadDocument | _Document) -> Key:
    return _sha(asdict(document))


@final
@record
class _FlatRead:
    symbols: FrozenOrderedDict[Symbol, FrozenList[str]]
    files: FrozenOrderedDict[RepoPath, FileDigest]
    present_files: FrozenOrderedSet[RepoPath]
    present_settings: FrozenOrderedSet[Setting]
    settings: FrozenOrderedDict[Setting, Digest]


def _flat(read: Read, *, snapshot: ReadScope) -> _FlatRead:
    graph = snapshot.graph
    nodes = select(read.selection, tree=snapshot.tree, graph=graph)
    presence = read.aspect is Aspect.PRESENCE
    files, settings = files_of(nodes), settings_of(nodes)
    return _FlatRead(
        symbols=FrozenOrderedDict.of_pairs(
            (symbol, _hashed(symbol, aspect=read.aspect, graph=graph))
            for symbol in symbols_of(nodes)
        ),
        files=FrozenOrderedDict.of_pairs(
            (file.path, digest)
            for file in (() if presence else files)
            if (digest := snapshot.files.get(file.path)) is not None
        ),
        present_files=FrozenOrderedSet.of(
            file.path for file in files if presence
        ),
        present_settings=FrozenOrderedSet.of(settings if presence else ()),
        settings=FrozenOrderedDict.of_pairs(
            (setting, digest)
            for setting in (() if presence else settings)
            if (digest := graph.configs.digest_of(setting)) is not None
        ),
    )


def _setting_document(
    setting: Setting,
    *,
    digest: Digest | None,
) -> _SettingDocument:
    return _SettingDocument(
        file=SettingFile(str(setting.file.path)),
        path=SettingPath(str(setting.path)),
        digest=digest,
    )


def _flat_digest(read: Read, *, snapshot: ReadScope) -> Key:
    found = _flat(read, snapshot=snapshot)
    present = FrozenOrderedSet.of(
        str(node) for node in (*found.present_files, *found.present_settings)
    )
    settings = FrozenOrderedSet.of(
        _setting_document(setting, digest=digest)
        for setting, digest in found.settings.items()
    )
    unique_values = FrozenOrderedSet.of(found.symbols.values())
    symbols = FrozenList.of(sorted(unique_values))
    files = FrozenList.of(
        sorted((str(path), digest) for path, digest in found.files.items())
    )
    new_present = FrozenList.of(sorted(present))
    new_settings = FrozenList.of(sorted(settings, key=_setting_order))
    return _digest(
        _ReadDocument(
            symbols=symbols,
            files=files,
            present=new_present,
            settings=new_settings,
        )
    )


@final
@record
class _Over:
    relation: Direction
    aspect: Aspect


@final
class _Walked:
    def __init__(
        self,
        *,
        over: _Over,
        starts: OrderedSet[SymbolId],
        links: Links,
    ) -> None:
        self.over = over
        self.starts = starts
        self.links = links


def _lock_document(
    setting: Setting,
    *,
    aspect: Aspect,
    graph: Graph,
) -> _SettingDocument:
    return _setting_document(
        setting,
        digest=graph.configs.digest_of(setting)
        if aspect is not Aspect.PRESENCE
        else None,
    )


def _line_range(symbol: Symbol) -> FrozenList[int]:
    match symbol:
        case File() | TopLevel():
            return FrozenList()
        case _:
            return FrozenList(symbol.span.start.line, symbol.span.end.line)


class _Position(StrEnum):
    TRACKED = auto()
    IGNORED = auto()


def _own(
    symbol: Symbol,
    *,
    aspect: Aspect,
    targets: OrderedSet[SymbolId],
    position: _Position,
    snapshot: ReadScope,
) -> str:
    graph = snapshot.graph
    locks = locked_settings(
        FrozenOrderedSet(symbol), tree=snapshot.tree, graph=graph
    )
    documents = FrozenList.of(
        _lock_document(setting, aspect=aspect, graph=graph)
        for setting in settings_of(locks)
    )
    return dumps(
        (
            _hashed(symbol, aspect=aspect, graph=graph),
            sorted(map(str, targets)),
            FrozenList.of(
                asdict(document)
                for document in sorted(documents, key=_setting_order)
            ),
            *(_line_range(symbol) if position is _Position.TRACKED else ()),
        ),
        separators=(",", ":"),
    )


def _walked(
    reads: Iterable[Read],
    *,
    snapshot: ReadScope,
) -> OrderedMapping[Read, _Walked]:
    tree, graph = snapshot.tree, snapshot.graph
    rooted_reads = FrozenOrderedDict.of_pairs(
        (read, found)
        for read in reads
        if (found := rooted(read.selection)) is not None
    )
    linking = FrozenOrderedDict.of_pairs(
        (relation, digest_links(relation, tree=tree, graph=graph))
        for relation in FrozenOrderedSet.of(
            found.relation for found in rooted_reads.values()
        )
    )
    return FrozenOrderedDict.of_pairs(
        (
            read,
            _Walked(
                over=_Over(relation=found.relation, aspect=read.aspect),
                starts=rooted_starts(
                    found, links=links, tree=tree, graph=graph
                ),
                links=links,
            ),
        )
        for read, found in rooted_reads.items()
        if (links := linking.get(found.relation)) is not None
    )


type _Adjacency = FrozenOrderedDict[SymbolId, FrozenOrderedSet[SymbolId]]


def _reading_positions(
    edges: OrderedMapping[SymbolId, FrozenOrderedSet[SymbolId]],
    *,
    aspect: Aspect,
    readers: OrderedSet[SymbolId],
) -> Iterator[SymbolId]:
    reading = FrozenOrderedSet.of(
        reader for reader in readers if reader in edges
    )
    if aspect is not Aspect.BODY or not reading:
        return
    callers = callers_of(edges)
    yield from (
        node
        for node, _ in reachable(
            reading, links=partial(_callers, callers=callers)
        )
    )


def _callers(
    node: SymbolId,
    *,
    callers: OrderedMapping[SymbolId, FrozenOrderedSet[SymbolId]],
) -> FrozenOrderedSet[SymbolId]:
    if node.qualname == TOPLEVEL:
        return FrozenOrderedSet()
    return callers.get(node, FrozenOrderedSet())


@final
@record
class _Traversal:
    starts: FrozenOrderedSet[SymbolId]
    edges: _Adjacency
    lined: FrozenOrderedSet[SymbolId]


def _traverse(
    walks: OrderedSet[_Walked],
    *,
    over: _Over,
    snapshot: ReadScope,
) -> _Traversal:
    starts = FrozenOrderedSet.of(
        start for each in walks for start in each.starts
    )
    first = next(iter(walks))
    input_reachable = reachable(starts, links=first.links)
    edges = FrozenOrderedDict.of_pairs(input_reachable)
    lined = _reading_positions(
        edges, aspect=over.aspect, readers=snapshot.position_readers
    )
    return _Traversal(
        starts=starts, edges=edges, lined=FrozenOrderedSet.of(lined)
    )


type ReadVersions = FrozenOrderedDict[_Over, Versions[SymbolId]]
NO_READ_VERSIONS: Final[ReadVersions] = FrozenOrderedDict()


def _merkle(
    walks: OrderedSet[_Walked],
    *,
    over: _Over,
    snapshot: ReadScope,
    previous: Versions[SymbolId] | None,
) -> Versions[SymbolId]:
    found = _traverse(walks, over=over, snapshot=snapshot)
    by_id = snapshot.graph.by_id
    return versions(
        found.edges,
        previous=previous,
        owns=FrozenOrderedDict.of_pairs(
            (
                node,
                _own(
                    symbol,
                    aspect=over.aspect,
                    targets=targets,
                    position=_Position.TRACKED
                    if node in found.lined
                    else _Position.IGNORED,
                    snapshot=snapshot,
                ),
            )
            for node, targets in found.edges.items()
            if (symbol := by_id.get(node)) is not None
        ),
    )


def _merkles(
    walked: Iterable[_Walked],
    *,
    snapshot: ReadScope,
    previous: ReadVersions,
) -> ReadVersions:
    by_over = FrozenList.of((each.over, each) for each in walked) ^ related()
    return FrozenOrderedDict.of_pairs(
        (
            over,
            _merkle(
                walks, over=over, snapshot=snapshot, previous=previous.get(over)
            ),
        )
        for over, walks in by_over.items()
    )


def _closure_digest(
    walked: _Walked,
    *,
    merkles: ReadVersions,
) -> Key:
    version = merkles.get(walked.over)
    found = FrozenOrderedSet.of(
        (str(each), digest)
        for each in walked.starts
        if version is not None
        and (digest := version.digests.get(each)) is not None
    )
    items = FrozenList.of(sorted(found))
    return _sha(items)


@final
@record
class ReadFact:
    target: Subject | RepoPath
    aspect: Aspect


@final
@record
class PositionFact:
    symbol: SymbolId


type ReadFacts = FrozenOrderedDict[ReadFact | PositionFact, Key]


def _flat_facts(read: Read, *, snapshot: Snapshot) -> ReadFacts:
    found = _flat(read, snapshot=snapshot)
    aspect = read.aspect
    return FrozenOrderedDict(
        *(
            (ReadFact(target=symbol.id, aspect=aspect), _sha(document))
            for symbol, document in found.symbols.items()
        ),
        *(
            (ReadFact(target=path, aspect=aspect), _sha(asdict(digest)))
            for path, digest in found.files.items()
        ),
        *(
            (ReadFact(target=target, aspect=aspect), _sha(None))
            for target in (*found.present_files, *found.present_settings)
        ),
        *(
            (ReadFact(target=setting, aspect=aspect), _sha(digest))
            for setting, digest in found.settings.items()
        ),
    )


type _Fact = tuple[ReadFact | PositionFact, Key]


def _symbol_facts(
    symbol: Symbol,
    *,
    aspect: Aspect,
    lined: OrderedSet[SymbolId],
    snapshot: Snapshot,
) -> Iterator[_Fact]:
    graph = snapshot.graph
    yield (
        ReadFact(target=symbol.id, aspect=aspect),
        _sha(_hashed(symbol, aspect=aspect, graph=graph)),
    )
    settings = locked_settings(
        FrozenOrderedSet[Node](symbol), tree=snapshot.tree, graph=graph
    )
    yield from (
        (
            ReadFact(target=setting, aspect=aspect),
            _sha(_lock_document(setting, aspect=aspect, graph=graph).digest),
        )
        for setting in settings_of(settings)
    )
    if symbol.id in lined and (lines := _line_range(symbol)):
        yield PositionFact(symbol=symbol.id), _sha(lines)


@final
@record
class ReadTrace:
    facts: ReadFacts
    starts: FrozenOrderedSet[SymbolId] = FrozenOrderedSet()
    links: FrozenList[tuple[SymbolId, FrozenOrderedSet[SymbolId]]] = (
        FrozenList()
    )

    @property
    def references(self) -> _Adjacency:
        return FrozenOrderedDict.of_pairs(self.links)


def _closure_facts(
    walks: OrderedSet[_Walked],
    *,
    over: _Over,
    snapshot: Snapshot,
) -> Iterator[tuple[_Walked, ReadTrace]]:
    found = _traverse(walks, over=over, snapshot=snapshot)
    facts = FrozenOrderedDict.of_pairs(
        (
            node,
            FrozenList.of(
                _symbol_facts(
                    symbol,
                    aspect=over.aspect,
                    lined=found.lined,
                    snapshot=snapshot,
                )
            ),
        )
        for node in found.edges
        if (symbol := snapshot.graph.by_id.get(node)) is not None
    )
    outgoing = FrozenOrderedDict.of_pairs(
        (source, (source, targets))
        for source, targets in sorted(found.edges.items())
        if targets
    )
    if len(walks) == 1:
        yield (
            next(iter(walks)),
            ReadTrace(
                facts=FrozenOrderedDict.of_pairs(
                    pair for rows in facts.values() for pair in rows
                ),
                starts=found.starts,
                links=FrozenList.of(outgoing.values()),
            ),
        )
        return

    def links(node: SymbolId) -> Iterable[SymbolId]:
        return found.edges.get(node, ())

    items = SymbolOrder(sorted(found.edges))
    reach = Closures(items, links=links)
    for walk in walks:
        nodes = members(closure(walk.starts, closures=reach), closures=reach)
        yield (
            walk,
            ReadTrace(
                facts=FrozenOrderedDict.of_pairs(
                    pair for node in nodes for pair in facts.get(node, ())
                ),
                starts=FrozenOrderedSet.of(walk.starts),
                links=FrozenList.of(
                    link
                    for node in nodes
                    if (link := outgoing.get(node)) is not None
                ),
            ),
        )


def read_facts(
    reads: Iterable[Read],
    *,
    snapshot: Snapshot,
) -> OrderedMapping[Read, ReadFacts]:
    return FrozenOrderedDict.of_pairs(
        (read, trace.facts)
        for read, trace in read_traces(reads, snapshot=snapshot).items()
    )


def read_traces(
    reads: Iterable[Read],
    *,
    snapshot: Snapshot,
) -> OrderedMapping[Read, ReadTrace]:
    unique = FrozenOrderedSet.of(reads)
    walked = _walked(unique, snapshot=snapshot)
    by_over = ((each.over, each) for each in walked.values()) ^ related()
    evidence = FrozenOrderedDict.of_pairs(
        pair
        for over, walks in by_over.items()
        for pair in _closure_facts(walks, over=over, snapshot=snapshot)
    )
    return FrozenOrderedDict.of_pairs(
        (
            read,
            found
            if (walk := walked.get(read)) is not None
            and (found := evidence.get(walk)) is not None
            else ReadTrace(facts=_flat_facts(read, snapshot=snapshot)),
        )
        for read in unique
    )


class UnitKeyer(Protocol):
    def __call__(
        self,
        unit: Unit,
        *,
        reads: OrderedSequence[Key],
        analyzers: AnalyzerInputs,
    ) -> Key: ...


def unit_keyer(pins: Pins) -> UnitKeyer:
    @cache
    def analyzer_document(analyzers: AnalyzerInputs) -> str:
        scoped = analyzers.pinned(pins)
        return _json(
            _sha((
                asdict(scoped),
                FrozenList.of(
                    asdict(setting) for setting in analyzers.settings
                ),
            ))
        )

    @cache
    def check_document(check: Check) -> str:
        input_asdict = asdict(_unit_check(check))
        return _json(input_asdict)

    def key(
        unit: Unit,
        *,
        reads: OrderedSequence[Key],
        analyzers: AnalyzerInputs,
    ) -> Key:
        subject = _json(_unit_subject(unit.subject))
        ordered = sorted(FrozenOrderedSet.of(reads))
        digests = _json(ordered)
        inputs = analyzer_document(analyzers)
        document = (
            f'{{"check":{check_document(unit.check)},"subject":{subject},'
            f'"reads":{digests},"pins":{inputs}}}'
        )
        return Key(sha256(document.encode()).hexdigest())

    return key


def unit_key(unit: Unit, *, reads: OrderedSequence[Key], pins: Pins) -> Key:
    return unit_keyer(pins)(
        unit,
        reads=reads,
        analyzers=AnalyzerInputs(index=pins.index, indexers=pins.indexers),
    )


@final
@record
class VersionedReads:
    digests: FrozenOrderedDict[Read, Key]
    versions: ReadVersions


def versioned_reads(
    reads: Iterable[Read],
    *,
    snapshot: ReadScope,
    previous: ReadVersions,
) -> VersionedReads:
    unique = FrozenOrderedSet.of(reads)
    walked = _walked(unique, snapshot=snapshot)
    merkles = _merkles(walked.values(), snapshot=snapshot, previous=previous)
    digests = FrozenOrderedDict.of_pairs(
        (
            read,
            _closure_digest(found, merkles=merkles)
            if (found := walked.get(read)) is not None
            else _flat_digest(read, snapshot=snapshot),
        )
        for read in unique
    )
    return VersionedReads(digests=digests, versions=merkles)


def read_digests(
    reads: Iterable[Read],
    *,
    snapshot: ReadScope,
) -> OrderedMapping[Read, Key]:
    return versioned_reads(
        reads, snapshot=snapshot, previous=NO_READ_VERSIONS
    ).digests


def digested[R](
    reads: Iterable[R],
    *,
    digests: OrderedMapping[R, Key],
) -> OrderedSequence[Key]:
    return FrozenList.of(
        digest for read in reads if (digest := digests.get(read)) is not None
    )


def fingerprint(claim: Claim, *, snapshot: ReadScope) -> Key:
    unique_values = FrozenOrderedSet.of(
        read_digests(claim.reads, snapshot=snapshot).values()
    )
    reads = FrozenList.of(sorted(unique_values))
    return _digest(
        _Document(
            holder=_AgentDocument(agent=claim.holder.name),
            reads=reads,
        )
    )


def drifted(hold: Hold, *, snapshot: Snapshot) -> bool:
    return fingerprint(hold.claim, snapshot=snapshot) != hold.fingerprint
