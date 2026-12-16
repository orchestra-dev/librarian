from dataclasses import asdict
from enum import Enum, auto
from html import escape
from json import dumps
from pathlib import PurePosixPath
from typing import Final, NewType, final, override
lazy from collections.abc import Iterable

from std.collections import (
    FrozenList,
    FrozenOrderedDict,
    FrozenOrderedSet,
    OrderedSequence,
)
from std.record import record
lazy from std.collections import OrderedSet

from librarian.core.diff import BodyChanged, SignatureChanged, change_label
from librarian.core.edges import Evidence
from librarian.core.graph import affected_tests, nearest_first
from librarian.core.symbols import kind_of
lazy from librarian.core.diff import Change
lazy from librarian.core.edges import Edge
lazy from librarian.core.graph import Impact
lazy from librarian.core.symbols import Symbol, SymbolId

CYTOSCAPE: Final = (
    "https://cdn.jsdelivr.net/npm/cytoscape@3.35.0/dist/cytoscape.min.js"
)
CYTOSCAPE_INTEGRITY: Final = (
    "sha384-kp3V5E6ICGTVK17un/PMnK9szzrW0dQW+dEyUb3B7dKhimb1EVzqm1wZ/Ulo7BJf"
)
CURRENT: Final = "."
STYLE: Final = """
body { margin: 0; font: 13px system-ui, sans-serif; display: flex; flex-direction: column; height: 100vh; }
header { display: flex; gap: 1em; align-items: center; padding: 6px 10px; border-bottom: 1px solid #ccc; flex-wrap: wrap; }
header input { width: 28em; }
main { flex: 1; display: flex; min-height: 0; }
#graph { flex: 1; }
#info { width: 26em; margin: 0; padding: 8px; overflow: auto; border-left: 1px solid #ccc; font-size: 12px; white-space: pre-wrap; }
.key { display: inline-block; width: 10px; height: 10px; border-radius: 50%; margin: 0 4px 0 8px; }
"""
SCRIPT: Final = """
const data = JSON.parse(document.getElementById("map-data").textContent);
const changed = new Map(data.changes.map(c => [c.symbol, c.kind]));
const reached = new Set(data.dependents.map(h => h.symbol));
const hit = new Set(data.tests);
const marks = s => [s.kind, s.test ? "test" : "", changed.get(s.id) || "", reached.has(s.id) ? "impact" : "", hit.has(s.id) ? "hit" : ""].join(" ");
const elements = [
  ...data.groups.map(g => ({data: {id: g.id, label: g.name, parent: g.parent ?? undefined}})),
  ...data.symbols.map(s => ({data: {id: s.id, label: s.name, parent: s.file}, classes: marks(s)})),
  ...data.edges.map((e, i) => ({data: {id: "e" + i, source: e.src, target: e.dst, kind: e.kind}, classes: e.exact ? "exact" : "named"})),
];
const cy = cytoscape({
  container: document.getElementById("graph"),
  elements,
  layout: {name: "cose", animate: false, randomize: true},
  style: [
    {selector: "node", style: {label: "data(label)", "font-size": 7, width: 10, height: 10, "background-color": "#8a9ba8"}},
    {selector: ":parent", style: {"background-color": "#f4f6f8", "background-opacity": 0.6, "border-color": "#b0b8c0", "border-width": 1, "text-valign": "top", "font-size": 9, color: "#555"}},
    {selector: "node.class, node.contract", style: {shape: "round-rectangle"}},
    {selector: "node.toplevel", style: {shape: "hexagon", "background-color": "#c0c8d0"}},
    {selector: "node.test", style: {shape: "diamond"}},
    {selector: "node.impact", style: {"border-width": 2, "border-color": "#c0392b"}},
    {selector: "node.hit", style: {"border-width": 2, "border-color": "#2e6bd6"}},
    {selector: "node.body", style: {"background-color": "#e69500", width: 16, height: 16}},
    {selector: "node.added", style: {"background-color": "#2e9e4f", width: 16, height: 16}},
    {selector: "node.signature", style: {"background-color": "#c0392b", width: 18, height: 18}},
    {selector: "edge", style: {width: 0.5, "line-color": "#c8cdd2", "curve-style": "haystack", opacity: 0.6}},
    {selector: "edge.named", style: {"line-style": "dashed"}},
    {selector: ".faded", style: {opacity: 0.08}},
    {selector: "node.dependent", style: {"background-color": "#8e44ad"}},
    {selector: "node.dependency", style: {"background-color": "#16a085"}},
    {selector: "node.tested", style: {"background-color": "#2e6bd6"}},
    {selector: "node.focus", style: {"background-color": "#111", width: 18, height: 18}},
    {selector: "edge.lit", style: {opacity: 1, width: 1.2, "line-color": "#555", "curve-style": "straight", "target-arrow-shape": "triangle", "target-arrow-color": "#555", "arrow-scale": 0.6}},
  ],
});
const info = document.getElementById("info");
const names = list => list.map(n => n.id()).sort().join("\\n") || "none";
const summary = () => data.base === null
  ? `${data.symbols.length} symbols, ${data.edges.length} edges.\\nClick a symbol for its dependents, dependencies and tests.`
  : `Changed since ${data.base}:\\n${data.changes.map(c => `${c.kind.padEnd(9)} ${c.symbol}`).join("\\n") || "none"}\\n\\nDependents:\\n${data.dependents.map(h => h.symbol).join("\\n") || "none"}\\n\\nAffected tests:\\n${data.tests.join("\\n") || "none"}`;
const symbols = () => cy.nodes().filter(n => !n.isParent());
const reset = () => {
  cy.elements().removeClass("faded focus dependent dependency tested lit");
  info.textContent = summary();
};
const focus = node => {
  reset();
  const dependencies = node.outgoers("node");
  const dependents = node.incomers("node");
  const tests = node.predecessors("node").filter(n => n.hasClass("test"));
  const near = node.union(dependencies).union(dependents).union(tests);
  symbols().difference(near).addClass("faded");
  cy.edges().difference(node.connectedEdges()).addClass("faded");
  node.connectedEdges().addClass("lit");
  dependencies.addClass("dependency");
  dependents.addClass("dependent");
  tests.addClass("tested");
  node.addClass("focus");
  info.textContent = `${node.id()}\\n\\nDependents (${dependents.length}):\\n${names(dependents)}\\n\\nDependencies (${dependencies.length}):\\n${names(dependencies)}\\n\\nTests (${tests.length}):\\n${names(tests)}`;
};
cy.on("tap", "node", e => e.target.isParent() || focus(e.target));
cy.on("tap", e => e.target === cy && reset());
const search = document.getElementById("search");
document.getElementById("symbols").append(...data.symbols.map(s => new Option(s.id)));
search.addEventListener("change", () => {
  const term = search.value.trim().toLowerCase();
  const found = symbols().filter(n => n.id().toLowerCase().includes(term));
  if (term && found.length) {
    cy.fit(found, 60);
    if (found.length === 1) focus(found);
  }
});
const marked = symbols().filter(n => changed.has(n.id()));
if (marked.length) cy.fit(marked.union(marked.incomers("node")), 60);
reset();
"""
LEGEND: Final = (
    ('<span class="key" style="background:#c0392b"></span>signature changed'),
    ('<span class="key" style="background:#e69500"></span>body changed'),
    ('<span class="key" style="background:#2e9e4f"></span>added'),
    ('<span class="key" style="border:2px solid #c0392b"></span>dependent'),
    ('<span class="key" style="border:2px solid #2e6bd6"></span>affected test'),
)


