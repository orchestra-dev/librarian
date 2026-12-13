from functools import lru_cache
from types import GenericAlias
from typing import Annotated, Final, Literal, assert_never, final, get_args
lazy from collections.abc import Sequence

from pydantic import (
    AfterValidator,
    BeforeValidator,
    Field,
    GetCoreSchemaHandler,
    GetPydanticSchema,
    InstanceOf,
    PlainSerializer,
    PlainValidator,
)
from pydantic_core import core_schema
from std.collections import FrozenList, FrozenOrderedSet
from std.record import record

from librarian.core.digests import Digest
from librarian.core.holds import Auto, Commit, Stated
from librarian.core.outcomes import Failed, Finding, Observed, Passed
from librarian.core.recordings import (
    CaseId,
    CaseName,
    CaseRecording,
    ModuleRecording,
)
from librarian.core.settings import InvalidKeyPath, KeyPath, key_path
from librarian.core.symbols import (
    Alias,
    Class,
    Constant,
    Contract,
    File,
    Function,
    InvalidSymbolId,
    Position,
    Span,
    SymbolId,
    SymbolKind,
    TopLevel,
    parse_symbol_id,
)
from librarian.core.tree import InvalidPath, RepoPath, parse_path
lazy from librarian.core.holds import Intent
lazy from librarian.core.outcomes import Outcome
lazy from librarian.core.symbols import Declaration, Symbol

NOT_LISTED: Final = "Listed takes exactly one item type"
READ_CACHE: Final = 1 << 16


@final
class InvalidSymbolIdError(ValueError):
    def __init__(self, invalid: InvalidSymbolId) -> None:
        super().__init__(str(invalid))


@lru_cache(maxsize=READ_CACHE)
def read_symbol_id(text: str) -> SymbolId:
    match parse_symbol_id(text):
        case SymbolId() as found:
            return found
        case invalid:
            raise InvalidSymbolIdError(invalid)


@final
class InvalidKeyPathError(ValueError):
    def __init__(self, invalid: InvalidKeyPath) -> None:
        super().__init__(invalid.text)


def read_key_path(text: str) -> KeyPath:
    match key_path(text):
        case KeyPath() as found:
            return found
        case invalid:
            raise InvalidKeyPathError(invalid)


@lru_cache(maxsize=READ_CACHE)
def read_path(text: str) -> RepoPath | InvalidPath:
    return parse_path(text)


type WireId = Annotated[
    SymbolId, PlainValidator(read_symbol_id), PlainSerializer(str)
]
type WireKeyPath = Annotated[
    KeyPath, PlainValidator(read_key_path), PlainSerializer(str)
]
type WirePath = Annotated[
    InstanceOf[RepoPath], BeforeValidator(read_path), PlainSerializer(str)
]


def _item(listed: object) -> object:
    match get_args(listed):
        case (object() as item,):
            return item
        case _:
            raise TypeError(NOT_LISTED)


@final
@record
class ListedSchema:
    def __call__(
        self, listed: object, handler: GetCoreSchemaHandler
    ) -> core_schema.CoreSchema:
        return handler.generate_schema(
            GenericAlias(tuple, (_item(listed), ...))
        )


type Listed[T] = Annotated[
    FrozenList[T], GetPydanticSchema(ListedSchema()), AfterValidator(FrozenList)
]


@final
@record
class WireFunction:
    kind: Literal[SymbolKind.FUNCTION]
    id: WireId
    parent: WireId | None
    span: Span
    name_at: Position
    signature: Digest
    body: Digest

    @property
    def symbol(self) -> Function:
        return Function(
            id=self.id,
            parent=self.parent,
            span=self.span,
            name_at=self.name_at,
            signature=self.signature,
            body=self.body,
        )


