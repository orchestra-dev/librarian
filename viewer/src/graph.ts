import {
  Number as count,
  decodeUnknownSync,
  Boolean as flag,
  fromJsonString,
  Array as items,
  Literals as literals,
  NullOr as nullable,
  Struct as struct,
  String as text,
} from "effect/Schema";
import type Cytoscape from "cytoscape";

const group = struct({ id: text, name: text, parent: nullable(text) });
const textItems = items(text);
const invocationSchema = struct({
  arguments: textItems,
  directory: text,
  targets: textItems,
  version: text,
});
const statusSchema = literals(["missing", "unreadable", "partial", "outdated", "complete"]);
const collection = struct({
  case_count: count,
  function_count: count,
  invocation: invocationSchema,
  status: statusSchema,
  unmapped_count: count,
});
const roleSchema = literals(["code", "confirmed_test", "test_candidate"]);
const symbolSchema = struct({
  cases: textItems,
  file: text,
  id: text,
  kind: text,
  name: text,
  role: roleSchema,
});
const graph = struct({
  base: nullable(text),
  candidates: textItems,
  changes: items(struct({ kind: text, symbol: text })),
  collection,
  dependents: items(struct({ hops: count, symbol: text })),
  edges: items(struct({ dst: text, exact: flag, kind: text, src: text })),
  groups: items(group),
  symbols: items(symbolSchema),
  tests: textItems,
  unmapped: textItems,
});

type Graph = typeof graph.Type;
const readMap = decodeUnknownSync(fromJsonString(graph));

const elements = (data: Graph): ReadonlyArray<Cytoscape.ElementDefinition> => {
  const changed = new Map(data.changes.map(({ symbol, kind }) => [symbol, kind]));
  const reached = new Set(data.dependents.map(({ symbol }) => symbol));
  const hit = new Set([...data.tests, ...data.candidates]);
  return [
    ...data.groups.map(({ id, name, parent }) => ({
      data: parent === null ? { id, label: name } : { id, label: name, parent },
    })),
    ...data.symbols.map(({ id, name, file, kind, role }) => ({
      classes: [
        kind,
        role === "code" ? "" : role,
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
const collectionSummary = ({
  status,
  invocation,
  case_count,
  function_count,
  unmapped_count,
}: Graph["collection"]): string => {
  const counts =
    status === "complete" || status === "partial"
      ? ` Cases ${case_count} · Function units ${function_count} · Unmapped ${unmapped_count}.`
      : "";
  const selection =
    invocation.directory === ""
      ? ""
      : `
Selection from ${invocation.directory} (pytest ${invocation.version}) · ${invocation.arguments.map((argument) => JSON.stringify(argument)).join(" ")}`;
  return `Pytest collection ${status}.${counts}${selection}`;
};

const overview = (data: Graph): string => {
  const collected = collectionSummary(data.collection);
  if (data.base === null) {
    return `${data.symbols.length} symbols, ${data.edges.length} edges.\n\n${collected}`;
  }
  const changes = data.changes.map(({ symbol, kind }) => `${kind.padEnd(labelWidth)} ${symbol}`);
  const dependents = data.dependents.map(({ symbol }) => symbol);
  const files = data.unmapped.join("\n");
  const outside =
    files === ""
      ? ""
      : `\n\nChanged files outside the symbol graph:\n${files}\n\nThese files can change check keys even when no symbol changes.`;
  return `Changed symbols since ${data.base}:\n${lines(changes)}\n\nDependents:\n${lines(dependents)}\n\nConfirmed tests linked to changed symbols:\n${lines(data.tests)}\n\nTest candidates linked to changed symbols:\n${lines(data.candidates)}\n\n${collected}${outside}`;
};
const section = (heading: string, ids: ReadonlyArray<string>): string =>
  `${heading} (${ids.length}):\n${lines(ids.toSorted())}`;

export { elements, overview, readMap, section };
