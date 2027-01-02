import re
from enum import Enum, auto
from itertools import chain
from pathlib import PurePosixPath
from typing import Final, NewType, TypeIs, final
lazy from collections.abc import Iterable, Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import record
lazy from std.collections import OrderedMapping, OrderedSequence, OrderedSet

from librarian.core.imports import (
    Ecosystem,
    ImportUsers,
    PartyUsers,
    ThirdParty,
    UsedBy,
    WholeModule,
)
from librarian.core.packages import PackageName
from librarian.core.settings import (
    LOCKFILES,
    NO_SETTINGS,
    ConfigKey,
    Item,
    KeyPath,
    Named,
)
from librarian.core.tree import BYTECODE, RepoPath, parse_path
lazy from librarian.core.digests import Digest
lazy from librarian.core.settings import Setting, SettingDigests
lazy from librarian.core.symbols import SymbolId

SEPARATORS: Final = re.compile(r"[-_.]+")
MODULE_SUFFIXES: Final = FrozenOrderedSet(".py", ".so")
PACKAGE: Final = Named(name=ConfigKey("package"))
PYTEST: Final = PackageName("pytest")
NPM_PACKAGES: Final = Named(name=ConfigKey("packages"))
ENTRY_DEPTH: Final = 2

DistributionFile = NewType("DistributionFile", str)

type Modules = FrozenOrderedDict[str, FrozenOrderedSet[PackageName]]

NO_MODULES: Final = FrozenOrderedDict[str, FrozenOrderedSet[PackageName]]()
NO_PLUGINS: Final = FrozenOrderedSet[PackageName]()
NO_IMPORTS: Final = FrozenOrderedDict[RepoPath, PartyUsers]()


class PluginRole(Enum):
    PYTEST = auto()
    ORDINARY = auto()


@final
@record
class NoTopLevel:
    pass


NO_TOP_LEVEL: Final = NoTopLevel()


@final
@record
class Distribution:
    name: str
    top_level: FrozenList[str] | NoTopLevel
    files: FrozenList[DistributionFile]
    plugin: PluginRole = PluginRole.ORDINARY


@final
@record
class Environment:
    listing: FrozenList[str]
    modules: Modules
    plugins: FrozenOrderedSet[PackageName] = NO_PLUGINS


NO_ENVIRONMENT: Final = Environment(listing=FrozenList(), modules=NO_MODULES)


type LockedKey = tuple[RepoPath, KeyPath]

NO_KEYS: Final = FrozenOrderedSet[LockedKey]()
NO_PATHS: Final = FrozenOrderedSet[KeyPath]()


@final
@record
class FileLocks:
    module: FrozenOrderedSet[LockedKey]
    used: FrozenOrderedDict[SymbolId, FrozenOrderedSet[LockedKey]]

    @property
    def whole(self) -> FrozenOrderedSet[LockedKey]:
        flattened_values = chain.from_iterable(self.used.values())
        return self.module | FrozenOrderedSet.of(flattened_values)

    def of(self, symbol: SymbolId) -> FrozenOrderedSet[LockedKey]:
        return self.module | self.used.get(symbol, NO_KEYS)


NO_LOCKS: Final = FileLocks(module=NO_KEYS, used=FrozenOrderedDict())


@final
@record
class Configs:
    settings: FrozenOrderedDict[RepoPath, SettingDigests]
    imports: FrozenOrderedDict[RepoPath, PartyUsers]
    environment: Environment
    locked: FrozenOrderedDict[RepoPath, FileLocks]
    runners: FrozenOrderedDict[RepoPath, FrozenOrderedSet[KeyPath]]

    @classmethod
    def of(
        cls,
        settings: OrderedMapping[RepoPath, SettingDigests],
        *,
        imports: OrderedMapping[RepoPath, PartyUsers] = NO_IMPORTS,
        environment: Environment = NO_ENVIRONMENT,
    ) -> Configs:
        locks = FrozenList.of(
            _lock(path, ecosystem=ecosystem, keys=keys)
            for path, keys in settings.items()
            if (ecosystem := LOCKFILES.get(path.name or "")) is not None
        )
        return cls(
            settings=FrozenOrderedDict.of(settings),
            imports=FrozenOrderedDict.of(imports),
            environment=environment,
            locked=FrozenOrderedDict.of_pairs(
                (
                    path,
                    _file_locks(
                        path,
                        parties=parties,
                        locks=locks,
                        environment=environment,
                    ),
                )
                for path, parties in imports.items()
            ),
            runners=FrozenOrderedDict.of_pairs(
                (lock.path, FrozenOrderedSet.of(lock.runner(environment)))
                for lock in locks
                if lock.ecosystem is Ecosystem.PYTHON
            ),
        )

    def locks_of(self, path: RepoPath) -> FileLocks:
        return self.locked.get(path, NO_LOCKS)

    def runner_of(self, path: RepoPath) -> OrderedSet[LockedKey]:
        return FrozenOrderedSet.of(
            (lock, key)
            for lock, keys in self.runners.items()
            if _under(path, lock=lock)
            for key in keys
        )

    def digest_of(self, setting: Setting) -> Digest | None:
        found = self.settings.get(setting.file.path)
        return found.get(setting.path) if found is not None else None


