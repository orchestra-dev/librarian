from itertools import chain
from typing import final
lazy from collections.abc import Iterator

from std.collections import FrozenList, FrozenOrderedDict, FrozenOrderedSet
from std.consumers import related
from std.record import amend, record, to
lazy from std.collections import OrderedMapping, OrderedSet

from librarian.core.closures import routes
from librarian.core.collection import DEFAULT_DISCOVERY
from librarian.core.fixtures import fixture_edges, fixture_sites
from librarian.core.imports import UsedBy, imported_paths, resolutions
from librarian.core.languages import parser_for
from librarian.core.names import references
from librarian.core.packages import NO_PACKAGES
from librarian.core.selection import CONFTESTS, conftests
from librarian.core.symbols import TOPLEVEL, SymbolId, parsed_source
from librarian.core.tree import Language, RepoPath, Role, classify, file_tree
lazy from librarian.core.fixtures import FixtureRequest, FixtureSites
lazy from librarian.core.symbols import ParsedSource
lazy from librarian.core.tree import FileTree


def _top(path: RepoPath) -> SymbolId:
    return SymbolId(path=path, qualname=TOPLEVEL)


def _parsed(path: RepoPath, *, text: str) -> ParsedSource | None:
    file = classify(path)
    if file.language is not Language.PYTHON or file.role is not Role.TEST:
        return None
    return parsed_source(path, source=text.encode(), parsers=parser_for)


def _local(module: ParsedSource) -> Iterator[tuple[SymbolId, SymbolId]]:
    top = _top(module.path)
    if module.path.name not in CONFTESTS:
        yield from ((top, symbol) for symbol in module.symbols if symbol != top)
    calls = references(module)
    named = FrozenOrderedDict.of_pairs(
        (str(symbol.name), symbol)
        for symbol in calls
        if len(symbol.qualname.parts) == 1
    )
    yield from (
        (caller, callee)
        for caller, names in calls.items()
        for name in names
        if (callee := named.get(name)) is not None
    )


def _imports(
    modules: OrderedMapping[RepoPath, ParsedSource],
    *,
    sources: OrderedMapping[RepoPath, str],
    targets: OrderedSet[RepoPath],
) -> Iterator[tuple[SymbolId, SymbolId]]:
    included = FrozenOrderedDict.of_pairs(
        (str(path), _top(path)) for path in chain(modules, targets)
    )
    sites = FrozenList.of(
        site for module in modules.values() for site in imported_paths(module)
    )
    matches = resolutions(sites, files=map(str, sources), packages=NO_PACKAGES)
    for site, paths in matches:
        owners = (
            site.users.symbols
            if isinstance(site.users, UsedBy)
            else (_top(site.owner.path),)
        )
        yield from (
            (owner, target)
            for path in paths
            if (target := included.get(path)) is not None
            and target.path != site.owner.path
            for owner in owners
        )


def _inherited(
    suites: OrderedSet[RepoPath],
    *,
    sites: OrderedMapping[RepoPath, FixtureSites],
    tree: FileTree,
) -> Iterator[FixtureRequest]:
    for suite in suites:
        for config in conftests(classify(suite), tree=tree):
            if (setup := sites.get(config)) is not None:
                yield from (
                    amend(request, to(FixtureRequest, requester=_top(suite)))
                    for request in setup.module_lookups()
                )


def _fixtures(
    modules: OrderedMapping[RepoPath, ParsedSource],
    *,
    suites: OrderedSet[RepoPath],
    tree: FileTree,
) -> Iterator[tuple[SymbolId, SymbolId]]:
    sites = FrozenOrderedDict.of_pairs(
        (path, fixture_sites(module)) for path, module in modules.items()
    )
    requests = (request for site in sites.values() for request in site.requests)
    inherited = _inherited(suites, sites=sites, tree=tree)
    edges = fixture_edges(
        FrozenList(*requests, *inherited),
        fixtures=FrozenList.of(
            fixture for site in sites.values() for fixture in site.fixtures
        ),
        tree=tree,
    )
    return ((edge.src, edge.dst) for edge in edges)


@final
@record
class SuiteReach:
    suite: RepoPath
    routes: FrozenList[FrozenList[SymbolId]]


def suite_reach(
    sources: OrderedMapping[RepoPath, str],
    *,
    targets: OrderedSet[RepoPath],
    excluded: OrderedSet[RepoPath],
) -> Iterator[SuiteReach]:
    tree = file_tree(FrozenList.of(sources))
    modules = FrozenOrderedDict.of_pairs(
        (path, module)
        for path, text in sources.items()
        if (module := _parsed(path, text=text)) is not None
    )
    suites = FrozenOrderedSet.of(
        path for path in modules if DEFAULT_DISCOVERY.includes(classify(path))
    )
    fixtures = _fixtures(modules, suites=suites, tree=tree)
    imports = _imports(modules, sources=sources, targets=targets)
    local = (edge for module in modules.values() for edge in _local(module))
    links = chain(fixtures, imports, local) ^ related()
    destinations = FrozenOrderedSet.of(map(_top, targets))
    for suite in suites:
        if suite not in excluded:
            yield SuiteReach(
                suite=suite,
                routes=FrozenList.of(
                    route
                    for target, route in routes(_top(suite), edges=links)
                    if target in destinations and target.path != suite
                ),
            )
