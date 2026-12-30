from typing import Final

from google.protobuf.descriptor_pb2 import (
    DescriptorProto,
    FieldDescriptorProto,
    FileDescriptorProto,
    OneofDescriptorProto,
)
from google.protobuf.descriptor_pool import DescriptorPool
from google.protobuf.message_factory import GetMessageClass

_INT: Final = FieldDescriptorProto.TYPE_INT32
_STRING: Final = FieldDescriptorProto.TYPE_STRING
_MANY: Final = FieldDescriptorProto.LABEL_REPEATED
_PATH: Final = FieldDescriptorProto(
    name="relative_path", number=1, type=_STRING
)


def _message(name: str, *fields: FieldDescriptorProto) -> DescriptorProto:
    return DescriptorProto(name=name, field=fields)


def _integer(name: str, number: int) -> FieldDescriptorProto:
    return FieldDescriptorProto(name=name, number=number, type=_INT)


def _nested(
    name: str,
    number: int,
    *,
    message: str,
    label: FieldDescriptorProto.Label.ValueType = FieldDescriptorProto.LABEL_OPTIONAL,
) -> FieldDescriptorProto:
    return FieldDescriptorProto(
        name=name,
        number=number,
        type_name=message,
        type=FieldDescriptorProto.TYPE_MESSAGE,
        label=label,
    )


def _pool(schema: FileDescriptorProto) -> DescriptorPool:
    pool = DescriptorPool()
    pool.Add(schema)
    return pool


_SCHEMA: Final = FileDescriptorProto(
    name="scip.proto",
    syntax="proto3",
    message_type=(
        _message(
            "SingleLineRange",
            _integer("line", 1),
            _integer("start_character", 2),
            _integer("end_character", 3),
        ),
        _message(
            "MultiLineRange",
            _integer("start_line", 1),
            _integer("start_character", 2),
            _integer("end_line", 3),
            _integer("end_character", 4),
        ),
        _message("Diagnostic", _integer("severity", 1)),
        _message(
            "Occurrence",
            FieldDescriptorProto(
                name="range", number=1, type=_INT, label=_MANY
            ),
            FieldDescriptorProto(name="symbol", number=2, type=_STRING),
            _integer("symbol_roles", 3),
            _nested("diagnostics", 6, message="Diagnostic", label=_MANY),
            FieldDescriptorProto(
                name="enclosing_range", number=7, type=_INT, label=_MANY
            ),
            _nested("single_line_range", 8, message="SingleLineRange"),
            _nested("multi_line_range", 9, message="MultiLineRange"),
        ),
        DescriptorProto(
            name="Relationship",
            oneof_decl=(OneofDescriptorProto(name="_symbol"),),
            field=(
                FieldDescriptorProto(
                    name="symbol",
                    number=1,
                    type=_STRING,
                    proto3_optional=True,
                    oneof_index=0,
                ),
                FieldDescriptorProto(
                    name="is_implementation",
                    number=3,
                    type=FieldDescriptorProto.TYPE_BOOL,
                ),
            ),
        ),
        _message(
            "SymbolInformation",
            FieldDescriptorProto(name="symbol", number=1, type=_STRING),
            _nested("relationships", 4, message="Relationship", label=_MANY),
        ),
        _message("DocumentPath", _PATH),
        _message(
            "Document",
            _PATH,
            _nested("occurrences", 2, message="Occurrence", label=_MANY),
            _nested("symbols", 3, message="SymbolInformation", label=_MANY),
            _integer("position_encoding", 6),
        ),
    ),
)

_POOL: Final = _pool(_SCHEMA)
Document: Final = GetMessageClass(_POOL.FindMessageTypeByName("Document"))
DocumentPath: Final = GetMessageClass(
    _POOL.FindMessageTypeByName("DocumentPath")
)
Occurrence: Final = GetMessageClass(_POOL.FindMessageTypeByName("Occurrence"))
