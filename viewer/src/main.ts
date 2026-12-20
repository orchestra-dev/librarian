import type { Graph, Relationship } from "./graph.ts";
import { collectionSummary, connections, readMap, route } from "./graph.ts";

type View = ReadonlyArray<HTMLElement>;
type Open = (id: string) => void;
type Pick = (id: string, label?: string, note?: string) => HTMLElement;

const first = 0;
const limit = 60;
const compact = 8;
const empty = "";
const data = readMap(document.querySelector("#map-data")?.textContent);
const inputs = connections(data.relationships, "consumer");
const consumers = connections(data.relationships, "input");
const symbols: ReadonlyMap<string, Graph["symbols"][number]> = new Map(
  data.symbols.map((item) => [item.id, item]),
);
const checks: ReadonlyMap<string, Graph["checks"][number]> = new Map(
  data.checks.map((item) => [item.id, item]),
);
const changes: ReadonlyMap<string, string> = new Map(
  data.changes.map(({ kind, symbol }) => [symbol, kind]),
);
const unmapped: ReadonlySet<string> = new Set(data.unmapped);
const folders = Map.groupBy(data.groups, (group) => group.parent ?? empty);
const definitions = Map.groupBy(data.symbols, (symbol) => symbol.file);
const products = data.relationships.filter((edge) => edge.kind === "produced_by");
const limits = [...data.verification, ...data.limitations] as const;
const targets: ReadonlySet<string> = new Set([
  ...checks.keys(),
  ...data.symbols.filter((symbol) => symbol.role !== "code").map(({ id }) => id),
  ...data.relationships
    .filter((edge) => edge.kind === "consumes" || edge.kind === "verifies")
    .map((edge) => edge.consumer),
]);
const names = [
  ...new Set([
    ...data.groups.map(({ id }) => id),
    ...data.changed_files,
    ...data.packages.map(({ root }) => root),
    ...changes.keys(),
    ...symbols.keys(),
    ...checks.keys(),
    ...data.relationships.flatMap(({ consumer, input }) => [consumer, input]),
  ]),
].toSorted();

const element = (tag: string, content: string, style = empty): HTMLElement => {
  const node = document.createElement(tag);
  node.textContent = content;
  node.className = style;
  return node;
};

const button = (label: string, action: () => void, note = empty): HTMLButtonElement => {
  const result = document.createElement("button");
  result.type = "button";
  result.append(element("span", label));
  if (note !== empty) {
    result.append(element("small", note));
  }
  result.addEventListener("click", action);
  return result;
};

const list = <Item>(
  label: string,
  records: ReadonlyArray<Item>,
  row: (value: Item) => HTMLElement,
): View => {
  if (records.length === first) {
    return [];
  }
  const panel = document.createElement("details");
  panel.open = records.length <= compact;
  panel.append(element("summary", `${label} (${records.length})`));
  const more = (offset: number): void => {
    const next = offset + limit;
    const rows = records.slice(offset, next).map((record) => row(record));
    panel.append(...rows);
    if (offset > first) {
      rows.at(first)?.focus();
    }
    if (next < records.length) {
      const show = button("Show more", () => {
        show.remove();
        more(next);
      });
      panel.append(show);
    }
  };
  more(first);
  return [panel];
};

const nameOf = (id: string): string => checks.get(id)?.name ?? (id || "Repository root");
const describe = (edge: Relationship): string =>
  [edge.kind.replaceAll("_", " "), edge.aspect, edge.evidence, edge.resolution]
    .filter((part) => part !== empty)
    .join(" · ");

const pickWith =
  (open: Open): Pick =>
  (id, label = nameOf(id), note = empty) =>
    button(
      label,
      () => {
        open(id);
      },
      note,
    );

const checkDetails = (check: Graph["checks"][number]): View => [
  element("p", check.reason, "result"),
  ...(check.origin === empty ? [] : [element("p", `Recorded at ${check.origin}`, "mono")]),
  element("p", check.previous_result, "mono"),
  ...(check.changed_inputs
    ? list("Changed check inputs", check.changed_inputs, (input) => element("p", input, "mono"))
    : [element("p", "Input comparison unavailable.")]),
  ...list(
    "Check keys",
    [
      ...(check.key === empty ? [] : [`Current  ${check.key}`]),
      ...(check.previous_key === empty ? [] : [`Previous  ${check.previous_key}`]),
    ],
    (line) => element("p", line, "mono"),
  ),
];

const shortest = (id: string, pick: Pick): View => {
  const path = route(id, (node) => targets.has(node), consumers);
  if (path.length === first) {
    return targets.has(id)
      ? []
      : [element("p", "No path to a check or build consumer in the available graph.", "note")];
  }
  return [
    element("h3", "Shortest path to a check or build consumer"),
    ...path.map((edge) =>
      pick(edge.consumer, `${nameOf(edge.input)} → ${nameOf(edge.consumer)}`, describe(edge)),
    ),
  ];
};

