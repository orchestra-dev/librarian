from dataclasses import asdict, replace
from enum import StrEnum, auto
from hashlib import sha256
from json import dumps
from typing import Final, NewType, assert_never, final
lazy from collections.abc import Iterable, Mapping, Sequence

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core import masks
from librarian.core.digests import Digest, FileDigest
from librarian.core.keys import Key
from librarian.core.selection import (
    Exactly,
    One,
    Reached,
    Settings,
    Union,
    Uses,
    all_symbols,
    files_of,
    following,
    select,
    settings_of,
    starting,
    stored_with_locks,
    symbols_of,
)
from librarian.core.settings import Setting
from librarian.core.symbols import (
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    TopLevel,
)
from librarian.core.units import (
    Composed,
    EveryMutation,
    InFile,
    InPart,
    Interface,
    Local,
    Mutant,
    Mutation,
    NamedTest,
    Recorded,
    RuleCode,
    RuleFile,
    RuleTool,
    TestCase,
    Unit,
    Whole,
)
lazy from librarian.core import units
lazy from librarian.core.keys import KeySession, Provenance
lazy from librarian.core.selection import Graph, Node, Selection
lazy from librarian.core.symbols import (
    Symbol,
    SymbolId,
    module_id,
    scope_of,
    signature_of,
)
lazy from librarian.core.tree import FileTree, RepoPath
lazy from librarian.core.units import Check, Reach, Rule

AgentName = NewType("AgentName", str)
HoldId = NewType("HoldId", int)
Commit = NewType("Commit", str)
WorktreeRoot = NewType("WorktreeRoot", str)

EVERY_MUTATION: Final = "*"


class Aspect(StrEnum):
    BODY = auto()
    SIGNATURE = auto()
    MEMBERS = auto()
    PRESENCE = auto()

    def clashes(self, other: Aspect) -> bool:
        return (self, other) in CLASHES


CLASHES: Final = FrozenOrderedSet((
    (Aspect.BODY, Aspect.BODY),
    (Aspect.BODY, Aspect.SIGNATURE),
    (Aspect.SIGNATURE, Aspect.BODY),
    (Aspect.SIGNATURE, Aspect.SIGNATURE),
    (Aspect.SIGNATURE, Aspect.MEMBERS),
    (Aspect.MEMBERS, Aspect.SIGNATURE),
    (Aspect.PRESENCE, Aspect.MEMBERS),
    (Aspect.MEMBERS, Aspect.PRESENCE),
))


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
    agent: Agent, *, writes: Sequence[Write], intent: Intent, tree: FileTree
) -> Claim:
    written = Union(parts=FrozenList(write.selection for write in writes))
    uses = Uses(of=written, within=all_symbols(tree))
    reads = FrozenList((Read(selection=uses, aspect=Aspect.SIGNATURE),))
    return Claim(
        holder=agent, writes=FrozenList(writes), reads=reads, intent=intent
    )


def widened(claim: Claim, *, wider: Sequence[Read]) -> Claim:
    return replace(claim, reads=FrozenList((*claim.reads, *wider)))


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
    selection: Selection, *, tree: FileTree, graph: Graph
) -> FrozenOrderedSet[Node]:
    match selection:
        case One(symbol=symbol):
            return FrozenOrderedSet((symbol,))
        case Settings(of=Exactly(file=file), under=under):
            return FrozenOrderedSet((Setting(file=file, path=under),))
        case Union(parts=parts):
            return FrozenOrderedSet(
                node
                for part in parts
                for node in _found(part, tree=tree, graph=graph)
            )
        case _:
            return select(selection, tree=tree, graph=graph)


def _subjects(nodes: OrderedSet[Node]) -> FrozenOrderedSet[Subject]:
    return FrozenOrderedSet((
        *(symbol.id for symbol in symbols_of(nodes)),
        *settings_of(nodes),
    ))


def _written(write: Write, *, subject: Subject) -> Written:
    match subject:
        case Setting():
            return Written(subject=subject, aspect=Aspect.SIGNATURE)
        case _:
            return Written(subject=subject, aspect=write.aspect)


def _targets(
    selection: Selection, *, tree: FileTree, graph: Graph
) -> FrozenOrderedSet[Subject]:
    nodes = _found(selection, tree=tree, graph=graph)
    return FrozenOrderedSet((
        *(module_id(file.path) for file in files_of(nodes)),
        *_subjects(nodes),
    ))


