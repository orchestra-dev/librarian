from ast import AsyncFunctionDef, FunctionDef, dump
from typing import Final, final
lazy from ast import AST, Module, stmt
lazy from pathlib import PurePosixPath

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.digests import chunks_digest, source_chunks
lazy from librarian.core.digests import Digest

FUNCTION_FIELDS: Final = (
    "name",
    "args",
    "body",
    "decorator_list",
    "returns",
    "type_comment",
    "type_params",
)


@final
@record
class ModuleInterface:
    digest: Digest
    functions: FrozenList[tuple[int, int]]

    def covers(self, inspected: OrderedSet[int]) -> bool:
        return not any(
            start <= line <= end
            for start, end in self.functions
            for line in inspected
        )


def _dump(node: AST) -> str:
    return dump(node, include_attributes=True, show_empty=True, color=False)


def _declaration(node: stmt) -> bytes:
    match node:
        case FunctionDef() | AsyncFunctionDef():
            pass
        case _:
            return _dump(node).encode()
    signature = (
        type(node).__name__,
        node.name,
        node.lineno,
        node.col_offset,
        node.end_lineno,
        node.end_col_offset,
        _dump(node.args),
        FrozenList.of(map(_dump, node.decorator_list)),
        _dump(node.returns) if node.returns is not None else None,
        node.type_comment,
        FrozenList.of(map(_dump, node.type_params)),
    )
    return repr(signature).encode()


def module_interface(tree: Module) -> ModuleInterface | None:
    declarations = FrozenList.of(
        node
        for node in tree.body
        if isinstance(node, FunctionDef | AsyncFunctionDef)
    )
    functions = FrozenList.of(
        (node.lineno, node.end_lineno)
        for node in declarations
        if node.end_lineno is not None
    )
    if (
        not functions
        or len(functions) != len(declarations)
        or tree.type_ignores
        or any(node._fields != FUNCTION_FIELDS for node in declarations)
    ):
        return None
    digest = chunks_digest(
        block
        for node in tree.body
        for block in source_chunks("statement", data=_declaration(node))
    )
    return ModuleInterface(digest=digest, functions=functions)


@final
@record
class PythonCleanEvidence:
    snapshot: str
    content: str
    role: str
    imports: FrozenOrderedDict[str, str]
    interfaces: FrozenOrderedDict[str, str]


@final
@record
class PythonFeatures:
    snapshot: str | None
    names: FrozenOrderedSet[str]
    imports: FrozenOrderedDict[str, str]


@final
@record
class PythonScanEvidence:
    features: PythonFeatures | None
    files: FrozenOrderedDict[PurePosixPath, PythonCleanEvidence]

    @property
    def provided(self) -> FrozenOrderedSet[str]:
        return (
            self.features.names
            if self.features is not None
            else FrozenOrderedSet()
        )


EMPTY_SCAN: Final = PythonScanEvidence(features=None, files=FrozenOrderedDict())
