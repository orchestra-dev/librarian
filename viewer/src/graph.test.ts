import { describe, expect, it } from "@effect/vitest";
import { elements, overview, readMap, section } from "./graph.ts";

const model = readMap(`{
  "base": "main",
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

describe(elements, () => {
  it("groups symbols by file and marks changed symbols, impacted tests and edge evidence", () => {
    expect.assertions(1);
    expect(elements(model)).toStrictEqual([
      { data: { id: "pkg", label: "pkg" } },
      { data: { id: "pkg/a.py", label: "a.py", parent: "pkg" } },
      { classes: "class body", data: { id: "a", label: "changed", parent: "pkg/a.py" } },
      {
        classes: "function confirmed_test impact hit",
        data: { id: "b", label: "test_a", parent: "t.py" },
      },
      {
        classes: "function test_candidate hit",
        data: { id: "c", label: "test_b", parent: "t.py" },
      },
      { classes: "exact", data: { id: "e0", kind: "call", source: "b", target: "a" } },
      { classes: "named", data: { id: "e1", kind: "ref", source: "a", target: "b" } },
    ]);
  });
});

describe(overview, () => {
  it("lists changes by kind with the dependents and linked tests", () => {
    expect.assertions(1);
    expect(overview(model)).toBe(
      'Changed symbols since main:\nbody      a\n\nDependents:\nb\n\nConfirmed tests linked to changed symbols:\nb\n\nTest candidates linked to changed symbols:\nc\n\nPytest collection complete. Cases 2 · Function units 1 · Unmapped 0.\nSelection from /worktree (pytest 9.2) · "--collect-only"',
    );
  });

  it("shows data changes even when no symbol changed", () => {
    expect.assertions(1);
    const data = readMap(
      '{"base":"main","candidates":[],"collection":{"status":"missing","invocation":{"arguments":[],"directory":"","targets":[],"version":""},"case_count":0,"function_count":0,"unmapped_count":0},"groups":[],"symbols":[],"edges":[],"changes":[],"dependents":[],"tests":[],"unmapped":["rates.json"]}',
    );
    expect(overview(data)).toBe(
      "Changed symbols since main:\nnone\n\nDependents:\nnone\n\nConfirmed tests linked to changed symbols:\nnone\n\nTest candidates linked to changed symbols:\nnone\n\nPytest collection missing.\n\nChanged files outside the symbol graph:\nrates.json\n\nThese files can change check keys even when no symbol changes.",
    );
  });

  it("counts symbols and edges without a base", () => {
    expect.assertions(1);
    const plain = readMap(
      '{"base":null,"candidates":[],"collection":{"status":"missing","invocation":{"arguments":[],"directory":"","targets":[],"version":""},"case_count":0,"function_count":0,"unmapped_count":0},"groups":[],"symbols":[],"edges":[],"changes":[],"dependents":[],"tests":[],"unmapped":[]}',
    );
    expect(overview(plain)).toBe("0 symbols, 0 edges.\n\nPytest collection missing.");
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
