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
const relationship = struct({
  aspect: text,
  consumer: text,
  evidence: text,
  input: text,
  kind: text,
  resolution: text,
});
const check = struct({
  changed_inputs: nullable(textItems),
  id: text,
  key: text,
  name: text,
  origin: text,
  previous_key: text,
  previous_result: text,
  reason: text,
});
const graph = struct({
  base: nullable(text),
  candidates: textItems,
  changed_files: textItems,
  changes: items(struct({ kind: text, symbol: text })),
  checks: items(check),
  collection,
  dependents: items(struct({ hops: count, symbol: text })),
  edges: items(struct({ dst: text, exact: flag, kind: text, src: text })),
  groups: items(group),
  limitations: textItems,
  packages: items(struct({ name: text, root: text })),
  relationships: items(relationship),
  symbols: items(symbolSchema),
  tests: textItems,
  unmapped: textItems,
  verification: textItems,
});

type Graph = typeof graph.Type;
const readMap = decodeUnknownSync(fromJsonString(graph));

type Relationship = typeof relationship.Type;
type Direction = "input" | "consumer";

type Neighbors = (id: string) => Graph["relationships"];
type Destination = (id: string) => boolean;

interface Path {
  readonly id: string;
  readonly last?: { readonly edge: Relationship; readonly from: Path };
}

const connections = (edges: Graph["relationships"], endpoint: Direction): Neighbors => {
  const grouped = Map.groupBy(edges, (edge) => edge[endpoint]);
  return (id) => grouped.get(id) ?? [];
};

const retrace = (path: Path): Graph["relationships"] => {
  const steps = Array.of<Relationship>();
  for (let { last } = path; last !== undefined; { last } = last.from) {
    steps.push(last.edge);
  }
  return steps.toReversed();
};

const route = (
  start: string,
  destination: Destination,
  outgoing: Neighbors,
): Graph["relationships"] => {
  const visited = new Set([start]);
  const queue = Array.of<Path>({ id: start });
  for (const current of queue) {
    if (destination(current.id)) {
      return retrace(current);
    }
    for (const edge of outgoing(current.id)) {
      if (!visited.has(edge.consumer)) {
        visited.add(edge.consumer);
        queue.push({ id: edge.consumer, last: { edge, from: current } });
      }
    }
  }
  return [];
};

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

export { collectionSummary, connections, readMap, route };
export type { Graph, Relationship };
