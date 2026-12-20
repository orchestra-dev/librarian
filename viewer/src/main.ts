import { elements, overview, readMap, section } from "./graph.ts";

import type Cytoscape from "cytoscape";

interface Identified {
  readonly id: () => string;
}
const single = 1;
const noCases = 0;

declare const cytoscape: typeof Cytoscape;

const padding = 60;
const data = readMap(document.querySelector("#map-data")?.textContent);
const info = document.querySelector("#info");
const search = document.querySelector<HTMLInputElement>("#search");
const container = document.querySelector<HTMLElement>("#graph");
const options = document.querySelector("#symbols");
const style = document.querySelector<HTMLScriptElement>("#graph-style");
if (container && info && search && options && style) {
  const cy = cytoscape({ container });
  cy.style(style.textContent);
  cy.add([...elements(data)]);
  cy.layout({ animate: false, name: "cose", randomize: true }).run();

  const summary = overview(data);
  const symbols = cy.nodes(":childless");
  const cases: ReadonlyMap<string, ReadonlyArray<string>> = new Map(
    data.symbols.map((symbol) => [symbol.id, symbol.cases]),
  );
  const reset = (): void => {
    cy.elements().removeClass("faded focus dependent dependency tested lit");
    info.textContent = summary;
  };

  const focus = (id: string): void => {
    const node = cy.$id(id);
    const dependencies = node.outgoers("node");
    const dependents = node.incomers("node");
    const tests = node.predecessors("node.confirmed_test");
    const candidates = node.predecessors("node.test_candidate");
    const highlight = (): void => {
      reset();
      const near = node.union(dependencies).union(dependents).union(tests).union(candidates);
      symbols.difference(near).addClass("faded");
      cy.edges().difference(node.connectedEdges()).addClass("faded");
      node.connectedEdges().addClass("lit");
      dependencies.addClass("dependency");
      dependents.addClass("dependent");
      tests.addClass("tested");
      candidates.addClass("tested");
      node.addClass("focus");
    };
    highlight();
    const selected = cases.get(id);
    info.textContent = [
      id,
      ...(selected !== undefined && selected.length > noCases
        ? [section("Collected cases in this function unit", selected)]
        : []),
      section(
        "Dependents",
        dependents.map((each: Identified) => each.id()),
      ),
      section(
        "Dependencies",
        dependencies.map((each: Identified) => each.id()),
      ),
      section(
        "Confirmed tests",
        tests.map((each: Identified) => each.id()),
      ),
      section(
        "Test candidates",
        candidates.map((each: Identified) => each.id()),
      ),
    ].join("\n\n");
  };

  cy.on("tap", "node:childless", ({ target }: { readonly target: Identified }) => {
    focus(target.id());
  });
  cy.on("tap", ({ target }: { readonly target: unknown }) => {
    if (target === cy) {
      reset();
    }
  });
  for (const { id } of data.symbols) {
    options.append(new Option(id));
  }
  search.addEventListener("change", () => {
    const term = search.value.trim().toLowerCase();
    if (term !== "") {
      const matches = symbols.filter((node: Identified) => node.id().toLowerCase().includes(term));
      if (matches.nonempty()) {
        cy.fit(matches, padding);
      }
      if (matches.length === single) {
        focus(matches.first().id());
      }
    }
  });
  const changed: ReadonlySet<string> = new Set(data.changes.map(({ symbol }) => symbol));
  const marked = symbols.filter((node: Identified) => changed.has(node.id()));
  if (marked.nonempty()) {
    cy.fit(marked.union(marked.incomers("node")), padding);
  }
  reset();
}