@final
@record
class CodeMap:
    base: str | None
    symbols: FrozenList[Symbol]
    edges: FrozenList[Edge]
    changes: FrozenList[Change]
    impact: Impact


@final
@record
class NoMergeBase:
    revision: str

    @override
    def __str__(self) -> str:
        return f"HEAD shares no history with {self.revision!r}"


MapGroupId = NewType("MapGroupId", str)
MapSymbolId = NewType("MapSymbolId", str)
MapFile = NewType("MapFile", str)


class MapRole(Enum):
    CODE = auto()
    TEST = auto()


class MapLink(Enum):
    EXACT = auto()
    NAMED = auto()


@final
@record
class MapGroup:
    id: MapGroupId
    name: str
    parent: MapGroupId | None


@final
@record
class MapSymbol:
    id: MapSymbolId
    name: str
    file: MapFile
    kind: str
    role: MapRole

    @property
    def test(self) -> bool:
        return self.role is MapRole.TEST


@final
@record
class MapEdge:
    src: str
    dst: str
    kind: str
    link: MapLink

    @property
    def exact(self) -> bool:
        return self.link is MapLink.EXACT


@final
@record
class MapChange:
    symbol: str
    kind: str


@final
@record
class MapHop:
    symbol: str
    hops: int


@final
@record
class MapData:
    base: str | None
    groups: FrozenList[MapGroup]
    symbols: FrozenList[MapSymbol]
    edges: FrozenList[MapEdge]
    changes: FrozenList[MapChange]
    dependents: FrozenList[MapHop]
    tests: FrozenList[str]


