import { describe, expect, it } from "@effect/vitest";
import { elements, overview, readMap, section } from "./graph.ts";

const model = readMap(`{
  "base": "main",
  "groups": [
    {"id": "pkg", "name": "pkg", "parent": null},
    {"id": "pkg/a.py", "name": "a.py", "parent": "pkg"}
  ],
  "symbols": [
    {"id": "a", "name": "changed", "file": "pkg/a.py", "kind": "class", "test": false},
    {"id": "b", "name": "test_a", "file": "t.py", "kind": "function", "test": true}
  ],
  "edges": [
    {"src": "b", "dst": "a", "kind": "call", "exact": true},
    {"src": "a", "dst": "b", "kind": "ref", "exact": false}
  ],
  "changes": [{"symbol": "a", "kind": "body"}],
  "dependents": [{"symbol": "b", "hops": 1}],
  "tests": ["b"]
}`);

describe(elements, () => {
  it("groups symbols by file and marks changed symbols, impacted tests and edge evidence", () => {
    expect.assertions(1);
    expect(elements(model)).toStrictEqual([
      { data: { id: "pkg", label: "pkg" } },
      { data: { id: "pkg/a.py", label: "a.py", parent: "pkg" } },
      { classes: "class body", data: { id: "a", label: "changed", parent: "pkg/a.py" } },
      { classes: "function test impact hit", data: { id: "b", label: "test_a", parent: "t.py" } },
      { classes: "exact", data: { id: "e0", kind: "call", source: "b", target: "a" } },
      { classes: "named", data: { id: "e1", kind: "ref", source: "a", target: "b" } },
    ]);
  });
});

describe(overview, () => {
  it("lists changes by kind with the dependents and affected tests", () => {
    expect.assertions(1);
    expect(overview(model)).toBe(
      "Changed since main:\nbody      a\n\nDependents:\nb\n\nAffected tests:\nb",
    );
  });

  it("counts symbols and edges without a base", () => {
    expect.assertions(1);
    const plain = readMap(
      '{"base":null,"groups":[],"symbols":[],"edges":[],"changes":[],"dependents":[],"tests":[]}',
    );
    expect(overview(plain)).toBe(
      "0 symbols, 0 edges.\nClick a symbol for its dependents, dependencies and tests.",
    );
  });
});

describe(section, () => {
  it("sorts the focused symbol's neighbours by name", () => {
    expect.assertions(1);
    expect(section("Dependents", ["z", "a"])).toBe("Dependents (2):\na\nz");
  });

  it("labels an empty list", () => {
    expect.assertions(1);
    expect(section("Tests", [])).toBe("Tests (0):\nnone");
  });
});
