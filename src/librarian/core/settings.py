import re
from datetime import date, time
from enum import StrEnum, auto
from functools import reduce
from hashlib import sha256
from json import dumps
from pathlib import PurePosixPath
from typing import Final, NewType, final, override
lazy from re import Match

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    OrderedMapping,
    OrderedSequence,
)
from std.consumers import related
from std.record import record
from std.result import Err, Ok, Result
lazy from std.codec import JsonValue, TomlValue

from librarian.core.digests import Digest
from librarian.core.imports import Ecosystem
from librarian.core.symbols import ID_SEPARATOR
from librarian.core.tree import File, RepoPath
lazy from librarian.core.packages import Manifest

ConfigKey = NewType("ConfigKey", str)

BARE: Final = re.compile(r"[A-Za-z0-9_-]+")
KEY: Final = r'(?:[A-Za-z0-9_-]+|"[^"]*")'
ITEM: Final = r"\[[^\]]+\]"
PATH: Final = re.compile(rf"(?:(?:{KEY}|{ITEM})(?:\.{KEY}|{ITEM})*)?")
PARTS: Final = re.compile(
    r'(?P<bare>[A-Za-z0-9_-]+)|"(?P<quoted>[^"]*)"|\[(?P<item>[^\]]+)\]'
)


class ConfigFormat(StrEnum):
    TOML = auto()
    JSON = auto()


FORMATS: Final = FrozenOrderedDict[str, ConfigFormat](
    (".toml", ConfigFormat.TOML),
    (".json", ConfigFormat.JSON),
    (".lock", ConfigFormat.TOML),
)
LOCKFILES: Final = FrozenOrderedDict[str, Ecosystem](
    ("uv.lock", Ecosystem.PYTHON),
    ("poetry.lock", Ecosystem.PYTHON),
    ("Cargo.lock", Ecosystem.CARGO),
    ("package-lock.json", Ecosystem.NPM),
)

type ConfigValue = TomlValue | JsonValue


@final
@record
class Named:
    name: ConfigKey

    @override
    def __str__(self) -> str:
        return self.name if BARE.fullmatch(self.name) else f'"{self.name}"'


@final
@record
class Item:
    name: ConfigKey

    @override
    def __str__(self) -> str:
        return f"[{self.name}]"


@final
@record
class Entry:
    digest: Digest
    fields: FrozenOrderedDict[ConfigKey, str]

    @override
    def __str__(self) -> str:
        return f"[#{self.digest}]"


type KeyPart = Named | Item | Entry


def _joined(text: str, part: KeyPart) -> str:
    match part:
        case Named() if text:
            return f"{text}.{part}"
        case _:
            return f"{text}{part}"


@final
@record
class KeyPath:
    parts: FrozenList[KeyPart]

    @classmethod
    def from_text(cls, text: str, /) -> Result[KeyPath, InvalidKeyPath]:
        match key_path(text):
            case InvalidKeyPath() as failure:
                return Err(failure)
            case found:
                return Ok(found)

    def to_text(self) -> str:
        return str(self)

    @override
    def __str__(self) -> str:
        return reduce(_joined, self.parts, "")

    def child(self, part: KeyPart) -> KeyPath:
        return KeyPath(parts=FrozenList(*self.parts, part))

    def overlaps(self, other: KeyPath) -> bool:
        return self.encloses(other) or other.encloses(self)

    def encloses(self, inner: KeyPath) -> bool:
        return inner.parts[: len(self.parts)] == self.parts


ROOT_KEY: Final = KeyPath(parts=FrozenList())


@final
@record
class InvalidKeyPath:
    text: str


@final
@record
class Setting:
    file: File
    path: KeyPath

    @override
    def __str__(self) -> str:
        return f"{self.file.path}{ID_SEPARATOR}{self.path}"


type SettingDigests = FrozenOrderedDict[KeyPath, Digest]

NO_KEYS: Final = FrozenOrderedDict[KeyPath, Digest]()
NO_SETTINGS: Final = FrozenOrderedDict[RepoPath, SettingDigests]()


@final
@record
class ConfigFiles:
    settings: FrozenOrderedDict[RepoPath, SettingDigests]
    manifests: FrozenOrderedDict[RepoPath, Manifest]


