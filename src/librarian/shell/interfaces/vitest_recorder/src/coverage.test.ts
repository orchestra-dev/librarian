import { describe, expect, it } from "@effect/vitest";
import { lineStarts, recorded, runLine, startOf } from "./coverage.ts";
import type { Script } from "./coverage.ts";

const FILE = "/repo/calc.ts";

const script = (overrides: Readonly<Partial<Script>> = {}): Script => ({
  entry: (line, column) => ({ generatedLine: line, originalLine: line * 10 + column }),
  file: FILE,
  starts: [0, 4, 9],
  wrapper: 2,
  ...overrides,
});

describe(lineStarts, () => {
  it("starts the first line at zero and each next line after a newline", () => {
    expect.hasAssertions();
    expect(lineStarts("abc\ndefg\n\nh")).toStrictEqual([0, 4, 9, 10]);
  });

  it("has one line for text without a newline", () => {
    expect.hasAssertions();
    expect(lineStarts("abc")).toStrictEqual([0]);
  });
});

describe(startOf, () => {
  it("starts the module itself when the offset is in the wrapper", () => {
    expect.hasAssertions();
    expect(startOf(script(), 1)).toStrictEqual({ file: FILE, kind: "module" });
  });

  it("maps the first line past the wrapper and counts lines from one", () => {
    expect.hasAssertions();
    expect(startOf(script(), 2)).toStrictEqual({ file: FILE, kind: "function", line: 1 });
    expect(startOf(script(), 3)).toStrictEqual({ file: FILE, kind: "function", line: 2 });
  });

  it("places an offset on the line it falls in and keeps the column there", () => {
    expect.hasAssertions();
    expect(startOf(script(), 4)).toStrictEqual({ file: FILE, kind: "function", line: 11 });
    expect(startOf(script(), 8)).toStrictEqual({ file: FILE, kind: "function", line: 15 });
    expect(startOf(script(), 12)).toStrictEqual({ file: FILE, kind: "function", line: 24 });
  });

  it("skips a script without a source map", () => {
    expect.hasAssertions();
    const { file, starts, wrapper } = script();
    expect(startOf({ file, starts, wrapper }, 6)).toBeUndefined();
  });

  it("skips an entry on another generated line", () => {
    expect.hasAssertions();
    const moved = script({ entry: () => ({ generatedLine: 0, originalLine: 3 }) });
    expect(startOf(moved, 6)).toBeUndefined();
  });

  it("skips a position the source map has no entry for", () => {
    expect.hasAssertions();
    expect(startOf(script({ entry: () => ({}) }), 6)).toBeUndefined();
  });

  it("skips an entry without an original line", () => {
    expect.hasAssertions();
    expect(startOf(script({ entry: (line) => ({ generatedLine: line }) }), 6)).toBeUndefined();
  });
});

describe(recorded, () => {
  it("records the project's files", () => {
    expect.hasAssertions();
    expect(recorded(FILE, "/lib/setup.ts")).toBe(true);
  });

  it("leaves out the recorder itself and installed packages", () => {
    expect.hasAssertions();
    expect(recorded("/lib/setup.ts", "/lib/setup.ts")).toBe(false);
    expect(recorded("/repo/node_modules/vitest/index.js", "/lib/setup.ts")).toBe(false);
  });
});

describe(runLine, () => {
  it("writes a test's run as one JSON line", () => {
    expect.hasAssertions();
    const run = { file: "/repo/calc.test.ts", kind: "test", test: "calc > doubles" } as const;
    expect(runLine(run, [{ file: FILE, kind: "function", line: 3 }])).toBe(
      '{"file":"/repo/calc.test.ts","kind":"test","test":"calc > doubles",' +
        '"starts":[{"file":"/repo/calc.ts","kind":"function","line":3}]}\n',
    );
  });

  it("writes what importing the file ran as one JSON line", () => {
    expect.hasAssertions();
    const run = { file: "/repo/calc.test.ts", kind: "import" } as const;
    expect(runLine(run, [{ file: FILE, kind: "module" }])).toBe(
      '{"file":"/repo/calc.test.ts","kind":"import",' +
        '"starts":[{"file":"/repo/calc.ts","kind":"module"}]}\n',
    );
  });
});
