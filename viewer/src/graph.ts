import {
  Number as count,
  decodeUnknownSync,
  Boolean as flag,
  fromJsonString,
  Array as items,
  NullOr as nullable,
  Struct as struct,
  String as text,
} from "effect/Schema";
import type Cytoscape from "cytoscape";

const group = struct({ id: text, name: text, parent: nullable(text) });
const graph = struct({
  base: nullable(text),
  changes: items(struct({ kind: text, symbol: text })),
  dependents: items(struct({ hops: count, symbol: text })),
  edges: items(struct({ dst: text, exact: flag, kind: text, src: text })),
  groups: items(group),
  symbols: items(struct({ file: text, id: text, kind: text, name: text, test: flag })),
  tests: items(text),
  unmapped: items(text),
});

type Graph = typeof graph.Type;
const readMap = decodeUnknownSync(fromJsonString(graph));

const elements = (data: Graph): ReadonlyArray<Cytoscape.ElementDefinition> => {
  const changed = new Map(data.changes.map(({ symbol, kind }) => [symbol, kind]));
  const reached = new Set(data.dependents.map(({ symbol }) => symbol));
  const hit = new Set(data.tests);
  return [
    ...data.groups.map(({ id, name, parent }) => ({
      data: parent === null ? { id, label: name } : { id, label: name, parent },
    })),
    ...data.symbols.map(({ id, name, file, kind, test }) => ({
      classes: [
        kind,
        test ? "test" : "",
        changed.get(id) ?? "",
        reached.has(id) ? "impact" : "",
        hit.has(id) ? "hit" : "",
      ]
        .filter((mark) => mark !== "")
        .join(" "),
      data: { id, label: name, parent: file },
    })),
    ...data.edges.map(({ src, dst, kind, exact }, index) => ({
      classes: exact ? "exact" : "named",
      data: { id: `e${index}`, kind, source: src, target: dst },
    })),
  ];
};

const labelWidth = 9;
const lines = (entries: ReadonlyArray<string>): string => entries.join("\n") || "none";
const overview = (data: Graph): string => {
  if (data.base === null) {
    return `${data.symbols.length} symbols, ${data.edges.length} edges.\nClick a symbol for its dependents, dependencies and tests.`;
  }
  const changes = data.changes.map(({ symbol, kind }) => `${kind.padEnd(labelWidth)} ${symbol}`);
  const dependents = data.dependents.map(({ symbol }) => symbol);
  const files = data.unmapped.join("\n");
  const outside =
    files === ""
      ? ""
      : `\n\nChanged files outside the symbol graph:\n${files}\n\nThese files can change check keys even when no symbol changes.`;
  return `Changed symbols since ${data.base}:\n${lines(changes)}\n\nDependents:\n${lines(dependents)}\n\nTests linked to changed symbols:\n${lines(data.tests)}${outside}`;
};
const section = (heading: string, ids: ReadonlyArray<string>): string =>
  `${heading} (${ids.length}):\n${lines(ids.toSorted())}`;

export { elements, overview, readMap, section };