NO_CONFIGS: Final = Configs.of(NO_SETTINGS)


def third_party_paths(
    found: OrderedMapping[str, PartyUsers],
) -> OrderedMapping[RepoPath, PartyUsers]:
    return FrozenOrderedDict.of_pairs(
        (path, parties)
        for text, parties in found.items()
        if isinstance(path := parse_path(text), RepoPath)
    )


def distribution_name(text: str) -> PackageName:
    return PackageName(SEPARATORS.sub("-", text).lower())


def _recorded(file_name: str) -> str | None:
    match PurePosixPath(file_name).parts:
        case [name] if PurePosixPath(name).suffix in MODULE_SUFFIXES:
            module, _, _ = name.partition(".")
            return module
        case [directory, _, *_]:
            return directory
        case _:
            return None


def _module(name: str | None) -> TypeIs[str]:
    return name is not None and name.isidentifier() and name != BYTECODE


def _provided(distribution: Distribution) -> OrderedSet[str]:
    match distribution.top_level:
        case NoTopLevel():
            found = (_recorded(path) for path in distribution.files)
        case names:
            found = (name.strip() for name in names)
    return FrozenOrderedSet.of(name for name in found if _module(name))


def pytest_plugins(
    distributions: Iterable[Distribution],
) -> OrderedSet[PackageName]:
    return FrozenOrderedSet.of(
        distribution_name(distribution.name)
        for distribution in distributions
        if distribution.plugin is PluginRole.PYTEST
    )


def module_distributions(distributions: Iterable[Distribution]) -> Modules:
    grouped = (
        FrozenList.of(
            (module, distribution_name(distribution.name))
            for distribution in distributions
            for module in _provided(distribution)
        )
        ^ related()
    )
    return FrozenOrderedDict.of(grouped)


def _entry(parent: Named, *, name: str) -> KeyPath:
    return KeyPath(parts=FrozenList(parent, Item(name=ConfigKey(name))))


def _locked_under(
    party: ThirdParty,
    *,
    environment: Environment,
) -> OrderedSequence[KeyPath]:
    match party.ecosystem:
        case Ecosystem.PYTHON if not environment.listing:
            return FrozenList(KeyPath(parts=FrozenList(PACKAGE)))
        case Ecosystem.PYTHON:
            return FrozenList.of(
                _entry(PACKAGE, name=name)
                for name in environment.modules.get(party.name, ())
            )
        case Ecosystem.CARGO:
            return FrozenList.of(
                _entry(PACKAGE, name=name)
                for name in FrozenOrderedSet(
                    party.name, party.name.replace("_", "-")
                )
            )
        case _:
            return FrozenList(
                KeyPath(
                    parts=FrozenList(
                        NPM_PACKAGES,
                        Named(name=ConfigKey(f"node_modules/{party.name}")),
                    )
                )
            )


@final
@record
class _Lock:
    path: RepoPath
    ecosystem: Ecosystem
    keys: SettingDigests
    below: FrozenOrderedDict[KeyPath, FrozenOrderedSet[KeyPath]]
    requires: FrozenOrderedDict[KeyPath, FrozenOrderedSet[KeyPath]]

    def governs(self, path: RepoPath, *, party: ThirdParty) -> bool:
        return self.ecosystem is party.ecosystem and _under(
            path, lock=self.path
        )

    def entries(
        self,
        party: ThirdParty,
        *,
        environment: Environment,
    ) -> OrderedSequence[KeyPath]:
        return FrozenList.of(
            key
            for under in _locked_under(party, environment=environment)
            for key in self._reached(under)
        )

    def runner(self, environment: Environment) -> Iterator[KeyPath]:
        yield from (
            reached
            for name in (PYTEST, *environment.plugins)
            for reached in self._required(_entry(PACKAGE, name=name))
            if reached in self.below
        )

    def _required(self, under: KeyPath) -> FrozenOrderedSet[KeyPath]:
        return FrozenOrderedSet(under) | self.requires.get(under, NO_PATHS)

    def _reached(self, under: KeyPath) -> OrderedSequence[KeyPath]:
        return FrozenList.of(
            key
            for reached in self._required(under)
            for key in self._overlapping(reached)
        )

    def _overlapping(self, under: KeyPath) -> FrozenList[KeyPath]:
        above = (
            KeyPath(parts=FrozenList.of(under.parts[:depth]))
            for depth in range(len(under.parts))
        )
        combined = chain(
            (key for key in above if key in self.keys),
            self.below.get(under, ()),
        )
        return FrozenList.of(combined)