def written(
    claim: Claim, *, tree: FileTree, graph: Graph
) -> FrozenOrderedSet[Written]:
    return FrozenOrderedSet(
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
    claim: Claim, *, writes: OrderedSet[Written], tree: FileTree, graph: Graph
) -> FrozenOrderedSet[Written]:
    return FrozenOrderedSet(
        write
        for read in claim.reads
        for write in _touching(
            writes=FrozenOrderedSet(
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
    *, writes: OrderedSet[Written], nodes: OrderedSet[Node]
) -> FrozenOrderedSet[Written]:
    files = FrozenOrderedSet(file.path for file in files_of(nodes))
    subjects = _subjects(nodes)
    return FrozenOrderedSet(
        write
        for write in writes
        if _path_of(write.subject) in files
        or any(overlaps(write.subject, other=other) for other in subjects)
    )


def read_subjects(
    claim: Claim, *, tree: FileTree, graph: Graph
) -> FrozenOrderedSet[Subject]:
    return FrozenOrderedSet(
        subject
        for read in claim.reads
        for subject in _subjects(_found(read.selection, tree=tree, graph=graph))
    )


def _under_reads(
    writes: OrderedSet[Written], *, reads: OrderedSet[Subject]
) -> FrozenOrderedSet[Subject]:
    return FrozenOrderedSet(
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
    claim: Claim, *, tree: FileTree, graph: Graph
) -> ClaimSubjects:
    return ClaimSubjects(
        writes=written(claim, tree=tree, graph=graph),
        reads=read_subjects(claim, tree=tree, graph=graph),
    )


def _against(
    claim: Claim, *, mine: ClaimSubjects, hold: Hold, theirs: ClaimSubjects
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
    return FrozenList((*both, *under_their_reads, *under_my_reads))


def conflicts(
    claim: Claim,
    *,
    subjects: ClaimSubjects,
    holds: Mapping[Hold, ClaimSubjects],
) -> FrozenList[Conflict]:
    return FrozenList(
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
class _UnitCheckDocument:
    tool: str
    version: str
    rule: FrozenList[str]
    reach: str | _UnitCheckDocument


@final
@record
class _UnitDocument:
    check: _UnitCheckDocument
    subject: FrozenList[str]
    reads: FrozenList[Key]
    provenance: Provenance


@final
@record
class _SettingDocument:
    file: str
    path: str
    digest: Digest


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
    provenance: None


def _setting_order(document: _SettingDocument) -> tuple[str, str]:
    return document.file, document.path


def _rule(rule: Rule) -> FrozenList[str]:
    match rule:
        case RuleFile(file=file):
            return FrozenList(("file", str(file.path)))
        case RuleCode(symbol=symbol):
            return FrozenList(("code", str(symbol.id)))
        case RuleTool(id=rule_id):
            return FrozenList(("tool", rule_id))
        case _:
            assert_never(rule)


def _reach(reach: Reach) -> str | _UnitCheckDocument:
    match reach:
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


def _unit_check(check: Check) -> _UnitCheckDocument:
    return _UnitCheckDocument(
        tool=check.tool.name,
        version=check.tool.version,
        rule=_rule(check.rule),
        reach=_reach(check.reach),
    )


def _unit_subject(subject: units.Subject) -> FrozenList[str]:
    match subject:
        case Whole():
            return FrozenList(("whole",))
        case InPart(part=part):
            return FrozenList(("part", str(part.path)))
        case InFile(file=file):
            return FrozenList(("file", str(file.path)))
        case TestCase(test=test, case=case):
            cases = (case,) if case is not None else ()
            return FrozenList(("test", str(test.id), *cases))
        case NamedTest(file=file, name=name):
            return FrozenList(("named", str(file.path), name))
        case Mutant(symbol=symbol, mutation=EveryMutation()):
            return FrozenList(("mutant", str(symbol.id), EVERY_MUTATION))
        case Mutant(
            symbol=symbol,
            mutation=Mutation(change=change, occurrence=occurrence),
        ):
            return FrozenList((
                "mutant",
                str(symbol.id),
                change.replaced,
                change.replacement,
                str(occurrence),
            ))
        case _:
            assert_never(subject)


def _members(symbol: Symbol, *, graph: Graph) -> FrozenList[str]:
    return FrozenList(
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
            return FrozenList((signature, body))
        case Contract(signature=signature) | Alias(signature=signature):
            return FrozenList((signature,))
        case TopLevel(body=body):
            return FrozenList((body,))
        case File(content=content):
            return FrozenList((content,))
        case _:
            assert_never(symbol)


def _hashed(symbol: Symbol, *, aspect: Aspect, graph: Graph) -> FrozenList[str]:
    name = str(symbol.id)
    match aspect:
        case Aspect.SIGNATURE:
            return FrozenList((name, signature_of(symbol)))
        case Aspect.BODY:
            return FrozenList((name, aspect, *_bodied(symbol)))
        case Aspect.MEMBERS:
            return FrozenList((name, aspect, *_members(symbol, graph=graph)))
        case Aspect.PRESENCE:
            return FrozenList((name, aspect))
        case _:
            assert_never(aspect)


def _digest_fields(fields: Mapping[str, object]) -> Key:
    encoded = dumps(fields, separators=(",", ":")).encode()
    return Key(sha256(encoded).hexdigest())


def _digest(document: _ReadDocument | _Document | _UnitDocument) -> Key:
    return _digest_fields(asdict(document))


def _read_digest(read: Read, *, session: KeySession) -> Key:
    graph = session.graph
    nodes = select(read.selection, tree=session.tree, graph=graph)
    return _digest(_read_document(nodes, aspect=read.aspect, session=session))


def _read_document(
    nodes: OrderedSet[Node], *, aspect: Aspect, session: KeySession
) -> _ReadDocument:
    graph = session.graph
    presence = aspect is Aspect.PRESENCE
    symbols = FrozenOrderedSet(
        _hashed(symbol, aspect=aspect, graph=graph)
        for symbol in symbols_of(nodes)
    )
    files = FrozenOrderedDict(
        (str(file.path), digest)
        for file in (() if presence else files_of(nodes))
        if (digest := session.digests.get(file.path)) is not None
    )
    present = FrozenOrderedSet(
        str(node)
        for node in (
            (*(file.path for file in files_of(nodes)), *settings_of(nodes))
            if presence
            else ()
        )
    )
    settings = FrozenOrderedSet(
        _SettingDocument(
            file=str(setting.file.path), path=str(setting.path), digest=digest
        )
        for setting in (() if presence else settings_of(nodes))
        if (digest := graph.configs.digest_of(setting)) is not None
    )
    return _ReadDocument(
        symbols=FrozenList(sorted(symbols)),
        files=FrozenList(sorted(files.items())),
        present=FrozenList(sorted(present)),
        settings=FrozenList(sorted(settings, key=_setting_order)),
    )


def _unit_document(
    unit: Unit, *, reads: Sequence[Key], provenance: Provenance
) -> _UnitDocument:
    return _UnitDocument(
        check=_unit_check(unit.check),
        subject=_unit_subject(unit.subject),
        reads=FrozenList(sorted(FrozenOrderedSet(reads))),
        provenance=provenance,
    )


def unit_key(
    unit: Unit, *, reads: Sequence[Key], provenance: Provenance
) -> Key:
    return _digest(_unit_document(unit, reads=reads, provenance=provenance))


def unit_keys_for_tests(
    unit: Unit, *, reads: Iterable[Key], provenance: Provenance
) -> FrozenOrderedDict[Key, Key]:
    fields = asdict(_unit_document(unit, reads=(), provenance=provenance))
    return FrozenOrderedDict(
        (read, _digest_fields(dict(fields, reads=FrozenList((read,)))))
        for read in FrozenOrderedSet(reads)
    )


def _body_digests(
    starts: Mapping[Read, OrderedSet[SymbolId]], *, session: KeySession
) -> FrozenOrderedDict[Read, Key]:
    links = following(
        FrozenOrderedSet(node for seeds in starts.values() for node in seeds),
        graph=session.graph,
    )
    documents = FrozenOrderedDict(
        (
            node,
            _read_document(
                stored_with_locks(node, tree=session.tree, graph=session.graph),
                aspect=Aspect.BODY,
                session=session,
            ),
        )
        for node in links
    )
    symbols = FrozenList(
        sorted(
            FrozenOrderedSet(
                row for doc in documents.values() for row in doc.symbols
            )
        )
    )
    settings = FrozenList(
        sorted(
            FrozenOrderedSet(
                row for doc in documents.values() for row in doc.settings
            ),
            key=_setting_order,
        )
    )
    symbol_bits = masks.positions(symbols)
    setting_bits = masks.positions(settings)
    width = len(symbols)
    own = FrozenOrderedDict(
        (
            node,
            masks.combined(doc.symbols, masks=symbol_bits)
            | (masks.combined(doc.settings, masks=setting_bits) << width),
        )
        for node, doc in documents.items()
    )
    reached = masks.propagated(own, links=links)
    return FrozenOrderedDict(
        (
            read,
            _digest(
                _ReadDocument(
                    symbols=masks.selected(symbols, mask=mask),
                    files=FrozenList(),
                    present=FrozenList(),
                    settings=masks.selected(settings, mask=mask >> width),
                )
            ),
        )
        for read, seeds in starts.items()
        for mask in (masks.combined(seeds, masks=reached),)
    )


def read_digests(
    reads: Sequence[Read], *, session: KeySession
) -> FrozenOrderedDict[Read, Key]:
    unique = FrozenOrderedSet(reads)
    starts = FrozenOrderedDict(
        (read, starting(read.selection, tree=session.tree, graph=session.graph))
        for read in unique
        if isinstance(read.selection, Reached) and read.aspect is Aspect.BODY
    )
    shared = (
        _body_digests(starts, session=session)
        if len(starts) > 1
        else FrozenOrderedDict[Read, Key]()
    )
    return FrozenOrderedDict(
        (read, shared.get(read) or _read_digest(read, session=session))
        for read in unique
    )


def digested(
    reads: Sequence[Read], *, digests: Mapping[Read, Key]
) -> FrozenList[Key]:
    return FrozenList(
        digest for read in reads if (digest := digests.get(read)) is not None
    )


def fingerprint(claim: Claim, *, session: KeySession) -> Key:
    return _digest(
        _Document(
            holder=_AgentDocument(agent=claim.holder.name),
            reads=FrozenList(
                sorted(
                    FrozenOrderedSet(
                        _read_digest(read, session=session)
                        for read in claim.reads
                    )
                )
            ),
            provenance=None,
        )
    )


def drifted(hold: Hold, *, session: KeySession) -> bool:
    return fingerprint(hold.claim, session=session) != hold.fingerprint