def _part(found: Match[str]) -> KeyPart:
    match found.lastgroup:
        case "item":
            return Item(name=ConfigKey(found.group("item")))
        case "quoted":
            return Named(name=ConfigKey(found.group("quoted")))
        case _:
            return Named(name=ConfigKey(found.group("bare")))


def key_path(text: str) -> KeyPath | InvalidKeyPath:
    if PATH.fullmatch(text) is None:
        return InvalidKeyPath(text=text)
    return KeyPath(
        parts=FrozenList.of(_part(found) for found in PARTS.finditer(text))
    )


def config_format(path: RepoPath) -> ConfigFormat | None:
    found = PurePosixPath(*path.parts)
    match found.suffix:
        case ".lock" if found.name not in LOCKFILES:
            return None
        case suffix:
            return FORMATS.get(suffix)


def _isoformat(value: date | time) -> str:
    return value.isoformat()


def _digest(value: object) -> Digest:
    canonical = dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_isoformat,
    )
    return Digest(sha256(canonical.encode()).hexdigest())


def _entry_name(entry: ConfigValue) -> ConfigKey | None:
    match entry:
        case {"name": str() as name}:
            return ConfigKey(name)
        case _:
            return None


def _items(
    values: OrderedSequence[ConfigValue],
) -> OrderedMapping[ConfigKey, OrderedSequence[ConfigValue]] | None:
    named = FrozenList.of(
        (name, entry)
        for entry in values
        if (name := _entry_name(entry)) is not None
    )
    if not values or len(named) != len(values):
        return None
    positions = (
        FrozenList.of((name, index) for index, (name, _) in enumerate(named))
        ^ related()
    )
    entries = FrozenOrderedDict.of_pairs(enumerate(values))
    return FrozenOrderedDict.of_pairs(
        (
            name,
            FrozenList.of(
                entry
                for index in indices
                if (entry := entries.get(index)) is not None
            ),
        )
        for name, indices in positions.items()
    )


def _tables(
    values: OrderedSequence[ConfigValue],
) -> OrderedSequence[Entry] | None:
    tables = FrozenList.of(
        found for value in values if (found := _entry(value)) is not None
    )
    if not values or len(tables) != len(values):
        return None
    return tables


def _entry(value: ConfigValue) -> Entry | None:
    match value:
        case {**table}:
            return Entry(
                digest=_digest(table),
                fields=FrozenOrderedDict.of_pairs(
                    (ConfigKey(key), field)
                    for key, field in table.items()
                    if isinstance(field, str)
                ),
            )
        case _:
            return None


def _entries(
    path: KeyPath,
    *,
    entries: OrderedSequence[ConfigValue],
) -> OrderedSequence[tuple[KeyPath, Digest]]:
    match entries:
        case [only]:
            return _below(path, value=only)
        case _:
            return FrozenList((path, _digest(entries)))


def _below(
    path: KeyPath,
    *,
    value: ConfigValue,
) -> OrderedSequence[tuple[KeyPath, Digest]]:
    match value:
        case {**values} if values:
            return FrozenList.of(
                found
                for key, child in values.items()
                for found in _below(
                    path.child(Named(name=ConfigKey(key))), value=child
                )
            )
        case str():
            return FrozenList((path, _digest(value)))
        case [*values] if (items := _items(FrozenList.of(values))) is not None:
            return FrozenList.of(
                found
                for name, entries in items.items()
                for found in _entries(
                    path.child(Item(name=name)), entries=entries
                )
            )
        case [*values] if (
            tables := _tables(FrozenList.of(values))
        ) is not None:
            return FrozenList.of(
                (path.child(entry), entry.digest) for entry in tables
            )
        case _:
            return FrozenList((path, _digest(value)))


def config_settings(
    value: ConfigValue | None,
    *,
    content: Digest,
) -> SettingDigests:
    match value:
        case None:
            return FrozenOrderedDict((ROOT_KEY, content))
        case _:
            return FrozenOrderedDict.of_pairs(_below(ROOT_KEY, value=value))


def changed_settings(
    before: SettingDigests,
    *,
    after: SettingDigests,
) -> OrderedSequence[KeyPath]:
    return FrozenList.of(
        path
        for path in (*before, *(path for path in after if path not in before))
        if before.get(path) != after.get(path)
    )
