import re
from functools import cache
from itertools import chain
from re import ASCII
from typing import Final, NewType
lazy from collections.abc import Iterable, Iterator
lazy from re import Match

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSet, Relation
lazy from tree_sitter import Node

from librarian.core.closures import reachable
from librarian.core.languages import (
    PYTHON,
    captured,
    parse,
    preorder,
    query,
    text,
)
from librarian.core.python_definitions import WHOLE, WORD, definitions
from librarian.core.scip import LOCAL, Document, ScipPath
from librarian.core.symbols import Position, start_of
lazy from librarian.core.digests import Digest
lazy from librarian.core.python_definitions import Anchor, Definition

ModuleName = NewType("ModuleName", str)

SYMBOL: Final = re.compile(
    r"scip-python python \S+ \S+ (?:`([^`]+)`|(\w+))/(\w+)(?:#(\w+)(\(\))?)?",
    ASCII,
)
DECLARED: Final = re.compile(
    r"scip-python python \S+ \S+ [^/]+/(\w+)(?:#(\w+))?(?:\(\))?[.#]",
    ASCII,
)
MODULE: Final = "__init__"
UNRESOLVED: Final = ModuleName("")
NOWHERE: Final = -1
NAMES: Final = query(
    PYTHON.grammar,
    """
    (identifier) @name
    (type (string) @quoted)
    (import_statement) @path
    (import_from_statement module_name: (_) @path)
    (import_from_statement name: (_) @imported)
    """,
)


@record
class PythonName:
    module: ModuleName
    text: str


@cache
def _named(symbol: str) -> FrozenList[PythonName]:
    found = SYMBOL.match(symbol)
    if found is None:
        return FrozenList()
    module = ModuleName(found[1] or found[2])
    owner = PythonName(module=module, text=found[3])
    if found[4] is None or found[4].startswith("__"):
        return FrozenList(owner)
    member = PythonName(module=module, text=f"{found[3]}.{found[4]}")
    return FrozenList(member) if found[5] else FrozenList(member, owner)


def _module(doc: Document) -> ModuleName | None:
    return next(
        (
            name.module
            for item in doc.occurrences
            if item.is_definition
            for name in _named(item.symbol)
            if name.text == MODULE
        ),
        None,
    )


@record
class _Spelling:
    word: str
    at: Position


def _quoted(root: Node) -> Iterator[_Spelling]:
    for quoted in captured(root, found=NAMES, name="quoted"):
        for word in WORD.finditer(text(quoted)):
            yield _Spelling(
                word=word.group(),
                at=Position(line=start_of(quoted).line, column=NOWHERE),
            )


def _spelled(root: Node) -> Iterator[_Spelling]:
    paths = FrozenOrderedSet.of(
        part.start_byte
        for path in captured(root, found=NAMES, name="path")
        for part in preorder(path)
    )
    for node in captured(root, found=NAMES, name="name"):
        if node.start_byte not in paths:
            yield _Spelling(word=text(node), at=start_of(node))
    yield from _quoted(root)


def _unresolved_imports(root: Node, *, doc: Document) -> OrderedSet[str]:
    imported = FrozenOrderedSet.of(
        start_of(node).line
        for node in captured(root, found=NAMES, name="imported")
    )
    return FrozenOrderedSet.of(
        item.symbol
        for item in doc.occurrences
        if item.symbol.startswith(LOCAL) and item.start.line in imported
    )


@record
class Use:
    path: ScipPath
    owner: PythonName | None


@record
class Edit:
    before: FrozenOrderedDict[str, Digest]
    after: FrozenOrderedDict[str, Digest]

    def changed(self) -> Iterator[str]:
        for name in self.before | self.after:
            if self.kept(name):
                continue
            yield name
            owner, member, _ = name.partition(".")
            if member:
                yield owner

    def kept(self, name: str) -> bool:
        return self.before.get(name) == self.after.get(name)


@record
class _Line:
    row: int
    recorded: int | None
    owner: str


def _dotted(found: Match[str]) -> str:
    owner, member = found.group(1, 2)
    return f"{owner}.{member}" if member else owner


def _declared(doc: Document) -> OrderedMapping[str, int]:
    rows = (
        (_dotted(found), item.start.line)
        for item in doc.occurrences
        if item.is_definition
        and (found := DECLARED.fullmatch(item.symbol)) is not None
    ) ^ related()
    return FrozenOrderedDict.of_pairs(
        (name, next(iter(places)))
        for name, places in rows.items()
        if len(places) == 1
    )


def _recorded_at(
    anchor: Anchor | None,
    *,
    declared: OrderedMapping[str, int],
) -> int | None:
    return declared.get(anchor.name) if anchor is not None else None


def _shifted(item: Definition, *, known: int | None) -> Iterator[_Line]:
    shift = (
        known - item.anchor.row
        if item.anchor is not None and known is not None
        else None
    )
    for row in item.surface():
        yield _Line(
            row=row,
            recorded=row + shift if shift is not None else None,
            owner=item.name,
        )


def _kept_lines(
    found: Iterable[Definition],
    *,
    doc: Document,
    edit: Edit,
) -> Iterator[_Line]:
    declared = _declared(doc)
    for item in found:
        if edit.kept(item.name):
            yield from _shifted(
                item, known=_recorded_at(item.anchor, declared=declared)
            )


def _lines(found: Iterable[Definition]) -> Iterator[_Line]:
    for item in found:
        for row in item.surface():
            yield _Line(row=row, recorded=row, owner=item.name)