@final
@record
class WireClass:
    kind: Literal[SymbolKind.CLASS]
    id: WireId
    parent: WireId | None
    span: Span
    name_at: Position
    signature: Digest
    body: Digest

    @property
    def symbol(self) -> Class:
        return Class(
            id=self.id,
            parent=self.parent,
            span=self.span,
            name_at=self.name_at,
            signature=self.signature,
            body=self.body,
        )


@final
@record
class WireContract:
    kind: Literal[SymbolKind.CONTRACT]
    id: WireId
    parent: WireId | None
    span: Span
    name_at: Position
    signature: Digest

    @property
    def symbol(self) -> Contract:
        return Contract(
            id=self.id,
            parent=self.parent,
            span=self.span,
            name_at=self.name_at,
            signature=self.signature,
        )


@final
@record
class WireConstant:
    kind: Literal[SymbolKind.CONSTANT]
    id: WireId
    span: Span
    name_at: Position
    signature: Digest
    body: Digest

    @property
    def symbol(self) -> Constant:
        return Constant(
            id=self.id,
            span=self.span,
            name_at=self.name_at,
            signature=self.signature,
            body=self.body,
        )


@final
@record
class WireAlias:
    kind: Literal[SymbolKind.ALIAS]
    id: WireId
    span: Span
    name_at: Position
    signature: Digest

    @property
    def symbol(self) -> Alias:
        return Alias(
            id=self.id,
            span=self.span,
            name_at=self.name_at,
            signature=self.signature,
        )


@final
@record
class WireTopLevel:
    kind: Literal[SymbolKind.TOPLEVEL]
    path: WirePath
    span: Span
    body: Digest

    @property
    def symbol(self) -> TopLevel:
        return TopLevel(path=self.path, span=self.span, body=self.body)


@final
@record
class WireFile:
    kind: Literal[SymbolKind.FILE]
    path: WirePath
    content: Digest

    @property
    def symbol(self) -> File:
        return File(path=self.path, content=self.content)


type WireSymbol = Annotated[
    WireFunction
    | WireClass
    | WireContract
    | WireConstant
    | WireAlias
    | WireTopLevel
    | WireFile,
    Field(discriminator="kind"),
]