def _parent(path: PurePosixPath) -> MapGroupId | None:
    parent = str(path.parent)
    return None if parent == CURRENT else MapGroupId(parent)


def _directories(files: OrderedSequence[str]) -> FrozenList[str]:
    return FrozenList(
        sorted(
            FrozenOrderedSet(
                str(directory)
                for file in files
                for directory in PurePosixPath(file).parents
                if str(directory) != CURRENT
            )
        )
    )


def _group(path: str) -> MapGroup:
    pure = PurePosixPath(path)
    return MapGroup(id=MapGroupId(path), name=pure.name, parent=_parent(pure))


def groups(files: Iterable[str]) -> FrozenList[MapGroup]:
    paths = FrozenList(files)
    return FrozenList(map(_group, (*_directories(paths), *paths)))


def _symbols(symbols: OrderedSequence[Symbol]) -> OrderedSequence[MapSymbol]:
    tests = FrozenOrderedSet(affected_tests(symbols))
    return FrozenList(
        MapSymbol(
            id=MapSymbolId(str(symbol.id)),
            name=str(symbol.id.qualname),
            file=MapFile(str(symbol.id.path)),
            kind=kind_of(symbol).value,
            role=MapRole.TEST if symbol.id in tests else MapRole.CODE,
        )
        for symbol in symbols
    )


def _drawn(edge: Edge, *, present: OrderedSet[SymbolId]) -> bool:
    return edge.src != edge.dst and edge.src in present and edge.dst in present


def drawn_edges(
    symbols: OrderedSequence[Symbol], *, edges: OrderedSequence[Edge]
) -> FrozenList[Edge]:
    present = FrozenOrderedSet(symbol.id for symbol in symbols)
    return FrozenList(
        FrozenOrderedSet(
            edge for edge in edges if _drawn(edge, present=present)
        )
    )


def _by_distance(impact: Impact) -> FrozenList[tuple[SymbolId, int]]:
    return nearest_first(impact.reach)


def map_edges(edges: OrderedSequence[Edge]) -> OrderedSequence[MapEdge]:
    return FrozenList(
        MapEdge(
            src=str(edge.src),
            dst=str(edge.dst),
            kind=edge.kind.value,
            link=MapLink.EXACT
            if edge.evidence is Evidence.SCIP
            else MapLink.NAMED,
        )
        for edge in edges
    )


def _dependents(impact: Impact) -> OrderedSequence[MapHop]:
    return FrozenList(
        MapHop(symbol=str(sid), hops=hops) for sid, hops in _by_distance(impact)
    )