const connectionsFor = (id: string, pick: Pick): View => [
  ...list("Files and folders", folders.get(id) ?? [], (item) => pick(item.id, item.name)),
  ...list("Definitions", definitions.get(id) ?? [], (item) => pick(item.id, item.name, item.kind)),
  ...list("Inputs", inputs(id), (edge) => pick(edge.input, nameOf(edge.input), describe(edge))),
  ...list("Consumers", consumers(id), (edge) =>
    pick(edge.consumer, nameOf(edge.consumer), describe(edge)),
  ),
];

const detail = (id: string, pick: Pick): View => {
  const symbol = symbols.get(id);
  const check = checks.get(id);
  const status = [changes.get(id), symbol?.kind, symbol?.role.replaceAll("_", " ")]
    .filter((label) => label !== undefined)
    .join(" · ");
  return [
    element("p", status || (check ? "Check" : "Graph detail"), "eyebrow"),
    element("h2", nameOf(id)),
    ...(check === undefined ? [] : checkDetails(check)),
    ...(symbol === undefined
      ? []
      : [
          pick(symbol.file),
          ...list("Collected cases", symbol.cases, (name) => element("p", name, "mono")),
        ]),
    ...shortest(id, pick),
    ...connectionsFor(id, pick),
    ...list("Evidence limits", limits, (message) => element("p", message, "note")),
  ];
};

const inventory = (): View => [
  element("h3", "Pytest collection"),
  element("p", collectionSummary(data.collection), "mono"),
  ...(data.collection.status === "complete"
    ? []
    : [
        element(
          "p",
          "Save current pytest cases with python -m pytest -p librarian.shell.interfaces.inventory --collect-only in the project's pytest environment.",
          "note",
        ),
      ]),
];

const home = (pick: Pick): View => [
  element("p", "Review overview", "eyebrow"),
  element(
    "h2",
    `${data.symbols.length.toLocaleString()} definitions · ${data.relationships.length.toLocaleString()} relationships`,
  ),
  ...limits.map((message) => element("p", message, "note")),
  ...list("Changed files", data.changed_files, (id) =>
    pick(id, id, unmapped.has(id) ? "No changed definition · may still affect checks" : empty),
  ),
  ...list("Checks", data.checks, (check) => pick(check.id, check.name, check.reason)),
  ...list("Changed definitions", data.changes, (change) =>
    pick(change.symbol, change.symbol, change.kind),
  ),
  ...list("Confirmed tests linked to changes", data.tests, (id) => pick(id)),
  ...list("Test candidates linked to changes", data.candidates, (id) => pick(id)),
  ...list("Packages", data.packages, (item) => pick(item.root, item.name, item.root)),
  ...list("Build products", products, (edge) => pick(edge.consumer, edge.consumer, edge.input)),
  ...inventory(),
];

const searchView = (query: string, pick: Pick): View => {
  const term = query.trim().toLowerCase();
  const matches =
    term === empty
      ? (folders.get(empty) ?? []).map(({ id }) => id)
      : names.filter((id) => nameOf(id).toLowerCase().includes(term));
  return [
    element("h2", term === empty ? "Source" : `Search results (${matches.length})`),
    ...matches.slice(first, limit).map((id) => pick(id)),
    ...(matches.length > limit ? [element("p", "Refine your search to see more results.")] : []),
  ];
};

const controls = {
  back: document.querySelector<HTMLButtonElement>("#back"),
  graph: document.querySelector<HTMLElement>("#graph"),
  info: document.querySelector<HTMLElement>("#info"),
  search: document.querySelector<HTMLInputElement>("#search"),
} as const;

const start = (): void => {
  const { back, graph, info, search } = controls;
  if (search && graph && info && back) {
    const history = Array.of<() => void>();
    const show = (view: () => View): void => {
      const previous = [...info.childNodes];
      const focus = document.querySelector<HTMLElement>(":focus");
      history.push(() => {
        info.replaceChildren(...previous);
        focus?.focus();
      });
      info.replaceChildren(...view());
      back.disabled = false;
      info.focus();
    };
    const pick: Pick = pickWith((id) => {
      show(() => detail(id, pick));
    });
    const update = (): void => {
      graph.replaceChildren(...searchView(search.value, pick));
    };
    back.addEventListener("click", () => {
      history.pop()?.();
      back.disabled = history.length === first;
    });
    search.addEventListener("input", update);
    update();
    info.replaceChildren(...home(pick));
  }
};

start();