def _wire_declaration(declaration: Declaration) -> WireSymbol:
    match declaration:
        case Function():
            return WireFunction(
                kind=SymbolKind.FUNCTION,
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Class():
            return WireClass(
                kind=SymbolKind.CLASS,
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Contract():
            return WireContract(
                kind=SymbolKind.CONTRACT,
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
            )
        case Constant():
            return WireConstant(
                kind=SymbolKind.CONSTANT,
                id=declaration.id,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Alias():
            return WireAlias(
                kind=SymbolKind.ALIAS,
                id=declaration.id,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
            )
        case _:
            assert_never(declaration)


def wire_symbol(symbol: Symbol) -> WireSymbol:
    match symbol:
        case TopLevel():
            return WireTopLevel(
                kind=SymbolKind.TOPLEVEL,
                path=symbol.path,
                span=symbol.span,
                body=symbol.body,
            )
        case File():
            return WireFile(
                kind=SymbolKind.FILE, path=symbol.path, content=symbol.content
            )
        case _:
            return _wire_declaration(symbol)


@final
@record
class WireAuto:
    kind: Literal["auto"]

    @property
    def intent(self) -> Auto:
        return Auto()


@final
@record
class WireStated:
    kind: Literal["stated"]
    text: str

    @property
    def intent(self) -> Stated:
        return Stated(text=self.text)


type WireIntent = Annotated[WireAuto | WireStated, Field(discriminator="kind")]


def wire_intent(intent: Intent) -> WireAuto | WireStated:
    match intent:
        case Auto():
            return WireAuto(kind="auto")
        case Stated(text=text):
            return WireStated(kind="stated", text=text)
        case _:
            assert_never(intent)


@final
@record
class WireCaseRun:
    test: WireId
    case: str | None
    body: Digest
    module: Digest
    symbols: Listed[WireId]
    opened: Listed[WirePath]
    fingerprint: Digest

    @property
    def name(self) -> CaseName:
        return CaseName(
            test=self.test, case=self.case, body=self.body, module=self.module
        )

    @property
    def recording(self) -> CaseRecording:
        return CaseRecording(
            test=self.test,
            case=self.case,
            body=self.body,
            symbols=FrozenOrderedSet(self.symbols),
            opened=FrozenOrderedSet(self.opened),
            fingerprint=self.fingerprint,
        )


def wire_case(name: CaseName, *, ran: CaseRecording) -> WireCaseRun:
    return WireCaseRun(
        test=name.test,
        case=name.case,
        body=name.body,
        module=name.module,
        symbols=FrozenList(ran.symbols),
        opened=FrozenList(ran.opened),
        fingerprint=ran.fingerprint,
    )


@final
@record
class WireModuleRun:
    path: WirePath
    body: Digest
    symbols: Listed[WireId]
    opened: Listed[WirePath]
    fingerprint: Digest

    @property
    def recording(self) -> ModuleRecording:
        return ModuleRecording(
            path=self.path,
            body=self.body,
            symbols=FrozenOrderedSet(self.symbols),
            opened=FrozenOrderedSet(self.opened),
            fingerprint=self.fingerprint,
        )


@final
@record
class WireCaseId:
    test: WireId
    case: str | None

    @property
    def case_id(self) -> CaseId:
        return CaseId(test=self.test, case=self.case)


@final
@record
class WireFileCases:
    path: WirePath
    content: Digest
    cases: Listed[WireCaseId]

    @property
    def case_ids(self) -> FrozenList[CaseId]:
        return FrozenList(each.case_id for each in self.cases)


def wire_file_cases(
    path: RepoPath, *, content: Digest, cases: Sequence[CaseId]
) -> WireFileCases:
    return WireFileCases(
        path=path,
        content=content,
        cases=FrozenList(
            WireCaseId(test=each.test, case=each.case) for each in cases
        ),
    )


def wire_module(module: ModuleRecording) -> WireModuleRun:
    return WireModuleRun(
        path=module.path,
        body=module.body,
        symbols=FrozenList(module.symbols),
        opened=FrozenList(module.opened),
        fingerprint=module.fingerprint,
    )


@final
@record
class WireFinding:
    path: WirePath
    span: Span | None
    rule: str
    message: str

    @property
    def finding(self) -> Finding:
        return Finding(
            path=self.path, span=self.span, rule=self.rule, message=self.message
        )


@final
@record
class WirePassed:
    kind: Literal["passed"]

    @property
    def outcome(self) -> Passed:
        return Passed()


@final
@record
class WireFailed:
    kind: Literal["failed"]
    findings: Annotated[Listed[WireFinding], Field(min_length=1)]

    @property
    def outcome(self) -> Failed:
        first, *rest = (each.finding for each in self.findings)
        return Failed(first=first, rest=FrozenList(rest))


type WireOutcome = Annotated[
    WirePassed | WireFailed, Field(discriminator="kind")
]


@final
@record
class WireObserved:
    outcome: WireOutcome
    commit: Commit

    @property
    def observed(self) -> Observed:
        return Observed(outcome=self.outcome.outcome, commit=self.commit)


def _wire_finding(finding: Finding) -> WireFinding:
    return WireFinding(
        path=finding.path,
        span=finding.span,
        rule=finding.rule,
        message=finding.message,
    )


def _wire_outcome(outcome: Outcome) -> WirePassed | WireFailed:
    match outcome:
        case Passed():
            return WirePassed(kind="passed")
        case Failed(findings=findings):
            return WireFailed(
                kind="failed",
                findings=FrozenList(_wire_finding(each) for each in findings),
            )
        case _:
            assert_never(outcome)


def wire_observed(observed: Observed) -> WireObserved:
    return WireObserved(
        outcome=_wire_outcome(observed.outcome), commit=observed.commit
    )
