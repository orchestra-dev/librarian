import { collectionSummary, connections, readMap, route } from "./graph.ts";
import { describe, expect, it } from "@effect/vitest";

const model = readMap(`{
  "base": "main",
  "packages": [], "checks": [], "changed_files": [], "limitations": [], "relationships": [], "verification": [],
  "candidates": ["c"],
  "collection": {
    "status": "complete",
    "invocation": {"directory": "/worktree", "arguments": ["--collect-only"], "targets": ["tests"], "version": "9.2"},
    "case_count": 2,
    "function_count": 1,
    "unmapped_count": 0
  },
  "groups": [
    {"id": "pkg", "name": "pkg", "parent": null},
    {"id": "pkg/a.py", "name": "a.py", "parent": "pkg"}
  ],
  "symbols": [
    {"id": "a", "name": "changed", "file": "pkg/a.py", "kind": "class", "role": "code", "cases": []},
    {"id": "b", "name": "test_a", "file": "t.py", "kind": "function", "role": "confirmed_test", "cases": ["t.py::test_a[x]", "t.py::test_a[y]"]},
    {"id": "c", "name": "test_b", "file": "t.py", "kind": "function", "role": "test_candidate", "cases": []}
  ],
  "edges": [
    {"src": "b", "dst": "a", "kind": "call", "exact": true},
    {"src": "a", "dst": "b", "kind": "ref", "exact": false}
  ],
  "changes": [{"symbol": "a", "kind": "body"}],
  "dependents": [{"symbol": "b", "hops": 1}],
  "tests": ["b"],
  "unmapped": []
}`);

describe(route, () => {
  it("finds the shortest declared path from a build input to a consumer", () => {
    expect.assertions(1);
    const edge = { aspect: "body", evidence: "declaration", resolution: "resolved" };
    const relationships = [
      { ...edge, consumer: "build", input: "source", kind: "build_input" },
      { ...edge, consumer: "asset", input: "build", kind: "produced_by" },
      { ...edge, consumer: "reader", input: "asset", kind: "consumes" },
    ];
    expect(
      route("source", (id) => id === "reader", connections(relationships, "input")),
    ).toStrictEqual(relationships);
  });

  it("keeps the shortest path through cycles and reports a missing route", () => {
    expect.assertions(3);
    const edge = { aspect: "body", evidence: "declaration", kind: "read", resolution: "resolved" };
    const direct = { ...edge, consumer: "reader", input: "source" };
    const outgoing = connections(
      [
        { ...edge, consumer: "other", input: "source" },
        { ...edge, consumer: "source", input: "other" },
        { ...edge, consumer: "reader", input: "other" },
        direct,
      ],
      "input",
    );
    expect(route("source", (id) => id === "reader", outgoing)).toStrictEqual([direct]);
    expect(route("source", (id) => id === "missing", outgoing)).toStrictEqual([]);
    expect(route("source", (id) => id === "source", outgoing)).toStrictEqual([]);
  });
});

describe(collectionSummary, () => {
  it("reports the pytest selection and collected counts", () => {
    expect.assertions(1);
    expect(collectionSummary(model.collection)).toBe(
      'Pytest collection complete. Cases 2 · Function units 1 · Unmapped 0.\nSelection from /worktree (pytest 9.2) · "--collect-only"',
    );
  });

  it("reports absence separately from a completed collection", () => {
    expect.assertions(1);
    expect(
      collectionSummary({
        ...model.collection,
        invocation: { arguments: [], directory: "", targets: [], version: "" },
        status: "missing",
      }),
    ).toBe("Pytest collection missing.");
  });
});