def _under(path: RepoPath, *, lock: RepoPath) -> bool:
    directory = lock.parts[:-1]
    return path.parts[: len(directory)] == directory


def _required_by(key: KeyPath) -> tuple[KeyPath, KeyPath] | None:
    match key.parts:
        case [
            Named(name="package"),
            Item() as package,
            Named(name="dependencies"),
            Item() as required,
            *_,
        ] | [
            Named(name="package"),
            Item() as package,
            Named(name="optional-dependencies"),
            Named(),
            Item() as required,
            *_,
        ]:
            return _package(package), _package(required)
        case _:
            return None


def _package(item: Item) -> KeyPath:
    return KeyPath(parts=FrozenList(PACKAGE, item))


def _requires(
    keys: SettingDigests,
) -> FrozenOrderedDict[KeyPath, FrozenOrderedSet[KeyPath]]:
    pairs = FrozenList.of(
        found for key in keys if (found := _required_by(key)) is not None
    )
    return FrozenOrderedDict.of(pairs ^ related())


def _reach(
    seen: OrderedSet[KeyPath],
    *,
    frontier: OrderedSet[KeyPath],
    direct: OrderedMapping[KeyPath, FrozenOrderedSet[KeyPath]],
) -> FrozenOrderedSet[KeyPath]:
    new = FrozenOrderedSet.of(
        required
        for key in frontier
        for required in direct.get(key, NO_PATHS)
        if required not in seen
    )
    if not new:
        return FrozenOrderedSet.of(seen)
    return _reach(FrozenOrderedSet.of(seen) | new, frontier=new, direct=direct)


def _transitive(
    direct: OrderedMapping[KeyPath, FrozenOrderedSet[KeyPath]],
) -> Iterator[tuple[KeyPath, FrozenOrderedSet[KeyPath]]]:
    yield from (
        (key, _reach(required, frontier=required, direct=direct))
        for key, required in direct.items()
    )


def _lock(
    path: RepoPath,
    *,
    ecosystem: Ecosystem,
    keys: SettingDigests,
) -> _Lock:
    transitive = _transitive(_requires(keys))
    grouped = (
        FrozenList.of(
            (KeyPath(parts=FrozenList.of(key.parts[:depth])), key)
            for key in keys
            for depth in range(min(len(key.parts), ENTRY_DEPTH) + 1)
        )
        ^ related()
    )
    return _Lock(
        path=path,
        ecosystem=ecosystem,
        keys=keys,
        requires=FrozenOrderedDict.of_pairs(transitive),
        below=FrozenOrderedDict.of(grouped),
    )


def _locked(
    path: RepoPath,
    *,
    party: ThirdParty,
    locks: Iterable[_Lock],
    environment: Environment,
) -> OrderedSet[LockedKey]:
    return FrozenOrderedSet.of(
        (lock.path, key)
        for lock in locks
        if lock.governs(path, party=party)
        for key in lock.entries(party, environment=environment)
    )


def _file_locks(
    path: RepoPath,
    *,
    parties: PartyUsers,
    locks: OrderedSequence[_Lock],
    environment: Environment,
) -> FileLocks:
    keyed = FrozenList.of(
        (
            users,
            _locked(path, party=party, locks=locks, environment=environment),
        )
        for party, users in parties.items()
    )
    return FileLocks(
        module=FrozenOrderedSet.of(
            key
            for users, keys in keyed
            if isinstance(users, WholeModule)
            for key in keys
        ),
        used=FrozenOrderedDict.of(_used(keyed)),
    )


def _symbols(users: ImportUsers) -> FrozenOrderedSet[SymbolId]:
    match users:
        case UsedBy(symbols=symbols):
            return symbols
        case _:
            return FrozenOrderedSet()


def _used(
    keyed: OrderedSequence[tuple[ImportUsers, OrderedSet[LockedKey]]],
) -> OrderedMapping[SymbolId, FrozenOrderedSet[LockedKey]]:
    locked = FrozenOrderedDict.of_pairs(
        (position, keys) for position, (_, keys) in enumerate(keyed) if keys
    )
    positions = (
        (symbol, position)
        for position, (users, _) in enumerate(keyed)
        if position in locked
        for symbol in _symbols(users)
    ) ^ related()
    merged = FrozenOrderedDict.of_pairs(
        (
            together,
            FrozenOrderedSet.of(
                chain.from_iterable(
                    keys
                    for position, keys in locked.items()
                    if position in together
                )
            ),
        )
        for together in FrozenOrderedSet.of(positions.values())
    )
    return FrozenOrderedDict.of_pairs(
        (symbol, merged.get(together, NO_KEYS))
        for symbol, together in positions.items()
    )
