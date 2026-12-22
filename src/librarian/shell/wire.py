from functools import lru_cache
from typing import Annotated, Final, Literal, assert_never, final

from std.collections import FrozenList
from std.record import record
from std.result import Ok
from std.schema import Length, TextForm

from librarian.core.digests import Digest
from librarian.core.holds import Auto, Commit, Stated
from librarian.core.outcomes import Evidence, Failed, Finding, Observed, Passed
from librarian.core.settings import KeyPath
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
    TopLevel,
)
from librarian.core.tree import RepoPath
lazy from librarian.core.holds import Intent
lazy from librarian.core.outcomes import Outcome
lazy from librarian.core.symbols import Declaration, Symbol

READ_CACHE: Final = 1 << 16


@final
class InvalidSymbolIdError(ValueError):
    def __init__(self, invalid: InvalidSymbolId) -> None:
        super().__init__(str(invalid))


@lru_cache(maxsize=READ_CACHE)
def read_symbol_id(text: str) -> SymbolId:
    match SymbolId.from_text(text):
        case Ok(found):
            return found
        case failure:
            raise InvalidSymbolIdError(failure.error)


type WireId = TextForm[SymbolId]
type WireKeyPath = TextForm[KeyPath]
type WirePath = TextForm[RepoPath]


@final
@record
class WireFunction:
    kind: Literal["function"]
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
    kind: Literal["class"]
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
    kind: Literal["contract"]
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
    kind: Literal["constant"]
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
    kind: Literal["alias"]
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
    kind: Literal["toplevel"]
    path: WirePath
    span: Span
    body: Digest
    initializers: FrozenList[WireId]

    @property
    def symbol(self) -> TopLevel:
        return TopLevel(
            path=self.path,
            span=self.span,
            body=self.body,
            initializers=self.initializers,
        )


@final
@record
class WireFile:
    kind: Literal["file"]
    path: WirePath
    content: Digest

    @property
    def symbol(self) -> File:
        return File(path=self.path, content=self.content)


type WireSymbol = (
    WireFunction
    | WireClass
    | WireContract
    | WireConstant
    | WireAlias
    | WireTopLevel
    | WireFile
)


def _wire_declaration(declaration: Declaration) -> WireSymbol:
    match declaration:
        case Function():
            return WireFunction(
                kind="function",
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Class():
            return WireClass(
                kind="class",
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Contract():
            return WireContract(
                kind="contract",
                id=declaration.id,
                parent=declaration.parent,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
            )
        case Constant():
            return WireConstant(
                kind="constant",
                id=declaration.id,
                span=declaration.span,
                name_at=declaration.name_at,
                signature=declaration.signature,
                body=declaration.body,
            )
        case Alias():
            return WireAlias(
                kind="alias",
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
                kind="toplevel",
                path=symbol.path,
                span=symbol.span,
                body=symbol.body,
                initializers=symbol.initializers,
            )
        case File():
            return WireFile(
                kind="file", path=symbol.path, content=symbol.content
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


type WireIntent = WireAuto | WireStated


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
    findings: Annotated[FrozenList[WireFinding], Length(least=1)]

    @property
    def outcome(self) -> Failed:
        first, *rest = (each.finding for each in self.findings)
        return Failed(first=first, rest=FrozenList(rest))


type WireOutcome = WirePassed | WireFailed


@final
@record
class WireObserved:
    outcome: WireOutcome
    commit: Commit
    evidence: Evidence

    @property
    def observed(self) -> Observed:
        return Observed(
            outcome=self.outcome.outcome,
            commit=self.commit,
            evidence=self.evidence,
        )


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
        outcome=_wire_outcome(observed.outcome),
        commit=observed.commit,
        evidence=observed.evidence,
    )