@record
class _Source:
    path: ScipPath
    module: ModuleName
    doc: Document
    lines: FrozenList[_Line]
    spelled: FrozenList[_Spelling]
    known: FrozenOrderedSet[Position]

    @classmethod
    def of(
        cls,
        source: bytes,
        *,
        doc: Document,
        module: ModuleName,
        edit: Edit | None,
    ) -> _Source:
        root = parse(PYTHON, source=source).root_node
        found = definitions(source, root=root)
        lines = (
            _kept_lines(found, doc=doc, edit=edit)
            if edit is not None
            else _lines(found)
        )
        spelled = _spelled(root)
        missing = (
            FrozenOrderedSet[str]()
            if edit is not None
            else _unresolved_imports(root, doc=doc)
        )
        return cls(
            path=doc.relative_path,
            module=module,
            doc=doc,
            lines=FrozenList.of(lines),
            spelled=FrozenList.of(spelled),
            known=FrozenOrderedSet.of(
                item.start
                for item in doc.occurrences
                if item.symbol not in missing
            ),
        )

    def _by(self, owner: str) -> Use:
        return Use(
            path=self.path, owner=PythonName(module=self.module, text=owner)
        )

    def resolved(self) -> Iterator[tuple[PythonName, Use]]:
        owners = (
            (line.recorded, self._by(line.owner)) for line in self.lines
        ) ^ related()
        for item in self.doc.occurrences:
            if item.is_definition:
                continue
            for name in _named(item.symbol):
                yield name, Use(path=self.path, owner=None)
                for use in owners.at(item.start.line):
                    yield name, use

    def unresolved(self) -> Iterator[tuple[PythonName, Use]]:
        written = ((line.row, line) for line in self.lines) ^ related()
        for spelling in self.spelled:
            name = PythonName(module=UNRESOLVED, text=spelling.word)
            if spelling.at not in self.known:
                yield name, Use(path=self.path, owner=None)
            for line in written.at(spelling.at.line):
                if (
                    line.recorded is None
                    or Position(line=line.recorded, column=spelling.at.column)
                    not in self.known
                ):
                    yield name, self._by(line.owner)

    def own(self) -> Iterator[tuple[PythonName, Use]]:
        written = (
            (line.row, self._by(line.owner)) for line in self.lines
        ) ^ related()
        for spelling in self.spelled:
            name = PythonName(module=self.module, text=spelling.word)
            for use in written.at(spelling.at.line):
                yield name, use


def _uses(
    documents: OrderedMapping[str, Document],
    *,
    sources: OrderedMapping[str, bytes],
    modules: OrderedMapping[str, ModuleName],
    edits: OrderedMapping[str, Edit],
) -> Iterator[tuple[PythonName, Use]]:
    for path, doc in documents.items():
        source = _Source.of(
            sources.get(path, b""),
            doc=doc,
            module=modules.get(path, ModuleName(path)),
            edit=edits.get(path),
        )
        yield from source.resolved()
        yield from source.unresolved()
        if path in edits:
            yield from source.own()


@record
class _Reach:
    uses: Relation[PythonName, Use]
    members: Relation[ModuleName, PythonName]
    readers: Relation[ModuleName, ScipPath]

    @classmethod
    def of(cls, uses: Relation[PythonName, Use]) -> _Reach:
        return cls(
            uses=uses,
            members=((name.module, name) for name in uses) ^ related(),
            readers=(
                (name.module, use.path)
                for name, found in uses.items()
                for use in found
            )
            ^ related(),
        )

    def found(self, name: PythonName) -> Iterator[Use]:
        yield from self.uses.at(name)
        _, _, member = name.text.partition(".")
        if member:
            yield from self.uses.at(PythonName(module=UNRESOLVED, text=member))
            return
        submodule = ModuleName(f"{name.module}.{name.text}")
        yield from self.uses.at(PythonName(module=submodule, text=MODULE))
        unresolved = PythonName(module=UNRESOLVED, text=name.text)
        readers = self.readers.at(name.module)
        yield from (
            use for use in self.uses.at(unresolved) if use.path in readers
        )
        importing = PythonName(module=name.module, text=MODULE)
        yield from (
            use
            for use in self.uses.at(importing)
            if use.owner is not None and use.owner.text == WHOLE
        )

    def following(self, name: PythonName) -> Iterator[PythonName]:
        if name.text == WHOLE:
            yield from self.members.at(name.module)
            return
        for use in self.found(name):
            if use.owner is not None:
                yield use.owner


def affected(
    edits: OrderedMapping[str, Edit],
    *,
    documents: OrderedMapping[str, Document],
    sources: OrderedMapping[str, bytes],
) -> OrderedSet[str] | None:
    modules = FrozenOrderedDict.of_pairs(
        (path, module)
        for path, doc in documents.items()
        if (module := _module(doc)) is not None
    )
    changes = FrozenOrderedDict.of_pairs(
        (path, names)
        for path, edit in edits.items()
        if (names := FrozenOrderedSet.of(edit.changed()))
    )
    if not changes:
        return FrozenOrderedSet.of(edits)
    seeds = FrozenOrderedSet.of(
        PythonName(module=module, text=name)
        for path, names in changes.items()
        if (module := modules.get(path)) is not None
        for name in names
    )
    if any(path not in modules for path in changes):
        return None
    uses = (
        _uses(documents, sources=sources, modules=modules, edits=edits)
        ^ related()
    )
    reach = _Reach.of(uses)

    def links(name: PythonName) -> FrozenOrderedSet[PythonName]:
        return FrozenOrderedSet.of(reach.following(name))

    return FrozenOrderedSet.of(
        chain(
            edits,
            (
                use.path
                for name, _ in reachable(seeds, links=links)
                for use in reach.found(name)
            ),
        )
    )