def map_data(codemap: CodeMap) -> MapData:
    symbols = codemap.symbols
    files = FrozenList(
        FrozenOrderedSet(str(symbol.id.path) for symbol in symbols)
    )
    return MapData(
        base=codemap.base,
        groups=groups(files),
        symbols=FrozenList(_symbols(symbols)),
        edges=FrozenList(map_edges(drawn_edges(symbols, edges=codemap.edges))),
        changes=FrozenList(
            MapChange(symbol=str(change.symbol_id), kind=change_label(change))
            for change in codemap.changes
        ),
        dependents=FrozenList(_dependents(codemap.impact)),
        tests=FrozenList(str(test) for test in codemap.impact.tests),
    )


def embedded(data: MapData) -> str:
    symbols = FrozenList(
        FrozenOrderedDict((
            ("id", symbol.id),
            ("name", symbol.name),
            ("file", symbol.file),
            ("kind", symbol.kind),
            ("test", symbol.test),
        ))
        for symbol in data.symbols
    )
    edges = FrozenList(
        FrozenOrderedDict((
            ("src", edge.src),
            ("dst", edge.dst),
            ("kind", edge.kind),
            ("exact", edge.exact),
        ))
        for edge in data.edges
    )
    document = FrozenOrderedDict.of(asdict(data)) | FrozenOrderedDict((
        ("symbols", symbols),
        ("edges", edges),
    ))
    return dumps(document, separators=(",", ":"), default=dict).replace(
        "<", "\\u003c"
    )


def _title(base: str | None) -> str:
    match base:
        case None:
            return "Codebase map"
        case revision:
            return f"Codebase map: changes since {revision}"


def page(codemap: CodeMap) -> str:
    title = escape(_title(codemap.base))
    return "".join((
        '<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n',
        f"<title>{title}</title>\n<style>{STYLE}</style>\n",
        f'<script src="{CYTOSCAPE}" integrity="{CYTOSCAPE_INTEGRITY}" crossorigin="anonymous"></script>\n',
        f"</head>\n<body>\n<header><strong>{title}</strong>\n",
        '<input id="search" list="symbols" placeholder="Find a symbol">\n',
        '<datalist id="symbols"></datalist>\n',
        f"<span>{''.join(LEGEND)}</span></header>\n",
        '<main><div id="graph"></div><pre id="info"></pre></main>\n',
        '<script type="application/json" id="map-data">',
        embedded(map_data(codemap)),
        f"</script>\n<script>{SCRIPT}</script>\n</body>\n</html>\n",
    ))


def _code(text: str) -> str:
    return f"`{text.replace('`', '')}`"


def _section(title: str, *, entries: Iterable[str]) -> str:
    listed = "".join(f"- {entry}\n" for entry in entries) or "None.\n"
    return f"\n### {title}\n\n{listed}"


def _changed(change: Change) -> str:
    match change:
        case SignatureChanged():
            return f"{_code(str(change.symbol_id))}: signature changed"
        case BodyChanged():
            return f"{_code(str(change.symbol_id))}: body changed"
        case _:
            return f"{_code(str(change.symbol_id))}: {change_label(change)}"


def _hop(symbol_id: SymbolId, *, hops: int) -> str:
    return f"{_code(str(symbol_id))} at distance {hops}"


def _counts(codemap: CodeMap) -> str:
    symbols = codemap.symbols
    files = FrozenOrderedSet(symbol.id.path for symbol in symbols)
    edges = drawn_edges(symbols, edges=codemap.edges)
    return (
        f"{len(symbols)} symbols in {len(files)} files, {len(edges)} edges.\n"
    )


def _impact(codemap: CodeMap) -> str:
    impact = codemap.impact
    reach = _by_distance(impact)
    return "".join((
        _section(
            "Changed symbols",
            entries=FrozenList(map(_changed, codemap.changes)),
        ),
        _section(
            "Dependents",
            entries=FrozenList(
                _hop(symbol_id, hops=hops) for symbol_id, hops in reach
            ),
        ),
        _section(
            "Affected tests",
            entries=FrozenList(_code(str(test)) for test in impact.tests),
        ),
    ))


def summary(codemap: CodeMap) -> str:
    header = f"## {_title(codemap.base)}\n\n{_counts(codemap)}"
    match codemap.base:
        case None:
            return header
        case _:
            return header + _impact(codemap)
